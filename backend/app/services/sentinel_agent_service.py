"""
AeroGuard — Agente 1: Centinela (Basado en Objetivos + ML + Reactivo Automático)

Envuelve `goal_based_agent.py` (4 metas tácticas deterministas) y
`predictive_ml_service.py` (analítica continua ML sin tokens LLM).
Filtra ruido / falsos positivos aviares en milisegundos y escala con Handoff
estructurado al Agente 2 (Comandante Táctico) solo ante amenazas reales o metas críticas violadas.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Mapping, Optional

import structlog
from sqlalchemy import case, desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import database
from app.core.config import settings
from app.models.models import (
    AgentAction,
    AgentTrace,
    Alert,
    AlertStatus,
    Detection,
    DetectionStatus,
    RestrictedZone,
    SentinelEvent,
    SystemConfig,
    ThreatLevel,
    User,
)
from app.services.agent_actions_service import get_autonomy_mode, get_kill_switch_state
from app.services.agent_llmops import get_llmops_summary
from app.services.agent_rag_service import agent_rag_service
from app.services.audit_service import log_audit
from app.services.geospatial_service import geospatial_service
from app.services.goal_based_agent import GOALS, GoalDecision, evaluate_goals
from app.services.predictive_ml_service import predictive_ml_service

logger = structlog.get_logger(__name__)

SENTINEL_AUTO_MODE_KEY = "sentinel_auto_mode"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _safe_db_user_id(user_id: Optional[str]) -> Optional[str]:
    if not user_id or str(user_id).startswith(("user-", "system-")):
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
        logger.warning("Audit checkpoint degradado en Centinela", error=str(exc))
        await db.commit()


async def _safe_broadcast(event_type: str, payload: dict[str, Any]) -> None:
    try:
        from app.api.v1.endpoints.websocket import broadcast_agent_event

        await broadcast_agent_event(event_type, payload)
    except Exception as exc:
        logger.debug("Broadcast WebSocket de Centinela omitido", event_type=event_type, error=str(exc))


def serialize_sentinel_event(ev: SentinelEvent) -> dict[str, Any]:
    goals_summary = ev.goals_summary_json if isinstance(ev.goals_summary_json, dict) else {}
    return {
        "id": ev.id,
        "detection_id": ev.detection_id,
        "drone_id": ev.drone_id,
        "trigger_source": ev.trigger_source,
        "decision": ev.decision,
        "threat_level": ev.threat_level,
        "risk_score": round(float(ev.risk_score or 0.0), 2),
        "goals_summary": goals_summary,
        "handoff_triggered": bool(ev.handoff_triggered),
        "commander_trace_id": ev.commander_trace_id,
        "commander_session_id": ev.commander_session_id,
        "latency_ms": round(float(ev.latency_ms or 0.0), 2),
        "created_at": ev.created_at.isoformat() if ev.created_at else None,
    }


async def get_sentinel_auto_mode(db: Optional[AsyncSession]) -> dict[str, Any]:
    """Retorna si el triaje automático del Agente 1 (Centinela) está activo."""
    if db is None:
        return {"enabled": True, "updated_by": None, "updated_at": None}

    row = (
        await db.execute(select(SystemConfig).where(SystemConfig.key == SENTINEL_AUTO_MODE_KEY))
    ).scalar_one_or_none()
    if row is None:
        return {"enabled": True, "updated_by": None, "updated_at": None}

    if isinstance(row.value, Mapping):
        return {
            "enabled": bool(row.value.get("enabled", True)),
            "updated_by": row.value.get("updated_by"),
            "updated_at": row.value.get("updated_at") or (row.updated_at.isoformat() if row.updated_at else None),
        }

    enabled = str(row.value if row.value is not None else "true").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
        "enabled",
    }
    return {
        "enabled": enabled,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def set_sentinel_auto_mode(
    db: AsyncSession,
    *,
    enabled: bool,
    actor_username: str,
    actor_user_id: Optional[str] = None,
) -> dict[str, Any]:
    """Activa o pausa el modo automático del Agente 1 (Centinela) con registro de auditoría."""
    db_uid = _safe_db_user_id(actor_user_id)
    if db_uid is not None and await db.get(User, db_uid) is None:
        db_uid = None

    now_iso = _utcnow().isoformat()
    val_payload = {
        "enabled": bool(enabled),
        "updated_by": actor_username,
        "updated_at": now_iso,
    }
    row = (
        await db.execute(select(SystemConfig).where(SystemConfig.key == SENTINEL_AUTO_MODE_KEY))
    ).scalar_one_or_none()
    if row is None:
        row = SystemConfig(
            key=SENTINEL_AUTO_MODE_KEY,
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
        action="SENTINEL_AUTO_MODE_UPDATED",
        resource="sentinel_agent",
        resource_id=SENTINEL_AUTO_MODE_KEY,
        username=actor_username,
        user_id=actor_user_id,
        details={"enabled": bool(enabled)},
    )
    await db.commit()
    payload = {
        "event_kind": "auto_mode",
        "enabled": bool(enabled),
        "updated_by": actor_username,
        "updated_at": now_iso,
    }
    await _safe_broadcast("agent_handoff_event", payload)
    return payload


async def _resolve_zone_context(
    db: AsyncSession,
    *,
    lat: Optional[float],
    lng: Optional[float],
    alt: float,
    zone_arg: Optional[Mapping[str, Any]],
    zone_id: Optional[str] = None,
) -> tuple[dict[str, Any], Optional[float]]:
    if zone_arg and zone_arg.get("name") and zone_arg.get("max_allowed_altitude_m") is not None:
        return (
            {
                "name": str(zone_arg["name"]),
                "max_allowed_altitude_m": float(zone_arg["max_allowed_altitude_m"]),
            },
            None,
        )

    zones = (await db.execute(select(RestrictedZone).where(RestrictedZone.is_active.is_(True)))).scalars().all()
    if zone_id:
        direct_z = next((z for z in zones if z.id == zone_id), None)
        if direct_z is not None:
            dist = 0.0
            if lat is not None and lng is not None:
                res_z = geospatial_service.evaluate_zone_breach(float(lat), float(lng), float(alt), direct_z)
                dist = 0.0 if res_z["in_polygon_2d"] else float(res_z["distance_to_boundary_m"])
            return (
                {
                    "name": direct_z.name,
                    "max_allowed_altitude_m": float(direct_z.max_altitude if direct_z.max_altitude is not None else 120.0),
                },
                round(dist, 2),
            )

    if zones and lat is not None and lng is not None:
        best_eval: Optional[dict[str, Any]] = None
        for z in zones:
            ev_z = geospatial_service.evaluate_zone_breach(float(lat), float(lng), float(alt), z)
            if ev_z["in_polygon_2d"]:
                best_eval = {**ev_z, "effective_dist": 0.0}
                break
            d_m = float(ev_z["distance_to_boundary_m"])
            if best_eval is None or d_m < float(best_eval["effective_dist"]):
                best_eval = {**ev_z, "effective_dist": d_m}
        if best_eval is not None:
            return (
                {
                    "name": str(best_eval["zone_name"]),
                    "max_allowed_altitude_m": float(
                        zone_arg.get("max_allowed_altitude_m")
                        if zone_arg and zone_arg.get("max_allowed_altitude_m") is not None
                        else best_eval.get("max_altitude", 120.0)
                    ),
                },
                round(float(best_eval["effective_dist"]), 2),
            )

    return (
        {
            "name": str((zone_arg or {}).get("name") or "Perímetro Operativo C-UAS"),
            "max_allowed_altitude_m": float((zone_arg or {}).get("max_allowed_altitude_m") or 120.0),
        },
        None,
    )


def _build_four_goals_status(
    goal_dec: GoalDecision,
    norm_tel: Mapping[str, Any],
    norm_zone: Mapping[str, Any],
    ml_res: Mapping[str, Any],
    *,
    decision: str,
) -> list[dict[str, Any]]:
    altitude = float(norm_tel.get("altitude_m", 0.0))
    ceiling = float(norm_zone.get("max_allowed_altitude_m", 120.0))
    speed = norm_tel.get("speed_ms")
    conf = norm_tel.get("ai_confidence")

    goal1_status = "satisfied" if (altitude >= 0 and ceiling >= 0 and speed is not None) else "violated"
    exceeded = altitude > ceiling
    goal2_status = "violated" if exceeded else ("warning" if decision == "monitor_normal" else "satisfied")

    has_enough_evidence = conf is not None and float(conf) >= 0.5
    if exceeded and not has_enough_evidence:
        goal3_status = "warning"
    elif goal_dec.priority == "INDETERMINATE":
        goal3_status = "violated"
    else:
        goal3_status = "satisfied"

    goal4_status = "satisfied" if goal_dec.evidence and goal_dec.explanation else "violated"

    details = [
        f"Telemetría capturada: alt={altitude:g} m, vel={float(speed or 0.0):g} m/s ({norm_tel.get('drone_class', 'quadcopter')}).",
        (
            f"Techo superado: {altitude:g} m > {ceiling:g} m en '{norm_zone.get('name', 'Zona')}'."
            if exceeded
            else f"Dentro de umbral: {altitude:g} m <= {ceiling:g} m (ML={ml_res.get('threat_level')}, Risk={ml_res.get('risk_score')}/100)."
        ),
        (
            f"Confianza IA={float(conf):.2f} suficiente para sostener severidad {goal_dec.priority}."
            if has_enough_evidence
            else "Confianza baja/ausente: evita falsa alarma crítica y exige verificación humana."
        ),
        f"Acción '{goal_dec.action}' registrada con {len(goal_dec.evidence)} evidencias auditables.",
    ]
    statuses = [goal1_status, goal2_status, goal3_status, goal4_status]
    return [
        {
            "index": idx + 1,
            "goal": goal_txt,
            "status": statuses[idx],
            "detail": details[idx],
        }
        for idx, goal_txt in enumerate(GOALS)
    ]


async def evaluate_and_route(
    db: AsyncSession,
    *,
    telemetry: Optional[Mapping[str, Any]] = None,
    zone: Optional[Mapping[str, Any]] = None,
    trigger_source: str = "manual_eval",
    actor_username: str = "sentinel-auto",
    actor_user_id: Optional[str] = "system-sentinel-agent",
    actor_role: str = "admin",
    detection_id: Optional[str] = None,
    allow_handoff: bool = True,
    use_background_proactive: bool = False,
    alert_id: Optional[str] = None,
) -> dict[str, Any]:
    """Evalúa telemetría o detección con Agente 1 (Centinela) y decide descarte, monitoreo o Handoff al Agente 2."""
    t0 = time.perf_counter()

    det_row: Optional[Detection] = None
    if detection_id:
        det_row = await db.get(Detection, str(detection_id))
        if det_row is None and telemetry is None:
            raise ValueError("Detección no encontrada para evaluación del Agente 1.")

    raw_tel = dict(telemetry or {})
    if det_row is not None:
        raw_tel.setdefault("drone_id", f"DET-{str(det_row.id)[:8]}")
        raw_tel.setdefault("latitude", float(det_row.latitude))
        raw_tel.setdefault("longitude", float(det_row.longitude))
        raw_tel.setdefault("altitude_m", float(det_row.altitude))
        raw_tel.setdefault("speed_ms", round(float(det_row.speed or 0.0) / 3.6, 2))
        raw_tel.setdefault("ai_confidence", det_row.ai_confidence)
        is_confirmed_bird_row = bool(det_row.ai_analyzed and det_row.is_drone is False)
        raw_tel.setdefault("drone_class", "bird_false_pos" if is_confirmed_bird_row else "quadcopter")
        raw_tel.setdefault("ai_analyzed", bool(det_row.ai_analyzed))
        det_thr = det_row.threat_level.value if hasattr(det_row.threat_level, "value") else str(det_row.threat_level)
        raw_tel.setdefault("incoming_threat_level", det_thr)

    alt = float(raw_tel.get("altitude_m") if raw_tel.get("altitude_m") is not None else 120.0)
    spd = float(raw_tel.get("speed_ms") if raw_tel.get("speed_ms") is not None else 12.0)
    lat = raw_tel.get("latitude")
    lng = raw_tel.get("longitude")
    drone_id = str(raw_tel.get("drone_id") or (f"DET-{str(det_row.id)[:8]}" if det_row else "UAV-SENTINEL"))[:64]

    resolved_zone, computed_dist = await _resolve_zone_context(
        db,
        lat=float(lat) if lat is not None else None,
        lng=float(lng) if lng is not None else None,
        alt=alt,
        zone_arg=zone,
        zone_id=det_row.zone_id if det_row is not None else None,
    )
    ceiling = float(resolved_zone.get("max_allowed_altitude_m") or 120.0)
    dist_zone = (
        float(raw_tel["distance_to_zone_m"])
        if raw_tel.get("distance_to_zone_m") is not None
        else (computed_dist if computed_dist is not None else (80.0 if det_row and det_row.zone_id else 250.0))
    )
    drone_class = str(raw_tel.get("drone_class") or "quadcopter")
    flight_pattern = str(raw_tel.get("flight_pattern") or "Directo")
    ai_conf = raw_tel.get("ai_confidence")
    incoming_threat = str(raw_tel.get("incoming_threat_level") or raw_tel.get("threat_level") or "").strip().lower()

    norm_tel: dict[str, Any] = {
        "drone_id": drone_id,
        "latitude": float(lat) if lat is not None else 7.1254,
        "longitude": float(lng) if lng is not None else -73.1198,
        "altitude_m": max(0.0, alt),
        "speed_ms": max(0.0, spd),
        "distance_to_zone_m": max(0.0, dist_zone),
        "rf_signal_dbm": float(raw_tel.get("rf_signal_dbm") if raw_tel.get("rf_signal_dbm") is not None else (-92.0 if drone_class == "bird_false_pos" else -64.0)),
        "ai_confidence": float(ai_conf) if ai_conf is not None else None,
        "drone_class": drone_class,
        "flight_pattern": flight_pattern,
    }

    ml_input = dict(norm_tel)
    if ml_input["ai_confidence"] is None:
        ml_input["ai_confidence"] = 0.85

    goal_dec = evaluate_goals(norm_tel, resolved_zone)
    ml_res = predictive_ml_service.evaluate_telemetry(ml_input)
    ml_threat = str(ml_res.get("threat_level") or "LOW").upper()
    risk_score = round(float(ml_res.get("risk_score") or 0.0), 2)

    is_bird = drone_class == "bird_false_pos"
    ceiling_breached = norm_tel["altitude_m"] > ceiling
    critical_goal_violated = (
        goal_dec.priority == "CRITICAL"
        or incoming_threat == "critical"
        or (ml_threat == "CRITICAL" and not is_bird)
        or (ml_threat == "HIGH" and (ceiling_breached or norm_tel["distance_to_zone_m"] <= 150.0) and not is_bird)
        or (goal_dec.priority == "REVIEW" and ceiling_breached and (ml_threat in {"HIGH", "CRITICAL"} or incoming_threat == "critical"))
    )

    if critical_goal_violated:
        decision = "escalated_to_commander"
        effective_threat = "CRITICAL" if (goal_dec.priority == "CRITICAL" or incoming_threat == "critical" or ml_threat == "CRITICAL") else "HIGH"
        reason = (
            f"Agente 1 (Centinela) detectó violación crítica en {drone_id}: "
            f"alt={norm_tel['altitude_m']:g} m (techo {ceiling:g} m), "
            f"dist={norm_tel['distance_to_zone_m']:g} m, objetivo={goal_dec.action} [{goal_dec.priority}], "
            f"ML={ml_threat} (RiskScore={risk_score}/100)."
        )
    elif (is_bird and not ceiling_breached and incoming_threat not in {"high", "critical"}) or (
        ml_threat == "LOW" and not ceiling_breached and incoming_threat not in {"medium", "high", "critical"}
    ):
        decision = "auto_dismissed_noise"
        effective_threat = "LOW"
        reason = (
            f"Agente 1 (Centinela) clasificó {drone_id} como ruido / "
            f"{'falso positivo aviar' if is_bird else 'vuelo normal de riesgo bajo'} "
            f"sin violar metas críticas (0 tokens LLM)."
        )
    else:
        decision = "monitor_normal"
        effective_threat = "MEDIUM" if ml_threat in {"MEDIUM", "HIGH"} or goal_dec.priority == "REVIEW" else ml_threat
        reason = (
            f"Agente 1 (Centinela) mantiene {drone_id} en monitoreo preventivo "
            f"({goal_dec.action} [{goal_dec.priority}], ML={ml_threat})."
        )

    goals_status = _build_four_goals_status(goal_dec, norm_tel, resolved_zone, ml_res, decision=decision)

    # Descarte automático real en BD únicamente para falsos positivos aviares confirmados
    noise_actions_taken = 0
    if decision == "auto_dismissed_noise" and det_row is not None and (
        trigger_source == "demo_bird"
        or (trigger_source == "auto_detection" and is_bird and bool(det_row.ai_analyzed and det_row.is_drone is False))
    ):
        det_row.status = DetectionStatus.DISCARDED
        open_alerts = (
            await db.execute(
                select(Alert).where(
                    Alert.detection_id == det_row.id,
                    Alert.status.in_([AlertStatus.OPEN, AlertStatus.ASSIGNED]),
                )
            )
        ).scalars().all()
        for al in open_alerts:
            al.status = AlertStatus.RESOLVED
            al.resolved_at = _utcnow()
            al.notes = "[Agente 1 · Centinela] Falso positivo aviar descartado automáticamente (0 tokens)."
            noise_actions_taken += 1

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    goals_summary = {
        "action": goal_dec.action,
        "priority": goal_dec.priority,
        "explanation": goal_dec.explanation,
        "evidence": list(goal_dec.evidence),
        "zone_name": resolved_zone.get("name"),
        "ceiling_m": ceiling,
        "reason": reason,
        "goals_status": goals_status,
        "noise_alerts_resolved": noise_actions_taken,
        "handoff_blocked_by_kill_switch": False,
    }

    ev = SentinelEvent(
        detection_id=det_row.id if det_row is not None else None,
        drone_id=drone_id,
        trigger_source=trigger_source,
        decision=decision,
        threat_level=effective_threat,
        risk_score=risk_score,
        goals_summary_json=goals_summary,
        handoff_triggered=False,
        commander_trace_id=None,
        commander_session_id=None,
        latency_ms=latency_ms,
    )
    db.add(ev)
    await db.flush()

    ks_state = await get_kill_switch_state(db)
    ks_active = bool(ks_state.get("active", False))
    handoff_blocked = False
    commander_res: Optional[dict[str, Any]] = None

    if decision == "escalated_to_commander" and allow_handoff:
        if ks_active:
            handoff_blocked = True
            goals_summary["handoff_blocked_by_kill_switch"] = True
            goals_summary["kill_switch_reason"] = ks_state.get("reason") or "Kill Switch de emergencia activo."
            ev.goals_summary_json = dict(goals_summary)
        else:
            handoff_meta = {
                "direction": "sentinel_to_commander",
                "from_agent": "Agente 1 · Centinela",
                "to_agent": "Agente 2 · Comandante",
                "sentinel_event_id": ev.id,
                "reason": reason,
                "threat_level": effective_threat,
                "risk_score": risk_score,
                "goals_summary": {
                    "action": goal_dec.action,
                    "priority": goal_dec.priority,
                    "goals_status": goals_status,
                    "zone_name": resolved_zone.get("name"),
                    "ceiling_m": ceiling,
                },
            }
            if use_background_proactive:
                # Commit previo para liberar SQLite antes de que el Agente 2 abra su propia sesión async
                await db.commit()
                from app.services import agent_graph_service as ags

                proactive_ctx: dict[str, Any] = {
                    "source": "detection",
                    "detection_id": det_row.id if det_row is not None else detection_id,
                    "alert_id": alert_id,
                    "drone_id": drone_id,
                    "latitude": norm_tel["latitude"],
                    "longitude": norm_tel["longitude"],
                    "altitude_m": norm_tel["altitude_m"],
                    "speed_ms": norm_tel["speed_ms"],
                    "distance_to_zone_m": norm_tel["distance_to_zone_m"],
                    "ai_confidence": norm_tel["ai_confidence"],
                    "telemetry": norm_tel,
                    "zone": resolved_zone,
                    "handoff_from_sentinel": handoff_meta,
                }
                commander_res = await ags.run_proactive_critical_response(proactive_ctx)
                if isinstance(commander_res, Mapping) and commander_res.get("status") != "blocked_kill_switch":
                    ev.handoff_triggered = True
                    ev.commander_trace_id = commander_res.get("trace_id")
                    ev.commander_session_id = commander_res.get("session_id")
                elif isinstance(commander_res, Mapping) and commander_res.get("status") == "blocked_kill_switch":
                    handoff_blocked = True
                    goals_summary["handoff_blocked_by_kill_switch"] = True
                    ev.goals_summary_json = dict(goals_summary)
            else:
                from app.services.agent_graph_service import agent_graph_service

                cmd_query = (
                    f"Handoff automático desde Agente 1 (Centinela) sobre {drone_id} [{effective_threat}]: "
                    f"evalúa riesgo real en '{resolved_zone.get('name')}', verifica protocolo C-UAS y "
                    "propón o ejecuta (según modo de autonomía) la geocerca temporal o contención correspondiente."
                )
                commander_res = await agent_graph_service.run_query(
                    query=cmd_query,
                    user_id=str(actor_user_id or actor_username),
                    username=actor_username,
                    user_role=actor_role,
                    telemetry=norm_tel,
                    zone=resolved_zone,
                    dispatch_event=False,
                    proactive=True,
                    handoff_from_sentinel=handoff_meta,
                    db=db,
                )
                ev.handoff_triggered = True
                ev.commander_trace_id = commander_res.get("trace_id")
                ev.commander_session_id = commander_res.get("session_id")

    await db.commit()
    await db.refresh(ev)

    serialized = serialize_sentinel_event(ev)
    await _safe_broadcast(
        "agent_handoff_event",
        {
            "event_kind": "sentinel_evaluation",
            "sentinel_event": serialized,
            "handoff_blocked_by_kill_switch": handoff_blocked,
            "commander_trace_id": serialized.get("commander_trace_id"),
            "commander_session_id": serialized.get("commander_session_id"),
        },
    )

    return {
        "event": serialized,
        "goal_decision": goal_dec.to_dict(),
        "ml_evaluation": ml_res,
        "goals_status": goals_status,
        "handoff_blocked_by_kill_switch": handoff_blocked,
        "commander_response": commander_res,
    }


async def handle_incoming_detection_background(ctx: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Hook asíncrono para que toda detección entrante pase primero por el Agente 1 (Centinela)."""
    try:
        async with database.AsyncSessionLocal() as db:
            auto_cfg = await get_sentinel_auto_mode(db)
            if not auto_cfg.get("enabled", True):
                return None

            tel = {
                "drone_id": ctx.get("drone_id") or "UAV-DET",
                "latitude": ctx.get("latitude"),
                "longitude": ctx.get("longitude"),
                "altitude_m": ctx.get("altitude_m"),
                "speed_ms": ctx.get("speed_ms"),
                "distance_to_zone_m": ctx.get("distance_to_zone_m"),
                "ai_analyzed": bool(ctx.get("ai_analyzed", False)),
                "ai_confidence": ctx.get("ai_confidence"),
                "drone_class": ctx.get("drone_class") or "quadcopter",
                "incoming_threat_level": ctx.get("incoming_threat_level") or "",
            }
            return await evaluate_and_route(
                db,
                telemetry=tel,
                zone=ctx.get("zone"),
                trigger_source=str(ctx.get("trigger_source") or "auto_detection"),
                actor_username="sentinel-auto",
                actor_user_id="system-sentinel-agent",
                actor_role="admin",
                detection_id=ctx.get("detection_id"),
                allow_handoff=True,
                use_background_proactive=True,
                alert_id=ctx.get("alert_id"),
            )
    except Exception as exc:
        logger.warning("Error no bloqueante en triaje automático del Agente 1", error=str(exc))
        return None


