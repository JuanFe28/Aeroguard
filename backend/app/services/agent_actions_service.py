"""
AeroGuard — Acciones Reales del Agente IA y Confirmación Human-in-the-Loop (HITL)

Conecta al agente con acciones verificables sobre AeroGuard bajo RBAC + AuditLog:
1. Triaje de alertas (`triage_alert`: acknowledge directo; escalate / falso positivo ave vía HITL).
2. Geocerca temporal en PostGIS (`create_temp_geofence` vía HITL + broadcast WS a Leaflet).
3. Reporte forense real (`generate_forensic_report`: PDF/Excel con SHA-256 mediante `persist_report`).
4. Despacho SOAR (`dispatch_soar_event`: AMQP RabbitMQ `aio-pika` + n8n + WebSocket vía HITL).
"""

from __future__ import annotations

import asyncio
import json
import math
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Mapping, Optional

import structlog
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import has_permission
from app.models.models import (
    AgentAction,
    Alert,
    AlertSeverity,
    AlertStatus,
    AlertType,
    Detection,
    DetectionStatus,
    ReportFormat,
    ReportType,
    RestrictedZone,
    Sensor,
    SensorStatus,
    SystemConfig,
    ThreatLevel,
    User,
)
from app.services.ai_tactical_agent_service import ai_tactical_service
from app.services.audit_service import log_audit
from app.services.geospatial_service import geospatial_service

logger = structlog.get_logger(__name__)

AUTONOMY_CONFIG_KEY = "agent_autonomy_mode"
KILL_SWITCH_CONFIG_KEY = "agent_kill_switch"

ACTION_PERMISSIONS: dict[str, str] = {
    "triage_alert": "alerts:write",
    "create_temp_geofence": "zones:write",
    "generate_forensic_report": "reports:write",
    "dispatch_soar_event": "alerts:write",
    "create_operational_alert": "alerts:write",
    "resolve_detection": "detections:write",
    "update_sensor_status": "sensors:write",
}


def serialize_action(action: AgentAction) -> dict[str, Any]:
    return {
        "id": action.id,
        "session_id": action.session_id,
        "trace_id": action.trace_id,
        "action_type": action.action_type,
        "risk_level": action.risk_level,
        "status": action.status,
        "summary": action.summary,
        "payload": action.payload_json or {},
        "result": action.result_json or {},
        "requested_by": action.requested_by,
        "requested_role": action.requested_role,
        "decided_by": action.decided_by,
        "decision_note": action.decision_note,
        "created_at": action.created_at.isoformat() if action.created_at else None,
        "decided_at": action.decided_at.isoformat() if action.decided_at else None,
    }


def _safe_db_user_id(user_id: Optional[str]) -> Optional[str]:
    if not user_id or str(user_id).startswith("user-"):
        return None
    return str(user_id)


async def _safe_audit(
    db: AsyncSession,
    *,
    action: str,
    resource: str,
    resource_id: Optional[str],
    username: str,
    user_id: Optional[str],
    details: dict[str, Any],
) -> None:
    try:
        db_uid = _safe_db_user_id(user_id)
        if db_uid is not None and await db.get(User, db_uid) is None:
            db_uid = None
        await log_audit(
            db=db,
            action=action,
            resource=resource,
            resource_id=resource_id,
            username=username,
            user_id=db_uid,
            details=details,
        )
    except Exception as exc:
        logger.warning("Audit checkpoint degradado; asegurando commit de acción", error=str(exc))
        await db.commit()


async def _safe_broadcast(event_type: str, payload: dict[str, Any]) -> None:
    try:
        from app.api.v1.endpoints.websocket import broadcast_agent_event

        await broadcast_agent_event(event_type, payload)
    except Exception as exc:
        logger.debug("Broadcast WebSocket omitido", event_type=event_type, error=str(exc))


def _build_octagon_coords(lat: float, lng: float, radius_m: float) -> list[list[float]]:
    safe_lat = max(-89.5, min(89.5, float(lat)))
    safe_lng = max(-179.5, min(179.5, float(lng)))
    safe_rad = max(50.0, min(10000.0, float(radius_m)))
    d_lat = safe_rad / 111320.0
    cos_lat = max(0.15, math.cos(math.radians(safe_lat)))
    d_lng = safe_rad / (111320.0 * cos_lat)
    points: list[list[float]] = []
    for idx in range(8):
        angle = 2.0 * math.pi * idx / 8.0
        p_lat = round(max(-89.9, min(89.9, safe_lat + d_lat * math.sin(angle))), 6)
        p_lng = round(max(-179.9, min(179.9, safe_lng + d_lng * math.cos(angle))), 6)
        points.append([p_lat, p_lng])
    return geospatial_service.normalize_coordinates(points)


