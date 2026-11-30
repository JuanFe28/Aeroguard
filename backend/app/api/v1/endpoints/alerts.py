"""
AeroGuard — Alerts Endpoint (RF-013 a RF-016)
Gestión del ciclo de vida de alertas: emisión, asignación, resolución y notificación.
"""

from typing import List, Optional
from datetime import datetime, timezone
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc
import structlog

from app.core.config import settings
from app.core.database import get_db
from app.core.security import get_current_user, require_permission
from app.models.models import Alert, AlertStatus, AlertSeverity, AlertType
from app.services.audit_service import log_audit
from app.core.validation import UUIDText, valid_uuid

router = APIRouter()
logger = structlog.get_logger("AeroGuard-Alerts")


class AlertCreateSchema(BaseModel):
    detection_id: Optional[UUIDText] = None
    type: AlertType = AlertType.RESTRICTED_ZONE
    severity: AlertSeverity = AlertSeverity.HIGH
    title: str = Field(min_length=1, max_length=255)
    message: str = Field(min_length=1, max_length=10000)


class AlertResolveSchema(BaseModel):
    notes: str = Field(min_length=1, max_length=10000, pattern=r'\S')


@router.get("", summary="Listar alertas (RF-013)")
async def list_alerts(
    status: Optional[AlertStatus] = None,
    severity: Optional[AlertSeverity] = None,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
    current_user = Depends(require_permission("alerts:read")),
):
    """Lista alertas del sistema ordenadas cronológicamente inverso."""
    query = select(Alert).order_by(desc(Alert.created_at)).offset(skip).limit(limit)
    if status:
        query = query.where(Alert.status == status)
    if severity:
        query = query.where(Alert.severity == severity)

    result = await db.execute(query)
    return result.scalars().all()


@router.post("", status_code=status.HTTP_201_CREATED, summary="Generar alerta (RF-013)")
async def create_alert(
    body: AlertCreateSchema,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user = Depends(require_permission("alerts:write")),
):
    """Crea una nueva alerta de seguridad."""
    from app.models.models import Detection
    det = await db.get(Detection, body.detection_id) if body.detection_id else None
    if body.detection_id and det is None:
        raise HTTPException(404, 'Detección no encontrada.')
    alert = Alert(
        detection_id=body.detection_id,
        type=body.type,
        severity=body.severity,
        status=AlertStatus.OPEN,
        title=body.title,
        message=body.message,
    )
    db.add(alert)
    await db.commit()
    await db.refresh(alert)

    if body.severity == AlertSeverity.CRITICAL and settings.AGENT_ENABLED and settings.AGENT_PROACTIVE_ENABLED:
        from app.services.agent_graph_service import run_proactive_critical_response

        ctx = {
            "source": "alert",
            "alert_id": alert.id,
            "drone_id": f"ALT-{alert.id[:8]}",
            "latitude": float(det.latitude) if det else 7.1254,
            "longitude": float(det.longitude) if det else -73.1198,
            "altitude_m": float(det.altitude) if det else 170.0,
            "speed_ms": round(float(det.speed) / 3.6, 2) if det else 25.0,
            "distance_to_zone_m": 90.0,
        }
        background_tasks.add_task(run_proactive_critical_response, ctx)
    return alert


@router.patch("/{alert_id}/assign", summary="Asignar alerta a operador (RF-015)")
async def assign_alert(
    alert_id: str,
    user_id: Optional[str] = None,
    db: AsyncSession = Depends(get_db),
    current_user = Depends(require_permission("alerts:write")),
):
    """Asigna la alerta al operador especificado o al usuario actual si no se provee ID."""
    query = select(Alert).where(Alert.id == valid_uuid(alert_id))
    result = await db.execute(query)
    alert = result.scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alerta no encontrada.")

    assigned_target = user_id or str(getattr(current_user, "id", ""))
    from app.models.models import User
    from app.core.security import has_permission
    assigned_target = valid_uuid(assigned_target)
    target = await db.get(User, assigned_target)
    if target is None:
        raise HTTPException(404, 'Usuario asignado no encontrado.')
    if not target.is_active or not has_permission(target.role, 'alerts:write'):
        raise HTTPException(422, 'El destinatario debe estar activo y autorizado para gestionar alertas.')
    setattr(alert, "assigned_to_id", assigned_target)
    setattr(alert, "status", AlertStatus.ASSIGNED)

    await log_audit(
        db=db,
        action="ALERT_ASSIGNED",
        resource="alert",
        resource_id=alert_id,
        username=current_user.username,
        user_id=current_user.id,
        details={"assigned_to": assigned_target},
    )

    await db.commit()
    await db.refresh(alert)
    return alert


@router.patch("/{alert_id}/resolve", summary="Resolver alerta con justificación (RF-015)")
async def resolve_alert(
    alert_id: str,
    body: AlertResolveSchema,
    db: AsyncSession = Depends(get_db),
    current_user = Depends(require_permission("alerts:write")),
):
    """Marca la alerta como resuelta e incluye notas de resolución obligatorias."""
    query = select(Alert).where(Alert.id == valid_uuid(alert_id))
    result = await db.execute(query)
    alert = result.scalar_one_or_none()
    if not alert:
        raise HTTPException(status_code=404, detail="Alerta no encontrada.")

    setattr(alert, "status", AlertStatus.RESOLVED)
    setattr(alert, "resolved_at", datetime.now(timezone.utc))
    setattr(alert, "resolved_by_id", str(getattr(current_user, "id", "")))
    setattr(alert, "notes", body.notes)

    await log_audit(
        db=db,
        action="ALERT_RESOLVED",
        resource="alert",
        resource_id=alert_id,
        username=current_user.username,
        user_id=current_user.id,
        details={"notes": body.notes},
    )

    await db.commit()
    await db.refresh(alert)
    return alert