async def list_sentinel_events(db: AsyncSession, limit: int = 20) -> list[dict[str, Any]]:
    safe_lim = max(1, min(int(limit), 100))
    rows = (
        await db.execute(select(SentinelEvent).order_by(desc(SentinelEvent.created_at)).limit(safe_lim))
    ).scalars().all()
    return [serialize_sentinel_event(ev) for ev in rows]


async def get_sentinel_summary(db: AsyncSession, limit: int = 20) -> dict[str, Any]:
    auto_cfg = await get_sentinel_auto_mode(db)
    agg = (
        await db.execute(
            select(
                func.count(SentinelEvent.id),
                func.sum(case((SentinelEvent.decision == "auto_dismissed_noise", 1), else_=0)),
                func.sum(case((SentinelEvent.decision == "monitor_normal", 1), else_=0)),
                func.sum(case((SentinelEvent.decision == "escalated_to_commander", 1), else_=0)),
                func.sum(case((SentinelEvent.handoff_triggered.is_(True), 1), else_=0)),
                func.avg(SentinelEvent.latency_ms),
            )
        )
    ).one()

    events = await list_sentinel_events(db, limit=limit)
    return {
        "agent_id": "sentinel",
        "name": "Agente 1 · Centinela",
        "classification": "Basado en Objetivos + ML + Reactivo",
        "execution_mode": "Automático determinista (0 tokens LLM · sin latencia de red)",
        "auto_mode": bool(auto_cfg.get("enabled", True)),
        "auto_mode_updated_by": auto_cfg.get("updated_by"),
        "total_evaluated": int(agg[0] or 0),
        "noise_dismissed": int(agg[1] or 0),
        "monitored": int(agg[2] or 0),
        "escalated": int(agg[3] or 0),
        "handoffs_completed": int(agg[4] or 0),
        "avg_latency_ms": round(float(agg[5] or 0.0), 2),
        "recent_events": events,
    }


