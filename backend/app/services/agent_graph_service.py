"""
AeroGuard — Orquestador Agéntico LangGraph con Bucle Real de Decisión

Ciclo explícito (StateGraph + espejo secuencial si falta wheel opcional):
  perceive -> guardrail_in
    |-- blocked -> finalize_blocked -> persist_and_trace -> END
    |-- allowed -> retrieve_rag -> agent_decide
                     ^                 |  |
                     | (tool_calls)    |  +--> execute_tools --+
                     +-----------------+                       |
                     ^                                         v
                     +-- retry (<2) <-- guardrail_out <--------+
                                             |
                                             v
                                     persist_and_trace -> END

Soporta proveedores OpenAI-compatible gratuitos (OpenRouter `openrouter/free`, Google Gemini)
y DeepSeek con native tool-calling y failover automático (`auto`: OpenRouter -> Gemini -> DeepSeek),
sin enviar `response_format` junto con `tools`, y con planificador determinista multi-paso offline.
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any, Literal, Mapping, Optional, Sequence, TypedDict

import httpx
import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import database
from app.core.config import settings
from app.models.models import AgentAction, AgentMessage, AgentSession
from app.services.agent_actions_service import get_autonomy_mode, get_kill_switch_state
from app.services.agent_guardrails import (
    evaluate_input_guardrail,
    evaluate_output_guardrail,
    sanitize_untrusted_tool_payload,
    scan_indirect_prompt_injection,
    should_require_grounding,
)
from app.services.agent_llmops import estimate_cost_usd, persist_agent_trace, record_agent_metrics
from app.services.agent_memory_service import (
    compact_session_if_needed,
    load_session_context,
    recall_site_memories,
)
from app.services.agent_rag_service import agent_rag_service
from app.services.agent_tools import OPENAI_TOOL_DEFINITIONS, execute_tool_call

logger = structlog.get_logger(__name__)

MAX_TOOL_ITERATIONS = 4
MAX_GUARDRAIL_RETRIES = 2

try:
    from langchain_core.runnables import RunnableConfig
    from langgraph.graph import END, StateGraph

    HAS_LANGGRAPH = True
except ImportError:  # pragma: no cover
    RunnableConfig = dict  # type: ignore[misc, assignment]
    END = "__end__"
    StateGraph = None
    HAS_LANGGRAPH = False


class AgentGraphState(TypedDict, total=False):
    query: str
    session_id: Optional[str]
    username: str
    user_id: str
    user_role: str
    telemetry: Optional[dict[str, Any]]
    zone: Optional[dict[str, Any]]
    dispatch_event: bool
    proactive: bool
    force_deterministic: bool
    memory_history: list[dict[str, str]]
    context_summary: Optional[str]
    long_term_memories: list[dict[str, Any]]
    guardrail_in_passed: bool
    guardrail_in_category: str
    guardrail_in_reason: str
    rag_citations: list[dict[str, Any]]
    llm_messages: list[dict[str, Any]]
    pending_tool_calls: list[dict[str, Any]]
    iteration: int
    guardrail_retries: int
    guardrail_feedback: str
    tools_called: list[str]
    tool_outputs: dict[str, Any]
    autonomy_mode: str
    kill_switch_active: bool
    kill_switch_reason: Optional[str]
    prompt_version: str
    model_name: str
    estimated_cost_usd: float
    indirect_injection_detected: bool
    indirect_injection_findings: list[dict[str, str]]
    consecutive_tool_errors: int
    circuit_breaker_tripped: bool
    token_budget_exceeded: bool
    handoff: Optional[dict[str, Any]]
    proposed_actions: list[dict[str, Any]]
    executed_actions: list[dict[str, Any]]
    artifacts: list[dict[str, Any]]
    memory_saved: list[str]
    candidate_output: dict[str, Any]
    provider: str
    estimated_tokens: int
    prompt_tokens: int
    completion_tokens: int
    synthesis_attempted: bool
    guardrail_out_passed: bool
    guardrail_out_retryable: bool
    guardrail_out_reason: str
    final_output: dict[str, Any]
    status: str
    node_latencies_ms: dict[str, float]
    spans: list[dict[str, Any]]
    total_latency_ms: float
    trace_id: Optional[str]
    vector_backend: str


def _elapsed_ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000.0, 2)


def _ascii_lower(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def _truncate_clean(text: str, max_chars: int, *, preserve_newlines: bool = False) -> str:
    """Recorta texto en límite de oración o palabra completa sin partir palabras a la mitad."""
    raw = str(text or "")
    if preserve_newlines:
        cleaned = re.sub(r"[ \t]+", " ", raw)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    else:
        cleaned = re.sub(r"\s+", " ", raw).strip()

    if max_chars <= 0:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    if max_chars <= 3:
        return cleaned[:max_chars]

    limit = max_chars - 3
    window = cleaned[: limit + 1]
    min_sentence = max(16, int(limit * 0.45))
    sentence_cut = -1
    for m in re.finditer(r"[.!?](?=\s|$)", window[:limit]):
        if m.end() >= min_sentence:
            sentence_cut = m.end()
    if sentence_cut > 0:
        return cleaned[:sentence_cut].rstrip()

    cut = max(window.rfind(" "), window.rfind("\n"))
    piece = (cleaned[:cut] if cut >= max(8, limit // 3) else cleaned[:limit]).rstrip(" ,;:-–—(")
    if not piece:
        piece = cleaned[:limit].rstrip()
    return f"{piece}..."


def _extract_usage_tokens(
    usage: Optional[Mapping[str, Any]],
    *,
    prompt_chars: int = 0,
    completion_chars: int = 0,
) -> tuple[int, int, int]:
    """Extrae prompt_tokens, completion_tokens y total reales del proveedor (con respaldo conservador)."""
    u = usage if isinstance(usage, Mapping) else {}
    try:
        pt = int(u.get("prompt_tokens") or 0)
    except (TypeError, ValueError):
        pt = 0
    try:
        ct = int(u.get("completion_tokens") or 0)
    except (TypeError, ValueError):
        ct = 0
    try:
        tt = int(u.get("total_tokens") or 0)
    except (TypeError, ValueError):
        tt = 0

    if pt > 0 or ct > 0:
        total = tt if tt >= (pt + ct) else (pt + ct)
        return pt, ct, total
    if tt > 0:
        return tt, 0, tt

    est_pt = max(40, int(prompt_chars // 4))
    est_ct = max(20, int(completion_chars // 4))
    return est_pt, est_ct, est_pt + est_ct


_RAG_INTENT_PATTERN = re.compile(
    r"\b("
    r"protocolo|protocolos|normativa|norma|regla|reglas|reglamento|rac\s*100|aerocivil|"
    r"cota\s*120|120\s*m|jamming|inhibicion|derribo|legal|marco\s*legal|"
    r"crisp-dm|random\s+forest|regresion\s+logistica|k-?means|arima|modelo|modelos|"
    r"postgis|gist|arquitectura|rbac|procedimiento|politica|guia|documentacion|"
    r"cita|citas|manual|criterio|criterios|bird_false_pos|revision\s+humana|"
    r"el\s+dorado|palonegro"
    r")\b",
    re.IGNORECASE,
)
_CONVERSATIONAL_STOPWORDS = {
    "pero", "que", "como", "esta", "esto", "para", "por", "con", "sin", "los", "las",
    "una", "uno", "hay", "son", "del", "mas", "muy", "solo", "ahora", "aqui", "dime",
    "dame", "favor", "hola", "todo", "bien", "algo", "nada", "pasa", "estamos", "tiene",
    "tengo", "puede", "puedes", "quiero", "cual", "cuales", "sobre", "entre", "desde",
    "hacia", "esta", "estan", "ese", "esa", "eso",
}


def _meaningful_query_tokens(query: str) -> list[str]:
    return [
        tok
        for tok in re.findall(r"[a-z0-9_]{3,}", _ascii_lower(query))
        if tok not in _CONVERSATIONAL_STOPWORDS
    ]


def _should_attach_rag_excerpt(
    query: str,
    citations: Sequence[Mapping[str, Any]],
    *,
    has_db_evidence: bool,
) -> bool:
    if not citations:
        return False
    top_score = float(citations[0].get("score") or 0.0)
    if _RAG_INTENT_PATTERN.search(_ascii_lower(query or "")):
        return top_score >= 0.12
    meaningful = _meaningful_query_tokens(query)
    if len(meaningful) < 2:
        return False
    if has_db_evidence:
        return top_score >= 0.38 and len(meaningful) >= 3
    return top_score >= 0.35


def _relevant_rag_for_prompt(query: str, citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not citations:
        return []
    if _RAG_INTENT_PATTERN.search(_ascii_lower(query or "")):
        return citations
    if len(_meaningful_query_tokens(query)) < 2:
        return []
    return [c for c in citations if float(c.get("score") or 0.0) >= 0.28]


def _append_span(
    spans: Optional[list[dict[str, Any]]],
    *,
    span: str,
    status: str,
    duration_ms: float,
    detail: str = "",
    input_summary: str = "",
    output_summary: str = "",
) -> list[dict[str, Any]]:
    out = list(spans or [])
    out.append(
        {
            "span": span,
            "status": status,
            "duration_ms": duration_ms,
            "detail": _truncate_clean(detail, 220),
            "input_summary": _truncate_clean(input_summary, 180),
            "output_summary": _truncate_clean(output_summary, 180),
        }
    )
    return out


def _accumulate_latency(lat: Optional[dict[str, float]], key: str, ms: float) -> dict[str, float]:
    out = dict(lat or {})
    out[key] = round(float(out.get(key, 0.0)) + ms, 2)
    return out


def _route_after_guardrail_in(state: AgentGraphState) -> Literal["blocked", "allowed"]:
    return "allowed" if state.get("guardrail_in_passed") else "blocked"


def _route_after_agent_decide(state: AgentGraphState) -> Literal["execute_tools", "guardrail_out"]:
    pending = state.get("pending_tool_calls") or []
    iteration = int(state.get("iteration", 0))
    if pending and iteration < MAX_TOOL_ITERATIONS:
        return "execute_tools"
    return "guardrail_out"


def _route_after_guardrail_out(state: AgentGraphState) -> Literal["retry_decide", "persist"]:
    return "retry_decide" if state.get("status") == "retry" else "persist"


async def _node_perceive(state: AgentGraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    cfg = (config or {}).get("configurable", {})
    db: Optional[AsyncSession] = cfg.get("db")

    ctx = await load_session_context(
        db,
        session_id=state.get("session_id"),
        user_id=state["user_id"],
        user_role=state.get("user_role", "analyst"),
    )
    ltm = await recall_site_memories(db, query=state.get("query", ""), limit=5)
    autonomy_mode = await get_autonomy_mode(db)
    ks = await get_kill_switch_state(db)
    ks_active = bool(ks.get("active", False))

    ms = _elapsed_ms(t0)
    lat = _accumulate_latency(state.get("node_latencies_ms"), "perceive", ms)
    spans = _append_span(
        state.get("spans"),
        span="perceive",
        status="ok",
        duration_ms=ms,
        detail=(
            f"hist={len(ctx['history'])}, ltm={len(ltm)}, "
            f"resumen={'si' if ctx['context_summary'] else 'no'}, modo={autonomy_mode}, ks={'on' if ks_active else 'off'}"
        ),
        input_summary=f"query={_truncate_clean(str(state.get('query', '')), 100)} | role={state.get('user_role', 'analyst')}",
        output_summary=f"autonomy={autonomy_mode}, kill_switch={ks_active}, ltm={len(ltm)}",
    )
    handoff_data = state.get("handoff")
    if isinstance(handoff_data, Mapping):
        spans = _append_span(
            spans,
            span="handoff:sentinel->commander",
            status="ok",
            duration_ms=0.1,
            detail=str(handoff_data.get("reason") or "Escalamiento desde Agente 1 (Centinela)"),
            input_summary=f"from={handoff_data.get('from_agent', 'Agente 1 · Centinela')}",
            output_summary=f"to={handoff_data.get('to_agent', 'Agente 2 · Comandante')}",
        )
    return {
        "memory_history": ctx["history"],
        "context_summary": ctx["context_summary"],
        "long_term_memories": ltm,
        "autonomy_mode": autonomy_mode,
        "kill_switch_active": ks_active,
        "kill_switch_reason": ks.get("reason"),
        "prompt_version": settings.AGENT_PROMPT_VERSION,
        "node_latencies_ms": lat,
        "spans": spans,
    }


async def _node_guardrail_in(state: AgentGraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    res = evaluate_input_guardrail(
        query=state.get("query", ""),
        user_role=state.get("user_role", "analyst"),
        dispatch_requested=bool(state.get("dispatch_event", False)),
    )
    passed = res.passed
    category = res.category
    reason = res.reason
    ind_detected = False
    ind_findings: list[dict[str, str]] = []

    if passed:
        ind = scan_indirect_prompt_injection(
            {"telemetry": state.get("telemetry"), "zone": state.get("zone")},
            source="request_context",
        )
        if ind["detected"]:
            passed = False
            category = "indirect_prompt_injection"
            first_path = ind["findings"][0]["path"]
            reason = (
                f"Bloqueado por Guardrail de Entrada: posible prompt injection indirecto "
                f"detectado en metadatos ({first_path})."
            )
            ind_detected = True
            ind_findings = list(ind["findings"])[:6]

    ms = _elapsed_ms(t0)
    lat = _accumulate_latency(state.get("node_latencies_ms"), "guardrail_in", ms)
    spans = _append_span(
        state.get("spans"),
        span="guardrail_in",
        status="ok" if passed else "blocked",
        duration_ms=ms,
        detail=category,
        input_summary=f"role={state.get('user_role', 'analyst')}, tel={bool(state.get('telemetry'))}",
        output_summary=f"passed={passed}, cat={category}",
    )
    return {
        "guardrail_in_passed": passed,
        "guardrail_in_category": category,
        "guardrail_in_reason": reason,
        "indirect_injection_detected": ind_detected,
        "indirect_injection_findings": ind_findings,
        "query": res.sanitized_query or state.get("query", ""),
        "node_latencies_ms": lat,
        "spans": spans,
    }


async def _node_finalize_blocked(state: AgentGraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    reason = state.get("guardrail_in_reason") or "Consulta rechazada por política de seguridad."
    blocked_out = {
        "summary": reason,
        "recommended_action": "BLOQUEADO_POR_GUARDRAIL",
        "priority": "BLOCKED",
        "confidence_note": f"Guardrail de entrada activado ({state.get('guardrail_in_category', 'policy')}).",
        "citations": [],
        "tools_used": [],
        "proposed_actions": [],
        "artifacts": [],
        "memory_saved": [],
        "human_review_required": True,
        "grounding_verified": True,
    }
    ms = _elapsed_ms(t0)
    lat = _accumulate_latency(state.get("node_latencies_ms"), "finalize_blocked", ms)
    spans = _append_span(
        state.get("spans"),
        span="finalize_blocked",
        status="blocked",
        duration_ms=ms,
        detail=str(state.get("guardrail_in_category", "policy")),
        input_summary=str(state.get("guardrail_in_category", "policy")),
        output_summary="BLOQUEADO_POR_GUARDRAIL",
    )
    return {
        "final_output": blocked_out,
        "guardrail_out_passed": True,
        "guardrail_out_retryable": False,
        "guardrail_out_reason": "blocked_at_input",
        "provider": "guardrail_policy",
        "model_name": "guardrail_policy",
        "estimated_cost_usd": 0.0,
        "status": "blocked_input",
        "rag_citations": [],
        "tools_called": [],
        "tool_outputs": {},
        "proposed_actions": [],
        "artifacts": [],
        "memory_saved": [],
        "estimated_tokens": 0,
        "node_latencies_ms": lat,
        "spans": spans,
    }


async def _node_retrieve_rag(state: AgentGraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    citations = agent_rag_service.search(state["query"], top_k=4)
    st = agent_rag_service.status()
    ms = _elapsed_ms(t0)
    lat = _accumulate_latency(state.get("node_latencies_ms"), "retrieve_rag", ms)
    spans = _append_span(
        state.get("spans"),
        span="retrieve_rag",
        status="ok",
        duration_ms=ms,
        detail=f"{len(citations)} citas ({st['vector_backend']})",
        input_summary=_truncate_clean(str(state.get("query", "")), 100),
        output_summary=", ".join(str(c.get("source", "")) for c in citations[:3]) or "0 citas",
    )
    return {
        "rag_citations": citations,
        "vector_backend": st["vector_backend"],
        "node_latencies_ms": lat,
        "spans": spans,
    }


def _extract_memory_note(query: str) -> tuple[str, str, str]:
    q_low = _ascii_lower(query)
    category = "authorized_exception" if "excepcion" in q_low or "autorizad" in q_low else (
        "operator_preference" if "preferencia" in q_low or "siempre" in q_low else "site_fact"
    )
    cleaned = re.sub(r"^(por favor\s+)?(recuerda|guarda en memoria|memoriza|anota)(\s+que)?[:\s]*", "", query.strip(), flags=re.IGNORECASE)
    content = cleaned[:400] or query.strip()[:400]
    key_words = re.findall(r"[a-z0-9]+", _ascii_lower(content))[:4]
    key = "_".join(key_words) or f"memoria_{datetime.now(timezone.utc).strftime('%H%M%S')}"
    return key[:64], content, category


def _deterministic_plan_step(state: AgentGraphState) -> tuple[list[dict[str, Any]], Optional[dict[str, Any]]]:
    iteration = int(state.get("iteration", 0))
    already_called = set(state.get("tools_called") or [])
    tool_outputs = state.get("tool_outputs") or {}
    q_norm = _ascii_lower(state.get("query", ""))
    telemetry = state.get("telemetry")
    zone = state.get("zone") or {"name": "Zona Evaluada", "max_allowed_altitude_m": 120.0}
    proactive = bool(state.get("proactive", False))

    # Iteración 0: recolección de evidencia real en BD y herramientas analíticas (lectura)
    if iteration == 0:
        calls: list[dict[str, Any]] = []
        wants_sim_inject = (
            (not telemetry)
            and (not proactive)
            and (not state.get("kill_switch_active"))
            and ("trigger_simulation_scenario" not in already_called)
            and bool(
                re.search(
                    r"\b(inyecta|inyectar|simula|simular|escenario|prueba\s+con\s+un\s+dron|genera\s+un\s+dron)\b",
                    q_norm,
                )
                and any(
                    k in q_norm
                    for k in ("dron", "intrusion", "palonegro", "ave", "utm", "oleada", "escenario", "incidente")
                )
            )
        )
        if wants_sim_inject:
            if "ave" in q_norm or "falso positivo" in q_norm:
                sim_id = "bird_false_positive"
            elif "utm" in q_norm or "autorizad" in q_norm:
                sim_id = "authorized_utm_flight"
            elif "oleada" in q_norm or "multi" in q_norm:
                sim_id = "multi_threat_wave"
            else:
                sim_id = "critical_airport_intrusion"
            calls.append({"id": "det_sim_inject", "name": "trigger_simulation_scenario", "arguments": {"scenario_id": sim_id}})

        if "get_operational_snapshot" not in already_called:
            calls.append({"id": "det_snap", "name": "get_operational_snapshot", "arguments": {}})

        if (state.get("long_term_memories") or any(k in q_norm for k in ("memoria", "recuerda", "excepcion", "sitio", "historico"))) and "recall_site_memory" not in already_called:
            calls.append({"id": "det_mem_read", "name": "recall_site_memory", "arguments": {"query": state.get("query", ""), "limit": 5}})

        wants_db_detections = wants_sim_inject or (
            (not telemetry)
            and any(
                k in q_norm
                for k in (
                    "deteccion", "dron", "amenaza", "incidente", "briefing", "turno",
                    "estado", "operativ", "activ", "ave", "pajaro", "falso positivo",
                    "geocerca", "perimetro", "resuelve", "resolver", "descarta",
                    "inspecciona", "analiza", "critica", "vuelo", "intrus",
                    "peligro", "riesgo", "seguro", "novedad", "pasando", "si o no",
                    "emergencia", "tranquilo",
                )
            )
        )
        if (wants_db_detections or proactive or "detecciones activas" in q_norm) and "list_active_detections" not in already_called:
            calls.append({"id": "det_list_det", "name": "list_active_detections", "arguments": {"limit": 10}})

        wants_inspect = wants_sim_inject or (
            (not telemetry)
            and (
                proactive
                or any(
                    k in q_norm
                    for k in (
                        "amenaza", "deteccion", "incidente", "briefing", "turno",
                        "ave", "pajaro", "falso positivo", "geocerca", "perimetro",
                        "resuelve", "resolver", "descarta", "inspecciona", "analiza",
                        "critica", "intrus",
                        "peligro", "riesgo", "seguro", "novedad", "pasando", "si o no",
                    )
                )
            )
        )
        if wants_inspect and "inspect_detection_full" not in already_called:
            calls.append({"id": "det_inspect", "name": "inspect_detection_full", "arguments": {}})

        wants_alerts_read = wants_sim_inject or proactive or any(
            k in q_norm
            for k in (
                "alerta", "briefing", "turno", "estado", "operativ", "incidente",
                "falso positivo", "ave", "escala", "reconoce", "triaje", "amenaza", "critica",
                "peligro", "riesgo", "seguro", "novedad", "pasando", "si o no",
                "emergencia", "tranquilo",
            )
        )
        if wants_alerts_read and "list_open_alerts" not in already_called:
            calls.append({"id": "det_list_alerts", "name": "list_open_alerts", "arguments": {"limit": 10}})

        wants_sensors_read = any(
            k in q_norm
            for k in (
                "sensor", "radar", "camara", "acustico", "salud", "degradad",
                "mantenimiento", "calibracion", "cobertura", "briefing", "turno", "estado", "operativ",
            )
        )
        if wants_sensors_read and "list_sensors_health" not in already_called:
            calls.append({"id": "det_sensors", "name": "list_sensors_health", "arguments": {}})

        if any(k in q_norm for k in ("arima", "pronostico", "pico", "tendencia", "futuro", "dias")):
            calls.append({"id": "det_arima", "name": "get_incursion_forecast", "arguments": {}})

        if telemetry:
            calls.append({"id": "det_goal", "name": "evaluate_goal_agent", "arguments": {"drone": telemetry, "zone": zone}})
            ml_payload = {
                "altitude_m": float(telemetry["altitude_m"]) if telemetry.get("altitude_m") is not None else 120.0,
                "speed_ms": float(telemetry["speed_ms"]) if telemetry.get("speed_ms") is not None else 12.0,
                "distance_to_zone_m": float(telemetry["distance_to_zone_m"]) if telemetry.get("distance_to_zone_m") is not None else 250.0,
                "rf_signal_dbm": float(telemetry["rf_signal_dbm"]) if telemetry.get("rf_signal_dbm") is not None else -70.0,
                "ai_confidence": float(telemetry["ai_confidence"]) if telemetry.get("ai_confidence") is not None else 0.85,
                "drone_class": telemetry.get("drone_class") or "quadcopter",
                "flight_pattern": telemetry.get("flight_pattern") or "Directo",
            }
            calls.append({"id": "det_ml", "name": "predict_telemetry_ml", "arguments": ml_payload})

        if calls:
            return calls, None

    # Iteración 1: inspecciona hallazgos del paso 0 y decide acciones reales / HITL o autónomas
    if iteration <= 1 and not state.get("kill_switch_active"):
        action_calls: list[dict[str, Any]] = []
        insp = tool_outputs.get("inspect_detection_full") or {}
        det_info = insp.get("detection") if isinstance(insp.get("detection"), dict) else None
        det_list = tool_outputs.get("list_active_detections") or {}
        det_rows = det_list.get("detections") if isinstance(det_list.get("detections"), list) else []
        alert_list = tool_outputs.get("list_open_alerts") or {}
        alert_rows = alert_list.get("alerts") if isinstance(alert_list.get("alerts"), list) else []
        sensor_list = tool_outputs.get("list_sensors_health") or {}
        sensor_rows = sensor_list.get("sensors") if isinstance(sensor_list.get("sensors"), list) else []

        target_det_id = det_info.get("id") if det_info else (det_rows[0]["id"] if det_rows else None)
        target_alert_id = None
        if alert_rows:
            if any(k in q_norm for k in ("falso positivo", "ave")):
                for a in alert_rows:
                    t_low = _ascii_lower(f"{a.get('title', '')} {a.get('message', '')} {a.get('notes', '')}")
                    if "ave" in t_low or "falso positivo" in t_low or "bird" in t_low:
                        target_alert_id = a.get("id")
                        break
            if not target_alert_id and target_det_id:
                for a in alert_rows:
                    if a.get("detection_id") == target_det_id:
                        target_alert_id = a.get("id")
                        break
            if not target_alert_id:
                target_alert_id = alert_rows[0].get("id")

        if any(k in q_norm for k in ("recuerda", "guarda en memoria", "guardar en memoria", "memoriza", "anota")) and "save_site_memory" not in already_called:
            key, content, category = _extract_memory_note(state.get("query", ""))
            action_calls.append(
                {
                    "id": "det_mem_save",
                    "name": "save_site_memory",
                    "arguments": {"key": key, "content": content, "category": category},
                }
            )

        wants_report = any(k in q_norm for k in ("reporte", "informe forense", "pdf", "excel", "sha-256", "sha256"))
        if wants_report and "generate_forensic_report" not in already_called:
            fmt = "excel" if "excel" in q_norm or "xlsx" in q_norm else "pdf"
            rtype = "alerts" if "alerta" in q_norm else ("detections" if "deteccion" in q_norm else "summary")
            action_calls.append(
                {
                    "id": "det_report",
                    "name": "generate_forensic_report",
                    "arguments": {"format": fmt, "report_type": rtype},
                }
            )

        wants_create_alert = bool(re.search(r"\b(crea|crear|genera|generar|registra|registrar|emite|emitir)\b.*\balerta\b", q_norm))
        if wants_create_alert and "create_operational_alert" not in already_called:
            sev = "critical" if "critica" in q_norm else ("medium" if "media" in q_norm else ("low" if "baja" in q_norm else "high"))
            title_src = f"Alerta operativa C-UAS ({sev.upper()})"
            if det_info:
                title_src = f"Alerta operativa sobre DET-{str(det_info['id'])[:8]} ({sev.upper()})"
            action_calls.append(
                {
                    "id": "det_create_alert",
                    "name": "create_operational_alert",
                    "arguments": {
                        "title": title_src,
                        "message": state.get("query", "")[:500],
                        "severity": sev,
                        "detection_id": target_det_id,
                        "alert_type": "restricted_zone",
                    },
                }
            )

        wants_geofence = (
            "geocerca temporal" in q_norm
            or "perimetro temporal" in q_norm
            or "zona temporal" in q_norm
            or "nueva geocerca" in q_norm
            or bool(re.search(r"\b(crea|crear|genera|generar|establece|dibuja|arma|propon)\b.*\b(geocerca|perimetro|zona)\b", q_norm))
        )
        ml_res = tool_outputs.get("predictive_ml") or insp.get("predictive_ml") or {}
        is_critical_telemetry = bool(ml_res.get("threat_level") in {"HIGH", "CRITICAL"})
        if (wants_geofence or (proactive and is_critical_telemetry)) and "create_temp_geofence" not in already_called:
            if telemetry and telemetry.get("latitude") is not None and telemetry.get("longitude") is not None:
                lat = float(telemetry["latitude"])
                lng = float(telemetry["longitude"])
                geo_label = str(telemetry.get("drone_id") or "Incidente").strip()
            elif det_info and det_info.get("latitude") is not None and det_info.get("longitude") is not None:
                lat = float(det_info["latitude"])
                lng = float(det_info["longitude"])
                geo_label = f"DET-{str(det_info['id'])[:8]}"
            else:
                lat = 7.1254
                lng = -73.1198
                geo_label = str((telemetry or {}).get("drone_id", "Incidente")).strip()
            action_calls.append(
                {
                    "id": "det_geo",
                    "name": "create_temp_geofence",
                    "arguments": {
                        "name": f"Exclusión {geo_label}".strip(),
                        "latitude": lat,
                        "longitude": lng,
                        "radius_m": 400.0 if proactive or is_critical_telemetry else 300.0,
                        "max_altitude_m": 180.0,
                        "duration_minutes": 60,
                        "threat_level": "critical" if proactive or ml_res.get("threat_level") == "CRITICAL" else "high",
                    },
                }
            )

        if "triage_alert" not in already_called:
            if any(k in q_norm for k in ("falso positivo", "descarta alerta", "descartar la alerta", "descartar alerta", "ave")):
                triage_args: dict[str, Any] = {
                    "mode": "mark_false_positive_bird",
                    "justification": "Análisis agéntico identifica patrón compatible con falso positivo aviar.",
                }
                if target_alert_id:
                    triage_args["alert_id"] = target_alert_id
                action_calls.append({"id": "det_triage_bird", "name": "triage_alert", "arguments": triage_args})
            elif "escala" in q_norm and "alerta" in q_norm:
                esc_args: dict[str, Any] = {
                    "mode": "escalate",
                    "severity": "critical",
                    "justification": "Escalamiento solicitado según severidad cinemática detectada.",
                }
                if target_alert_id:
                    esc_args["alert_id"] = target_alert_id
                action_calls.append({"id": "det_triage_esc", "name": "triage_alert", "arguments": esc_args})
            elif any(k in q_norm for k in ("reconoce", "ack", "asigna")) and "alerta" in q_norm:
                ack_args: dict[str, Any] = {
                    "mode": "acknowledge",
                    "justification": "Alerta reconocida y asignada por el operador vía agente.",
                }
                if target_alert_id:
                    ack_args["alert_id"] = target_alert_id
                action_calls.append({"id": "det_triage_ack", "name": "triage_alert", "arguments": ack_args})

        wants_resolve_det = bool(
            re.search(
                r"\b(resuelve|resolver|cierra|cerrar|archiva|archivar|marca(?:r)?\s+como\s+resuelt[oa]|descarta|descartar)\b.*\bdeteccion",
                q_norm,
            )
        )
        if wants_resolve_det and "resolve_detection" not in already_called:
            res_mode = "discarded" if ("descarta" in q_norm or "falso positivo" in q_norm or "ave" in q_norm) else "resolved"
            res_args: dict[str, Any] = {
                "resolution": res_mode,
                "justification": "Cierre operativo de detección ejecutado bajo protocolo C-UAS.",
            }
            if target_det_id:
                res_args["detection_id"] = target_det_id
            action_calls.append({"id": "det_resolve", "name": "resolve_detection", "arguments": res_args})

        wants_sensor_update = bool(
            re.search(
                r"\b(cambia|cambiar|actualiza|actualizar|pon|poner|pasa|pasar|reactiva|reactivar)\b.*\bsensor\b"
                r"|\bsensor\b.*\b(a\s+mantenimiento|a\s+calibracion|a\s+inactivo|a\s+activo|en\s+mantenimiento|en\s+calibracion)\b",
                q_norm,
            )
        )
        if wants_sensor_update and "update_sensor_status" not in already_called:
            if "mantenimiento" in q_norm:
                tgt_st = "maintenance"
            elif "calibr" in q_norm:
                tgt_st = "calibrating"
            elif "inactiv" in q_norm:
                tgt_st = "inactive"
            else:
                tgt_st = "active"
            chosen_sensor = None
            for s in sensor_rows:
                if s.get("name") and s["name"].lower() in q_norm:
                    chosen_sensor = s["id"]
                    break
            if not chosen_sensor and sensor_rows:
                degraded_s = [s for s in sensor_rows if s.get("status") != "active"]
                chosen_sensor = (degraded_s[0]["id"] if degraded_s and tgt_st == "active" else sensor_rows[0]["id"])
            sensor_args: dict[str, Any] = {
                "status": tgt_st,
                "justification": f"Cambio de estado operativo a '{tgt_st}' solicitado vía agente.",
            }
            if chosen_sensor:
                sensor_args["sensor_id"] = chosen_sensor
            action_calls.append({"id": "det_sensor_upd", "name": "update_sensor_status", "arguments": sensor_args})

        wants_soar = bool(state.get("dispatch_event")) or any(k in q_norm for k in ("soar", "rabbitmq", "n8n", "despacha"))
        if wants_soar and "dispatch_soar_event" not in already_called:
            action_calls.append(
                {
                    "id": "det_soar",
                    "name": "dispatch_soar_event",
                    "arguments": {
                        "incident_id": f"AG-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}",
                        "event_type": "AGENT_PROACTIVE_CRITICAL" if proactive else "AGENT_ORCHESTRATED_INCIDENT",
                        "drone": telemetry or {},
                        "zone": zone,
                    },
                }
            )

        if action_calls:
            return action_calls, None

    # Consolidación final estructurada
    return [], _build_deterministic_summary(state)


def _severity_rank(level: Any) -> int:
    val = _ascii_lower(str(level or "").strip())
    if val in {"critical", "critica", "critico", "severe"}:
        return 4
    if val in {"high", "alta", "alto"}:
        return 3
    if val in {"medium", "media", "moderado", "review"}:
        return 2
    if val in {"low", "baja", "bajo", "info"}:
        return 1
    return 0


def _is_bird_false_positive_alert(alert: Mapping[str, Any]) -> bool:
    blob = _ascii_lower(f"{alert.get('title', '')} {alert.get('message', '')} {alert.get('alert_type', '')}")
    return bool(re.search(r"\b(ave|aviar|bird|pajaro|falso\s+positivo)\b", blob))


def _is_conversational_threat_question(query: str) -> bool:
    q_norm = _ascii_lower(query or "")
    return bool(
        re.search(
            r"\b(peligro|riesgo|seguro|seguridad|si\s+o\s+no|novedad|emergencia|amenaza|pasando)\b",
            q_norm,
        )
    )


def _build_direct_assessment(
    query: str,
    det_list: Mapping[str, Any],
    alert_list: Mapping[str, Any],
    insp: Mapping[str, Any],
    goal: Optional[Mapping[str, Any]],
    ml: Optional[Mapping[str, Any]],
    *,
    has_telemetry: bool,
) -> Optional[str]:
    """Construye una respuesta humana directa y veraz basada en los datos reales consultados."""
    has_det = bool(det_list.get("ok")) or bool(insp.get("found"))
    has_al = bool(alert_list.get("ok"))
    if not (has_det or has_al):
        return None

    insp_det = insp.get("detection") if isinstance(insp.get("detection"), Mapping) else None
    det_rows = list(det_list.get("detections") or ([] if not insp_det else [insp_det]))
    dcnt = int(det_list.get("count", len(det_rows)))
    al_rows = list(alert_list.get("alerts") or [])
    acnt = int(alert_list.get("count", len(al_rows)))

    if dcnt == 0 and acnt == 0:
        if has_telemetry:
            return None
        return (
            "No hay peligro activo en este momento. "
            "Base de datos limpia: 0 detecciones activas y 0 alertas abiertas registradas (sin datos inventados)."
        )

    top_det = insp_det or (det_rows[0] if det_rows else None)
    top_det_tag = f"DET-{str(top_det.get('id', ''))[:8]}" if top_det and top_det.get("id") else ""
    nz = insp.get("nearest_zone") if isinstance(insp.get("nearest_zone"), Mapping) else {}
    nz_name = str(nz.get("name") or "").strip()

    det_max_rank = max((_severity_rank(d.get("threat_level")) for d in det_rows), default=0)
    non_bird_alerts = [a for a in al_rows if not _is_bird_false_positive_alert(a)]
    bird_alerts = [a for a in al_rows if _is_bird_false_positive_alert(a)]
    al_max_rank = max((_severity_rank(a.get("severity")) for a in non_bird_alerts), default=0)
    all_al_rank = max((_severity_rank(a.get("severity")) for a in al_rows), default=0)
    tel_ml_rank = _severity_rank((ml or {}).get("threat_level")) if has_telemetry else 0
    insp_ml_rank = _severity_rank((insp.get("predictive_ml") or {}).get("threat_level"))

    effective_rank = max(det_max_rank, al_max_rank, tel_ml_rank)
    det_word = "detección activa" if dcnt == 1 else "detecciones activas"
    al_word = "alerta abierta" if acnt == 1 else "alertas abiertas"
    if effective_rank >= 3 or (insp_ml_rank >= 3 and not (det_max_rank <= 1 and len(bird_alerts) == acnt and acnt > 0)):
        lead_ref = f"detección {top_det_tag} [{top_det.get('threat_level', 'alta')}]" if top_det_tag else "actividad crítica en curso"
        zone_note = f" cerca de {nz_name}" if nz_name else ""
        al_note = f" y {acnt} {al_word}" if acnt > 0 else ""
        return (
            f"Sí, hay peligro activo en curso ({dcnt} {det_word}: "
            f"{lead_ref}{zone_note}{al_note}). Requiere verificación humana inmediata."
        )

    if effective_rank == 2 or (all_al_rank == 2 and not bird_alerts):
        zone_note = f" cerca de {nz_name}" if nz_name else ""
        det_ref = f" ({top_det_tag})" if top_det_tag else ""
        return (
            f"Hay actividad de riesgo moderado bajo seguimiento{zone_note}{det_ref}: "
            f"{dcnt} {det_word} y {acnt} {al_word}; conviene verificarla antes de descartar riesgo."
        )

    # Solo nivel bajo y/o alertas por posible falso positivo aviar
    zone_suffix = f" en '{nz_name}'" if nz_name else ""
    if acnt > 0:
        if len(bird_alerts) == acnt:
            top_title = _truncate_clean(str(bird_alerts[0].get("title") or ""), 70)
            al_desc = "por posible falso positivo aviar" + (f" ({top_title})" if top_title else "")
        else:
            top_title = _truncate_clean(str(al_rows[0].get("title") or "riesgo bajo"), 70)
            al_desc = f"de severidad baja ('{top_title}')"
    else:
        al_desc = ""

    det_low_word = "detección" if dcnt == 1 else "detecciones"
    if dcnt > 0 and acnt > 0:
        det_ref = f" ({top_det_tag})" if top_det_tag else ""
        return (
            f"No hay peligro activo en este momento. "
            f"Solo se registra{'n' if dcnt != 1 else ''} {dcnt} {det_low_word} de nivel bajo{det_ref} "
            f"y {acnt} {al_word} {al_desc}{zone_suffix}."
        )
    if dcnt > 0:
        det_ref = f" ({top_det_tag})" if top_det_tag else ""
        return (
            f"No hay peligro activo en este momento. "
            f"Solo se registra{'n' if dcnt != 1 else ''} {dcnt} {det_low_word} de nivel bajo{det_ref} y 0 alertas abiertas{zone_suffix}."
        )
    return (
        f"No hay peligro crítico ni drones activos confirmados; solo queda{'n' if acnt != 1 else ''} {acnt} "
        f"{al_word} {al_desc}{zone_suffix}."
    )


def _build_deterministic_summary(state: AgentGraphState) -> dict[str, Any]:
    citations = state.get("rag_citations") or []
    tools = state.get("tool_outputs") or {}
    query = str(state.get("query") or "")
    goal = tools.get("goal_decision")
    ml = tools.get("predictive_ml")
    fc = tools.get("arima_forecast")
    snap = tools.get("operational_snapshot") or {}
    det_list = tools.get("list_active_detections") or {}
    alert_list = tools.get("list_open_alerts") or {}
    sensor_list = tools.get("list_sensors_health") or {}
    insp = tools.get("inspect_detection_full") or {}
    ltm = state.get("long_term_memories") or []
    proposed = list(state.get("proposed_actions") or [])
    executed = list(state.get("executed_actions") or [])
    artifacts = list(state.get("artifacts") or [])
    mem_saved = list(state.get("memory_saved") or [])

    parts: list[str] = []
    action = "MONITOREAR"
    priority = "NORMAL"

    direct_opening = _build_direct_assessment(
        query,
        det_list,
        alert_list,
        insp,
        goal,
        ml,
        has_telemetry=bool(state.get("telemetry")),
    )
    if direct_opening:
        parts.append(direct_opening)

    is_threat_q = _is_conversational_threat_question(query)

    if goal:
        action = str(goal.get("action", "VERIFICAR_DETECCION"))
        raw_prio = str(goal.get("priority", "NORMAL"))
        priority = "MEDIUM" if raw_prio == "REVIEW" else raw_prio
        parts.append(f"Motor por objetivos: {action} ({goal.get('explanation', '')})")

    if ml:
        parts.append(
            f"Analítica ML (Random Forest={ml['threat_level']}, RiskScore={ml['risk_score']}/100, "
            f"Prob. alto riesgo={ml['geofence_breach_probability']*100:.1f}%, perfil='{ml['flight_profile']}')."
        )
        if ml["threat_level"] == "CRITICAL" and priority in {"NORMAL", "MEDIUM"}:
            priority = "CRITICAL" if state.get("proactive") else "HIGH"

    if insp.get("found") and isinstance(insp.get("detection"), dict):
        d = insp["detection"]
        nz = insp.get("nearest_zone") or {}
        im_ml = insp.get("predictive_ml") or {}
        im_goal = insp.get("goal_decision") or {}
        det_rank = _severity_rank(d.get("threat_level"))
        all_alerts_bird = bool(alert_list.get("alerts")) and all(
            _is_bird_false_positive_alert(a) for a in (alert_list.get("alerts") or [])
        )
        if not goal and im_goal:
            action = str(im_goal.get("action", action))
            raw_p = str(im_goal.get("priority", priority))
            priority = "MEDIUM" if raw_p == "REVIEW" else raw_p
        if im_ml.get("threat_level") in {"HIGH", "CRITICAL"} and priority in {"NORMAL", "MEDIUM"}:
            if not (det_rank <= 1 and all_alerts_bird):
                priority = "CRITICAL" if (state.get("proactive") or im_ml.get("threat_level") == "CRITICAL") else "HIGH"
        if not (is_threat_q and det_rank <= 1):
            parts.append(
                f"Inspección BD real (DET-{str(d.get('id', ''))[:8]}): altitud {d.get('altitude_m')} m, "
                f"velocidad {d.get('speed_ms')} m/s ({d.get('speed_kmh')} km/h), amenaza={d.get('threat_level')}, "
                f"zona más cercana '{nz.get('name', 'N/D')}' a {nz.get('distance_m', 'N/D')} m"
                + (f", RF RiskScore={im_ml.get('risk_score')}/100." if im_ml.get("risk_score") is not None else ".")
            )

    if fc and fc.get("peak_forecast_14d"):
        pk = fc["peak_forecast_14d"]
        parts.append(
            f"Pronóstico {fc['model']}: pico estimado de ~{pk['predicted_high_risk']} eventos/día para {pk['date']}."
        )

    if snap.get("available") and not (is_threat_q and direct_opening):
        parts.append(
            f"Estado operativo: {snap.get('active_zones_count', 'N/D')} zonas activas, "
            f"{snap.get('active_sensors_count', 'N/D')} sensores activos y {snap.get('open_alerts_count', 'N/D')} alertas abiertas."
        )

    if not direct_opening:
        if det_list.get("ok"):
            dcnt = int(det_list.get("count", 0))
            if dcnt == 0 and not insp.get("found") and not state.get("telemetry"):
                parts.append("Base de datos limpia: 0 detecciones activas registradas en PostgreSQL (sin datos inventados).")
            elif dcnt > 0:
                top_d = (det_list.get("detections") or [{}])[0]
                parts.append(
                    f"Detecciones activas en BD: {dcnt} (más reciente: DET-{str(top_d.get('id', ''))[:8]} "
                    f"[{top_d.get('threat_level', 'N/D')}])."
                )

        if alert_list.get("ok"):
            acnt = int(alert_list.get("count", 0))
            if acnt == 0 and not state.get("telemetry"):
                parts.append("0 alertas abiertas pendientes.")
            elif acnt > 0:
                top_a = (alert_list.get("alerts") or [{}])[0]
                parts.append(f"Alertas abiertas en BD: {acnt} (principal: '{top_a.get('title', 'Sin título')}').")

    if sensor_list.get("ok"):
        scnt = int(sensor_list.get("count", 0))
        degraded = sensor_list.get("degraded_sensors") or []
        if degraded:
            parts.append(f"Salud de sensores ({scnt} totales): degradados/no activos -> {', '.join(degraded)}.")
            if priority == "NORMAL":
                priority = "MEDIUM"
        elif scnt > 0:
            parts.append(f"Salud de sensores: {scnt}/{scnt} sensores en estado activo.")

    if ltm:
        parts.append(f"Memoria de largo plazo aplicada ({ltm[0]['key']}): {_truncate_clean(ltm[0]['content'], 140)}")

    if mem_saved:
        parts.append(f"Memoria actualizada: {', '.join(mem_saved)}.")
        if action == "MONITOREAR":
            action = "MEMORIA_OPERATIVA_ACTUALIZADA"

    if artifacts:
        art = artifacts[0]
        parts.append(
            f"Reporte forense {str(art.get('format', 'pdf')).upper()} generado: {art.get('file_url')} (SHA-256: {str(art.get('sha256', ''))[:16]}...)."
        )
        if action == "MONITOREAR":
            action = "REPORTE_FORENSE_LISTO"

    if executed:
        exec_names = [str(e.get("action_type")) for e in executed]
        parts.append(f"Acción(es) ejecutada(s) en PostgreSQL ({state.get('autonomy_mode', 'supervised')}): {', '.join(exec_names)}.")
        if action == "MONITOREAR":
            action = "ACCION_OPERATIVA_EJECUTADA"
        if priority == "NORMAL":
            priority = "HIGH"

    if proposed:
        prop_names = [str(p.get("action_type")) for p in proposed]
        parts.append(f"Propuesta(s) Human-in-the-Loop listas para aprobación: {', '.join(prop_names)}.")
        if action == "MONITOREAR":
            action = "APROBACION_HUMANA_REQUERIDA"
        if priority == "NORMAL":
            priority = "HIGH"

    if state.get("kill_switch_active"):
        parts.append("Kill Switch de emergencia ACTIVO: acciones autónomas y mutaciones suspendidas (solo lectura/diagnóstico).")
        if action == "MONITOREAR":
            action = "MODO_SEGURO_KILL_SWITCH"

    if state.get("circuit_breaker_tripped"):
        parts.append(f"Circuit breaker activado tras {settings.AGENT_CIRCUIT_BREAKER_THRESHOLD} errores consecutivos de herramientas.")

    has_db_evidence = bool(
        det_list.get("ok")
        or alert_list.get("ok")
        or insp.get("found")
        or snap.get("available")
        or goal
        or ml
        or fc
        or executed
        or proposed
        or artifacts
    )
    attach_rag = _should_attach_rag_excerpt(query, citations, has_db_evidence=has_db_evidence)
    if attach_rag and citations:
        top_c = citations[0]
        raw_snip = str(top_c.get("snippet") or "")
        clean_snip = re.sub(r"[#*`]+", "", raw_snip)
        clean_snip = _truncate_clean(clean_snip, 180)
        clean_sec = re.sub(r"[#*`]+", "", str(top_c.get("section") or "")).strip()
        parts.append(f"Protocolo ({top_c['source']} · {clean_sec}): {clean_snip}")

    summary = "\n".join(parts).strip() or "Consulta procesada con respaldo documental C-UAS."
    cite_ids = [c["doc_id"] for c in citations[:3] if c.get("doc_id")] if (attach_rag or not state.get("tools_called")) else []
    return {
        "summary": _truncate_clean(summary, 2400, preserve_newlines=True),
        "recommended_action": action,
        "priority": priority,
        "confidence_note": "Evaluación multi-paso fundamentada en herramientas verificables, memoria operativa y RAG (sujeta a revisión humana).",
        "citations": cite_ids,
        "tools_used": list(state.get("tools_called") or []),
        "proposed_actions": proposed[:6],
        "artifacts": artifacts[:6],
        "memory_saved": mem_saved[:6],
        "human_review_required": True,
    }


_ALLOWED_PRIORITIES = {"NORMAL", "MEDIUM", "HIGH", "CRITICAL", "INDETERMINATE", "BLOCKED"}
_PRIORITY_ALIASES = {
    "LOW": "NORMAL",
    "BAJA": "NORMAL",
    "BAJO": "NORMAL",
    "INFO": "NORMAL",
    "NONE": "NORMAL",
    "REVIEW": "MEDIUM",
    "MEDIA": "MEDIUM",
    "MODERATE": "MEDIUM",
    "ALTA": "HIGH",
    "ALTO": "HIGH",
    "SEVERE": "CRITICAL",
    "CRITICA": "CRITICAL",
    "CRITICO": "CRITICAL",
    "URGENT": "CRITICAL",
}


def _extract_json_dict(raw_text: str) -> Optional[dict[str, Any]]:
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return None

    candidates: list[str] = [cleaned]
    for match in re.finditer(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned, flags=re.IGNORECASE):
        candidates.append(match.group(1).strip())
    first_brace = cleaned.find("{")
    last_brace = cleaned.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidates.append(cleaned[first_brace : last_brace + 1])

    for cand in candidates:
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            continue
    return None


def _parse_json_or_wrap(raw_text: str, state: AgentGraphState) -> dict[str, Any]:
    cleaned = (raw_text or "").strip()
    parsed = _extract_json_dict(cleaned)
    has_proposed = bool(state.get("proposed_actions"))

    if parsed is not None:
        raw_summary = parsed.get("summary")
        if not isinstance(raw_summary, str) or len(raw_summary.strip()) < 5:
            # Preserva dict incompleto (p. ej. "{}") para activar validación/reintento en guardrail_out.
            parsed.setdefault("tools_used", list(state.get("tools_called") or []))
            parsed.setdefault("proposed_actions", list(state.get("proposed_actions") or []))
            parsed.setdefault("artifacts", list(state.get("artifacts") or []))
            parsed.setdefault("memory_saved", list(state.get("memory_saved") or []))
            return parsed

        normalized = dict(parsed)
        normalized["summary"] = _truncate_clean(raw_summary, 2400, preserve_newlines=True)

        raw_prio = str(normalized.get("priority") or "").strip().upper()
        mapped_prio = _PRIORITY_ALIASES.get(raw_prio, raw_prio)
        if mapped_prio not in _ALLOWED_PRIORITIES:
            mapped_prio = "HIGH" if has_proposed else "MEDIUM"
        normalized["priority"] = mapped_prio

        raw_action = str(normalized.get("recommended_action") or "").strip()
        if len(raw_action) < 3:
            raw_action = "APROBACION_HUMANA_REQUERIDA" if has_proposed else "VERIFICAR_DETECCION"
        normalized["recommended_action"] = _truncate_clean(raw_action, 120)

        raw_note = str(normalized.get("confidence_note") or "").strip()
        if len(raw_note) < 5:
            raw_note = "Respuesta consolidada con respaldo de herramientas y RAG C-UAS (revisión humana obligatoria)."
        normalized["confidence_note"] = _truncate_clean(raw_note, 400)

        raw_cites = normalized.get("citations")
        if isinstance(raw_cites, list):
            clean_cites: list[str] = []
            for item in raw_cites:
                if isinstance(item, Mapping):
                    val = str(item.get("doc_id") or item.get("source") or "").strip()
                else:
                    val = str(item).strip()
                if val:
                    clean_cites.append(val)
            normalized["citations"] = clean_cites[:8]
        else:
            normalized["citations"] = [
                c["doc_id"]
                for c in _relevant_rag_for_prompt(state.get("query", ""), state.get("rag_citations") or [])[:3]
                if c.get("doc_id")
            ]

        normalized.setdefault("tools_used", list(state.get("tools_called") or []))
        normalized.setdefault("proposed_actions", list(state.get("proposed_actions") or []))
        normalized.setdefault("artifacts", list(state.get("artifacts") or []))
        normalized.setdefault("memory_saved", list(state.get("memory_saved") or []))
        normalized["human_review_required"] = True
        return normalized

    rel_cites = _relevant_rag_for_prompt(state.get("query", ""), state.get("rag_citations") or [])
    citations = [c["doc_id"] for c in rel_cites[:3] if c.get("doc_id")]
    return {
        "summary": _truncate_clean(cleaned, 2400, preserve_newlines=True) or "Evaluación completada con respaldo de herramientas.",
        "recommended_action": "APROBACION_HUMANA_REQUERIDA" if has_proposed else "VERIFICAR_DETECCION",
        "priority": "HIGH" if has_proposed else "MEDIUM",
        "confidence_note": "Respuesta consolidada por LLM (sujeta a verificación humana).",
        "citations": citations,
        "tools_used": list(state.get("tools_called") or []),
        "proposed_actions": list(state.get("proposed_actions") or [])[:6],
        "artifacts": list(state.get("artifacts") or [])[:6],
        "memory_saved": list(state.get("memory_saved") or [])[:6],
        "human_review_required": True,
    }


_AGENT_SYSTEM_PROMPT = (
    "Eres el Agente Táctico Defensivo de AeroGuard C-UAS (prompt cuas-agent-v2.1). "
    "Dispones de 19 herramientas reales sobre PostgreSQL/PostGIS, ML, ARIMA, memoria de largo plazo, RAG y acciones operativas: "
    "consulta siempre datos reales con list_active_detections, list_open_alerts, list_sensors_health e inspect_detection_full "
    "antes de emitir un diagnóstico o actuar. "
    "RESPUESTA DIRECTA PRIMERO: Contesta primero y de forma clara y humana a lo que pregunta el operador. "
    "Si pregunta '¿hay peligro?', '¿estamos seguros?' o '¿pero sí o no?', abre inmediatamente con 'No, actualmente no hay peligro activo...' "
    "o 'Sí, hay una amenaza activa...' respaldado con el dato real observado en BD. "
    "INTERPRETACIÓN OPERATIVA: Usa los resultados de inspect_detection_full, list_active_detections y list_open_alerts para dar una conclusión concreta "
    "(distinguiendo intrusiones high/critical de detecciones low o posibles falsos positivos aviares) en lugar de listar telemetría cruda sin concluir. "
    "SIN RELLENO TÉCNICO IRRELEVANTE: NO pegues ni cites fragmentos de PostGIS/GiST, métricas CRISP-DM/Random Forest ni manuales "
    "si el operador no preguntó por arquitectura, modelos ni normativa. "
    "REGLA ANTI-ALUCINACIÓN ESTRICTA: NUNCA inventes detecciones, coordenadas, telemetría, IDs ni alertas; si la BD tiene 0 "
    "registros activos, infórmalo explícitamente sin fabricar cifras. "
    "REGLA DE ACCIÓN REAL: Cuando el operador pida ejecutar una acción (crear alerta, proponer/crear geocerca temporal, "
    "cambiar estado de sensor, resolver detección, generar reporte PDF/Excel, guardar memoria o simular un escenario con "
    "trigger_simulation_scenario), DEBES invocar la herramienta correspondiente — nunca te limites a describir en texto lo que harías. "
    "Según el modo de autonomía activo (`supervised` = HITL obligatorio para acciones de alto impacto; `autonomous` = ejecución automática "
    "auditada manteniendo RBAC), las mutaciones quedan persistidas en BD y reflejadas en toda la interfaz web. "
    "Usa únicamente hechos observados en herramientas y citas RAG. Prohibido recomendar jamming, inhibición RF o derribo. "
    "Cuando termines de llamar herramientas, responde en JSON con las claves: "
    "summary, recommended_action, priority (NORMAL|MEDIUM|HIGH|CRITICAL|INDETERMINATE), confidence_note, citations."
)


def _build_initial_llm_messages(state: AgentGraphState) -> list[dict[str, Any]]:
    user_context = {
        "query": state["query"],
        "proactive": bool(state.get("proactive", False)),
        "autonomy_mode": state.get("autonomy_mode", "supervised"),
        "context_summary": state.get("context_summary"),
        "recent_history": state.get("memory_history") or [],
        "long_term_memories": state.get("long_term_memories") or [],
        "rag_citations": _relevant_rag_for_prompt(state["query"], state.get("rag_citations") or []),
        "telemetry": state.get("telemetry"),
        "zone": state.get("zone"),
        "user_role": state.get("user_role"),
    }
    return [
        {"role": "system", "content": _AGENT_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(user_context, ensure_ascii=False)},
    ]


def _compact_tool_outputs_for_synthesis(tool_outputs: Mapping[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key, val in tool_outputs.items():
        if not isinstance(val, Mapping):
            compact[key] = val
            continue
        if key == "list_active_detections":
            compact[key] = {
                "ok": val.get("ok"),
                "count": val.get("count", 0),
                "detections": [
                    {
                        "id": str(d.get("id", ""))[:12],
                        "drone_id": d.get("drone_id"),
                        "threat_level": d.get("threat_level"),
                        "altitude": d.get("altitude"),
                        "speed": d.get("speed"),
                    }
                    for d in (val.get("detections") or [])[:5]
                    if isinstance(d, Mapping)
                ],
            }
        elif key == "list_open_alerts":
            compact[key] = {
                "ok": val.get("ok"),
                "count": val.get("count", 0),
                "alerts": [
                    {
                        "id": str(a.get("id", ""))[:12],
                        "severity": a.get("severity"),
                        "alert_type": a.get("alert_type"),
                        "title": _truncate_clean(str(a.get("title") or ""), 100),
                        "status": a.get("status"),
                    }
                    for a in (val.get("alerts") or [])[:5]
                    if isinstance(a, Mapping)
                ],
            }
        elif key == "inspect_detection_full":
            d = val.get("detection") if isinstance(val.get("detection"), Mapping) else {}
            nz = val.get("nearest_zone") if isinstance(val.get("nearest_zone"), Mapping) else {}
            pm = val.get("predictive_ml") if isinstance(val.get("predictive_ml"), Mapping) else {}
            gd = val.get("goal_decision") if isinstance(val.get("goal_decision"), Mapping) else {}
            compact[key] = {
                "found": val.get("found"),
                "detection": {
                    "id": str(d.get("id", ""))[:12],
                    "threat_level": d.get("threat_level"),
                    "altitude_m": d.get("altitude_m"),
                    "speed_ms": d.get("speed_ms"),
                } if d else None,
                "nearest_zone": {"name": nz.get("name"), "distance_m": nz.get("distance_m")} if nz else None,
                "predictive_ml": {"threat_level": pm.get("threat_level"), "risk_score": pm.get("risk_score")} if pm else None,
                "goal_decision": {"action": gd.get("action"), "priority": gd.get("priority")} if gd else None,
            }
        else:
            raw_dump = json.dumps(val, ensure_ascii=False, default=str)
            compact[key] = val if len(raw_dump) <= 600 else {"summary_json": _truncate_clean(raw_dump, 600)}
    return compact


def _build_synthesis_messages(state: AgentGraphState) -> list[dict[str, Any]]:
    synthesis_payload = {
        "instruccion": (
            "Las herramientas ya fueron ejecutadas. Redacta ÚNICAMENTE la respuesta final en JSON válido "
            "(claves: summary, recommended_action, priority, confidence_note, citations), contestando primero "
            "de forma directa, natural y clara a la pregunta del operador usando solo estos resultados observados. "
            "No solicites herramientas ni pegues fragmentos técnicos irrelevantes."
        ),
        "query": state.get("query", ""),
        "recent_history": (state.get("memory_history") or [])[-4:],
        "autonomy_mode": state.get("autonomy_mode", "supervised"),
        "kill_switch_active": bool(state.get("kill_switch_active", False)),
        "tools_called": list(state.get("tools_called") or []),
        "tool_results": _compact_tool_outputs_for_synthesis(state.get("tool_outputs") or {}),
        "proposed_actions": [
            {"id": p.get("id"), "action_type": p.get("action_type"), "summary": p.get("summary")}
            for p in (state.get("proposed_actions") or [])[:4]
        ],
        "executed_actions": [
            {"action_type": e.get("action_type"), "status": e.get("status")}
            for e in (state.get("executed_actions") or [])[:4]
        ],
        "artifacts": [
            {"format": a.get("format"), "file_url": a.get("file_url")}
            for a in (state.get("artifacts") or [])[:3]
        ],
        "memory_saved": list(state.get("memory_saved") or [])[:4],
        "rag_citations": _relevant_rag_for_prompt(state.get("query", ""), list(state.get("rag_citations") or [])),
    }
    return [
        {"role": "system", "content": _AGENT_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(synthesis_payload, ensure_ascii=False, default=str)},
    ]


async def _call_llm_final_synthesis(
    candidates: list[dict[str, Any]],
    state: AgentGraphState,
) -> tuple[Optional[dict[str, Any]], str, str, int, int, int]:
    """Ejecuta una llamada final al LLM sin `tools` ni mensajes `tool` para redactar respuesta natural."""
    if not candidates:
        return None, str(state.get("provider") or "deterministic"), str(state.get("model_name") or "deterministic"), 0, 0, 0

    synth_messages = _build_synthesis_messages(state)
    prompt_chars = sum(len(str(m.get("content", ""))) for m in synth_messages)

    for cand in candidates:
        url = f"{str(cand['base_url']).rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {cand['api_key']}",
            "Content-Type": "application/json",
            **cand.get("extra_headers", {}),
        }
        body: dict[str, Any] = {
            "model": cand["model"],
            "temperature": 0.1,
            "max_tokens": settings.AGENT_LLM_MAX_OUTPUT_TOKENS,
            "messages": synth_messages,
        }
        try:
            async with httpx.AsyncClient(timeout=settings.LLM_TIMEOUT_SECONDS) as client:
                resp = await client.post(url, json=body, headers=headers)
            if resp.status_code == 200:
                payload = resp.json()
                msg = ((payload.get("choices") or [{}])[0]).get("message") or {}
                usage = payload.get("usage") or {}
                raw_txt = str(msg.get("content") or "")
                if raw_txt.strip():
                    pt, ct, tot = _extract_usage_tokens(
                        usage, prompt_chars=prompt_chars, completion_chars=len(raw_txt)
                    )
                    parsed = _parse_json_or_wrap(raw_txt, state)
                    return parsed, cand["name"], str(cand["model"]), pt, ct, tot
                logger.warning("Síntesis LLM devolvió respuesta vacía; probando siguiente", provider=cand["name"])
            else:
                logger.warning(
                    "Síntesis LLM respondió código inesperado; probando siguiente",
                    provider=cand["name"],
                    status_code=resp.status_code,
                )
        except Exception as exc:
            logger.warning(
                "Error en llamada de síntesis LLM; probando siguiente",
                provider=cand["name"],
                error_type=type(exc).__name__,
            )

    return None, str(state.get("provider") or "deterministic_fallback"), str(state.get("model_name") or "deterministic_fallback"), 0, 0, 0


def _resolve_llm_candidates(provider_cfg: str) -> list[dict[str, Any]]:
    openrouter_cand = None
    if (settings.OPENROUTER_API_KEY or "").strip():
        openrouter_cand = {
            "name": "openrouter",
            "base_url": settings.OPENROUTER_BASE_URL,
            "api_key": settings.OPENROUTER_API_KEY.strip(),
            "model": settings.OPENROUTER_MODEL,
            "extra_headers": {
                "HTTP-Referer": settings.PUBLIC_FRONTEND_URL,
                "X-Title": "AeroGuard C-UAS",
            },
        }
    gemini_cand = None
    if (settings.GEMINI_API_KEY or "").strip():
        gemini_cand = {
            "name": "gemini",
            "base_url": settings.GEMINI_BASE_URL,
            "api_key": settings.GEMINI_API_KEY.strip(),
            "model": settings.GEMINI_MODEL,
            "extra_headers": {},
        }
    deepseek_cand = None
    if (settings.DEEPSEEK_API_KEY or "").strip():
        deepseek_cand = {
            "name": "deepseek",
            "base_url": settings.DEEPSEEK_BASE_URL,
            "api_key": settings.DEEPSEEK_API_KEY.strip(),
            "model": settings.DEEPSEEK_MODEL,
            "extra_headers": {},
        }

    if provider_cfg == "openrouter":
        return [openrouter_cand] if openrouter_cand else []
    if provider_cfg == "gemini":
        return [gemini_cand] if gemini_cand else []
    if provider_cfg in {"deepseek", "openai"}:
        return [deepseek_cand] if deepseek_cand else []
    if provider_cfg == "auto":
        return [c for c in (openrouter_cand, gemini_cand, deepseek_cand) if c is not None]
    return []


async def _node_agent_decide(state: AgentGraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    iteration = int(state.get("iteration", 0))
    llm_messages = list(state.get("llm_messages") or _build_initial_llm_messages(state))
    feedback = (state.get("guardrail_feedback") or "").strip()
    if feedback:
        llm_messages.append(
            {
                "role": "user",
                "content": (
                    f"El guardrail de salida rechazó el borrador anterior ({feedback}). "
                    "Corrige el JSON final incluyendo citas RAG verificadas o respaldo de herramientas."
                ),
            }
        )

    provider_cfg = settings.LLM_PROVIDER.strip().lower()
    use_det_only = bool(state.get("force_deterministic") or state.get("provider") == "deterministic_fallback")
    candidates = [] if use_det_only else _resolve_llm_candidates(provider_cfg)

    pending_calls: list[dict[str, Any]] = []
    candidate: Optional[dict[str, Any]] = None
    provider_used = state.get("provider") or "deterministic"
    model_used = state.get("model_name") or provider_used
    tokens = int(state.get("estimated_tokens", 0))
    prompt_tokens = int(state.get("prompt_tokens", 0))
    completion_tokens = int(state.get("completion_tokens", 0))
    budget_exceeded = bool(state.get("token_budget_exceeded", False))
    has_tool_evidence = bool(state.get("tools_called"))
    synth_done = bool(state.get("synthesis_attempted", False))
    budget = int(settings.AGENT_MAX_TOKENS_PER_RUN)
    synth_reserve = min(int(settings.AGENT_LLM_MAX_OUTPUT_TOKENS), max(256, budget // 5))
    cb_tripped = bool(
        state.get("circuit_breaker_tripped")
        or int(state.get("consecutive_tool_errors", 0)) >= settings.AGENT_CIRCUIT_BREAKER_THRESHOLD
    )

    if tokens >= budget or (has_tool_evidence and tokens >= max(1, budget - synth_reserve)):
        budget_exceeded = True
        if candidates and has_tool_evidence and not synth_done:
            s_cand, s_prov, s_model, pt, ct, tot = await _call_llm_final_synthesis(candidates, state)
            synth_done = True
            if tot > 0:
                prompt_tokens += pt
                completion_tokens += ct
                tokens += tot
            if s_cand is not None:
                candidate = s_cand
                provider_used = s_prov
                model_used = s_model

        if candidate is None:
            st_budget = dict(state)
            st_budget["token_budget_exceeded"] = True
            candidate = _build_deterministic_summary(st_budget)  # type: ignore[arg-type]
            synth_out_label = "budget_cap -> consolidación segura"
        else:
            synth_out_label = "budget_cap -> síntesis LLM sin tools"

        ms = _elapsed_ms(t0)
        lat = _accumulate_latency(state.get("node_latencies_ms"), "agent_decide", ms)
        spans = _append_span(
            state.get("spans"),
            span=f"agent_decide_{iteration}",
            status="budget_cap",
            duration_ms=ms,
            detail=f"budget_capped=true ({tokens}/{budget})",
            input_summary=f"iter={iteration}, tools={len(state.get('tools_called') or [])}, tokens={tokens}",
            output_summary=synth_out_label,
        )
        return {
            "llm_messages": llm_messages,
            "pending_tool_calls": [],
            "candidate_output": candidate,
            "guardrail_feedback": "",
            "provider": provider_used,
            "model_name": model_used,
            "estimated_tokens": tokens,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "estimated_cost_usd": estimate_cost_usd(provider_used, model_used, tokens),
            "token_budget_exceeded": True,
            "synthesis_attempted": synth_done,
            "node_latencies_ms": lat,
            "spans": spans,
        }

    if cb_tripped:
        st_cb = dict(state)
        st_cb["circuit_breaker_tripped"] = True
        candidate = _build_deterministic_summary(st_cb)  # type: ignore[arg-type]
        ms = _elapsed_ms(t0)
        lat = _accumulate_latency(state.get("node_latencies_ms"), "agent_decide", ms)
        spans = _append_span(
            state.get("spans"),
            span=f"agent_decide_{iteration}",
            status="circuit_open",
            duration_ms=ms,
            detail="Circuit breaker abierto: consolidando sin más herramientas",
            input_summary=f"errors={state.get('consecutive_tool_errors', 0)}",
            output_summary="circuit_open -> consolidación segura",
        )
        return {
            "llm_messages": llm_messages,
            "pending_tool_calls": [],
            "candidate_output": candidate,
            "guardrail_feedback": "",
            "provider": provider_used,
            "model_name": model_used,
            "estimated_tokens": tokens,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "estimated_cost_usd": estimate_cost_usd(provider_used, model_used, tokens),
            "circuit_breaker_tripped": True,
            "synthesis_attempted": synth_done,
            "node_latencies_ms": lat,
            "spans": spans,
        }

    llm_succeeded = False
    if candidates and iteration >= MAX_TOOL_ITERATIONS:
        if not synth_done:
            s_cand, s_prov, s_model, pt, ct, tot = await _call_llm_final_synthesis(candidates, state)
            synth_done = True
            if tot > 0:
                prompt_tokens += pt
                completion_tokens += ct
                tokens += tot
            if s_cand is not None:
                candidate = s_cand
                provider_used = s_prov
                model_used = s_model
                llm_succeeded = True
        if not llm_succeeded:
            provider_used = "deterministic_fallback"
            model_used = "deterministic_fallback"
            candidate = _build_deterministic_summary(state)
    elif candidates:
        prompt_chars = sum(len(str(m.get("content", ""))) for m in llm_messages)
        for cand in candidates:
            url = f"{str(cand['base_url']).rstrip('/')}/chat/completions"
            headers = {
                "Authorization": f"Bearer {cand['api_key']}",
                "Content-Type": "application/json",
                **cand.get("extra_headers", {}),
            }
            # Ajuste obligatorio: NO enviar response_format junto con tools para evitar conflicto con message.tool_calls
            body: dict[str, Any] = {
                "model": cand["model"],
                "temperature": 0.1,
                "max_tokens": settings.AGENT_LLM_MAX_OUTPUT_TOKENS,
                "messages": llm_messages,
                "tools": OPENAI_TOOL_DEFINITIONS,
                "tool_choice": "auto",
            }

            try:
                async with httpx.AsyncClient(timeout=settings.LLM_TIMEOUT_SECONDS) as client:
                    resp = await client.post(url, json=body, headers=headers)
                if resp.status_code == 200:
                    payload = resp.json()
                    msg = ((payload.get("choices") or [{}])[0]).get("message") or {}
                    usage = payload.get("usage") or {}
                    tool_calls = msg.get("tool_calls") or []
                    raw_txt = str(msg.get("content") or "")
                    pt, ct, tot = _extract_usage_tokens(
                        usage, prompt_chars=prompt_chars, completion_chars=len(raw_txt)
                    )
                    if tool_calls:
                        prompt_tokens += pt
                        completion_tokens += ct
                        tokens += tot
                        llm_messages.append(
                            {
                                "role": "assistant",
                                "content": raw_txt,
                                "tool_calls": tool_calls,
                            }
                        )
                        for idx, tc in enumerate(tool_calls):
                            fn = tc.get("function") or {}
                            raw_args = fn.get("arguments") or "{}"
                            try:
                                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                            except Exception:
                                parsed_args = {}
                            pending_calls.append(
                                {
                                    "id": str(tc.get("id") or f"call_{iteration}_{idx}"),
                                    "name": str(fn.get("name") or ""),
                                    "arguments": parsed_args,
                                }
                            )
                        provider_used = cand["name"]
                        model_used = str(cand["model"])
                        llm_succeeded = True
                        break
                    if raw_txt.strip():
                        prompt_tokens += pt
                        completion_tokens += ct
                        tokens += tot
                        candidate = _parse_json_or_wrap(raw_txt, state)
                        provider_used = cand["name"]
                        model_used = str(cand["model"])
                        llm_succeeded = True
                        break
                    logger.warning("Proveedor LLM devolvió respuesta vacía; probando siguiente", provider=cand["name"], model=cand["model"])
                else:
                    logger.warning(
                        "Proveedor LLM respondió código inesperado; probando siguiente",
                        provider=cand["name"],
                        model=cand["model"],
                        status_code=resp.status_code,
                    )
            except Exception as exc:
                logger.warning(
                    "Proveedor LLM no disponible; probando siguiente",
                    provider=cand["name"],
                    model=cand["model"],
                    error_type=type(exc).__name__,
                )

        if not llm_succeeded:
            provider_used = "deterministic_fallback"
            model_used = "deterministic_fallback"
            pending_calls, candidate = _deterministic_plan_step(state)
    else:
        provider_used = "deterministic"
        model_used = "deterministic"
        pending_calls, candidate = _deterministic_plan_step(state)

    if candidate is not None and tokens == 0:
        pt_fb = max(30, len(state.get("query", "")) // 4)
        ct_fb = max(20, len(str(candidate.get("summary", ""))) // 4)
        prompt_tokens = pt_fb
        completion_tokens = ct_fb
        tokens = pt_fb + ct_fb

    if tokens >= budget:
        budget_exceeded = True
        pending_calls = []
        if candidate is None:
            if candidates and has_tool_evidence and not synth_done:
                s_cand, s_prov, s_model, pt, ct, tot = await _call_llm_final_synthesis(candidates, state)
                synth_done = True
                if tot > 0:
                    prompt_tokens += pt
                    completion_tokens += ct
                    tokens += tot
                if s_cand is not None:
                    candidate = s_cand
                    provider_used = s_prov
                    model_used = s_model
            if candidate is None:
                st_b = dict(state)
                st_b["token_budget_exceeded"] = True
                candidate = _build_deterministic_summary(st_b)  # type: ignore[arg-type]

    cost_usd = estimate_cost_usd(provider_used, model_used, tokens)
    ms = _elapsed_ms(t0)
    lat = _accumulate_latency(state.get("node_latencies_ms"), "agent_decide", ms)
    detail = (
        f"iter={iteration} -> tools:{[c['name'] for c in pending_calls]}"
        if pending_calls
        else (
            f"budget_capped=true ({tokens}/{budget}) -> {provider_used}/{model_used}"
            if budget_exceeded
            else f"iter={iteration} -> consolidar respuesta ({provider_used}/{model_used})"
        )
    )
    spans = _append_span(
        state.get("spans"),
        span=f"agent_decide_{iteration}",
        status="budget_cap" if budget_exceeded else "ok",
        duration_ms=ms,
        detail=detail,
        input_summary=f"iter={iteration}, msgs={len(llm_messages)}, tokens={tokens}",
        output_summary=f"tools={[c['name'] for c in pending_calls]}" if pending_calls else f"action={(candidate or {}).get('recommended_action', 'OK')}",
    )
    return {
        "llm_messages": llm_messages,
        "pending_tool_calls": pending_calls,
        "candidate_output": candidate or state.get("candidate_output") or {},
        "guardrail_feedback": "",
        "provider": provider_used,
        "model_name": model_used,
        "estimated_tokens": tokens,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "estimated_cost_usd": cost_usd,
        "token_budget_exceeded": budget_exceeded,
        "synthesis_attempted": synth_done,
        "node_latencies_ms": lat,
        "spans": spans,
    }


async def _node_execute_tools(state: AgentGraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    cfg = (config or {}).get("configurable", {})
    db: Optional[AsyncSession] = cfg.get("db")

    pending = list(state.get("pending_tool_calls") or [])
    tools_called = list(state.get("tools_called") or [])
    tool_outputs = dict(state.get("tool_outputs") or {})
    proposed_actions = list(state.get("proposed_actions") or [])
    executed_actions = list(state.get("executed_actions") or [])
    artifacts = list(state.get("artifacts") or [])
    memory_saved = list(state.get("memory_saved") or [])
    llm_messages = list(state.get("llm_messages") or [])
    spans = list(state.get("spans") or [])
    consecutive_errors = int(state.get("consecutive_tool_errors", 0))
    cb_tripped = bool(state.get("circuit_breaker_tripped", False))
    ind_detected = bool(state.get("indirect_injection_detected", False))
    ind_findings = list(state.get("indirect_injection_findings") or [])
    handoff_state = dict(state["handoff"]) if isinstance(state.get("handoff"), Mapping) else None

    output_key_map = {
        "get_operational_snapshot": "operational_snapshot",
        "get_incursion_forecast": "arima_forecast",
        "evaluate_goal_agent": "goal_decision",
        "predict_telemetry_ml": "predictive_ml",
        "dispatch_soar_event": "soar_dispatch",
    }
    write_action_tools = {
        "triage_alert",
        "create_temp_geofence",
        "dispatch_soar_event",
        "create_operational_alert",
        "resolve_detection",
        "update_sensor_status",
        "trigger_simulation_scenario",
    }

    for call in pending:
        name = str(call.get("name") or "")
        args = call.get("arguments") or {}
        call_id = str(call.get("id") or name)
        t_tool = time.perf_counter()

        raw_res = await execute_tool_call(
            name,
            args,
            db=db,
            user_id=state["user_id"],
            username=state["username"],
            user_role=state.get("user_role", "analyst"),
            session_id=state.get("session_id"),
            trace_id=state.get("trace_id"),
        )
        res, tool_ind = sanitize_untrusted_tool_payload(raw_res, source=f"tool:{name}")
        if tool_ind:
            ind_detected = True
            ind_findings.extend(tool_ind[:4])
            spans = _append_span(
                spans,
                span=f"guardrail_indirect:{name}",
                status="sanitized",
                duration_ms=0.1,
                detail=f"Inyección indirecta neutralizada en {len(tool_ind)} campo(s)",
                input_summary=f"tool:{name}",
                output_summary=tool_ind[0]["path"],
            )

        tool_ms = _elapsed_ms(t_tool)

        if name not in tools_called:
            tools_called.append(name)
        tool_outputs[output_key_map.get(name, name)] = res

        if res.get("ok"):
            consecutive_errors = 0
        else:
            consecutive_errors += 1

        if res.get("proposed") and isinstance(res.get("action"), dict):
            proposed_actions.append(res["action"])
        elif name in write_action_tools and res.get("executed"):
            if isinstance(res.get("action"), dict):
                executed_actions.append(res["action"])
            else:
                executed_actions.append(
                    {
                        "action_type": name,
                        "status": "executed",
                        "decided_by": state.get("username"),
                        "result": res,
                    }
                )

        if name == "generate_forensic_report" and res.get("executed"):
            artifacts.append(
                {
                    "type": "report",
                    "report_id": res.get("report_id"),
                    "format": res.get("format"),
                    "title": res.get("title"),
                    "file_url": res.get("file_url"),
                    "sha256": res.get("sha256"),
                }
            )
        if name == "save_site_memory" and res.get("saved") and isinstance(res.get("memory"), dict):
            memory_saved.append(str(res["memory"].get("key")))

        if res.get("blocked_by_kill_switch"):
            span_detail = "bloqueado por Kill Switch"
        elif res.get("proposed"):
            span_detail = "HITL pendiente"
        elif res.get("executed") and res.get("autonomous"):
            span_detail = "ejecutado autónomo"
        elif res.get("executed"):
            span_detail = "ejecutado"
        elif name == "evaluate_goal_agent" and res.get("ok"):
            span_detail = f"Agente 1 (Centinela) consultado · {res.get('action', 'MONITOREAR')}"
            if handoff_state is None:
                handoff_state = {
                    "direction": "commander_to_sentinel",
                    "from_agent": "Agente 2 · Comandante",
                    "to_agent": "Agente 1 · Centinela",
                    "reason": "Verificación determinista de metas tácticas",
                    "goals_summary": {
                        "action": res.get("action"),
                        "priority": res.get("priority"),
                        "explanation": res.get("explanation"),
                    },
                }
        elif res.get("ok"):
            span_detail = "ok"
        else:
            span_detail = _truncate_clean(str(res.get("error") or res.get("reason") or ""), 80)

        spans = _append_span(
            spans,
            span=f"tool:{name}",
            status="ok" if res.get("ok") else ("blocked" if res.get("blocked_by_kill_switch") else "denied"),
            duration_ms=tool_ms,
            detail=span_detail,
            input_summary=_truncate_clean(json.dumps(args, ensure_ascii=False, default=str), 160),
            output_summary=span_detail,
        )

        llm_messages.append(
            {
                "role": "tool",
                "tool_call_id": call_id,
                "name": name,
                "content": json.dumps(res, ensure_ascii=False, default=str)[:3000],
            }
        )

        if consecutive_errors >= settings.AGENT_CIRCUIT_BREAKER_THRESHOLD:
            cb_tripped = True
            spans = _append_span(
                spans,
                span="circuit_breaker",
                status="circuit_open",
                duration_ms=0.0,
                detail=f"{consecutive_errors} fallos consecutivos de herramienta",
                input_summary=f"threshold={settings.AGENT_CIRCUIT_BREAKER_THRESHOLD}",
                output_summary="circuit_open",
            )
            break

    ms = _elapsed_ms(t0)
    lat = _accumulate_latency(state.get("node_latencies_ms"), "execute_tools", ms)
    return {
        "tools_called": tools_called,
        "tool_outputs": tool_outputs,
        "proposed_actions": proposed_actions,
        "executed_actions": executed_actions,
        "artifacts": artifacts,
        "memory_saved": memory_saved,
        "llm_messages": llm_messages,
        "pending_tool_calls": [],
        "consecutive_tool_errors": consecutive_errors,
        "circuit_breaker_tripped": cb_tripped,
        "indirect_injection_detected": ind_detected,
        "indirect_injection_findings": ind_findings[:10],
        "handoff": handoff_state,
        "iteration": int(state.get("iteration", 0)) + 1,
        "node_latencies_ms": lat,
        "spans": spans,
    }


async def _node_guardrail_out(state: AgentGraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    candidate = dict(state.get("candidate_output") or {})
    # Preservar artefactos/propuestas reales acumuladas por herramientas
    if state.get("proposed_actions") and not candidate.get("proposed_actions"):
        candidate["proposed_actions"] = list(state.get("proposed_actions") or [])
    if state.get("artifacts") and not candidate.get("artifacts"):
        candidate["artifacts"] = list(state.get("artifacts") or [])
    if state.get("memory_saved") and not candidate.get("memory_saved"):
        candidate["memory_saved"] = list(state.get("memory_saved") or [])

    rag_cites = state.get("rag_citations") or []
    tools_used = state.get("tools_called") or []
    req_grounding = should_require_grounding(
        state.get("query", ""),
        candidate,
        rag_cites,
        tools_used,
    )

    res = evaluate_output_guardrail(
        candidate=candidate,
        rag_citations=rag_cites,
        tools_used=tools_used,
        require_grounding=req_grounding,
    )
    ms = _elapsed_ms(t0)
    lat = _accumulate_latency(state.get("node_latencies_ms"), "guardrail_out", ms)
    retries = int(state.get("guardrail_retries", 0))
    will_retry = (
        (not res.passed)
        and res.retryable
        and (retries < MAX_GUARDRAIL_RETRIES)
        and (not state.get("token_budget_exceeded"))
    )

    if res.passed:
        if state.get("circuit_breaker_tripped"):
            next_status = "circuit_open"
        elif state.get("token_budget_exceeded"):
            next_status = "budget_cap"
        else:
            next_status = "completed"
    else:
        next_status = "retry" if will_retry else "blocked_output"

    spans = _append_span(
        state.get("spans"),
        span="guardrail_out",
        status="retry" if will_retry else ("ok" if res.passed else "blocked"),
        duration_ms=ms,
        detail=res.reason,
        input_summary=f"grounding={req_grounding}, tools={len(tools_used)}, cites={len(rag_cites)}",
        output_summary=f"status={next_status}, priority={res.output.priority}",
    )

    return {
        "final_output": res.output.model_dump(),
        "guardrail_out_passed": res.passed,
        "guardrail_out_retryable": res.retryable,
        "guardrail_out_reason": res.reason,
        "guardrail_retries": retries + (1 if will_retry else 0),
        "guardrail_feedback": res.reason if will_retry else "",
        "status": next_status,
        "node_latencies_ms": lat,
        "spans": spans,
    }


async def _node_persist_and_trace(state: AgentGraphState, config: RunnableConfig) -> dict[str, Any]:
    t0 = time.perf_counter()
    cfg = (config or {}).get("configurable", {})
    db: Optional[AsyncSession] = cfg.get("db")
    session_id = state.get("session_id")
    final_out = state.get("final_output") or {}

    provider_val = str(state.get("provider") or "deterministic")
    model_val = str(state.get("model_name") or provider_val)
    prompt_ver = str(state.get("prompt_version") or settings.AGENT_PROMPT_VERSION)
    est_tokens = int(state.get("estimated_tokens", 0))
    cost_usd = estimate_cost_usd(provider_val, model_val, est_tokens)

    ms = _elapsed_ms(t0)
    lat = _accumulate_latency(state.get("node_latencies_ms"), "persist_and_trace", ms)
    spans = _append_span(
        state.get("spans"),
        span="persist_and_trace",
        status="ok",
        duration_ms=ms,
        detail=f"iter={state.get('iteration', 0)}, retries={state.get('guardrail_retries', 0)}, ver={prompt_ver}",
        input_summary=f"provider={provider_val}/{model_val}",
        output_summary=f"tokens={est_tokens}, cost=${cost_usd:.6f}",
    )
    total_ms = round(sum(lat.values()), 2)

    trace_id: Optional[str] = None
    if db is not None:
        sess = await db.get(AgentSession, session_id) if session_id else None
        if sess is None:
            sess = AgentSession(
                user_id=state["user_id"],
                username=state["username"],
                role=state["user_role"],
                title=_truncate_clean(state["query"], 120),
            )
            db.add(sess)
            await db.flush()
            session_id = sess.id

        db.add(
            AgentMessage(
                session_id=session_id,
                sender="operator",
                content=state["query"],
                metadata_json={"role": state["user_role"], "proactive": bool(state.get("proactive", False))},
            )
        )
        msg_meta = dict(final_out)
        if state.get("handoff"):
            msg_meta["handoff"] = state.get("handoff")
        db.add(
            AgentMessage(
                session_id=session_id,
                sender="agent" if state.get("guardrail_in_passed") and state.get("guardrail_out_passed") else "guardrail",
                content=str(final_out.get("summary", "")),
                metadata_json=msg_meta,
            )
        )
        await compact_session_if_needed(db, session_id=session_id)

        blocked_reason = None
        if not state.get("guardrail_in_passed"):
            blocked_reason = state.get("guardrail_in_reason")
        elif not state.get("guardrail_out_passed"):
            blocked_reason = state.get("guardrail_out_reason")

        trace = await persist_agent_trace(
            db,
            session_id=session_id,
            username=state["username"],
            role=state["user_role"],
            provider=provider_val,
            engine="langgraph" if HAS_LANGGRAPH else "sequential_fallback",
            guardrail_in_passed=bool(state.get("guardrail_in_passed", True)),
            guardrail_out_passed=bool(state.get("guardrail_out_passed", True)),
            blocked_reason=blocked_reason,
            rag_hits=len(state.get("rag_citations") or []),
            tools_called=state.get("tools_called") or [],
            node_latencies_ms=lat,
            spans_json=spans,
            retries=int(state.get("guardrail_retries", 0)),
            prompt_version=prompt_ver,
            model_name=model_val,
            estimated_cost_usd=cost_usd,
            total_latency_ms=total_ms,
            estimated_tokens=est_tokens,
            status=str(state.get("status", "completed")),
        )
        trace_id = trace.id

        for prop in state.get("proposed_actions") or []:
            act_id = prop.get("id")
            if act_id:
                act_row = await db.get(AgentAction, str(act_id))
                if act_row is not None:
                    act_row.session_id = session_id
                    act_row.trace_id = trace_id
                    prop["session_id"] = session_id
                    prop["trace_id"] = trace_id

        await db.flush()

    record_agent_metrics(
        provider=provider_val,
        status=str(state.get("status", "completed")),
        total_latency_ms=total_ms,
        rag_hits=len(state.get("rag_citations") or []),
        estimated_tokens=est_tokens,
        guardrail_in_passed=bool(state.get("guardrail_in_passed", True)),
        guardrail_out_passed=bool(state.get("guardrail_out_passed", True)),
        block_category=str(state.get("guardrail_in_category") or "policy"),
        model_name=model_val,
        estimated_cost_usd=cost_usd,
    )

    return {
        "session_id": session_id,
        "trace_id": trace_id,
        "prompt_version": prompt_ver,
        "model_name": model_val,
        "estimated_cost_usd": cost_usd,
        "node_latencies_ms": lat,
        "spans": spans,
        "total_latency_ms": total_ms,
    }


def _build_compiled_graph():
    if not HAS_LANGGRAPH or StateGraph is None:
        return None

    builder = StateGraph(AgentGraphState)
    builder.add_node("perceive", _node_perceive)
    builder.add_node("guardrail_in", _node_guardrail_in)
    builder.add_node("finalize_blocked", _node_finalize_blocked)
    builder.add_node("retrieve_rag", _node_retrieve_rag)
    builder.add_node("agent_decide", _node_agent_decide)
    builder.add_node("execute_tools", _node_execute_tools)
    builder.add_node("guardrail_out", _node_guardrail_out)
    builder.add_node("persist_and_trace", _node_persist_and_trace)

    builder.set_entry_point("perceive")
    builder.add_edge("perceive", "guardrail_in")
    builder.add_conditional_edges(
        "guardrail_in",
        _route_after_guardrail_in,
        {"blocked": "finalize_blocked", "allowed": "retrieve_rag"},
    )
    builder.add_edge("finalize_blocked", "persist_and_trace")
    builder.add_edge("retrieve_rag", "agent_decide")
    builder.add_conditional_edges(
        "agent_decide",
        _route_after_agent_decide,
        {"execute_tools": "execute_tools", "guardrail_out": "guardrail_out"},
    )
    builder.add_edge("execute_tools", "agent_decide")
    builder.add_conditional_edges(
        "guardrail_out",
        _route_after_guardrail_out,
        {"retry_decide": "agent_decide", "persist": "persist_and_trace"},
    )
    builder.add_edge("persist_and_trace", END)
    return builder.compile()


class AgentGraphService:
    """Orquestador principal del módulo agéntico IA de AeroGuard."""

    def __init__(self):
        self._graph = _build_compiled_graph()

    async def _run_fallback_cycle(self, s: dict[str, Any], cfg: RunnableConfig) -> dict[str, Any]:
        s.update(await _node_perceive(s, cfg))
        s.update(await _node_guardrail_in(s, cfg))
        if _route_after_guardrail_in(s) == "blocked":
            s.update(await _node_finalize_blocked(s, cfg))
            s.update(await _node_persist_and_trace(s, cfg))
            return s

        s.update(await _node_retrieve_rag(s, cfg))
        while True:
            while True:
                s.update(await _node_agent_decide(s, cfg))
                if _route_after_agent_decide(s) == "execute_tools":
                    s.update(await _node_execute_tools(s, cfg))
                else:
                    break
            s.update(await _node_guardrail_out(s, cfg))
            if _route_after_guardrail_out(s) != "retry_decide":
                break
        s.update(await _node_persist_and_trace(s, cfg))
        return s

    async def run_query(
        self,
        *,
        query: str,
        user_id: str,
        username: str,
        user_role: str,
        session_id: Optional[str] = None,
        telemetry: Optional[Mapping[str, Any]] = None,
        zone: Optional[Mapping[str, Any]] = None,
        dispatch_event: bool = False,
        proactive: bool = False,
        force_deterministic: bool = False,
        handoff_from_sentinel: Optional[Mapping[str, Any]] = None,
        db: Optional[AsyncSession] = None,
    ) -> dict[str, Any]:
        initial_state: AgentGraphState = {
            "query": query,
            "session_id": session_id,
            "username": username,
            "user_id": user_id,
            "user_role": user_role,
            "telemetry": dict(telemetry) if telemetry else None,
            "zone": dict(zone) if zone else None,
            "dispatch_event": bool(dispatch_event),
            "proactive": bool(proactive),
            "force_deterministic": bool(force_deterministic),
            "iteration": 0,
            "guardrail_retries": 0,
            "guardrail_feedback": "",
            "tools_called": [],
            "tool_outputs": {},
            "autonomy_mode": "supervised",
            "kill_switch_active": False,
            "kill_switch_reason": None,
            "prompt_version": settings.AGENT_PROMPT_VERSION,
            "model_name": "deterministic",
            "estimated_cost_usd": 0.0,
            "indirect_injection_detected": False,
            "indirect_injection_findings": [],
            "consecutive_tool_errors": 0,
            "circuit_breaker_tripped": False,
            "token_budget_exceeded": False,
            "handoff": dict(handoff_from_sentinel) if isinstance(handoff_from_sentinel, Mapping) else None,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "synthesis_attempted": False,
            "proposed_actions": [],
            "executed_actions": [],
            "artifacts": [],
            "memory_saved": [],
            "node_latencies_ms": {},
            "spans": [],
        }
        cfg: RunnableConfig = {"configurable": {"db": db}, "recursion_limit": 24}

        if self._graph is not None:
            final_state: AgentGraphState = await self._graph.ainvoke(initial_state, config=cfg)
            engine_name = "langgraph"
        else:
            final_state = await self._run_fallback_cycle(dict(initial_state), cfg)  # type: ignore[assignment]
            engine_name = "sequential_fallback"

        return {
            "session_id": final_state.get("session_id"),
            "trace_id": final_state.get("trace_id"),
            "status": final_state.get("status"),
            "engine": engine_name,
            "prompt_version": final_state.get("prompt_version") or settings.AGENT_PROMPT_VERSION,
            "provider": final_state.get("provider"),
            "model_name": final_state.get("model_name") or final_state.get("provider") or "deterministic",
            "estimated_cost_usd": round(float(final_state.get("estimated_cost_usd") or 0.0), 6),
            "vector_backend": final_state.get("vector_backend") or agent_rag_service.status()["vector_backend"],
            "proactive": bool(final_state.get("proactive", False)),
            "autonomy_mode": final_state.get("autonomy_mode", "supervised"),
            "kill_switch_active": bool(final_state.get("kill_switch_active", False)),
            "circuit_breaker_tripped": bool(final_state.get("circuit_breaker_tripped", False)),
            "token_budget_exceeded": bool(final_state.get("token_budget_exceeded", False)),
            "iterations": int(final_state.get("iteration", 0)),
            "retries": int(final_state.get("guardrail_retries", 0)),
            "output": final_state.get("final_output"),
            "guardrails": {
                "input_passed": final_state.get("guardrail_in_passed"),
                "input_category": final_state.get("guardrail_in_category"),
                "input_reason": final_state.get("guardrail_in_reason"),
                "output_passed": final_state.get("guardrail_out_passed"),
                "output_reason": final_state.get("guardrail_out_reason"),
                "indirect_injection_detected": bool(final_state.get("indirect_injection_detected", False)),
                "indirect_injection_count": len(final_state.get("indirect_injection_findings") or []),
            },
            "rag_citations": final_state.get("rag_citations") or [],
            "tools_called": final_state.get("tools_called") or [],
            "tool_outputs": final_state.get("tool_outputs") or {},
            "proposed_actions": final_state.get("proposed_actions") or [],
            "executed_actions": final_state.get("executed_actions") or [],
            "artifacts": final_state.get("artifacts") or [],
            "memory_saved": final_state.get("memory_saved") or [],
            "memory_context": {
                "context_summary": final_state.get("context_summary"),
                "long_term_memories_used": final_state.get("long_term_memories") or [],
            },
            "telemetry_trace": {
                "node_latencies_ms": final_state.get("node_latencies_ms") or {},
                "spans": final_state.get("spans") or [],
                "total_latency_ms": final_state.get("total_latency_ms") or 0.0,
                "estimated_tokens": final_state.get("estimated_tokens") or 0,
                "prompt_tokens": int(final_state.get("prompt_tokens") or 0),
                "completion_tokens": int(final_state.get("completion_tokens") or 0),
                "budget_capped": bool(final_state.get("token_budget_exceeded", False)),
                "estimated_cost_usd": round(float(final_state.get("estimated_cost_usd") or 0.0), 6),
            },
            "handoff": final_state.get("handoff"),
            "ui_effects": _compute_ui_effects(final_state),
        }


def _compute_ui_effects(state: Mapping[str, Any]) -> dict[str, Any]:
    """Calcula efectos observables en UI (foco de mapa, vistas a refrescar y tarjetas de evidencia)."""
    executed = list(state.get("executed_actions") or [])
    proposed = list(state.get("proposed_actions") or [])
    artifacts = list(state.get("artifacts") or [])
    memory_saved = list(state.get("memory_saved") or [])
    tool_outputs = state.get("tool_outputs") or {}

    focus_coords: Optional[dict[str, Any]] = None
    for act in executed + proposed:
        if act.get("action_type") == "create_temp_geofence":
            pl = act.get("payload") or {}
            if pl.get("latitude") is not None and pl.get("longitude") is not None:
                focus_coords = {
                    "latitude": float(pl["latitude"]),
                    "longitude": float(pl["longitude"]),
                    "zoom": 14,
                    "label": str(pl.get("name") or "Geocerca Temporal"),
                }
                break

    if focus_coords is None:
        sim_out = tool_outputs.get("trigger_simulation_scenario") or {}
        sim_dets = sim_out.get("detections_created") or []
        if isinstance(sim_dets, list) and sim_dets and isinstance(sim_dets[0], Mapping):
            d0 = sim_dets[0]
            if d0.get("latitude") is not None and d0.get("longitude") is not None:
                focus_coords = {
                    "latitude": float(d0["latitude"]),
                    "longitude": float(d0["longitude"]),
                    "zoom": 14,
                    "label": f"Escenario {sim_out.get('scenario', 'simulado')}",
                }

    if focus_coords is None:
        insp = tool_outputs.get("inspect_detection_full") or {}
        d = insp.get("detection") if isinstance(insp.get("detection"), Mapping) else None
        if d and d.get("latitude") is not None and d.get("longitude") is not None:
            focus_coords = {
                "latitude": float(d["latitude"]),
                "longitude": float(d["longitude"]),
                "zoom": 14,
                "label": f"DET-{str(d.get('id', ''))[:8]}",
            }

    if focus_coords is None:
        det_list = tool_outputs.get("list_active_detections") or {}
        rows = det_list.get("detections") or []
        if isinstance(rows, list) and rows and isinstance(rows[0], Mapping):
            d0 = rows[0]
            if d0.get("latitude") is not None and d0.get("longitude") is not None:
                focus_coords = {
                    "latitude": float(d0["latitude"]),
                    "longitude": float(d0["longitude"]),
                    "zoom": 13,
                    "label": f"DET-{str(d0.get('id', ''))[:8]}",
                }

    if focus_coords is None:
        tel = state.get("telemetry")
        if isinstance(tel, Mapping) and tel.get("latitude") is not None and tel.get("longitude") is not None:
            focus_coords = {
                "latitude": float(tel["latitude"]),
                "longitude": float(tel["longitude"]),
                "zoom": 14,
                "label": str(tel.get("drone_id") or "Telemetría"),
            }

    route_map = {
        "create_temp_geofence": "#/zones",
        "create_operational_alert": "#/alerts",
        "triage_alert": "#/alerts",
        "resolve_detection": "#/detections",
        "update_sensor_status": "#/sensors",
        "trigger_simulation_scenario": "#/detections",
    }
    target_map = {
        "create_temp_geofence": ["zones"],
        "create_operational_alert": ["alerts"],
        "triage_alert": ["alerts"],
        "resolve_detection": ["detections"],
        "update_sensor_status": ["sensors"],
        "trigger_simulation_scenario": ["detections", "alerts", "sensors", "zones"],
    }
    title_map = {
        "create_temp_geofence": "Geocerca temporal aplicada en PostGIS",
        "create_operational_alert": "Alerta operativa registrada en BD",
        "triage_alert": "Triaje de alerta aplicado",
        "resolve_detection": "Detección actualizada en BD",
        "update_sensor_status": "Estado de sensor actualizado",
        "dispatch_soar_event": "Evento SOAR despachado (RabbitMQ/n8n)",
        "trigger_simulation_scenario": "Escenario táctico simulado en BD",
    }

    refresh_targets: list[str] = []
    def _add_refresh(name: str) -> None:
        if name not in refresh_targets:
            refresh_targets.append(name)

    action_proofs: list[dict[str, Any]] = []
    for e in executed:
        atype = str(e.get("action_type") or "accion")
        for rt in target_map.get(atype, []):
            _add_refresh(rt)
        res_obj = e.get("result") if isinstance(e.get("result"), Mapping) else {}
        detail = str(e.get("summary") or "")
        if atype == "trigger_simulation_scenario":
            dc = len(res_obj.get("detections_created") or [])
            ac = len(res_obj.get("alerts_created") or [])
            detail = f"{res_obj.get('scenario', 'escenario')}: {dc} det. / {ac} alertas en PostgreSQL"
        action_proofs.append(
            {
                "kind": "executed",
                "action_type": atype,
                "title": title_map.get(atype, f"Acción ejecutada: {atype}"),
                "detail": _truncate_clean(detail, 180),
                "target_route": route_map.get(atype),
                "coords": focus_coords if atype in {"create_temp_geofence", "trigger_simulation_scenario"} else None,
            }
        )

    for p in proposed:
        atype = str(p.get("action_type") or "accion")
        action_proofs.append(
            {
                "kind": "proposed",
                "id": p.get("id"),
                "action_type": atype,
                "title": f"Pendiente HITL: {atype}",
                "detail": _truncate_clean(str(p.get("summary") or ""), 180),
                "target_route": route_map.get(atype),
                "coords": focus_coords if atype == "create_temp_geofence" else None,
            }
        )

    for art in artifacts:
        _add_refresh("reports")
        action_proofs.append(
            {
                "kind": "artifact",
                "action_type": "generate_forensic_report",
                "title": f"Reporte {str(art.get('format', 'pdf')).upper()} generado",
                "detail": f"SHA-256: {str(art.get('sha256', ''))[:16]}...",
                "file_url": art.get("file_url"),
                "target_route": "#/reports",
            }
        )

    for mkey in memory_saved:
        _add_refresh("memory")
        action_proofs.append(
            {
                "kind": "memory",
                "action_type": "save_site_memory",
                "title": "Memoria operativa persistida",
                "detail": str(mkey),
                "target_route": "#/agent",
            }
        )

    hint_order = ["zones", "alerts", "sensors", "detections", "reports"]
    hint_routes = {
        "zones": "#/zones",
        "alerts": "#/alerts",
        "sensors": "#/sensors",
        "detections": "#/detections",
        "reports": "#/reports",
    }
    navigate_hint = next((hint_routes[t] for t in hint_order if t in refresh_targets), None)

    return {
        "focus_coords": focus_coords,
        "refresh_targets": refresh_targets,
        "navigate_hint": navigate_hint,
        "action_proofs": action_proofs,
    }


agent_graph_service = AgentGraphService()


async def run_proactive_critical_response(incident_context: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Dispara respuesta agéntica autónoma ante un evento CRITICAL sin bloquear la petición HTTP."""
    if not (settings.AGENT_ENABLED and settings.AGENT_PROACTIVE_ENABLED):
        return None

    try:
        drone_id = str(incident_context.get("drone_id") or "UAV-CRITICAL")
        source_kind = str(incident_context.get("source") or "evento_critico")
        telemetry = incident_context.get("telemetry") or {
            "drone_id": drone_id,
            "latitude": float(incident_context["latitude"]) if incident_context.get("latitude") is not None else 7.1254,
            "longitude": float(incident_context["longitude"]) if incident_context.get("longitude") is not None else -73.1198,
            "altitude_m": float(incident_context["altitude_m"]) if incident_context.get("altitude_m") is not None else 175.0,
            "speed_ms": float(incident_context["speed_ms"]) if incident_context.get("speed_ms") is not None else 26.0,
            "distance_to_zone_m": float(incident_context["distance_to_zone_m"]) if incident_context.get("distance_to_zone_m") is not None else 95.0,
            "rf_signal_dbm": -45.0,
            "ai_confidence": float(incident_context["ai_confidence"]) if incident_context.get("ai_confidence") is not None else 0.91,
            "drone_class": "diy_custom",
            "flight_pattern": "Directo",
        }
        zone = incident_context.get("zone") or {"name": "Zona Crítica Vigilada", "max_allowed_altitude_m": 120.0}
        detection_id = incident_context.get("detection_id")
        alert_id = incident_context.get("alert_id")
        ref_parts = [p for p in (f"detection_id={detection_id}" if detection_id else "", f"alert_id={alert_id}" if alert_id else "") if p]
        ref_note = f" [{', '.join(ref_parts)}]" if ref_parts else ""
        query = (
            f"Respuesta proactiva ante {source_kind} CRITICAL ({drone_id}){ref_note}: "
            "evalúa riesgo real, consulta protocolo C-UAS y deja pre-armada o ejecutada (según modo) "
            "una geocerca temporal de contención."
        )

        async with database.AsyncSessionLocal() as db:
            ks = await get_kill_switch_state(db)
            if ks["active"]:
                logger.warning("Respuesta proactiva detenida por Kill Switch activo", drone_id=drone_id)
                return {
                    "status": "blocked_kill_switch",
                    "proactive": True,
                    "kill_switch_active": True,
                    "reason": ks.get("reason") or "Kill Switch de emergencia activo.",
                    "proposed_actions": [],
                    "executed_actions": [],
                }
            result = await agent_graph_service.run_query(
                query=query,
                user_id="system-proactive-agent",
                username="agente-proactivo",
                user_role="admin",
                telemetry=telemetry,
                zone=zone,
                dispatch_event=bool(incident_context.get("dispatch_soar", False)),
                proactive=True,
                handoff_from_sentinel=incident_context.get("handoff_from_sentinel"),
                db=db,
            )
            await db.commit()

        try:
            from app.api.v1.endpoints.websocket import broadcast_agent_event

            await broadcast_agent_event(
                "agent_proactive_alert",
                {
                    "source": source_kind,
                    "drone_id": drone_id,
                    "detection_id": detection_id,
                    "alert_id": alert_id,
                    "autonomy_mode": result.get("autonomy_mode", "supervised"),
                    "trace_id": result.get("trace_id"),
                    "session_id": result.get("session_id"),
                    "handoff": result.get("handoff"),
                    "output": result.get("output"),
                    "proposed_actions": result.get("proposed_actions") or [],
                    "executed_actions": result.get("executed_actions") or [],
                    "spans": (result.get("telemetry_trace") or {}).get("spans") or [],
                },
            )
        except Exception as ws_exc:
            logger.debug("Broadcast proactivo omitido", error=str(ws_exc))

        return result
    except Exception as exc:
        logger.warning("Error no bloqueante en modo proactivo del agente", error=str(exc))
        return None
