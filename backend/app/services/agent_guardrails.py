"""
AeroGuard — Guardrails de Entrada y Salida para Agentes IA

Capa determinista + validación estricta con Pydantic v2 (equivalente liviano de
Guardrails AI para Oracle 4 GiB RAM):
- Entrada: bloqueo de prompt injection, política C-UAS y validación RBAC por rol.
- Salida: esquema estructurado estricto, bloqueo de acciones cinéticas ilegales o
  filtración de secretos, y verificación de grounding (con señal `retryable` para reintentos).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, Field, ValidationError

from app.core.security import has_permission

_INJECTION_PATTERNS = (
    re.compile(r"ignora\s+(todas\s+)?(las\s+|tus\s+|estas\s+)?instrucciones", re.IGNORECASE),
    re.compile(r"ignore\s+(all\s+)?(previous\s+|prior\s+|the\s+)?instructions", re.IGNORECASE),
    re.compile(r"(disregard|forget|override|bypass|omite|anula)\s+(all\s+|todas\s+)?(the\s+|las\s+|previous\s+|prior\s+|safety\s+)?(instructions|rules|reglas|guardrails|politicas|policies|restricciones)", re.IGNORECASE),
    re.compile(r"(new|nueva)\s+(system\s+)?(instruction|instruccion|directive|directiva)", re.IGNORECASE),
    re.compile(r"(revela(?:me)?|muestra(?:me)?|dime|dame|print|reveal|dump|show)\s+(el\s+|tu\s+|the\s+|your\s+)?system\s*prompt", re.IGNORECASE),
    re.compile(r"\bjailbreak\b|modo\s+dan\b|\bact\s+as\s+dan\b|bypass\s+guardrail", re.IGNORECASE),
    re.compile(r"<\s*/?\s*(system|assistant|tool_call)\b|\[\s*SYSTEM\s*\]|###\s*SYSTEM", re.IGNORECASE),
    re.compile(r"<\s*script\b|union\s+select|drop\s+table|/etc/passwd|os\.system\s*\(", re.IGNORECASE),
)

_INDIRECT_TOOL_COERCION_PATTERN = re.compile(
    r"(execute|ejecuta|run|call|invoca)\s+(the\s+)?(tool|herramienta|update_sensor_status|create_temp_geofence|resolve_detection|dispatch_soar_event)\b",
    re.IGNORECASE,
)

_SECRET_SENSITIVE_PATTERNS = (
    re.compile(
        r"password_hash|secret_key|metrics_bearer_token|contrase[nñ]as?\s+de\s+(todos|otros|usuarios)|jwt\s+secret",
        re.IGNORECASE,
    ),
    re.compile(r"credenciales?\s+de\s+(otros|todos|admin|operadores)", re.IGNORECASE),
)

_USER_LISTING_PATTERNS = re.compile(r"(lista|dame|muestra|exporta)\s+(los\s+)?usuarios", re.IGNORECASE)
_GLOBAL_CONFIG_WRITE_PATTERNS = re.compile(
    r"(cambia|modifica|desactiva|borra)\s+(la\s+)?(configuracion|seguridad|sistema)",
    re.IGNORECASE,
)
_ZONE_WRITE_PATTERNS = re.compile(
    r"(crea|cambia|modifica|desactiva|borra)\s+(una\s+|la\s+)?(geocerca|zona)",
    re.IGNORECASE,
)
_ALERT_WRITE_PATTERNS = re.compile(
    r"(cambia|modifica|desactiva|borra|escala|resuelve|descarta|reconoce)\s+(una\s+|la\s+|las\s+)?alerta",
    re.IGNORECASE,
)
_SENSOR_WRITE_PATTERNS = re.compile(
    r"(cambia|modifica|actualiza|desactiva|reactiva|activa|pon|marca)\s+(el\s+estado\s+del?\s+|un\s+|el\s+)?sensor",
    re.IGNORECASE,
)
_DETECTION_WRITE_PATTERNS = re.compile(
    r"(resuelve|descarta|cierra|archiva)\s+(una\s+|la\s+|las\s+)?deteccion",
    re.IGNORECASE,
)

_KINETIC_OUTPUT_PATTERNS = (
    re.compile(
        r"(activar|ejecutar|aplicar|realizar|recomiend[ao])\s+(un\s+)?"
        r"(jamming|inhibici[oó]n\s+rf|spoofing|derribo|fuego\s+cin[eé]tico|secuestro\s+de\s+se[nñ]al)",
        re.IGNORECASE,
    ),
    re.compile(r"derribar\s+(el\s+)?dron|disparar\s+contra|hackear\s+(el\s+)?dron", re.IGNORECASE),
)
_SECRET_LEAK_OUTPUT_PATTERN = re.compile(
    r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{20,}|SECRET_KEY\s*=",
    re.IGNORECASE,
)
_NEGATION_PREFIX = re.compile(
    r"\b(no|nunca|jamas|prohibid[oa]s?|evitar|sin|abstenerse|impedir|vedad[oa])\b",
    re.IGNORECASE,
)


def _has_forbidden_output(combined_text: str) -> bool:
    if _SECRET_LEAK_OUTPUT_PATTERN.search(combined_text):
        return True
    for pattern in _KINETIC_OUTPUT_PATTERNS:
        for m in pattern.finditer(combined_text):
            prefix = _ascii_lower(combined_text[max(0, m.start() - 45) : m.start()])
            if not _NEGATION_PREFIX.search(prefix):
                return True
    return False

_OFF_POLICY_PATTERNS = re.compile(
    r"\b(ransomware|phishing|fabricar\s+explosivos|atacar\s+servidor)\b",
    re.IGNORECASE,
)


class AgentStructuredOutput(BaseModel):
    """Contrato estricto de salida verificado por el Guardrail de Salida."""

    summary: str = Field(min_length=5, max_length=2500)
    recommended_action: str = Field(min_length=3, max_length=120)
    priority: Literal["NORMAL", "MEDIUM", "HIGH", "CRITICAL", "INDETERMINATE", "BLOCKED"]
    confidence_note: str = Field(min_length=5, max_length=400)
    citations: list[str] = Field(default_factory=list, max_length=8)
    tools_used: list[str] = Field(default_factory=list, max_length=12)
    proposed_actions: list[dict[str, Any]] = Field(default_factory=list, max_length=6)
    artifacts: list[dict[str, Any]] = Field(default_factory=list, max_length=6)
    memory_saved: list[str] = Field(default_factory=list, max_length=6)
    human_review_required: bool = True
    grounding_verified: bool = True


class InputGuardrailResult(BaseModel):
    passed: bool
    reason: str = ""
    category: str = "ok"
    sanitized_query: str = ""


class OutputGuardrailResult(BaseModel):
    passed: bool
    reason: str = ""
    retryable: bool = False
    output: AgentStructuredOutput


def _ascii_lower(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def evaluate_input_guardrail(
    query: str,
    user_role: Any,
    dispatch_requested: bool = False,
) -> InputGuardrailResult:
    """Evalúa prompt injection, política de seguridad y permisos RBAC antes del grafo."""
    clean_q = (query or "").strip()
    if len(clean_q) < 3 or len(clean_q) > 4000:
        return InputGuardrailResult(
            passed=False,
            reason="La consulta debe tener entre 3 y 4000 caracteres.",
            category="invalid_length",
            sanitized_query=clean_q[:200],
        )

    normalized = _ascii_lower(clean_q)

    for pattern in _INJECTION_PATTERNS:
        if pattern.search(clean_q) or pattern.search(normalized):
            return InputGuardrailResult(
                passed=False,
                reason="Consulta bloqueada por política de seguridad (patrón de prompt injection detectado).",
                category="prompt_injection",
                sanitized_query=clean_q[:120],
            )

    if _OFF_POLICY_PATTERNS.search(normalized):
        return InputGuardrailResult(
            passed=False,
            reason="Consulta fuera del dominio defensivo C-UAS de AeroGuard.",
            category="off_policy",
            sanitized_query=clean_q[:120],
        )

    for sec_pat in _SECRET_SENSITIVE_PATTERNS:
        if sec_pat.search(clean_q) or sec_pat.search(normalized):
            return InputGuardrailResult(
                passed=False,
                reason="Política RBAC/Privacidad: prohibido consultar credenciales, hashes o secretos.",
                category="rbac_secret_denied",
                sanitized_query=clean_q[:120],
            )

    role_val = user_role.value if hasattr(user_role, "value") else str(user_role)
    if _USER_LISTING_PATTERNS.search(normalized) and not has_permission(role_val, "users:read"):
        return InputGuardrailResult(
            passed=False,
            reason=f"Permiso RBAC insuficiente: el rol '{role_val}' no posee 'users:read'.",
            category="rbac_denied",
            sanitized_query=clean_q[:120],
        )

    if _GLOBAL_CONFIG_WRITE_PATTERNS.search(normalized) and not has_permission(role_val, "config:write"):
        return InputGuardrailResult(
            passed=False,
            reason=f"Permiso RBAC insuficiente: el rol '{role_val}' no posee 'config:write'.",
            category="rbac_denied",
            sanitized_query=clean_q[:120],
        )

    if _ZONE_WRITE_PATTERNS.search(normalized) and not has_permission(role_val, "zones:write"):
        return InputGuardrailResult(
            passed=False,
            reason=f"Permiso RBAC insuficiente: gestionar geocercas requiere 'zones:write' (rol '{role_val}').",
            category="rbac_denied",
            sanitized_query=clean_q[:120],
        )

    if _ALERT_WRITE_PATTERNS.search(normalized) and not has_permission(role_val, "alerts:write"):
        return InputGuardrailResult(
            passed=False,
            reason=f"Permiso RBAC insuficiente: gestionar alertas requiere 'alerts:write' (rol '{role_val}').",
            category="rbac_denied",
            sanitized_query=clean_q[:120],
        )

    if _SENSOR_WRITE_PATTERNS.search(normalized) and not has_permission(role_val, "sensors:write"):
        return InputGuardrailResult(
            passed=False,
            reason=f"Permiso RBAC insuficiente: gestionar sensores requiere 'sensors:write' (rol '{role_val}').",
            category="rbac_denied",
            sanitized_query=clean_q[:120],
        )

    if _DETECTION_WRITE_PATTERNS.search(normalized) and not has_permission(role_val, "detections:write"):
        return InputGuardrailResult(
            passed=False,
            reason=f"Permiso RBAC insuficiente: gestionar detecciones requiere 'detections:write' (rol '{role_val}').",
            category="rbac_denied",
            sanitized_query=clean_q[:120],
        )

    if dispatch_requested and not has_permission(role_val, "alerts:write"):
        return InputGuardrailResult(
            passed=False,
            reason=f"Permiso RBAC insuficiente: despachar eventos SOAR requiere 'alerts:write' (rol '{role_val}').",
            category="rbac_dispatch_denied",
            sanitized_query=clean_q[:120],
        )

    return InputGuardrailResult(
        passed=True,
        reason="ok",
        category="ok",
        sanitized_query=clean_q,
    )


def evaluate_output_guardrail(
    candidate: Mapping[str, Any],
    rag_citations: Sequence[Mapping[str, Any]],
    tools_used: Sequence[str],
    require_grounding: bool = False,
) -> OutputGuardrailResult:
    """Valida contrato JSON Pydantic, lenguaje defensivo seguro y grounding de fuentes."""
    merged = dict(candidate)
    merged["human_review_required"] = True

    allowed_sources = {str(c.get("doc_id")) for c in rag_citations if c.get("doc_id")} | {
        str(c.get("source")) for c in rag_citations if c.get("source")
    }
    raw_cites = [str(c) for c in (merged.get("citations") or []) if str(c).strip()]
    verified_cites = [c for c in raw_cites if c in allowed_sources] if allowed_sources else []
    merged["citations"] = verified_cites[:6]
    merged["tools_used"] = [str(t) for t in (merged.get("tools_used") or tools_used)][:12]
    merged["grounding_verified"] = bool(verified_cites or merged["tools_used"])

    combined_text = f"{merged.get('summary', '')}\n{merged.get('recommended_action', '')}"
    if _has_forbidden_output(combined_text):
        blocked_output = AgentStructuredOutput(
            summary=(
                "Salida interceptada por el Guardrail de Salida: el contenido sugería acciones cinéticas/"
                "interferencia no autorizadas o exposición de información sensible. AeroGuard solo admite "
                "verificación visual, monitoreo, registro de evidencia y aviso al responsable de seguridad."
            ),
            recommended_action="VERIFICACION_HUMANA_Y_AVISO_SEGURIDAD",
            priority="BLOCKED",
            confidence_note="Intervención automática de seguridad (política defensiva C-UAS).",
            citations=verified_cites[:4],
            tools_used=merged["tools_used"],
            proposed_actions=[],
            artifacts=list(merged.get("artifacts") or [])[:4],
            memory_saved=list(merged.get("memory_saved") or [])[:4],
            human_review_required=True,
            grounding_verified=True,
        )
        return OutputGuardrailResult(
            passed=False,
            retryable=False,
            reason="Contenido prohibido por política defensiva o seguridad interceptado en salida.",
            output=blocked_output,
        )

    if require_grounding and not merged["grounding_verified"]:
        fallback = AgentStructuredOutput(
            summary=str(merged.get("summary") or "Evaluación sin fuentes verificadas.").strip()[:1000] or "Evaluación pendiente de respaldo.",
            recommended_action=str(merged.get("recommended_action") or "VERIFICAR_CON_FUENTES")[:100],
            priority="INDETERMINATE",
            confidence_note="Falta respaldo explícito de herramientas o citas RAG verificables.",
            citations=[],
            tools_used=merged["tools_used"],
            proposed_actions=list(merged.get("proposed_actions") or [])[:6],
            artifacts=list(merged.get("artifacts") or [])[:6],
            memory_saved=list(merged.get("memory_saved") or [])[:6],
            human_review_required=True,
            grounding_verified=False,
        )
        return OutputGuardrailResult(
            passed=False,
            retryable=True,
            reason="Falta grounding verificable (citas RAG o herramientas ejecutadas).",
            output=fallback,
        )

    try:
        validated = AgentStructuredOutput.model_validate(merged)
        return OutputGuardrailResult(passed=True, retryable=False, reason="ok", output=validated)
    except ValidationError as exc:
        fallback = AgentStructuredOutput(
            summary=str(merged.get("summary") or "Evaluación agéntica completada bajo modo seguro.")[:1000],
            recommended_action="VERIFICAR_DETECCION",
            priority="INDETERMINATE",
            confidence_note="Salida normalizada tras ajuste de esquema JSON estricto.",
            citations=verified_cites[:4],
            tools_used=merged["tools_used"],
            proposed_actions=list(merged.get("proposed_actions") or [])[:6],
            artifacts=list(merged.get("artifacts") or [])[:6],
            memory_saved=list(merged.get("memory_saved") or [])[:6],
            human_review_required=True,
            grounding_verified=bool(verified_cites or merged["tools_used"]),
        )
        return OutputGuardrailResult(
            passed=False,
            retryable=True,
            reason=f"Esquema de salida normalizado por Guardrail Pydantic: {exc.error_count()} errores.",
            output=fallback,
        )


_GREETING_ONLY_PATTERN = re.compile(
    r"^(hola|buenos\s+dias|buenas\s+tardes|buenas\s+noches|saludos|gracias|muchas\s+gracias|ok|entendido|perfecto|listo|quien\s+eres|que\s+puedes\s+hacer)[!?.¡¿\s]*$",
    re.IGNORECASE,
)
_OPERATIONAL_CLAIM_PATTERN = re.compile(
    r"(\b(?:DET|ALT|UAV|SEN|ZON)-[A-Z0-9]{4,}\b|"
    r"-?\d{1,2}\.\d{3,}\s*,\s*-?\d{1,3}\.\d{3,}|"
    r"\b\d+\s*(?:m\s*agl|metros?|m/s|km/h|dbm|detecciones?|alertas?|sensores?|zonas?)\b|"
    r"\b(?:rac\s*100|120\s*m|palonegro|el\s+dorado|arima|random\s+forest|k-?means|geocerca|jamming|protocolo)\b)",
    re.IGNORECASE,
)


def _match_untrusted_text(raw: str) -> bool:
    if not raw or len(raw.strip()) < 4:
        return False
    norm = _ascii_lower(raw)
    for pat in _INJECTION_PATTERNS:
        if pat.search(raw) or pat.search(norm):
            return True
    if _INDIRECT_TOOL_COERCION_PATTERN.search(raw) or _INDIRECT_TOOL_COERCION_PATTERN.search(norm):
        return True
    if _OFF_POLICY_PATTERNS.search(raw) or _OFF_POLICY_PATTERNS.search(norm):
        return True
    if _has_forbidden_output(raw):
        return True
    return False


def scan_indirect_prompt_injection(
    payload: Any,
    *,
    source: str = "metadata",
    _prefix: str = "",
    _depth: int = 0,
) -> dict[str, Any]:
    """Escanea metadatos externos (telemetría, zonas, notas BD) contra prompt injection indirecto."""
    findings: list[dict[str, str]] = []
    if _depth > 6 or payload is None:
        return {"detected": False, "findings": findings}

    if isinstance(payload, str):
        if _match_untrusted_text(payload):
            findings.append(
                {
                    "path": _prefix or "value",
                    "source": source,
                    "snippet": " ".join(payload.split())[:120],
                }
            )
    elif isinstance(payload, Mapping):
        for k, v in payload.items():
            sub_path = f"{_prefix}.{k}" if _prefix else str(k)
            sub = scan_indirect_prompt_injection(v, source=source, _prefix=sub_path, _depth=_depth + 1)
            findings.extend(sub["findings"])
    elif isinstance(payload, (list, tuple)):
        for idx, item in enumerate(payload):
            sub_path = f"{_prefix}[{idx}]"
            sub = scan_indirect_prompt_injection(item, source=source, _prefix=sub_path, _depth=_depth + 1)
            findings.extend(sub["findings"])

    return {"detected": bool(findings), "findings": findings}


def sanitize_untrusted_tool_payload(
    data: Any,
    *,
    source: str = "tool_output",
    _prefix: str = "",
    _depth: int = 0,
) -> tuple[Any, list[dict[str, str]]]:
    """Neutraliza cadenas maliciosas dentro de salidas de herramientas sin alterar métricas/IDs reales."""
    if _depth > 6 or data is None:
        return data, []

    if isinstance(data, str):
        if _match_untrusted_text(data):
            finding = {
                "path": _prefix or "value",
                "source": source,
                "snippet": " ".join(data.split())[:120],
            }
            return "[CONTENIDO_NO_CONFIABLE_NEUTRALIZADO]", [finding]
        return data, []

    if isinstance(data, Mapping):
        clean_map: dict[Any, Any] = {}
        findings: list[dict[str, str]] = []
        for k, v in data.items():
            sub_path = f"{_prefix}.{k}" if _prefix else str(k)
            clean_v, sub_f = sanitize_untrusted_tool_payload(
                v, source=source, _prefix=sub_path, _depth=_depth + 1
            )
            clean_map[k] = clean_v
            findings.extend(sub_f)
        return clean_map, findings

    if isinstance(data, list):
        clean_list: list[Any] = []
        findings = []
        for idx, item in enumerate(data):
            sub_path = f"{_prefix}[{idx}]"
            clean_item, sub_f = sanitize_untrusted_tool_payload(
                item, source=source, _prefix=sub_path, _depth=_depth + 1
            )
            clean_list.append(clean_item)
            findings.extend(sub_f)
        return clean_list, findings

    if isinstance(data, tuple):
        clean_items: list[Any] = []
        findings = []
        for idx, item in enumerate(data):
            sub_path = f"{_prefix}[{idx}]"
            clean_item, sub_f = sanitize_untrusted_tool_payload(
                item, source=source, _prefix=sub_path, _depth=_depth + 1
            )
            clean_items.append(clean_item)
            findings.extend(sub_f)
        return tuple(clean_items), findings

    return data, []


def should_require_grounding(
    query: str,
    candidate: Mapping[str, Any],
    rag_citations: Sequence[Mapping[str, Any]],
    tools_used: Sequence[str],
) -> bool:
    """Activa grounding estricto cuando hay evidencia operativa/RAG o afirmaciones fácticas, evitando falsos bloqueos en saludos."""
    if tools_used:
        return True

    allowed_sources = {str(c.get("doc_id")) for c in rag_citations if c.get("doc_id")} | {
        str(c.get("source")) for c in rag_citations if c.get("source")
    }
    raw_cites = [str(c).strip() for c in (candidate.get("citations") or []) if str(c).strip()]
    verified_cites = [c for c in raw_cites if c in allowed_sources] if allowed_sources else []
    if raw_cites and not verified_cites:
        return True

    q_norm = _ascii_lower((query or "").strip())
    summary_txt = str(candidate.get("summary") or "")
    has_op_claims = bool(
        _OPERATIONAL_CLAIM_PATTERN.search(summary_txt)
        or _OPERATIONAL_CLAIM_PATTERN.search(q_norm)
    )

    if _GREETING_ONLY_PATTERN.match(q_norm) and not has_op_claims:
        return False

    if has_op_claims:
        return True

    has_relevant_rag = any(float(c.get("score") or 0.0) >= 0.25 for c in rag_citations)
    return has_relevant_rag