async def get_team_overview(db: AsyncSession) -> dict[str, Any]:
    """Estado unificado del equipo de 2 agentes conectados y sus últimos handoffs."""
    sentinel = await get_sentinel_summary(db, limit=20)
    commander_ops = await get_llmops_summary(db)
    autonomy_mode = await get_autonomy_mode(db)
    kill_switch = await get_kill_switch_state(db)
    rag_st = agent_rag_service.status()
    pending_hitl = int(
        (
            await db.execute(
                select(func.count(AgentAction.id)).where(AgentAction.status == "pending_approval")
            )
        ).scalar_one()
        or 0
    )

    handoff_rows = (
        await db.execute(
            select(SentinelEvent)
            .where(SentinelEvent.decision == "escalated_to_commander")
            .order_by(desc(SentinelEvent.created_at))
            .limit(12)
        )
    ).scalars().all()
    recent_handoffs: list[dict[str, Any]] = []
    for ev in handoff_rows:
        item = serialize_sentinel_event(ev)
        if ev.commander_trace_id:
            tr = await db.get(AgentTrace, ev.commander_trace_id)
            if tr is not None:
                item["commander_status"] = tr.status
                item["commander_provider"] = tr.provider
                item["commander_latency_ms"] = round(float(tr.total_latency_ms or 0.0), 2)
        recent_handoffs.append(item)

    # También contar consultas inversas Agente 2 -> Agente 1 (vía herramienta evaluate_goal_agent)
    recent_traces = (
        await db.execute(select(AgentTrace).order_by(desc(AgentTrace.created_at)).limit(30))
    ).scalars().all()
    commander_to_sentinel_calls = sum(
        1 for tr in recent_traces if "evaluate_goal_agent" in (tr.tools_called or [])
    )

    ks_active = bool(kill_switch.get("active", False))
    sentinel_state = "paused" if not sentinel["auto_mode"] else ("shield_only" if ks_active else "online")
    commander_state = "frozen_kill_switch" if ks_active else autonomy_mode

    return {
        "agents_count": 2,
        "kill_switch": kill_switch,
        "agent_1_sentinel": {
            **sentinel,
            "status": sentinel_state,
            "route_hash": "#/agent?tab=sentinel",
        },
        "agent_2_commander": {
            "agent_id": "commander",
            "name": "Agente 2 · Comandante Táctico",
            "classification": "Deliberativo, Proactivo y Adaptativo (LangGraph + RAG + MCP)",
            "execution_mode": "Semiautomático HITL" if autonomy_mode == "supervised" else "Autónomo Total Auditado",
            "autonomy_mode": autonomy_mode,
            "status": commander_state,
            "llm_provider": settings.LLM_PROVIDER,
            "prompt_version": commander_ops.get("prompt_version", settings.AGENT_PROMPT_VERSION),
            "tools_count": 19,
            "total_runs": commander_ops.get("total_runs", 0),
            "pending_hitl": pending_hitl,
            "avg_latency_ms": commander_ops.get("avg_latency_ms", 0.0),
            "satisfaction_pct": commander_ops.get("satisfaction_pct"),
            "vector_backend": rag_st.get("vector_backend"),
            "route_hash": "#/agent?tab=commander",
        },
        "connection": {
            "forward_label": "Escalado automático (Handoff): Agente 1 → Agente 2",
            "reverse_label": "Verificación de metas: Agente 2 → Agente 1",
            "sentinel_to_commander_count": sentinel["handoffs_completed"],
            "commander_to_sentinel_count": commander_to_sentinel_calls,
            "recent_handoffs": recent_handoffs,
            "route_hash": "#/agent?tab=handoffs",
        },
        "support_orchestrator": {
            "name": "n8n SOAR + RabbitMQ",
            "role": "Orquestador externo de flujos/notificaciones de apoyo (no es un tercer agente).",
        },
    }


