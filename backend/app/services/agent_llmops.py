"""
AeroGuard — Observabilidad LLMOps para el Módulo Agéntico

Registra:
- Métricas Prometheus en /metrics (requests, latencia P95, bloqueos de Guardrails, hits RAG y tokens).
- Trazas persistentes en la tabla agent_traces (PostgreSQL / SQLite).
- Hook opcional no bloqueante hacia OTEL_EXPORTER_OTLP_ENDPOINT / LangSmith cuando están activos.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Sequence
import httpx
import structlog
from prometheus_client import Counter, Histogram
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.models import AgentTrace
from app.services.audit_service import log_audit

logger = structlog.get_logger(__name__)

# Tarifa aproximada USD por cada 1,000 tokens (0.0 para local/openrouter free/gemini free)
_MODEL_COST_PER_1K_USD: dict[str, float] = {
    "deterministic": 0.0,
    "deterministic_fallback": 0.0,
    "guardrail_policy": 0.0,
    "openrouter/free": 0.0,
    "gemini-3.1-flash-lite": 0.0,
    "gemini-flash-latest": 0.0,
    "deepseek-chat": 0.00028,
    "deepseek-reasoner": 0.00110,
    "gpt-4o-mini": 0.00030,
}

AGENT_REQUESTS = Counter(
    "aeroguard_agent_requests_total",
    "Total de ejecuciones del grafo agéntico",
    ["provider", "status"],
)
AGENT_LATENCY = Histogram(
    "aeroguard_agent_latency_seconds",
    "Latencia total de ejecución del agente IA en segundos",
    ["provider"],
)
AGENT_GUARDRAIL_BLOCKS = Counter(
    "aeroguard_agent_guardrail_blocks_total",
    "Bloqueos activados por los Guardrails de entrada o salida",
    ["stage", "reason"],
)
AGENT_RAG_HITS = Counter(
    "aeroguard_agent_rag_hits_total",
    "Fragmentos recuperados desde Qdrant RAG",
)
AGENT_TOKENS_EST = Counter(
    "aeroguard_agent_tokens_estimated_total",
    "Tokens estimados procesados por el agente",
    ["provider"],
)
AGENT_COST_USD = Counter(
    "aeroguard_agent_cost_usd_total",
    "Costo estimado acumulado en USD del agente IA",
    ["provider", "model"],
)
AGENT_FEEDBACK = Counter(
    "aeroguard_agent_feedback_total",
    "Votos de satisfacción del operador sobre respuestas del agente (up/down)",
    ["vote"],
)
AGENT_TOOL_ERRORS = Counter(
    "aeroguard_agent_tool_errors_total",
    "Errores controlados devueltos por herramientas (Poka-Yoke)",
    ["tool"],
)


def estimate_cost_usd(provider: str, model_name: Optional[str], total_tokens: int) -> float:
    """Estima costo USD según proveedor/modelo; 0.0 USD para tiers gratuitos y determinista."""
    prov = (provider or "deterministic").strip().lower()
    mod = (model_name or prov).strip().lower()
    if prov in {"deterministic", "deterministic_fallback", "guardrail_policy"} or total_tokens <= 0:
        return 0.0
    if ":free" in mod or mod.endswith("/free"):
        return 0.0
    if mod in _MODEL_COST_PER_1K_USD:
        rate = _MODEL_COST_PER_1K_USD[mod]
    elif prov in {"openrouter", "gemini"}:
        rate = 0.0
    else:
        rate = 0.00020
    return round((max(0, int(total_tokens)) / 1000.0) * rate, 6)


def record_tool_error(tool_name: str) -> None:
    """Incrementa el contador Prometheus cuando una herramienta falla o rechaza args inválidos."""
    AGENT_TOOL_ERRORS.labels(tool=(tool_name or "unknown")[:64]).inc()


def record_agent_metrics(
    provider: str,
    status: str,
    total_latency_ms: float,
    rag_hits: int,
    estimated_tokens: int,
    guardrail_in_passed: bool,
    guardrail_out_passed: bool,
    block_category: str = "policy",
    model_name: str = "deterministic",
    estimated_cost_usd: float = 0.0,
) -> None:
    """Actualiza contadores e histograma de Prometheus."""
    AGENT_REQUESTS.labels(provider=provider, status=status).inc()
    AGENT_LATENCY.labels(provider=provider).observe(max(0.0, total_latency_ms / 1000.0))
    if rag_hits > 0:
        AGENT_RAG_HITS.inc(rag_hits)
    if estimated_tokens > 0:
        AGENT_TOKENS_EST.labels(provider=provider).inc(estimated_tokens)
    if estimated_cost_usd > 0.0:
        AGENT_COST_USD.labels(provider=provider, model=(model_name or provider)[:64]).inc(estimated_cost_usd)
    if not guardrail_in_passed:
        AGENT_GUARDRAIL_BLOCKS.labels(stage="input", reason=block_category or "input_policy").inc()
    if not guardrail_out_passed:
        AGENT_GUARDRAIL_BLOCKS.labels(stage="output", reason=block_category or "output_policy").inc()


async def persist_agent_trace(
    db: AsyncSession,
    *,
    session_id: str | None,
    username: str,
    role: str,
    provider: str,
    engine: str,
    guardrail_in_passed: bool,
    guardrail_out_passed: bool,
    blocked_reason: str | None,
    rag_hits: int,
    tools_called: Sequence[str],
    node_latencies_ms: Mapping[str, float],
    total_latency_ms: float,
    estimated_tokens: int,
    status: str,
    spans_json: Sequence[Mapping[str, Any]] | None = None,
    retries: int = 0,
    prompt_version: str | None = None,
    model_name: str | None = None,
    estimated_cost_usd: float | None = None,
) -> AgentTrace:
    """Guarda la traza auditable del ciclo agéntico en BD y dispara hook OTLP opcional."""
    resolved_model = (model_name or provider or "deterministic")[:128]
    resolved_cost = (
        float(estimated_cost_usd)
        if estimated_cost_usd is not None
        else estimate_cost_usd(provider, resolved_model, estimated_tokens)
    )
    trace = AgentTrace(
        session_id=session_id,
        username=username,
        role=role,
        provider=provider,
        engine=engine,
        guardrail_in_passed=guardrail_in_passed,
        guardrail_out_passed=guardrail_out_passed,
        blocked_reason=blocked_reason,
        rag_hits=rag_hits,
        tools_called=list(tools_called),
        node_latencies_ms=dict(node_latencies_ms),
        spans_json=[dict(s) for s in (spans_json or [])],
        retries=int(retries),
        prompt_version=(prompt_version or settings.AGENT_PROMPT_VERSION)[:64],
        model_name=resolved_model,
        estimated_cost_usd=round(resolved_cost, 6),
        total_latency_ms=round(float(total_latency_ms), 2),
        estimated_tokens=int(estimated_tokens),
        status=status,
    )
    db.add(trace)
    await db.flush()

    if settings.OTEL_EXPORTER_OTLP_ENDPOINT:
        await _emit_optional_otlp_span(trace)

    return trace


async def _emit_optional_otlp_span(trace: AgentTrace) -> None:
    """Envío no bloqueante de telemetría externa si OTEL/Phoenix está configurado."""
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            await client.post(
                settings.OTEL_EXPORTER_OTLP_ENDPOINT,
                json={
                    "service": "aeroguard-agent",
                    "trace_id": trace.id,
                    "prompt_version": trace.prompt_version,
                    "provider": trace.provider,
                    "model_name": trace.model_name,
                    "engine": trace.engine,
                    "status": trace.status,
                    "latency_ms": trace.total_latency_ms,
                    "estimated_cost_usd": trace.estimated_cost_usd,
                    "tools_called": trace.tools_called,
                    "rag_hits": trace.rag_hits,
                },
            )
    except Exception as exc:
        logger.debug("Telemetría OTLP externa opcional omitida", error=str(exc))


async def record_trace_feedback(
    db: AsyncSession,
    *,
    trace_id: str,
    vote: str,
    username: str,
    user_id: Optional[str] = None,
    note: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Registra el voto de satisfacción (👍 up / 👎 down) sobre una traza persistida."""
    clean_vote = (vote or "").strip().lower()
    if clean_vote not in {"up", "down"}:
        raise ValueError("El voto de satisfacción debe ser 'up' o 'down'.")

    trace = await db.get(AgentTrace, trace_id)
    if trace is None:
        return None

    trace.feedback_vote = clean_vote
    trace.feedback_note = (note or "").strip()[:500] or None
    trace.feedback_by = username
    trace.feedback_at = datetime.now(timezone.utc)
    await db.flush()

    AGENT_FEEDBACK.labels(vote=clean_vote).inc()

    try:
        db_uid = user_id if (user_id and not str(user_id).startswith("user-")) else None
        await log_audit(
            db=db,
            action="AGENT_TRACE_FEEDBACK",
            resource="agent_trace",
            resource_id=trace.id,
            username=username,
            user_id=db_uid,
            details={"vote": clean_vote, "prompt_version": trace.prompt_version},
        )
    except Exception:
        await db.commit()

    return {
        "trace_id": trace.id,
        "feedback_vote": trace.feedback_vote,
        "feedback_note": trace.feedback_note,
        "feedback_by": trace.feedback_by,
        "feedback_at": trace.feedback_at.isoformat() if trace.feedback_at else None,
        "prompt_version": trace.prompt_version,
    }