# ============================================================
# Dictamen Táctico de IA (SOAR / n8n / Agente C-UAS)
# ============================================================

class AIVerdictSchema(BaseModel):
    incident_id: str
    ai_verdict: str
    drone_id: Optional[str] = None
    threat_level: Optional[str] = None


_latest_verdict: dict = {
    "incident_id": None,
    "timestamp": None,
    "ai_verdict": "Sin dictámenes registrados.",
    "threat_level": None,
    "drone_id": None,
    "agent_model": None,
    "goal_decision": None,
    "execution_source": None,
}


@router.get("/ai-verdict", summary="Consultar último dictamen táctico de IA")
async def get_latest_ai_verdict(current_user = Depends(require_permission("alerts:read"))):
    """Retorna el dictamen táctico más reciente emitido por el agente IA / SOAR."""
    return _latest_verdict


@router.post("/ai-verdict", summary="Registrar dictamen táctico de IA (n8n / Agente)")
async def register_ai_verdict(
    body: AIVerdictSchema,
    current_user = Depends(require_permission("alerts:write")),
):
    """Callback invocado por el workflow n8n o agente autónomo C-UAS."""
    global _latest_verdict
    _latest_verdict = {
        "incident_id": body.incident_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "ai_verdict": body.ai_verdict,
        "threat_level": body.threat_level,
        "drone_id": body.drone_id,
        "agent_model": None,
        "goal_decision": None,
        "execution_source": "external_callback",
    }

    try:
        from app.api.v1.endpoints.websocket import manager
        await manager.broadcast({
            "type": "ai_verdict",
            "data": _latest_verdict
        })
    except Exception as error:
        logger.warning("No se pudo retransmitir el dictamen por WebSocket", error=str(error))

    return {"status": "success", "message": "Dictamen registrado", "data": _latest_verdict}


class DroneTelemetrySchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    drone_id: str = Field(min_length=1)
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    altitude_m: float = Field(ge=0, le=15000)
    speed_ms: float = Field(ge=0)
    heading_deg: float = Field(ge=0, le=360)
    ai_confidence: Optional[float] = Field(default=None, ge=0, le=1)


class ZoneInfoSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    name: str = Field(min_length=1)
    max_allowed_altitude_m: float = Field(ge=0, le=15000)
    restriction_type: Optional[str] = "NO_FLY_ZONE"


class TriggerIncidentSchema(BaseModel):
    event_type: Optional[str] = "TELEMETRY_REVIEW"
    incident_id: Optional[str] = None
    drone: DroneTelemetrySchema
    zone: ZoneInfoSchema


@router.post("/evaluate-goals", summary="Simular el agente basado en objetivos sin generar alertas")
async def evaluate_goal_based_scenario(
    body: TriggerIncidentSchema,
    current_user=Depends(require_permission("alerts:read")),
):
    """Evaluación académica aislada: no escribe BD, no emite WebSocket ni contacta n8n.

    La salida es una recomendación, no una identificación ni una alarma operativa.
    """
    from app.services.goal_based_agent import evaluate_goals

    decision = evaluate_goals(body.drone.model_dump(), body.zone.model_dump())
    level_by_priority = {
        "CRITICAL": "CRITICAL",
        "REVIEW": "MEDIUM",
        "NORMAL": "LOW",
        "INDETERMINATE": "UNKNOWN",
    }
    return {
        "status": "success",
        "simulation": True,
        "data": {
            "incident_id": body.incident_id or "SIMULACION-ACADEMICA",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "drone_id": body.drone.drone_id,
            "agent_model": decision.model,
            "goal_decision": decision.to_dict(),
            "ai_verdict": f"{decision.action.replace('_', ' ')}: {decision.explanation}",
            "threat_level": level_by_priority[decision.priority],
            "execution_source": "goal_based_simulation",
            "simulation": True,
        },
    }


@router.post("/trigger-incident", summary="Disparar análisis de incidente táctico hacia n8n / Agente IA")
async def trigger_tactical_incident(
    body: TriggerIncidentSchema,
    current_user = Depends(require_permission("alerts:write")),
):
    """
    Dispara el análisis táctico de un incidente aéreo:
    - Despacha webhook hacia n8n SOAR
    - Ejecuta motor táctico embebido si n8n no está disponible
    - Retransmite el dictamen generado en tiempo real por WebSocket
    """
    from app.services.ai_tactical_agent_service import ai_tactical_service

    payload = {
        "event_type": body.event_type or "TELEMETRY_REVIEW",
        "incident_id": body.incident_id or f"INC-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "drone": body.drone.model_dump(),
        "zone": body.zone.model_dump()
    }

    result = await ai_tactical_service.analyze_incident(payload)
    return {
        "status": "success",
        "message": "Incidente analizado táctica y operativamente",
        "data": result
    }