async def run_team_demo_flow(
    db: AsyncSession,
    *,
    scenario: str,
    actor_username: str,
    actor_user_id: Optional[str],
    actor_role: str,
) -> dict[str, Any]:
    """Ejecuta de punta a punta una demostración en vivo de Agente 1 o del Handoff Agente 1 -> Agente 2."""
    from app.services.simulation_service import bootstrap_operational_infrastructure, inject_tactical_scenario

    await bootstrap_operational_infrastructure(db, actor_username=actor_username)

    if scenario == "noise_bird":
        sim = await inject_tactical_scenario(db, "bird_false_positive", actor_username=actor_username)
        det0 = (sim.get("detections_created") or [{}])[0]
        eval_res = await evaluate_and_route(
            db,
            telemetry={
                "drone_id": f"DET-{str(det0.get('id', 'BIRD'))[:8]}",
                "latitude": det0.get("latitude", 7.1170),
                "longitude": det0.get("longitude", -73.1160),
                "altitude_m": det0.get("altitude", 42.0),
                "speed_ms": round(float(det0.get("speed") or 18.0) / 3.6, 2),
                "distance_to_zone_m": 320.0,
                "ai_confidence": det0.get("ai_confidence", 0.46),
                "drone_class": "bird_false_pos",
                "flight_pattern": "Erratico",
            },
            trigger_source="demo_bird",
            actor_username=actor_username,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            detection_id=det0.get("id"),
            allow_handoff=True,
            use_background_proactive=False,
        )
        return {
            "scenario": scenario,
            "summary": (
                f"Agente 1 (Centinela) procesó '{det0.get('id', '')[:8]}' en "
                f"{eval_res['event']['latency_ms']} ms y descartó el falso positivo aviar automáticamente (0 tokens LLM)."
            ),
            "simulation": {"scenario": sim["scenario"], "detections": len(sim["detections_created"]), "alerts": len(sim["alerts_created"])},
            **eval_res,
        }

    if scenario == "critical_handoff":
        sim = await inject_tactical_scenario(db, "critical_airport_intrusion", actor_username=actor_username)
        det0 = (sim.get("detections_created") or [{}])[0]
        pctx = (sim.get("proactive_contexts") or [{}])[0]
        eval_res = await evaluate_and_route(
            db,
            telemetry={
                "drone_id": pctx.get("drone_id") or f"DET-{str(det0.get('id', 'CRIT'))[:8]}",
                "latitude": det0.get("latitude", 7.1241),
                "longitude": det0.get("longitude", -73.1750),
                "altitude_m": det0.get("altitude", 172.0),
                "speed_ms": round(float(det0.get("speed") or 93.6) / 3.6, 2),
                "distance_to_zone_m": pctx.get("distance_to_zone_m", 45.0),
                "ai_confidence": det0.get("ai_confidence", 0.94),
                "drone_class": "diy_custom",
                "flight_pattern": "Directo",
                "incoming_threat_level": "critical",
            },
            zone=pctx.get("zone"),
            trigger_source="demo_critical",
            actor_username=actor_username,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            detection_id=det0.get("id"),
            allow_handoff=True,
            use_background_proactive=False,
        )
        return {
            "scenario": scenario,
            "summary": (
                "Kill Switch activo: Agente 1 detectó la violación crítica pero congeló el escalamiento autónomo al Agente 2."
                if eval_res.get("handoff_blocked_by_kill_switch")
                else f"Flujo completo Agente 1 -> Agente 2 ejecutado: Handoff en {eval_res['event']['latency_ms']} ms y respuesta táctica generada."
            ),
            "simulation": {"scenario": sim["scenario"], "detections": len(sim["detections_created"]), "alerts": len(sim["alerts_created"])},
            **eval_res,
        }

    raise ValueError("Escenario de demostración no válido; usa 'noise_bird' o 'critical_handoff'.")