async def _publish_rabbitmq_event(
    payload: Mapping[str, Any],
    routing_key: str = "agent.soar.incident",
) -> tuple[bool, str]:
    try:
        import aio_pika

        conn = await asyncio.wait_for(
            aio_pika.connect_robust(settings.RABBITMQ_URL, timeout=1.5),
            timeout=2.0,
        )
        async with conn:
            channel = await conn.channel()
            exchange = await channel.declare_exchange(
                settings.RABBITMQ_EXCHANGE,
                aio_pika.ExchangeType.TOPIC,
                durable=True,
            )
            msg = aio_pika.Message(
                body=json.dumps(dict(payload), ensure_ascii=False, default=str).encode("utf-8"),
                content_type="application/json",
                delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
            )
            await exchange.publish(msg, routing_key=routing_key)
            return True, "published"
    except Exception as exc:
        logger.debug("Publicación AMQP RabbitMQ omitida (broker offline/test)", error=str(exc))
        return False, f"amqp_unavailable:{type(exc).__name__}"


async def execute_triage_alert(
    db: AsyncSession,
    payload: Mapping[str, Any],
    *,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Ejecuta reconocimiento, escalamiento o marcado de falso positivo en `Alert`."""
    ks = await get_kill_switch_state(db)
    if ks["active"]:
        return {"executed": False, "blocked_by_kill_switch": True, "reason": "Kill Switch de emergencia activo."}

    mode = str(payload.get("mode", "acknowledge")).lower()
    alert_id = payload.get("alert_id")
    alert: Optional[Alert] = None

    if alert_id:
        alert = await db.get(Alert, str(alert_id))
    if alert is None:
        alert = (
            await db.execute(
                select(Alert)
                .where(Alert.status.in_([AlertStatus.OPEN, AlertStatus.ASSIGNED]))
                .order_by(desc(Alert.created_at))
                .limit(1)
            )
        ).scalars().first()

    if alert is None:
        return {"executed": False, "reason": "No hay alertas abiertas disponibles para triaje."}

    justification = str(payload.get("justification") or "Triaje asistido por Agente IA AeroGuard.").strip()
    db_uid = _safe_db_user_id(actor_user_id)
    user_exists = db_uid is not None and (await db.get(User, db_uid) is not None)
    valid_uid = db_uid if user_exists else None

    if mode == "escalate":
        target_sev = str(payload.get("severity", "critical")).lower()
        alert.severity = AlertSeverity.CRITICAL if target_sev == "critical" else AlertSeverity.HIGH
        if alert.status == AlertStatus.OPEN and valid_uid:
            alert.status = AlertStatus.ASSIGNED
            alert.assigned_to_id = valid_uid
        alert.notes = f"[AGENTE ESCALADA] {justification}"
        audit_action = "AGENT_ALERT_ESCALATED"
    elif mode == "mark_false_positive_bird":
        alert.status = AlertStatus.RESOLVED
        alert.resolved_at = datetime.now(timezone.utc)
        alert.resolved_by_id = valid_uid
        alert.notes = f"[AGENTE ML FALSO POSITIVO AVE] {justification}"
        audit_action = "AGENT_ALERT_BIRD_DISMISSED"
    else:
        alert.status = AlertStatus.ASSIGNED
        if valid_uid:
            alert.assigned_to_id = valid_uid
        alert.notes = f"[AGENTE ACK] {justification}"
        audit_action = "AGENT_ALERT_ACKNOWLEDGED"

    await db.flush()
    await _safe_audit(
        db,
        action=audit_action,
        resource="alert",
        resource_id=alert.id,
        username=actor_username,
        user_id=valid_uid,
        details={"mode": mode, "severity": alert.severity.value, "status": alert.status.value},
    )

    out = {
        "executed": True,
        "alert_id": alert.id,
        "title": alert.title,
        "mode": mode,
        "new_status": alert.status.value,
        "new_severity": alert.severity.value,
        "notes": alert.notes,
    }
    await _safe_broadcast("agent_action_update", {"action_type": "triage_alert", "result": out})
    return out


async def execute_create_temp_geofence(
    db: AsyncSession,
    payload: Mapping[str, Any],
    *,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Crea una geocerca temporal en BD y la transmite al mapa Leaflet por WebSocket."""
    ks = await get_kill_switch_state(db)
    if ks["active"]:
        return {"executed": False, "blocked_by_kill_switch": True, "reason": "Kill Switch de emergencia activo."}

    lat = float(payload["latitude"]) if payload.get("latitude") is not None else 7.1254
    lng = float(payload["longitude"]) if payload.get("longitude") is not None else -73.1198
    radius_m = float(payload["radius_m"]) if payload.get("radius_m") is not None else 350.0
    max_alt = max(20.0, min(15000.0, float(payload["max_altitude_m"]) if payload.get("max_altitude_m") is not None else 180.0))
    duration_min = max(5, min(1440, int(payload["duration_minutes"]) if payload.get("duration_minutes") is not None else 60))
    raw_name = str(payload.get("name") or f"Perímetro Temporal {datetime.now(timezone.utc).strftime('%H:%M')}").strip()
    zone_name = raw_name if raw_name.startswith("[AGENTE TEMP]") else f"[AGENTE TEMP] {raw_name}"
    zone_name = zone_name[:120]

    coords = _build_octagon_coords(lat, lng, radius_m)
    sev_str = str(payload.get("threat_level", "high")).lower()
    threat = ThreatLevel.CRITICAL if sev_str == "critical" else ThreatLevel.HIGH
    color = "#ef4444" if threat == ThreatLevel.CRITICAL else "#f59e0b"
    expires_at = (datetime.now(timezone.utc) + timedelta(minutes=duration_min)).isoformat()

    zone = RestrictedZone(
        name=zone_name,
        description=(
            f"Geocerca temporal creada por Agente IA (radio ~{int(radius_m)} m, "
            f"expira {expires_at}, autorizada por {actor_username})."
        ),
        threat_level=threat,
        color=color,
        max_altitude=max_alt,
        min_altitude=0.0,
        coordinates=coords,
        is_active=True,
    )
    db.add(zone)
    await db.flush()
    await db.commit()
    await db.refresh(zone)

    await _safe_audit(
        db,
        action="AGENT_TEMP_GEOFENCE_CREATED",
        resource="zone",
        resource_id=zone.id,
        username=actor_username,
        user_id=actor_user_id,
        details={"name": zone.name, "radius_m": radius_m, "expires_at": expires_at},
    )

    serialized = {
        "id": zone.id,
        "name": zone.name,
        "description": zone.description,
        "threat_level": zone.threat_level.value,
        "severity": zone.threat_level.value,
        "color": zone.color,
        "max_altitude": zone.max_altitude,
        "min_altitude": zone.min_altitude,
        "coordinates": coords,
        "polygon": coords,
        "wkt": geospatial_service.to_wkt_polygon(coords),
        "geojson": geospatial_service.to_geojson_polygon(coords),
        "is_active": True,
        "expires_at": expires_at,
    }
    await _safe_broadcast("zone_update", serialized)
    return {
        "executed": True,
        "zone_id": zone.id,
        "name": zone.name,
        "radius_m": round(radius_m, 1),
        "expires_at": expires_at,
        "coordinates": coords,
    }


async def execute_generate_forensic_report(
    db: AsyncSession,
    payload: Mapping[str, Any],
    *,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Genera un reporte forense real PDF o Excel con SHA-256 usando `persist_report()`."""
    from app.api.v1.endpoints.reports import ReportCreateSchema, persist_report

    fmt_raw = str(payload.get("format", "pdf")).lower()
    fmt = ReportFormat.EXCEL if fmt_raw in {"excel", "xlsx"} else ReportFormat.PDF

    type_raw = str(payload.get("report_type", "summary")).lower()
    type_map = {
        "detections": ReportType.DETECTIONS,
        "alerts": ReportType.ALERTS,
        "audit": ReportType.AUDIT,
        "summary": ReportType.SUMMARY,
    }
    rtype = type_map.get(type_raw, ReportType.SUMMARY)
    title = str(
        payload.get("title")
        or f"Reporte Forense Agente IA ({datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')})"
    )[:240]

    db_uid = _safe_db_user_id(actor_user_id)
    user_obj = await db.get(User, db_uid) if db_uid else None
    report_actor = user_obj or SimpleNamespace(id=None, username=actor_username)

    schema = ReportCreateSchema(
        title=title,
        type=rtype,
        format=fmt,
        params={"generated_by": "aeroguard_agent", "requested_by": actor_username},
    )
    report = await persist_report(db, schema, report_actor)
    sha256 = (report.params or {}).get("file_sha256") or (report.params or {}).get("sha256")

    await _safe_audit(
        db,
        action="AGENT_REPORT_GENERATED",
        resource="report",
        resource_id=report.id,
        username=actor_username,
        user_id=getattr(report_actor, "id", None),
        details={"format": fmt.value, "type": rtype.value, "sha256": sha256},
    )

    return {
        "executed": True,
        "report_id": report.id,
        "title": report.title,
        "format": fmt.value,
        "report_type": rtype.value,
        "file_url": report.file_url,
        "file_size": report.file_size,
        "sha256": sha256,
    }


async def execute_dispatch_soar_event(
    db: AsyncSession,
    payload: Mapping[str, Any],
    *,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Publica evento real en RabbitMQ AMQP + pipeline n8n/WebSocket."""
    ks = await get_kill_switch_state(db)
    if ks["active"]:
        return {"executed": False, "dispatched": False, "blocked_by_kill_switch": True, "reason": "Kill Switch de emergencia activo."}

    incident_id = str(payload.get("incident_id") or f"AG-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}")
    soar_payload = {
        "event_type": str(payload.get("event_type") or "AGENT_ORCHESTRATED_INCIDENT"),
        "incident_id": incident_id,
        "drone": dict(payload.get("drone") or payload.get("telemetry") or {}),
        "zone": dict(payload.get("zone") or {"name": "Zona Evaluada", "max_allowed_altitude_m": 120.0}),
        "authorized_by": actor_username,
    }

    amqp_ok, amqp_status = await _publish_rabbitmq_event(soar_payload)
    tactical = await ai_tactical_service.analyze_incident(soar_payload)

    await _safe_audit(
        db,
        action="AGENT_SOAR_DISPATCHED",
        resource="soar_event",
        resource_id=incident_id,
        username=actor_username,
        user_id=actor_user_id,
        details={"rabbitmq_published": amqp_ok, "amqp_status": amqp_status, "n8n": tactical.get("dispatched_to_n8n")},
    )

    out = {
        "executed": True,
        "dispatched": True,
        "incident_id": tactical.get("incident_id"),
        "execution_source": tactical.get("execution_source"),
        "threat_level": tactical.get("threat_level"),
        "dispatched_to_n8n": bool(tactical.get("dispatched_to_n8n")),
        "rabbitmq_published": amqp_ok,
        "rabbitmq_status": amqp_status,
    }
    await _safe_broadcast("agent_action_update", {"action_type": "dispatch_soar_event", "result": out})
    return out


async def _safe_broadcast_channel(channel: str, payload: dict[str, Any]) -> None:
    try:
        from app.api.v1.endpoints.websocket import (
            broadcast_agent_event,
            broadcast_alert,
            broadcast_detection,
            broadcast_sensor_update,
        )

        if channel == "alert":
            await broadcast_alert(payload)
        elif channel == "detection":
            await broadcast_detection(payload)
        elif channel == "sensor":
            await broadcast_sensor_update(payload)
        else:
            await broadcast_agent_event(channel, payload)
    except Exception as exc:
        logger.debug("Broadcast WS omitido", channel=channel, error=str(exc))


async def get_kill_switch_state(db: Optional[AsyncSession]) -> dict[str, Any]:
    """Retorna el estado persistido del Kill Switch de emergencia (`active`: bool)."""
    if db is None:
        return {"active": False, "reason": None, "updated_by": None, "updated_at": None}
    row = (
        await db.execute(select(SystemConfig).where(SystemConfig.key == KILL_SWITCH_CONFIG_KEY))
    ).scalar_one_or_none()
    if row and isinstance(row.value, Mapping):
        return {
            "active": bool(row.value.get("active", False)),
            "reason": row.value.get("reason"),
            "updated_by": row.value.get("updated_by"),
            "updated_at": row.value.get("updated_at"),
        }
    return {"active": False, "reason": None, "updated_by": None, "updated_at": None}


async def set_kill_switch_state(
    db: AsyncSession,
    *,
    active: bool,
    reason: Optional[str] = None,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Activa o desactiva el Kill Switch de emergencia del agente (auditado + WebSocket)."""
    is_active = bool(active)
    clean_reason = (reason or "").strip()[:300] or (
        "Parada de emergencia activada por administrador." if is_active else "Operación agéntica reanudada por administrador."
    )

    db_uid = _safe_db_user_id(actor_user_id)
    if db_uid is not None and await db.get(User, db_uid) is None:
        db_uid = None

    now_iso = datetime.now(timezone.utc).isoformat()
    val_payload = {
        "active": is_active,
        "reason": clean_reason,
        "updated_by": actor_username,
        "updated_at": now_iso,
    }
    row = (
        await db.execute(select(SystemConfig).where(SystemConfig.key == KILL_SWITCH_CONFIG_KEY))
    ).scalar_one_or_none()
    if row is None:
        db.add(
            SystemConfig(
                key=KILL_SWITCH_CONFIG_KEY,
                value=val_payload,
                category="agent",
                updated_by=db_uid,
            )
        )
    else:
        row.value = val_payload
        row.updated_by = db_uid

    await db.flush()
    await _safe_audit(
        db,
        action="AGENT_KILL_SWITCH_ACTIVATED" if is_active else "AGENT_KILL_SWITCH_DEACTIVATED",
        resource="agent_kill_switch",
        resource_id=KILL_SWITCH_CONFIG_KEY,
        username=actor_username,
        user_id=db_uid,
        details={"active": is_active, "reason": clean_reason},
    )
    await _safe_broadcast("agent_kill_switch_update", val_payload)
    return val_payload


async def get_autonomy_mode(db: Optional[AsyncSession]) -> str:
    """Retorna el modo de autonomía persistido (`supervised` por defecto o `autonomous`)."""
    if db is None:
        return "supervised"
    row = (
        await db.execute(select(SystemConfig).where(SystemConfig.key == AUTONOMY_CONFIG_KEY))
    ).scalar_one_or_none()
    if row and isinstance(row.value, Mapping):
        val = str(row.value.get("mode", "supervised")).strip().lower()
        if val in {"supervised", "autonomous"}:
            return val
    return "supervised"


async def set_autonomy_mode(
    db: AsyncSession,
    *,
    mode: str,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    clean_mode = (mode or "").strip().lower()
    if clean_mode not in {"supervised", "autonomous"}:
        raise ValueError("El modo de autonomía debe ser 'supervised' o 'autonomous'.")

    db_uid = _safe_db_user_id(actor_user_id)
    if db_uid is not None and await db.get(User, db_uid) is None:
        db_uid = None

    row = (
        await db.execute(select(SystemConfig).where(SystemConfig.key == AUTONOMY_CONFIG_KEY))
    ).scalar_one_or_none()
    val_payload = {
        "mode": clean_mode,
        "updated_by": actor_username,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if row is None:
        row = SystemConfig(
            key=AUTONOMY_CONFIG_KEY,
            value=val_payload,
            category="agent",
            updated_by=db_uid,
        )
        db.add(row)
    else:
        row.value = val_payload
        row.updated_by = db_uid

    await db.flush()
    await _safe_audit(
        db,
        action="AGENT_AUTONOMY_MODE_CHANGED",
        resource="agent_autonomy",
        resource_id=AUTONOMY_CONFIG_KEY,
        username=actor_username,
        user_id=db_uid,
        details={"mode": clean_mode},
    )
    out = {"mode": clean_mode, "updated_by": actor_username, "updated_at": val_payload["updated_at"]}
    await _safe_broadcast("agent_autonomy_update", out)
    return out


async def execute_create_operational_alert(
    db: AsyncSession,
    payload: Mapping[str, Any],
    *,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Crea una alerta operativa real en BD y la transmite por WebSocket."""
    ks = await get_kill_switch_state(db)
    if ks["active"]:
        return {"executed": False, "blocked_by_kill_switch": True, "reason": "Kill Switch de emergencia activo."}

    title = str(payload.get("title") or "Alerta táctica generada por Agente IA").strip()[:250]
    message = str(payload.get("message") or title).strip()[:2000]
    sev_str = str(payload.get("severity") or "high").strip().lower()
    sev_map = {
        "low": AlertSeverity.LOW,
        "medium": AlertSeverity.MEDIUM,
        "high": AlertSeverity.HIGH,
        "critical": AlertSeverity.CRITICAL,
    }
    severity = sev_map.get(sev_str, AlertSeverity.HIGH)

    type_str = str(payload.get("alert_type") or "restricted_zone").strip().lower()
    type_map = {
        "restricted_zone": AlertType.RESTRICTED_ZONE,
        "anomalous_behavior": AlertType.ANOMALOUS_BEHAVIOR,
        "system": AlertType.SYSTEM,
    }
    atype = type_map.get(type_str, AlertType.RESTRICTED_ZONE)

    det_id = str(payload.get("detection_id") or "").strip() or None
    if det_id and await db.get(Detection, det_id) is None:
        det_id = None

    alert = Alert(
        detection_id=det_id,
        type=atype,
        severity=severity,
        status=AlertStatus.OPEN,
        title=title,
        message=message,
        notes=f"[AGENTE] Creada por {actor_username}",
    )
    db.add(alert)
    await db.flush()
    await _safe_audit(
        db,
        action="AGENT_ALERT_CREATED",
        resource="alert",
        resource_id=alert.id,
        username=actor_username,
        user_id=actor_user_id,
        details={"severity": severity.value, "detection_id": det_id},
    )

    out = {
        "executed": True,
        "alert_id": alert.id,
        "detection_id": det_id,
        "title": alert.title,
        "severity": severity.value,
        "status": alert.status.value,
    }
    await _safe_broadcast_channel(
        "alert",
        {
            "id": alert.id,
            "detection_id": det_id,
            "type": atype.value,
            "severity": severity.value,
            "status": alert.status.value,
            "title": alert.title,
            "message": alert.message,
            "description": alert.message,
            "created_at": alert.created_at.isoformat() if alert.created_at else datetime.now(timezone.utc).isoformat(),
        },
    )
    await _safe_broadcast("agent_action_update", {"action_type": "create_operational_alert", "result": out})
    return out


async def execute_resolve_detection(
    db: AsyncSession,
    payload: Mapping[str, Any],
    *,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Resuelve o descarta una detección real existente en BD."""
    ks = await get_kill_switch_state(db)
    if ks["active"]:
        return {"executed": False, "blocked_by_kill_switch": True, "reason": "Kill Switch de emergencia activo."}

    det_id = str(payload.get("detection_id") or "").strip()
    det = await db.get(Detection, det_id) if det_id else None
    if det is None:
        det = (
            await db.execute(
                select(Detection)
                .where(Detection.status.in_([DetectionStatus.ACTIVE, DetectionStatus.PENDING]))
                .order_by(desc(Detection.created_at))
                .limit(1)
            )
        ).scalars().first()
    if det is None:
        return {"executed": False, "reason": "No hay detecciones activas para resolver."}

    res_str = str(payload.get("resolution") or "resolved").strip().lower()
    target_status = DetectionStatus.DISCARDED if res_str in {"discard", "discarded", "false_positive"} else DetectionStatus.RESOLVED
    justification = str(payload.get("justification") or "Resolución asistida por Agente IA.").strip()[:400]

    det.status = target_status
    det.notes = f"{(det.notes or '').strip()} | [AGENTE {target_status.value.upper()}] {justification}".strip(" |")
    await db.flush()
    await _safe_audit(
        db,
        action="AGENT_DETECTION_RESOLVED",
        resource="detection",
        resource_id=det.id,
        username=actor_username,
        user_id=actor_user_id,
        details={"new_status": target_status.value, "justification": justification},
    )
    out = {
        "executed": True,
        "detection_id": det.id,
        "new_status": target_status.value,
        "notes": det.notes,
    }
    await _safe_broadcast_channel(
        "detection",
        {
            "id": det.id,
            "sensor_id": det.sensor_id,
            "zone_id": det.zone_id,
            "latitude": float(det.latitude),
            "longitude": float(det.longitude),
            "altitude": float(det.altitude),
            "speed": float(det.speed),
            "heading": float(det.heading),
            "status": target_status.value,
            "threat_level": det.threat_level.value if hasattr(det.threat_level, "value") else str(det.threat_level),
            "ai_analyzed": bool(det.ai_analyzed),
            "ai_confidence": det.ai_confidence,
            "is_drone": bool(det.is_drone),
            "notes": det.notes,
        },
    )
    await _safe_broadcast("agent_action_update", {"action_type": "resolve_detection", "result": out})
    return out


async def execute_update_sensor_status(
    db: AsyncSession,
    payload: Mapping[str, Any],
    *,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Actualiza el estado de un sensor real en BD y notifica por WebSocket."""
    ks = await get_kill_switch_state(db)
    if ks["active"]:
        return {"executed": False, "blocked_by_kill_switch": True, "reason": "Kill Switch de emergencia activo."}

    sensor_ref = str(payload.get("sensor_id") or payload.get("sensor_name") or "").strip()
    sensor: Optional[Sensor] = None
    if sensor_ref:
        sensor = await db.get(Sensor, sensor_ref)
        if sensor is None:
            sensor = (
                await db.execute(select(Sensor).where(Sensor.name == sensor_ref).limit(1))
            ).scalars().first()
    if sensor is None:
        sensor = (
            await db.execute(select(Sensor).order_by(Sensor.created_at).limit(1))
        ).scalars().first()
    if sensor is None:
        return {"executed": False, "reason": "No hay sensores registrados en la base de datos."}

    st_str = str(payload.get("status") or "active").strip().lower()
    st_map = {
        "active": SensorStatus.ACTIVE,
        "inactive": SensorStatus.INACTIVE,
        "maintenance": SensorStatus.MAINTENANCE,
        "calibrating": SensorStatus.CALIBRATING,
    }
    new_status = st_map.get(st_str, SensorStatus.ACTIVE)
    justification = str(payload.get("justification") or "Ajuste operativo de sensor.").strip()[:400]

    prev_status = sensor.status.value if hasattr(sensor.status, "value") else str(sensor.status)
    sensor.status = new_status
    if new_status == SensorStatus.ACTIVE:
        sensor.last_active = datetime.now(timezone.utc)
    await db.flush()
    await _safe_audit(
        db,
        action="AGENT_SENSOR_STATUS_UPDATED",
        resource="sensor",
        resource_id=sensor.id,
        username=actor_username,
        user_id=actor_user_id,
        details={"sensor_name": sensor.name, "previous": prev_status, "new_status": new_status.value, "justification": justification},
    )

    out = {
        "executed": True,
        "sensor_id": sensor.id,
        "sensor_name": sensor.name,
        "previous_status": prev_status,
        "new_status": new_status.value,
    }
    await _safe_broadcast_channel(
        "sensor",
        {
            "id": sensor.id,
            "name": sensor.name,
            "type": sensor.type.value if hasattr(sensor.type, "value") else str(sensor.type),
            "status": new_status.value,
            "latitude": float(sensor.latitude),
            "longitude": float(sensor.longitude),
            "range_km": float(sensor.range_km or 5.0),
            "detections_count": int(sensor.detections_count or 0),
            "last_active": sensor.last_active.isoformat() if sensor.last_active else None,
        },
    )
    await _safe_broadcast("agent_action_update", {"action_type": "update_sensor_status", "result": out})
    return out


async def _dispatch_action_execution(
    db: AsyncSession,
    *,
    action_type: str,
    payload: Mapping[str, Any],
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    if action_type == "triage_alert":
        return await execute_triage_alert(db, payload, actor_username=actor_username, actor_user_id=actor_user_id)
    if action_type == "create_temp_geofence":
        return await execute_create_temp_geofence(db, payload, actor_username=actor_username, actor_user_id=actor_user_id)
    if action_type == "generate_forensic_report":
        return await execute_generate_forensic_report(db, payload, actor_username=actor_username, actor_user_id=actor_user_id)
    if action_type == "dispatch_soar_event":
        return await execute_dispatch_soar_event(db, payload, actor_username=actor_username, actor_user_id=actor_user_id)
    if action_type == "create_operational_alert":
        return await execute_create_operational_alert(db, payload, actor_username=actor_username, actor_user_id=actor_user_id)
    if action_type == "resolve_detection":
        return await execute_resolve_detection(db, payload, actor_username=actor_username, actor_user_id=actor_user_id)
    if action_type == "update_sensor_status":
        return await execute_update_sensor_status(db, payload, actor_username=actor_username, actor_user_id=actor_user_id)
    raise ValueError(f"Tipo de acción no soportado: {action_type}")


async def propose_or_execute_action(
    db: Optional[AsyncSession],
    *,
    action_type: str,
    summary: str,
    payload: Mapping[str, Any],
    requested_by: str,
    requested_role: str,
    user_id: Optional[str] = None,
    session_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    risk_level: str = "high",
) -> dict[str, Any]:
    """En modo `supervised` propone HITL; en modo `autonomous` ejecuta directo respetando RBAC, Kill Switch y AuditLog."""
    if db is None:
        return {"proposed": False, "autonomous": False, "reason": "Sin sesión de base de datos."}

    ks = await get_kill_switch_state(db)
    if ks["active"]:
        return {
            "proposed": False,
            "autonomous": False,
            "executed": False,
            "blocked_by_kill_switch": True,
            "error": "Kill Switch de emergencia activo: acciones autónomas y mutaciones suspendidas.",
        }

    required_perm = ACTION_PERMISSIONS.get(action_type, "alerts:write")
    if not has_permission(requested_role, required_perm):
        return {
            "proposed": False,
            "autonomous": False,
            "executed": False,
            "error": f"Permiso '{required_perm}' requerido para '{action_type}' (rol '{requested_role}').",
        }

    mode = await get_autonomy_mode(db)
    if mode != "autonomous":
        prop = await propose_action(
            db,
            action_type=action_type,
            summary=summary,
            payload=payload,
            requested_by=requested_by,
            requested_role=requested_role,
            session_id=session_id,
            trace_id=trace_id,
            risk_level=risk_level,
        )
        return {**prop, "autonomous": False}

    result = await _dispatch_action_execution(
        db,
        action_type=action_type,
        payload=payload,
        actor_username=requested_by,
        actor_user_id=user_id,
    )
    action = AgentAction(
        session_id=session_id,
        trace_id=trace_id,
        action_type=action_type,
        risk_level=risk_level,
        status="executed" if result.get("executed") else "failed",
        summary=summary[:1000],
        payload_json=dict(payload),
        result_json=result,
        requested_by=requested_by,
        requested_role=requested_role,
        decided_by="agente-autonomo",
        decision_note="Ejecutado automáticamente en Modo Autónomo Total.",
        decided_at=datetime.now(timezone.utc),
    )
    db.add(action)
    await db.flush()
    await _safe_audit(
        db,
        action="AGENT_ACTION_AUTONOMOUS_EXECUTED",
        resource="agent_action",
        resource_id=action.id,
        username=requested_by,
        user_id=user_id,
        details={"action_type": action_type, "status": action.status},
    )
    serialized = serialize_action(action)
    await _safe_broadcast("agent_action_update", {"action_type": action_type, "action": serialized, "autonomous": True})
    return {
        "proposed": False,
        "autonomous": True,
        "executed": bool(result.get("executed")),
        "action": serialized,
        **result,
    }


async def propose_action(
    db: Optional[AsyncSession],
    *,
    action_type: str,
    summary: str,
    payload: Mapping[str, Any],
    requested_by: str,
    requested_role: str,
    session_id: Optional[str] = None,
    trace_id: Optional[str] = None,
    risk_level: str = "high",
) -> dict[str, Any]:
    """Crea una propuesta Human-in-the-Loop en estado `pending_approval`."""
    if db is None:
        return {"proposed": False, "reason": "Sin sesión de base de datos."}

    action = AgentAction(
        session_id=session_id,
        trace_id=trace_id,
        action_type=action_type,
        risk_level=risk_level,
        status="pending_approval",
        summary=summary[:1000],
        payload_json=dict(payload),
        result_json={},
        requested_by=requested_by,
        requested_role=requested_role,
    )
    db.add(action)
    await db.flush()
    await _safe_audit(
        db,
        action="AGENT_ACTION_PROPOSED",
        resource="agent_action",
        resource_id=action.id,
        username=requested_by,
        user_id=None,
        details={"action_type": action_type, "risk_level": risk_level},
    )
    data = serialize_action(action)
    await _safe_broadcast("agent_action_update", {"action_type": action_type, "action": data})
    return {"proposed": True, "action": data}


async def confirm_action(
    db: AsyncSession,
    *,
    action_id: str,
    approve: bool,
    actor_username: str,
    actor_role: str,
    actor_user_id: Optional[str] = None,
    note: Optional[str] = None,
) -> tuple[str, dict[str, Any]]:
    """Aprueba y ejecuta (o rechaza) una propuesta HITL respetando RBAC."""
    action = await db.get(AgentAction, action_id)
    if action is None:
        return "not_found", {"detail": "Acción agéntica no encontrada."}

    if action.status != "pending_approval":
        return "conflict", {"detail": f"La acción ya fue procesada con estado '{action.status}'."}

    required_perm = ACTION_PERMISSIONS.get(action.action_type, "alerts:write")
    if not has_permission(actor_role, required_perm):
        return "forbidden", {"detail": f"Permiso '{required_perm}' requerido para aprobar '{action.action_type}'."}

    action.decided_by = actor_username
    action.decision_note = (note or "").strip()[:500] or None
    action.decided_at = datetime.now(timezone.utc)

    if not approve:
        action.status = "rejected"
        action.result_json = {"approved": False, "rejected_by": actor_username}
        await db.flush()
        await _safe_audit(
            db,
            action="AGENT_ACTION_REJECTED",
            resource="agent_action",
            resource_id=action.id,
            username=actor_username,
            user_id=actor_user_id,
            details={"action_type": action.action_type, "note": action.decision_note},
        )
        data = serialize_action(action)
        await _safe_broadcast("agent_action_update", {"action_type": action.action_type, "action": data})
        return "ok", data

    payload = dict(action.payload_json or {})
    ks = await get_kill_switch_state(db)
    if ks["active"]:
        return "locked", {
            "detail": "Kill Switch de emergencia activo: aprobación/ejecución bloqueada hasta desactivarlo."
        }
    try:
        result = await _dispatch_action_execution(
            db,
            action_type=action.action_type,
            payload=payload,
            actor_username=actor_username,
            actor_user_id=actor_user_id,
        )
    except ValueError as exc:
        return "error", {"detail": str(exc)}

    action.status = "executed" if result.get("executed") else "failed"
    action.result_json = result
    await db.flush()
    await _safe_audit(
        db,
        action="AGENT_ACTION_CONFIRMED",
        resource="agent_action",
        resource_id=action.id,
        username=actor_username,
        user_id=actor_user_id,
        details={"action_type": action.action_type, "status": action.status},
    )
    data = serialize_action(action)
    await _safe_broadcast("agent_action_update", {"action_type": action.action_type, "action": data})
    return "ok", data


async def list_actions(
    db: Optional[AsyncSession],
    *,
    status: Optional[str] = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    if db is None:
        return []
    stmt = select(AgentAction).order_by(desc(AgentAction.created_at)).limit(limit)
    if status:
        stmt = stmt.where(AgentAction.status == status)
    rows = (await db.execute(stmt)).scalars().all()
    return [serialize_action(a) for a in rows]
