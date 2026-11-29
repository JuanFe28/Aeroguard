"""
AeroGuard — Catálogo Unificado de 18 Herramientas del Agente IA (Lectura BD Real + Acción + HITL/Autónomo)

Conecta el grafo LangGraph (y OpenRouter/Gemini/DeepSeek native tool-calling) + servidor MCP con:
- Lectura real PostgreSQL/PostGIS: RAG Qdrant, snapshot operativo, listado de detecciones/alertas/sensores,
  expediente completo `inspect_detection_full`, Goal Agent, ML predictivo, ARIMA 14d y memoria.
- Acciones bajo RBAC + Autonomía Dual (`supervised` HITL vs `autonomous`):
  * Directas: `save_site_memory`, `triage_alert` (`acknowledge`), `generate_forensic_report`, `create_operational_alert`.
  * Supervisadas HITL o Autónomas: `triage_alert` (`escalate` / `mark_false_positive_bird`),
    `create_temp_geofence`, `resolve_detection`, `update_sensor_status`, `dispatch_soar_event`.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import has_permission
from app.models.models import (
    Alert,
    AlertSeverity,
    AlertStatus,
    Detection,
    DetectionStatus,
    RestrictedZone,
    Sensor,
    SensorStatus,
    ThreatLevel,
    TrajectoryPoint,
)
from app.services.agent_actions_service import (
    execute_create_operational_alert,
    execute_generate_forensic_report,
    execute_triage_alert,
    propose_or_execute_action,
)
from app.services.agent_memory_service import recall_site_memories, save_site_memory
from app.services.agent_rag_service import agent_rag_service
from app.services.geospatial_service import geospatial_service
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
            "description": "Propone HITL (o ejecuta en modo autónomo) despachar evento táctico hacia RabbitMQ AMQP, n8n y WebSocket.",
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
    {
        "type": "function",
        "function": {
            "name": "list_active_detections",
            "description": "Lista detecciones activas/pendientes reales de PostgreSQL con ID, coordenadas, altitud, velocidad y nivel de amenaza.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "minimum": 1, "maximum": 25},
                    "threat_level": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_open_alerts",
            "description": "Lista alertas reales abiertas o asignadas en PostgreSQL con ID, título, severidad y detection_id asociado.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "minimum": 1, "maximum": 25},
                    "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_sensors_health",
            "description": "Consulta el estado real y métricas de todos los sensores registrados en PostgreSQL.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_detection_full",
            "description": "Inspecciona una detección real de PostgreSQL (o la más crítica activa), calcula distancia a zonas y ejecuta Goal + ML sobre datos reales.",
            "parameters": {
                "type": "object",
                "properties": {
                    "detection_id": {"type": "string", "description": "UUID opcional de la detección a inspeccionar."},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_operational_alert",
            "description": "Crea una alerta operativa real en PostgreSQL y la transmite por WebSocket.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "message": {"type": "string"},
                    "severity": {"type": "string", "enum": ["low", "medium", "high", "critical"]},
                    "detection_id": {"type": "string"},
                    "alert_type": {"type": "string", "enum": ["restricted_zone", "anomalous_behavior", "system"]},
                },
                "required": ["title", "message", "severity"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "resolve_detection",
            "description": "Propone HITL (o ejecuta en modo autónomo) marcar una detección real como resolved o discarded.",
            "parameters": {
                "type": "object",
                "properties": {
                    "detection_id": {"type": "string"},
                    "resolution": {"type": "string", "enum": ["resolved", "discarded"]},
                    "justification": {"type": "string"},
                },
                "required": ["resolution", "justification"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_sensor_status",
            "description": "Propone HITL (o ejecuta en modo autónomo, solo admin) cambiar el estado de un sensor real (active, maintenance, calibrating, inactive).",
            "parameters": {
                "type": "object",
                "properties": {
                    "sensor_id": {"type": "string", "description": "UUID o nombre del sensor (ej. ACO-BOGOTA-04)."},
                    "status": {"type": "string", "enum": ["active", "maintenance", "calibrating", "inactive"]},
                    "justification": {"type": "string"},
                },
                "required": ["status", "justification"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "trigger_simulation_scenario",
            "description": "Inyecta un escenario táctico realista persistido en PostgreSQL (detecciones, alertas, sensores y WebSocket) cuando el operador solicita simular o probar un incidente en vivo.",
            "parameters": {
                "type": "object",
                "properties": {
                    "scenario_id": {
                        "type": "string",
                        "enum": [
                            "critical_airport_intrusion",
                            "bird_false_positive",
                            "authorized_utm_flight",
                            "multi_threat_wave",
                        ],
                        "description": "Escenario táctico a simular en base de datos.",
                    },
                },
                "required": ["scenario_id"],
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
        return await propose_or_execute_action(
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


async def run_list_active_detections_tool(
    db: Optional[AsyncSession],
    user_role: Any,
    *,
    limit: int = 10,
    threat_level: Optional[str] = None,
) -> dict[str, Any]:
    role_val = user_role.value if hasattr(user_role, "value") else str(user_role)
    if not has_permission(role_val, "detections:read"):
        return {"ok": False, "error": f"Permiso 'detections:read' requerido (rol '{role_val}')."}
    if db is None:
        return {"ok": False, "error": "Sin sesión de base de datos."}

    stmt = (
        select(Detection)
        .where(Detection.status.in_([DetectionStatus.ACTIVE, DetectionStatus.PENDING]))
        .order_by(desc(Detection.created_at))
        .limit(max(1, min(25, int(limit))))
    )
    if threat_level:
        try:
            stmt = stmt.where(Detection.threat_level == ThreatLevel(str(threat_level).lower()))
        except ValueError:
            pass
    rows = (await db.execute(stmt)).scalars().all()
    items = [
        {
            "id": d.id,
            "sensor_id": d.sensor_id,
            "zone_id": d.zone_id,
            "latitude": round(float(d.latitude), 6),
            "longitude": round(float(d.longitude), 6),
            "altitude_m": round(float(d.altitude), 1),
            "speed_kmh": round(float(d.speed), 1),
            "speed_ms": round(float(d.speed) / 3.6, 2),
            "heading": round(float(d.heading), 1),
            "status": d.status.value if hasattr(d.status, "value") else str(d.status),
            "threat_level": d.threat_level.value if hasattr(d.threat_level, "value") else str(d.threat_level),
            "is_drone": bool(d.is_drone),
            "ai_confidence": d.ai_confidence,
            "notes": d.notes,
            "created_at": d.created_at.isoformat() if d.created_at else None,
        }
        for d in rows
    ]
    return {"ok": True, "count": len(items), "detections": items}


async def run_list_open_alerts_tool(
    db: Optional[AsyncSession],
    user_role: Any,
    *,
    limit: int = 10,
    severity: Optional[str] = None,
) -> dict[str, Any]:
    role_val = user_role.value if hasattr(user_role, "value") else str(user_role)
    if not has_permission(role_val, "alerts:read"):
        return {"ok": False, "error": f"Permiso 'alerts:read' requerido (rol '{role_val}')."}
    if db is None:
        return {"ok": False, "error": "Sin sesión de base de datos."}

    stmt = (
        select(Alert)
        .where(Alert.status.in_([AlertStatus.OPEN, AlertStatus.ASSIGNED]))
        .order_by(desc(Alert.created_at))
        .limit(max(1, min(25, int(limit))))
    )
    if severity:
        try:
            stmt = stmt.where(Alert.severity == AlertSeverity(str(severity).lower()))
        except ValueError:
            pass
    rows = (await db.execute(stmt)).scalars().all()
    items = [
        {
            "id": a.id,
            "detection_id": a.detection_id,
            "title": a.title,
            "message": a.message,
            "severity": a.severity.value if hasattr(a.severity, "value") else str(a.severity),
            "status": a.status.value if hasattr(a.status, "value") else str(a.status),
            "type": a.type.value if hasattr(a.type, "value") else str(a.type),
            "notes": a.notes,
            "created_at": a.created_at.isoformat() if a.created_at else None,
        }
        for a in rows
    ]
    return {"ok": True, "count": len(items), "alerts": items}


async def run_list_sensors_health_tool(
    db: Optional[AsyncSession],
    user_role: Any,
) -> dict[str, Any]:
    role_val = user_role.value if hasattr(user_role, "value") else str(user_role)
    if not has_permission(role_val, "sensors:read"):
        return {"ok": False, "error": f"Permiso 'sensors:read' requerido (rol '{role_val}')."}
    if db is None:
        return {"ok": False, "error": "Sin sesión de base de datos."}

    rows = (await db.execute(select(Sensor).order_by(Sensor.name))).scalars().all()
    items = [
        {
            "id": s.id,
            "name": s.name,
            "type": s.type.value if hasattr(s.type, "value") else str(s.type),
            "status": s.status.value if hasattr(s.status, "value") else str(s.status),
            "latitude": round(float(s.latitude), 6),
            "longitude": round(float(s.longitude), 6),
            "range_km": float(s.range_km or 5.0),
            "detections_count": int(s.detections_count or 0),
            "last_active": s.last_active.isoformat() if s.last_active else None,
        }
        for s in rows
    ]
    degraded = [i["name"] for i in items if i["status"] != SensorStatus.ACTIVE.value]
    return {"ok": True, "count": len(items), "degraded_sensors": degraded, "sensors": items}


async def run_inspect_detection_full_tool(
    db: Optional[AsyncSession],
    user_role: Any,
    *,
    detection_id: Optional[str] = None,
) -> dict[str, Any]:
    role_val = user_role.value if hasattr(user_role, "value") else str(user_role)
    if not has_permission(role_val, "detections:read"):
        return {"ok": False, "error": f"Permiso 'detections:read' requerido (rol '{role_val}')."}
    if db is None:
        return {"ok": False, "error": "Sin sesión de base de datos."}

    det: Optional[Detection] = None
    if detection_id:
        det = await db.get(Detection, str(detection_id).strip())
    if det is None:
        active_rows = (
            await db.execute(
                select(Detection)
                .where(Detection.status.in_([DetectionStatus.ACTIVE, DetectionStatus.PENDING]))
                .order_by(desc(Detection.created_at))
                .limit(20)
            )
        ).scalars().all()
        if active_rows:
            rank = {ThreatLevel.CRITICAL: 4, ThreatLevel.HIGH: 3, ThreatLevel.MEDIUM: 2, ThreatLevel.LOW: 1}
            det = max(active_rows, key=lambda d: rank.get(d.threat_level, 0))

    if det is None:
        return {"ok": True, "found": False, "message": "No hay detecciones activas registradas en la base de datos."}

    zones = (await db.execute(select(RestrictedZone).where(RestrictedZone.is_active.is_(True)))).scalars().all()
    nearest_zone_name = "Espacio Aéreo General"
    nearest_ceiling = 120.0
    nearest_dist_m = float("inf")
    found_zone = False
    for z in zones:
        ev = geospatial_service.evaluate_zone_breach(det.latitude, det.longitude, det.altitude, z)
        dist = 0.0 if ev["in_polygon_2d"] else float(ev["distance_to_boundary_m"])
        if dist < nearest_dist_m:
            nearest_dist_m = dist
            nearest_zone_name = z.name
            nearest_ceiling = float(z.max_altitude or 120.0)
            found_zone = True
    if not found_zone:
        nearest_dist_m = 500.0

    trail_count = int(
        (await db.execute(select(func.count()).select_from(TrajectoryPoint).where(TrajectoryPoint.detection_id == det.id))).scalar_one()
    )

    notes_low = (det.notes or "").lower()
    drone_cls = "bird_false_pos" if ((not det.is_drone) or "bird_false_pos" in notes_low or "ave" in notes_low) else "quadcopter"
    speed_ms = round(float(det.speed) / 3.6, 2)
    drone_ctx = {
        "drone_id": f"DET-{det.id[:8]}",
        "latitude": float(det.latitude),
        "longitude": float(det.longitude),
        "altitude_m": float(det.altitude),
        "speed_ms": speed_ms,
        "distance_to_zone_m": round(nearest_dist_m, 1),
        "rf_signal_dbm": -92.0 if drone_cls == "bird_false_pos" else -47.0,
        "ai_confidence": det.ai_confidence if det.ai_confidence is not None else 0.75,
        "drone_class": drone_cls,
        "flight_pattern": "Estacionario" if drone_cls == "bird_false_pos" else "Directo",
    }
    zone_ctx = {"name": nearest_zone_name, "max_allowed_altitude_m": nearest_ceiling}
    goal_res = run_goal_agent_tool(drone_ctx, zone_ctx)
    ml_res = run_predictive_ml_tool(drone_ctx)

    return {
        "ok": True,
        "found": True,
        "detection": {
            "id": det.id,
            "latitude": round(float(det.latitude), 6),
            "longitude": round(float(det.longitude), 6),
            "altitude_m": round(float(det.altitude), 1),
            "speed_kmh": round(float(det.speed), 1),
            "speed_ms": speed_ms,
            "threat_level": det.threat_level.value if hasattr(det.threat_level, "value") else str(det.threat_level),
            "is_drone": bool(det.is_drone),
            "ai_confidence": det.ai_confidence,
            "notes": det.notes,
            "trajectory_points": trail_count,
        },
        "nearest_zone": {"name": nearest_zone_name, "distance_m": round(nearest_dist_m, 1), "max_altitude_m": nearest_ceiling},
        "goal_decision": goal_res,
        "predictive_ml": ml_res,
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

    if name == "list_active_detections":
        return await run_list_active_detections_tool(
            db,
            role_val,
            limit=int(args.get("limit", 10)),
            threat_level=args.get("threat_level"),
        )

    if name == "list_open_alerts":
        return await run_list_open_alerts_tool(
            db,
            role_val,
            limit=int(args.get("limit", 10)),
            severity=args.get("severity"),
        )

    if name == "list_sensors_health":
        return await run_list_sensors_health_tool(db, role_val)

    if name == "inspect_detection_full":
        return await run_inspect_detection_full_tool(
            db,
            role_val,
            detection_id=args.get("detection_id"),
        )

    if name == "create_operational_alert":
        if not has_permission(role_val, "alerts:write"):
            return {"ok": False, "error": f"Permiso 'alerts:write' requerido (rol '{role_val}')."}
        if db is None:
            return {"ok": False, "error": "Sin sesión de base de datos."}
        res = await execute_create_operational_alert(db, args, actor_username=username, actor_user_id=user_id)
        return {"ok": bool(res.get("executed")), **res}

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
        res = await propose_or_execute_action(
            db,
            action_type="triage_alert",
            summary=summary,
            payload=args,
            requested_by=username,
            requested_role=role_val,
            user_id=user_id,
            session_id=session_id,
            trace_id=trace_id,
            risk_level="high",
        )
        return {"ok": bool(res.get("proposed") or res.get("executed")), **res}

    if name == "create_temp_geofence":
        if not has_permission(role_val, "zones:write"):
            return {"ok": False, "error": f"Permiso 'zones:write' requerido para crear geocerca (rol '{role_val}')."}
        if db is None:
            return {"ok": False, "error": "Sin sesión de base de datos."}
        rad = float(args.get("radius_m", 350.0))
        zone_name = str(args.get("name") or "Perímetro Temporal Incidente").strip()
        res = await propose_or_execute_action(
            db,
            action_type="create_temp_geofence",
            summary=f"Crear geocerca temporal '{zone_name}' (radio {int(rad)} m) en mapa Leaflet/PostGIS.",
            payload=args,
            requested_by=username,
            requested_role=role_val,
            user_id=user_id,
            session_id=session_id,
            trace_id=trace_id,
            risk_level="high",
        )
        return {"ok": bool(res.get("proposed") or res.get("executed")), **res}

    if name == "resolve_detection":
        if not has_permission(role_val, "detections:write"):
            return {"ok": False, "error": f"Permiso 'detections:write' requerido para resolver detección (rol '{role_val}')."}
        if db is None:
            return {"ok": False, "error": "Sin sesión de base de datos."}
        res_label = str(args.get("resolution", "resolved"))
        res = await propose_or_execute_action(
            db,
            action_type="resolve_detection",
            summary=f"Marcar detección como '{res_label}' tras verificación operativa.",
            payload=args,
            requested_by=username,
            requested_role=role_val,
            user_id=user_id,
            session_id=session_id,
            trace_id=trace_id,
            risk_level="high",
        )
        return {"ok": bool(res.get("proposed") or res.get("executed")), **res}

    if name == "update_sensor_status":
        if not has_permission(role_val, "sensors:write"):
            return {"ok": False, "error": f"Permiso 'sensors:write' requerido para cambiar estado de sensor (rol '{role_val}')."}
        if db is None:
            return {"ok": False, "error": "Sin sesión de base de datos."}
        target_sensor = str(args.get("sensor_id") or "sensor")
        target_st = str(args.get("status") or "active")
        res = await propose_or_execute_action(
            db,
            action_type="update_sensor_status",
            summary=f"Cambiar estado de sensor '{target_sensor}' a '{target_st}'.",
            payload=args,
            requested_by=username,
            requested_role=role_val,
            user_id=user_id,
            session_id=session_id,
            trace_id=trace_id,
            risk_level="high",
        )
        return {"ok": bool(res.get("proposed") or res.get("executed")), **res}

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

    if name == "trigger_simulation_scenario":
        if not has_permission(role_val, "alerts:write"):
            return {"ok": False, "error": f"Permiso 'alerts:write' requerido para simular escenarios (rol '{role_val}')."}
        if db is None:
            return {"ok": False, "error": "Sin sesión de base de datos."}
        from app.services.simulation_service import inject_tactical_scenario

        scenario_id = str(args.get("scenario_id") or "critical_airport_intrusion").strip()
        try:
            sim_res = await inject_tactical_scenario(db, scenario_id, actor_username=username)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {
            "ok": True,
            "executed": True,
            "scenario": sim_res.get("scenario"),
            "description": sim_res.get("description"),
            "detections_created": sim_res.get("detections_created") or [],
            "alerts_created": sim_res.get("alerts_created") or [],
            "sensors_updated": sim_res.get("sensors_updated") or [],
        }

    return {"ok": False, "error": f"Herramienta desconocida: {name}"}