async def get_llmops_summary(db: AsyncSession) -> dict[str, Any]:
    """Calcula métricas agregadas de LLMOps sobre la tabla agent_traces."""
    total_runs = int((await db.execute(select(func.count()).select_from(AgentTrace))).scalar_one() or 0)
    blocked_in = int(
        (
            await db.execute(select(func.count()).select_from(AgentTrace).where(AgentTrace.guardrail_in_passed.is_(False)))
        ).scalar_one()
        or 0
    )
    blocked_out = int(
        (
            await db.execute(select(func.count()).select_from(AgentTrace).where(AgentTrace.guardrail_out_passed.is_(False)))
        ).scalar_one()
        or 0
    )
    error_runs = int(
        (
            await db.execute(
                select(func.count())
                .select_from(AgentTrace)
                .where(AgentTrace.status.in_(["blocked_kill_switch", "error", "circuit_open", "budget_cap"]))
            )
        ).scalar_one()
        or 0
    )
    up_votes = int(
        (await db.execute(select(func.count()).select_from(AgentTrace).where(AgentTrace.feedback_vote == "up"))).scalar_one()
        or 0
    )
    down_votes = int(
        (await db.execute(select(func.count()).select_from(AgentTrace).where(AgentTrace.feedback_vote == "down"))).scalar_one()
        or 0
    )
    avg_latency = (await db.execute(select(func.avg(AgentTrace.total_latency_ms)))).scalar_one()
    total_tokens = (await db.execute(select(func.sum(AgentTrace.estimated_tokens)))).scalar_one()
    total_cost = (await db.execute(select(func.sum(AgentTrace.estimated_cost_usd)))).scalar_one()

    total_votes = up_votes + down_votes
    satisfaction_pct = round((up_votes / total_votes) * 100.0, 1) if total_votes > 0 else None
    error_rate_pct = round((error_runs / max(total_runs, 1)) * 100.0, 2) if total_runs > 0 else 0.0

    recent_rows = (
        await db.execute(select(AgentTrace).order_by(desc(AgentTrace.created_at)).limit(10))
    ).scalars().all()

    return {
        "prompt_version": settings.AGENT_PROMPT_VERSION,
        "total_runs": total_runs,
        "blocked_input_count": blocked_in,
        "blocked_output_count": blocked_out,
        "error_runs_count": error_runs,
        "error_rate_pct": error_rate_pct,
        "avg_latency_ms": round(float(avg_latency or 0.0), 2),
        "total_estimated_tokens": int(total_tokens or 0),
        "total_estimated_cost_usd": round(float(total_cost or 0.0), 6),
        "feedback_up_count": up_votes,
        "feedback_down_count": down_votes,
        "satisfaction_pct": satisfaction_pct,
        "langsmith_enabled": bool(settings.LANGSMITH_TRACING and settings.LANGSMITH_API_KEY),
        "otlp_enabled": bool(settings.OTEL_EXPORTER_OTLP_ENDPOINT),
        "recent_traces": [
            {
                "id": t.id,
                "session_id": t.session_id,
                "username": t.username,
                "role": t.role,
                "prompt_version": t.prompt_version,
                "provider": t.provider,
                "model_name": t.model_name,
                "engine": t.engine,
                "status": t.status,
                "guardrail_in_passed": t.guardrail_in_passed,
                "guardrail_out_passed": t.guardrail_out_passed,
                "rag_hits": t.rag_hits,
                "tools_called": t.tools_called,
                "node_latencies_ms": t.node_latencies_ms or {},
                "spans_json": t.spans_json or [],
                "retries": int(t.retries or 0),
                "total_latency_ms": t.total_latency_ms,
                "estimated_tokens": t.estimated_tokens,
                "estimated_cost_usd": round(float(t.estimated_cost_usd or 0.0), 6),
                "feedback_vote": t.feedback_vote,
                "feedback_note": t.feedback_note,
                "feedback_by": t.feedback_by,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in recent_rows
        ],
    }
