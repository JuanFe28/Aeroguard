"""
AeroGuard — Catálogo Unificado de Herramientas del Agente IA (Lectura + Acción + HITL)

Conecta el grafo LangGraph (y DeepSeek native tool-calling) + el servidor MCP con:
- Consultas: RAG Qdrant, estado operativo, motor basado en objetivos, ML predictivo, ARIMA y memoria.
- Acciones bajo RBAC + Human-in-the-Loop:
  * Bajo riesgo (directas): `save_site_memory`, `triage_alert` (acknowledge), `generate_forensic_report` (PDF/Excel).
  * Alto impacto (propuesta HITL): `triage_alert` (escalate / falso positivo ave), `create_temp_geofence`, `dispatch_soar_event`.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import has_permission
from app.models.models import Alert, AlertStatus, RestrictedZone, Sensor, SensorStatus
from app.services.agent_actions_service import (
    execute_generate_forensic_report,
    execute_triage_alert,
    propose_action,
)
from app.services.agent_memory_service import recall_site_memories, save_site_memory
from app.services.agent_rag_service import agent_rag_service
from app.services.goal_based_agent import evaluate_goals
from app.services.predictive_ml_service import predictive_ml_service


OPENAI_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_cuas_knowledge",
            "description": "Busca protocolos C-UAS, reglas de geocercas y conocimiento CRISP-DM en Qdrant.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Consulta semántica de protocolos o reglas."},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 8},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_operational_snapshot",
            "description": "Consulta zonas restringidas activas, sensores activos y alertas abiertas en BD.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "evaluate_goal_agent",
            "description": "Evalúa telemetría con el agente determinista basado en objetivos frente a una geocerca.",
            "parameters": {
                "type": "object",
                "properties": {
                    "drone": {"type": "object"},
                    "zone": {"type": "object"},
                },
                "required": ["drone", "zone"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "predict_telemetry_ml",
            "description": "Ejecuta Random Forest, Regresión Lineal/Logística y K-Means sobre telemetría.",
            "parameters": {
                "type": "object",
                "properties": {
                    "altitude_m": {"type": "number"},
                    "speed_ms": {"type": "number"},
                    "distance_to_zone_m": {"type": "number"},
                    "rf_signal_dbm": {"type": "number"},
                    "ai_confidence": {"type": "number"},
                    "drone_class": {"type": "string"},
                    "flight_pattern": {"type": "string"},
                },
                "required": ["altitude_m", "speed_ms", "distance_to_zone_m"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_incursion_forecast",
            "description": "Consulta el pronóstico temporal ARIMA(1,1,1) de incursiones HIGH/CRITICAL a 14 días.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "recall_site_memory",
            "description": "Recupera memoria operativa de largo plazo (hechos del sitio, excepciones autorizadas y preferencias).",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_site_memory",
            "description": "Guarda en memoria de largo plazo un hecho del sitio, excepción autorizada o preferencia operativa.",
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "content": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": ["site_fact", "authorized_exception", "operator_preference"],
                    },
                },
                "required": ["key", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "triage_alert",
            "description": (
                "Gestiona una alerta: acknowledge ejecuta directo; escalate y mark_false_positive_bird "
                "generan propuesta Human-in-the-Loop."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["acknowledge", "escalate", "mark_false_positive_bird"],
                    },
                    "alert_id": {"type": "string"},
                    "severity": {"type": "string", "enum": ["high", "critical"]},
                    "justification": {"type": "string"},
                },
                "required": ["mode", "justification"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_temp_geofence",
            "description": "Propone (Human-in-the-Loop) crear una geocerca temporal en el mapa alrededor de un incidente.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "latitude": {"type": "number"},
                    "longitude": {"type": "number"},
                    "radius_m": {"type": "number"},
                    "max_altitude_m": {"type": "number"},
                    "duration_minutes": {"type": "integer"},
                    "threat_level": {"type": "string", "enum": ["high", "critical"]},
                },
                "required": ["latitude", "longitude"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_forensic_report",
            "description": "Genera un reporte forense real en PDF (SHA-256) o Excel y entrega su URL de descarga.",
            "parameters": {
                "type": "object",
                "properties": {
                    "format": {"type": "string", "enum": ["pdf", "excel"]},
                    "report_type": {"type": "string", "enum": ["summary", "detections", "alerts", "audit"]},
                    "title": {"type": "string"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "dispatch_soar_event",
            "description": "Propone (Human-in-the-Loop) despachar evento táctico hacia RabbitMQ AMQP, n8n y WebSocket.",
            "parameters": {
                "type": "object",
                "properties": {
                    "incident_id": {"type": "string"},
                    "event_type": {"type": "string"},
                    "drone": {"type": "object"},
                    "zone": {"type": "object"},
                },
            },
        },
    },
]


def run_goal_agent_tool(drone: Mapping[str, Any], zone: Mapping[str, Any]) -> dict[str, Any]:
    """Ejecuta el motor basado en objetivos sin modificar ni romper su contrato."""
    decision = evaluate_goals(drone, zone)
    return decision.to_dict()


def run_predictive_ml_tool(telemetry: Mapping[str, Any]) -> dict[str, Any]:
    """Ejecuta Random Forest + Regresión Lineal + Regresión Logística + K-Means."""
    return predictive_ml_service.evaluate_telemetry(telemetry)


def run_forecast_tool() -> dict[str, Any]:
    """Consulta el pronóstico ARIMA(1,1,1) de incursiones diarias a 14 días."""
    fc = predictive_ml_service.get_forecast()
    return {
        "model": fc["model"],
        "peak_forecast_14d": fc["peak_forecast_14d"],
        "metrics": {
            "mae": fc["metrics"].get("test_mae"),
            "rmse": fc["metrics"].get("test_rmse"),
            "mape_pct": fc["metrics"].get("test_mape_pct"),
            "aic": fc["metrics"].get("aic"),
        },
    }


async def run_operational_snapshot_tool(
    db: Optional[AsyncSession],
    user_role: Any,
) -> dict[str, Any]:
    """Consulta el estado operativo en BD respetando permisos RBAC del operador."""
    if db is None:
        return {"available": False, "reason": "Sin sesión de base de datos."}

    role_val = user_role.value if hasattr(user_role, "value") else str(user_role)
    snapshot: dict[str, Any] = {"available": True, "role": role_val}

    if has_permission(role_val, "zones:read"):
        zone_rows = (
            await db.execute(
                select(RestrictedZone.name, RestrictedZone.max_altitude, RestrictedZone.threat_level)
                .where(RestrictedZone.is_active.is_(True))
                .limit(10)
            )
        ).all()
        snapshot["active_zones_count"] = len(zone_rows)
        snapshot["active_zones"] = [
            {
                "name": z.name,
                "max_altitude_m": float(z.max_altitude or 0.0),
                "threat_level": z.threat_level.value if hasattr(z.threat_level, "value") else str(z.threat_level),
            }
            for z in zone_rows
        ]

    if has_permission(role_val, "alerts:read"):
        open_alerts = (
            await db.execute(
                select(func.count()).select_from(Alert).where(Alert.status == AlertStatus.OPEN)
            )
        ).scalar_one()
        snapshot["open_alerts_count"] = int(open_alerts)

    if has_permission(role_val, "sensors:read"):
        active_sensors = (
            await db.execute(
                select(func.count()).select_from(Sensor).where(Sensor.status == SensorStatus.ACTIVE)
            )
        ).scalar_one()
        snapshot["active_sensors_count"] = int(active_sensors)

    return snapshot


async def run_dispatch_soar_tool(
    payload: Mapping[str, Any],
    user_role: Any,
    *,
    db: Optional[AsyncSession] = None,
    username: str = "agent",
    session_id: Optional[str] = None,
    trace_id: Optional[str] = None,
) -> dict[str, Any]:
    """Propone (o despacha en contexto legado sin BD) un evento táctico SOAR bajo RBAC."""
    role_val = user_role.value if hasattr(user_role, "value") else str(user_role)
    if not has_permission(role_val, "alerts:write"):
        return {
            "dispatched": False,
            "reason": f"Permiso 'alerts:write' requerido para despachar SOAR (rol '{role_val}').",
        }

    if db is not None:
        return await propose_action(
            db,
            action_type="dispatch_soar_event",
            summary="Despachar incidente táctico a RabbitMQ AMQP, pipeline n8n y WebSocket.",
            payload=payload,
            requested_by=username,
            requested_role=role_val,
            session_id=session_id,
            trace_id=trace_id,
            risk_level="high",
        )

    from app.services.ai_tactical_agent_service import ai_tactical_service

    result = await ai_tactical_service.analyze_incident(dict(payload))
    return {
        "dispatched": True,
        "incident_id": result.get("incident_id"),
        "execution_source": result.get("execution_source"),
        "threat_level": result.get("threat_level"),
        "dispatched_to_n8n": result.get("dispatched_to_n8n"),
    }


async def execute_tool_call(
    name: str,
    arguments: Mapping[str, Any],
    *,
    db: Optional[AsyncSession],
    user_id: str,
    username: str,
    user_role: Any,
    session_id: Optional[str] = None,
    trace_id: Optional[str] = None,
) -> dict[str, Any]:
    """Despachador central de herramientas con validación RBAC + HITL."""
    role_val = user_role.value if hasattr(user_role, "value") else str(user_role)
    args = dict(arguments or {})

    if not has_permission(role_val, "alerts:read"):
        return {"ok": False, "error": f"Permiso 'alerts:read' requerido (rol '{role_val}')."}

    if name == "search_cuas_knowledge":
        q = str(args.get("query", "")).strip()
        k = max(1, min(8, int(args.get("top_k", 4))))
        hits = agent_rag_service.search(q, top_k=k)
        return {"ok": True, "hits": hits}

    if name == "get_operational_snapshot":
        snap = await run_operational_snapshot_tool(db, role_val)
        return {"ok": True, **snap}

    if name == "evaluate_goal_agent":
        drone = args.get("drone") or {}
        zone = args.get("zone") or {"name": "Zona Evaluada", "max_allowed_altitude_m": 120.0}
        return {"ok": True, **run_goal_agent_tool(drone, zone)}

    if name == "predict_telemetry_ml":
        return {"ok": True, **run_predictive_ml_tool(args)}

    if name == "get_incursion_forecast":
        return {"ok": True, **run_forecast_tool()}

    if name == "recall_site_memory":
        memories = await recall_site_memories(
            db,
            query=str(args.get("query", "")),
            limit=max(1, min(10, int(args.get("limit", 5)))),
        )
        return {"ok": True, "memories": memories}

    if name == "save_site_memory":
        if not has_permission(role_val, "alerts:write"):
            return {"ok": False, "error": f"Permiso 'alerts:write' requerido para guardar memoria (rol '{role_val}')."}
        res = await save_site_memory(
            db,
            key=str(args.get("key", "hecho_operativo")),
            content=str(args.get("content", "")),
            category=str(args.get("category", "site_fact")),
            username=username,
            user_id=user_id,
        )
        return {"ok": bool(res.get("saved")), **res}

    if name == "triage_alert":
        if not has_permission(role_val, "alerts:write"):
            return {"ok": False, "error": f"Permiso 'alerts:write' requerido para triaje de alertas (rol '{role_val}')."}
        if db is None:
            return {"ok": False, "error": "Sin sesión de base de datos."}
        mode = str(args.get("mode", "acknowledge")).lower()
        if mode == "acknowledge":
            res = await execute_triage_alert(db, args, actor_username=username, actor_user_id=user_id)
            return {"ok": bool(res.get("executed")), **res}
        summary = (
            f"Escalar alerta a prioridad {str(args.get('severity', 'critical')).upper()}"
            if mode == "escalate"
            else "Descartar alerta como falso positivo de ave (respaldado por ML)"
        )
        res = await propose_action(
            db,
            action_type="triage_alert",
            summary=summary,
            payload=args,
            requested_by=username,
            requested_role=role_val,
            session_id=session_id,
            trace_id=trace_id,
            risk_level="high",
        )
        return {"ok": bool(res.get("proposed")), **res}

    if name == "create_temp_geofence":
        if not has_permission(role_val, "zones:write"):
            return {"ok": False, "error": f"Permiso 'zones:write' requerido para crear geocerca (rol '{role_val}')."}
        if db is None:
            return {"ok": False, "error": "Sin sesión de base de datos."}
        rad = float(args.get("radius_m", 350.0))
        zone_name = str(args.get("name") or "Perímetro Temporal Incidente").strip()
        res = await propose_action(
            db,
            action_type="create_temp_geofence",
            summary=f"Crear geocerca temporal '{zone_name}' (radio {int(rad)} m) en mapa Leaflet/PostGIS.",
            payload=args,
            requested_by=username,
            requested_role=role_val,
            session_id=session_id,
            trace_id=trace_id,
            risk_level="high",
        )
        return {"ok": bool(res.get("proposed")), **res}

    if name == "generate_forensic_report":
        if not has_permission(role_val, "reports:write"):
            return {"ok": False, "error": f"Permiso 'reports:write' requerido para generar reporte (rol '{role_val}')."}
        if db is None:
            return {"ok": False, "error": "Sin sesión de base de datos."}
        res = await execute_generate_forensic_report(
            db,
            args,
            actor_username=username,
            actor_user_id=user_id,
        )
        return {"ok": bool(res.get("executed")), **res}

    if name == "dispatch_soar_event":
        res = await run_dispatch_soar_tool(
            args,
            role_val,
            db=db,
            username=username,
            session_id=session_id,
            trace_id=trace_id,
        )
        ok = bool(res.get("proposed") or res.get("dispatched"))
        return {"ok": ok, **res}

    return {"ok": False, "error": f"Herramienta desconocida: {name}"}
