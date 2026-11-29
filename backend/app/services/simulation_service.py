"""
AeroGuard — Servicio de Simulación Operativa Persistida en PostgreSQL/PostGIS

Genera infraestructura real (zonas críticas y sensores) y telemetría operativa realista
persistida directamente en PostgreSQL/PostGIS + WebSocket (`detections`, `trajectory_points`,
`alerts`, `sensors`), sin inventar datos dentro del LLM y sin contenedores extra en Oracle.
"""

from __future__ import annotations

import asyncio
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import structlog
from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import database
from app.core.config import settings
from app.models.models import (
    Alert,
    AlertSeverity,
    AlertStatus,
    AlertType,
    Detection,
    DetectionStatus,
    RestrictedZone,
    Sensor,
    SensorStatus,
    SensorType,
    ThreatLevel,
    TrajectoryPoint,
)
from app.services.audit_service import log_audit
from app.services.geospatial_service import geospatial_service

logger = structlog.get_logger(__name__)

SIM_TAG = "[SIM]"
DEFAULT_STREAM_INTERVAL_SEC = 4.0
DEFAULT_STREAM_MAX_SECONDS = 600.0

BASE_ZONES: tuple[dict[str, Any], ...] = (
    {
        "name": "Aeropuerto Palonegro (Área Crítica)",
        "description": "Zona de aproximación y pista de aterrizaje principal.",
        "threat_level": ThreatLevel.CRITICAL,
        "color": "#ef4444",
        "max_altitude": 1200.0,
        "min_altitude": 0.0,
        "coordinates": [[7.1265, -73.1848], [7.1350, -73.1720], [7.1210, -73.1650], [7.1140, -73.1780]],
    },
    {
        "name": "Complejo Gubernamental Santander",
        "description": "Edificios administrativos centrales y centro de mando.",
        "threat_level": ThreatLevel.HIGH,
        "color": "#f59e0b",
        "max_altitude": 300.0,
        "min_altitude": 0.0,
        "coordinates": [[7.1190, -73.1250], [7.1240, -73.1200], [7.1210, -73.1140], [7.1150, -73.1190]],
    },
    {
        "name": "Aeropuerto El Dorado",
        "description": "Zona de exclusión aeroportuaria principal y corredores de aproximación.",
        "threat_level": ThreatLevel.CRITICAL,
        "color": "#ef4444",
        "max_altitude": 1200.0,
        "min_altitude": 0.0,
        "coordinates": [[4.7000, -74.1450], [4.7200, -74.1450], [4.7200, -74.1100], [4.7000, -74.1100]],
    },
    {
        "name": "Centro de Operaciones Bogotá",
        "description": "Zona de exclusión operativa, gubernamental y centro de control.",
        "threat_level": ThreatLevel.HIGH,
        "color": "#f59e0b",
        "max_altitude": 500.0,
        "min_altitude": 0.0,
        "coordinates": [[4.7050, -74.0800], [4.7150, -74.0800], [4.7150, -74.0650], [4.7050, -74.0650]],
    },
    {
        "name": "Zona Residencial Norte Bogotá",
        "description": "Zona de vuelo restringido sobre áreas urbanas densas y sedes diplomáticas.",
        "threat_level": ThreatLevel.MEDIUM,
        "color": "#3b82f6",
        "max_altitude": 200.0,
        "min_altitude": 0.0,
        "coordinates": [[4.7300, -74.0750], [4.7450, -74.0750], [4.7450, -74.0600], [4.7300, -74.0600]],
    },
)

BASE_SENSORS: tuple[dict[str, Any], ...] = (
    {
        "name": "RAD-PALONEGRO-01",
        "type": SensorType.RADAR,
        "status": SensorStatus.ACTIVE,
        "latitude": 7.1265,
        "longitude": -73.1848,
        "altitude": 1185.0,
        "range_km": 6.0,
        "config": {"sector": "Bucaramanga-Palonegro", "sim_base": True},
    },
    {
        "name": "RF-SANTANDER-02",
        "type": SensorType.RF,
        "status": SensorStatus.ACTIVE,
        "latitude": 7.1195,
        "longitude": -73.1195,
        "altitude": 960.0,
        "range_km": 4.5,
        "config": {"sector": "Bucaramanga-Centro", "sim_base": True},
    },
    {
        "name": "OPT-ELDORADO-03",
        "type": SensorType.OPTICAL,
        "status": SensorStatus.ACTIVE,
        "latitude": 4.7090,
        "longitude": -74.1320,
        "altitude": 2548.0,
        "range_km": 5.0,
        "config": {"sector": "Bogotá-ElDorado", "sim_base": True},
    },
    {
        "name": "ACO-BOGOTA-04",
        "type": SensorType.ACOUSTIC,
        "status": SensorStatus.ACTIVE,
        "latitude": 4.7105,
        "longitude": -74.0720,
        "altitude": 2580.0,
        "range_km": 3.5,
        "config": {"sector": "Bogotá-Operaciones", "sim_base": True},
    },
    {
        "name": "RAD-NORTE-05",
        "type": SensorType.RADAR,
        "status": SensorStatus.ACTIVE,
        "latitude": 4.7360,
        "longitude": -74.0670,
        "altitude": 2595.0,
        "range_km": 5.5,
        "config": {"sector": "Bogotá-Norte", "sim_base": True},
    },
)

SCENARIO_CATALOG: dict[str, str] = {
    "critical_airport_intrusion": "Intrusión crítica UAV sobre Aeropuerto Palonegro (172 m AGL)",
    "bird_false_positive": "Contacto lento aviar (falso positivo probable) en perímetro sur",
    "authorized_utm_flight": "Vuelo fotogramétrico autorizado UTM-2026 en sector norte Bogotá",
    "multi_threat_wave": "Oleada multi-amenaza (3 contactos + 2 alertas + 1 sensor en mantenimiento)",
}

_stream_task: Optional[asyncio.Task[Any]] = None
_stream_running: bool = False
_stream_started_at: Optional[datetime] = None
_stream_ticks: int = 0
_stream_interval_sec: float = DEFAULT_STREAM_INTERVAL_SEC
_stream_detection_ids: dict[str, str] = {}


def _serialize_detection(d: Detection, *, sensor_name: str = "", zone_name: str = "") -> dict[str, Any]:
    return {
        "id": d.id,
        "sensor_id": d.sensor_id,
        "sensor_name": sensor_name,
        "zone_id": d.zone_id,
        "zone_name": zone_name,
        "latitude": float(d.latitude),
        "longitude": float(d.longitude),
        "altitude": float(d.altitude),
        "speed": float(d.speed),
        "heading": float(d.heading),
        "status": d.status.value if hasattr(d.status, "value") else str(d.status),
        "threat_level": d.threat_level.value if hasattr(d.threat_level, "value") else str(d.threat_level),
        "ai_analyzed": bool(d.ai_analyzed),
        "ai_confidence": d.ai_confidence,
        "is_drone": bool(d.is_drone),
        "notes": d.notes,
        "created_at": d.created_at.isoformat() if d.created_at else datetime.now(timezone.utc).isoformat(),
    }


def _serialize_alert(a: Alert, *, zone_name: str = "") -> dict[str, Any]:
    return {
        "id": a.id,
        "detection_id": a.detection_id,
        "type": a.type.value if hasattr(a.type, "value") else str(a.type),
        "severity": a.severity.value if hasattr(a.severity, "value") else str(a.severity),
        "status": a.status.value if hasattr(a.status, "value") else str(a.status),
        "title": a.title,
        "message": a.message,
        "description": a.message,
        "zone_name": zone_name,
        "notes": a.notes,
        "created_at": a.created_at.isoformat() if a.created_at else datetime.now(timezone.utc).isoformat(),
    }


def _serialize_sensor(s: Sensor) -> dict[str, Any]:
    return {
        "id": s.id,
        "name": s.name,
        "type": s.type.value if hasattr(s.type, "value") else str(s.type),
        "status": s.status.value if hasattr(s.status, "value") else str(s.status),
        "latitude": float(s.latitude),
        "longitude": float(s.longitude),
        "altitude": float(s.altitude or 0.0),
        "range_km": float(s.range_km or 5.0),
        "detections_count": int(s.detections_count or 0),
        "last_active": s.last_active.isoformat() if s.last_active else None,
    }


async def _safe_broadcast_ws(kind: str, payload: dict[str, Any]) -> None:
    try:
        from app.api.v1.endpoints.websocket import (
            broadcast_agent_event,
            broadcast_alert,
            broadcast_detection,
            broadcast_sensor_update,
        )

        if kind == "detection":
            await broadcast_detection(payload)
        elif kind == "alert":
            await broadcast_alert(payload)
        elif kind == "sensor":
            await broadcast_sensor_update(payload)
        else:
            await broadcast_agent_event(kind, payload)
    except Exception as exc:
        logger.debug("Broadcast WS de simulación omitido", kind=kind, error=str(exc))


async def bootstrap_operational_infrastructure(
    db: AsyncSession,
    *,
    actor_username: str = "system",
) -> dict[str, Any]:
    """Siembra idempotente de 5 zonas críticas en Colombia y 5 sensores operativos reales."""
    existing_zone_names = {
        str(name)
        for name in (await db.execute(select(RestrictedZone.name))).scalars().all()
    }
    created_zones = 0
    for z in BASE_ZONES:
        if z["name"] in existing_zone_names:
            continue
        db.add(
            RestrictedZone(
                name=z["name"],
                description=z["description"],
                threat_level=z["threat_level"],
                color=z["color"],
                max_altitude=z["max_altitude"],
                min_altitude=z["min_altitude"],
                coordinates=z["coordinates"],
                is_active=True,
            )
        )
        created_zones += 1

    existing_sensor_names = {
        str(name)
        for name in (await db.execute(select(Sensor.name))).scalars().all()
    }
    created_sensors = 0
    now = datetime.now(timezone.utc)
    new_sensors: list[Sensor] = []
    for s in BASE_SENSORS:
        if s["name"] in existing_sensor_names:
            continue
        row = Sensor(
            name=s["name"],
            type=s["type"],
            status=s["status"],
            latitude=s["latitude"],
            longitude=s["longitude"],
            altitude=s["altitude"],
            range_km=s["range_km"],
            detections_count=0,
            last_active=now,
            config=s["config"],
        )
        db.add(row)
        new_sensors.append(row)
        created_sensors += 1

    await db.flush()
    total_zones = int((await db.execute(select(func.count()).select_from(RestrictedZone))).scalar_one())
    total_sensors = int((await db.execute(select(func.count()).select_from(Sensor))).scalar_one())

    try:
        await log_audit(
            db=db,
            action="SIMULATION_INFRASTRUCTURE_BOOTSTRAPPED",
            resource="simulation",
            username=actor_username,
            details={"created_zones": created_zones, "created_sensors": created_sensors},
        )
    except Exception:
        await db.commit()

    await _safe_broadcast_ws("zone_update", {"bootstrapped": True, "total_zones": total_zones})
    for srow in new_sensors:
        await _safe_broadcast_ws("sensor", _serialize_sensor(srow))

    return {
        "created_zones": created_zones,
        "created_sensors": created_sensors,
        "total_zones": total_zones,
        "total_sensors": total_sensors,
    }


async def _ensure_base_refs(db: AsyncSession, actor_username: str) -> tuple[dict[str, RestrictedZone], dict[str, Sensor]]:
    zones_rows = (await db.execute(select(RestrictedZone).where(RestrictedZone.is_active.is_(True)))).scalars().all()
    sensors_rows = (await db.execute(select(Sensor))).scalars().all()
    if not zones_rows or not sensors_rows:
        await bootstrap_operational_infrastructure(db, actor_username=actor_username)
        zones_rows = (await db.execute(select(RestrictedZone).where(RestrictedZone.is_active.is_(True)))).scalars().all()
        sensors_rows = (await db.execute(select(Sensor))).scalars().all()
    return ({z.name: z for z in zones_rows}, {s.name: s for s in sensors_rows})


async def _persist_detection_with_trail(
    db: AsyncSession,
    *,
    sensor: Optional[Sensor],
    zones_list: list[RestrictedZone],
    points: list[tuple[float, float, float, float, float]],
    threat_level: ThreatLevel,
    is_drone: bool,
    ai_confidence: float,
    notes: str,
) -> tuple[Detection, Optional[RestrictedZone]]:
    final_lat, final_lng, final_alt, final_speed, final_hdg = points[-1]
    _, top_breach = geospatial_service.evaluate_all_zones(final_lat, final_lng, final_alt, zones_list)
    breached_zone = None
    if top_breach:
        breached_zone = next((z for z in zones_list if z.id == top_breach["zone_id"]), None)

    det = Detection(
        sensor_id=sensor.id if sensor else None,
        latitude=final_lat,
        longitude=final_lng,
        altitude=final_alt,
        speed=final_speed,
        heading=final_hdg,
        status=DetectionStatus.ACTIVE,
        threat_level=threat_level,
        ai_analyzed=True,
        ai_confidence=ai_confidence,
        is_drone=is_drone,
        zone_id=breached_zone.id if breached_zone else None,
        notes=notes,
    )
    db.add(det)
    await db.flush()

    now = datetime.now(timezone.utc)
    for idx, (plat, plng, palt, pspd, phdg) in enumerate(points):
        db.add(
            TrajectoryPoint(
                detection_id=det.id,
                latitude=plat,
                longitude=plng,
                altitude=palt,
                speed=pspd,
                heading=phdg,
                timestamp=now - timedelta(seconds=(len(points) - 1 - idx) * 6),
                sequence=idx,
            )
        )

    if sensor is not None:
        sensor.detections_count = int(sensor.detections_count or 0) + 1
        sensor.last_active = now

    await db.flush()
    return det, breached_zone


async def inject_tactical_scenario(
    db: AsyncSession,
    scenario_id: str,
    *,
    actor_username: str = "operator",
) -> dict[str, Any]:
    """Inyecta un escenario operativo real persistido en BD y emite eventos WebSocket."""
    clean_id = (scenario_id or "").strip()
    if clean_id not in SCENARIO_CATALOG:
        raise ValueError(f"Escenario no válido '{clean_id}'. Opciones: {', '.join(SCENARIO_CATALOG)}")

    zone_map, sensor_map = await _ensure_base_refs(db, actor_username)
    zones_list = list(zone_map.values())
    default_sensor = next(iter(sensor_map.values()), None)

    created_detections: list[dict[str, Any]] = []
    created_alerts: list[dict[str, Any]] = []
    updated_sensors: list[dict[str, Any]] = []
    proactive_contexts: list[dict[str, Any]] = []

    async def _add_critical_palonegro() -> None:
        sen = sensor_map.get("RAD-PALONEGRO-01") or default_sensor
        pts = [
            (7.1312, -73.1842, 132.0, 72.0, 140.0),
            (7.1288, -73.1812, 148.0, 81.0, 142.0),
            (7.1264, -73.1780, 161.0, 88.5, 144.0),
            (7.1241, -73.1750, 172.0, 93.6, 145.0),
        ]
        det, zone = await _persist_detection_with_trail(
            db,
            sensor=sen,
            zones_list=zones_list,
            points=pts,
            threat_level=ThreatLevel.CRITICAL,
            is_drone=True,
            ai_confidence=0.94,
            notes=f"{SIM_TAG} Intrusión UAV-PALONEGRO-01 sobre corredor de aproximación crítico.",
        )
        zone_name = zone.name if zone else "Aeropuerto Palonegro (Área Crítica)"
        al = Alert(
            detection_id=det.id,
            type=AlertType.RESTRICTED_ZONE,
            severity=AlertSeverity.CRITICAL,
            status=AlertStatus.OPEN,
            title=f"{SIM_TAG} Incursión CRITICAL en {zone_name}",
            message=f"Contacto UAV a 172.0 m AGL y 93.6 km/h dentro de {zone_name}. Requiere evaluación inmediata.",
            notes=f"{SIM_TAG} Generada desde escenario {clean_id}",
        )
        db.add(al)
        await db.flush()
        created_detections.append(_serialize_detection(det, sensor_name=sen.name if sen else "", zone_name=zone_name))
        created_alerts.append(_serialize_alert(al, zone_name=zone_name))
        proactive_contexts.append(
            {
                "source": "simulacion_escenario",
                "detection_id": det.id,
                "alert_id": al.id,
                "drone_id": f"DET-{det.id[:8]}",
                "latitude": float(det.latitude),
                "longitude": float(det.longitude),
                "altitude_m": float(det.altitude),
                "speed_ms": round(float(det.speed) / 3.6, 2),
                "distance_to_zone_m": 45.0,
                "ai_confidence": det.ai_confidence,
                "zone": {"name": zone_name, "max_allowed_altitude_m": float(zone.max_altitude if zone else 120.0)},
            }
        )

    async def _add_bird_false_positive() -> None:
        sen = sensor_map.get("RF-SANTANDER-02") or default_sensor
        pts = [
            (7.1162, -73.1168, 39.0, 16.5, 82.0),
            (7.1170, -73.1160, 42.0, 18.0, 88.0),
        ]
        det, zone = await _persist_detection_with_trail(
            db,
            sensor=sen,
            zones_list=zones_list,
            points=pts,
            threat_level=ThreatLevel.LOW,
            is_drone=False,
            ai_confidence=0.46,
            notes=f"{SIM_TAG} Contacto biológico compatible con ave (bird_false_pos) en perímetro sur.",
        )
        zone_name = zone.name if zone else "Perímetro Sur Santander"
        al = Alert(
            detection_id=det.id,
            type=AlertType.ANOMALOUS_BEHAVIOR,
            severity=AlertSeverity.MEDIUM,
            status=AlertStatus.OPEN,
            title=f"{SIM_TAG} Posible falso positivo aviar en perímetro sur",
            message="Objeto de baja energía sin firma RF clara (42 m AGL, 18 km/h). Validar visualmente antes de escalar.",
            notes=f"{SIM_TAG} Escenario {clean_id}",
        )
        db.add(al)
        await db.flush()
        created_detections.append(_serialize_detection(det, sensor_name=sen.name if sen else "", zone_name=zone_name))
        created_alerts.append(_serialize_alert(al, zone_name=zone_name))

    async def _add_authorized_utm() -> None:
        sen = sensor_map.get("RAD-NORTE-05") or default_sensor
        pts = [
            (4.7340, -74.0695, 88.0, 28.0, 45.0),
            (4.7348, -74.0686, 92.0, 30.0, 46.0),
            (4.7355, -74.0680, 95.0, 32.0, 48.0),
        ]
        det, zone = await _persist_detection_with_trail(
            db,
            sensor=sen,
            zones_list=zones_list,
            points=pts,
            threat_level=ThreatLevel.MEDIUM,
            is_drone=True,
            ai_confidence=0.89,
            notes=f"{SIM_TAG} Dron fotogramétrico UTM-2026 en corredor norte autorizado.",
        )
        zone_name = zone.name if zone else "Zona Residencial Norte Bogotá"
        al = Alert(
            detection_id=det.id,
            type=AlertType.RESTRICTED_ZONE,
            severity=AlertSeverity.LOW,
            status=AlertStatus.OPEN,
            title=f"{SIM_TAG} Vuelo UTM-2026 detectado en sector norte",
            message="Aeronave de fotogrametría bajo 100 m AGL; contrastar contra excepciones en Memoria Operativa.",
            notes=f"{SIM_TAG} Escenario {clean_id}",
        )
        db.add(al)
        await db.flush()
        created_detections.append(_serialize_detection(det, sensor_name=sen.name if sen else "", zone_name=zone_name))
        created_alerts.append(_serialize_alert(al, zone_name=zone_name))

    if clean_id == "critical_airport_intrusion":
        await _add_critical_palonegro()
    elif clean_id == "bird_false_positive":
        await _add_bird_false_positive()
    elif clean_id == "authorized_utm_flight":
        await _add_authorized_utm()
    elif clean_id == "multi_threat_wave":
        await _add_critical_palonegro()
        sen_gov = sensor_map.get("RF-SANTANDER-02") or default_sensor
        pts_gov = [
            (7.1180, -73.1225, 138.0, 56.0, 62.0),
            (7.1197, -73.1195, 152.0, 64.0, 60.0),
        ]
        det_gov, z_gov = await _persist_detection_with_trail(
            db,
            sensor=sen_gov,
            zones_list=zones_list,
            points=pts_gov,
            threat_level=ThreatLevel.HIGH,
            is_drone=True,
            ai_confidence=0.87,
            notes=f"{SIM_TAG} Dron acercándose a Complejo Gubernamental Santander.",
        )
        z_gov_name = z_gov.name if z_gov else "Complejo Gubernamental Santander"
        al_gov = Alert(
            detection_id=det_gov.id,
            type=AlertType.RESTRICTED_ZONE,
            severity=AlertSeverity.HIGH,
            status=AlertStatus.OPEN,
            title=f"{SIM_TAG} Aproximación HIGH en {z_gov_name}",
            message="Dron detectado a 152 m AGL y 64 km/h sobre complejo institucional.",
            notes=f"{SIM_TAG} Escenario {clean_id}",
        )
        db.add(al_gov)
        await db.flush()
        created_detections.append(_serialize_detection(det_gov, sensor_name=sen_gov.name if sen_gov else "", zone_name=z_gov_name))
        created_alerts.append(_serialize_alert(al_gov, zone_name=z_gov_name))

        await _add_bird_false_positive()
        aco = sensor_map.get("ACO-BOGOTA-04")
        if aco is not None:
            aco.status = SensorStatus.MAINTENANCE
            updated_sensors.append(_serialize_sensor(aco))

    try:
        await log_audit(
            db=db,
            action="SIMULATION_SCENARIO_INJECTED",
            resource="simulation",
            resource_id=clean_id,
            username=actor_username,
            details={
                "detections": len(created_detections),
                "alerts": len(created_alerts),
                "sensors_updated": len(updated_sensors),
            },
        )
    except Exception:
        await db.commit()

    for det_d in created_detections:
        await _safe_broadcast_ws("detection", det_d)
    for al_d in created_alerts:
        await _safe_broadcast_ws("alert", al_d)
    for sen_d in updated_sensors:
        await _safe_broadcast_ws("sensor", sen_d)

    return {
        "scenario": clean_id,
        "description": SCENARIO_CATALOG[clean_id],
        "detections_created": created_detections,
        "alerts_created": created_alerts,
        "sensors_updated": updated_sensors,
        "proactive_contexts": proactive_contexts,
    }


async def run_telemetry_tick(tick_index: int) -> dict[str, Any]:
    """Ejecuta un paso de telemetría real en vivo para 2 contactos aéreos."""
    async with database.AsyncSessionLocal() as db:
        zone_map, sensor_map = await _ensure_base_refs(db, "simulador-live")
        zones_list = list(zone_map.values())
        sen_bga = sensor_map.get("RAD-PALONEGRO-01") or next(iter(sensor_map.values()), None)
        sen_bog = sensor_map.get("OPT-ELDORADO-03") or next(iter(sensor_map.values()), None)

        angle = (tick_index * 0.42) % (2.0 * math.pi)
        tracks = [
            {
                "key": "UAV-PATROL-BGA",
                "sensor": sen_bga,
                "lat": round(7.1241 + 0.0085 * math.sin(angle), 6),
                "lng": round(-73.1750 + 0.0095 * math.cos(angle), 6),
                "alt": round(110.0 + 48.0 * max(0.0, math.sin(angle)), 1),
                "speed": round(52.0 + 30.0 * abs(math.cos(angle)), 1),
                "heading": round((math.degrees(angle) + 90.0) % 360.0, 1),
            },
            {
                "key": "UAV-ROAM-BOG",
                "sensor": sen_bog,
                "lat": round(4.7100 + 0.0110 * math.cos(angle * 0.8), 6),
                "lng": round(-74.1275 + 0.0130 * math.sin(angle * 0.8), 6),
                "alt": round(85.0 + 30.0 * abs(math.sin(angle * 0.6)), 1),
                "speed": round(38.0 + 22.0 * abs(math.sin(angle)), 1),
                "heading": round((math.degrees(angle * 0.8) + 180.0) % 360.0, 1),
            },
        ]

        emitted_detections: list[dict[str, Any]] = []
        emitted_alerts: list[dict[str, Any]] = []
        now = datetime.now(timezone.utc)

        for tr in tracks:
            _, top_breach = geospatial_service.evaluate_all_zones(tr["lat"], tr["lng"], tr["alt"], zones_list)
            breached_zone = next((z for z in zones_list if top_breach and z.id == top_breach["zone_id"]), None)
            threat = ThreatLevel.HIGH if breached_zone or tr["alt"] > 120.0 else ThreatLevel.LOW
            if breached_zone and breached_zone.threat_level == ThreatLevel.CRITICAL and tr["alt"] > 120.0:
                threat = ThreatLevel.CRITICAL

            det: Optional[Detection] = None
            det_id = _stream_detection_ids.get(tr["key"])
            if det_id:
                det = await db.get(Detection, det_id)

            if det is None or det.status != DetectionStatus.ACTIVE:
                det = Detection(
                    sensor_id=tr["sensor"].id if tr["sensor"] else None,
                    latitude=tr["lat"],
                    longitude=tr["lng"],
                    altitude=tr["alt"],
                    speed=tr["speed"],
                    heading=tr["heading"],
                    status=DetectionStatus.ACTIVE,
                    threat_level=threat,
                    ai_analyzed=True,
                    ai_confidence=0.91 if threat in {ThreatLevel.HIGH, ThreatLevel.CRITICAL} else 0.68,
                    is_drone=True,
                    zone_id=breached_zone.id if breached_zone else None,
                    notes=f"{SIM_TAG} Telemetría en vivo {tr['key']}",
                )
                db.add(det)
                await db.flush()
                _stream_detection_ids[tr["key"]] = det.id
            else:
                det.latitude = tr["lat"]
                det.longitude = tr["lng"]
                det.altitude = tr["alt"]
                det.speed = tr["speed"]
                det.heading = tr["heading"]
                det.threat_level = threat
                det.zone_id = breached_zone.id if breached_zone else None

            db.add(
                TrajectoryPoint(
                    detection_id=det.id,
                    latitude=tr["lat"],
                    longitude=tr["lng"],
                    altitude=tr["alt"],
                    speed=tr["speed"],
                    heading=tr["heading"],
                    timestamp=now,
                    sequence=tick_index,
                )
            )

            if tr["sensor"] is not None:
                tr["sensor"].last_active = now
                tr["sensor"].detections_count = int(tr["sensor"].detections_count or 0) + 1

            if breached_zone is not None:
                open_existing = (
                    await db.execute(
                        select(Alert)
                        .where(Alert.detection_id == det.id)
                        .where(Alert.status.in_([AlertStatus.OPEN, AlertStatus.ASSIGNED]))
                        .limit(1)
                    )
                ).scalars().first()
                if open_existing is None:
                    sev = AlertSeverity.CRITICAL if threat == ThreatLevel.CRITICAL else AlertSeverity.HIGH
                    al = Alert(
                        detection_id=det.id,
                        type=AlertType.RESTRICTED_ZONE,
                        severity=sev,
                        status=AlertStatus.OPEN,
                        title=f"{SIM_TAG} {tr['key']} ingresó a {breached_zone.name}",
                        message=(
                            f"Telemetría en vivo detectó incursión a {tr['alt']} m AGL y {tr['speed']} km/h "
                            f"dentro de {breached_zone.name}."
                        ),
                        notes=f"{SIM_TAG} stream_tick={tick_index}",
                    )
                    db.add(al)
                    await db.flush()
                    emitted_alerts.append(_serialize_alert(al, zone_name=breached_zone.name))

            emitted_detections.append(
                _serialize_detection(
                    det,
                    sensor_name=tr["sensor"].name if tr["sensor"] else "",
                    zone_name=breached_zone.name if breached_zone else "",
                )
            )

        await db.commit()

    for det_d in emitted_detections:
        await _safe_broadcast_ws("detection", det_d)
    for al_d in emitted_alerts:
        await _safe_broadcast_ws("alert", al_d)

    return {"tick": tick_index, "detections": len(emitted_detections), "alerts": len(emitted_alerts)}


async def _stream_loop(interval_sec: float, max_duration_sec: float) -> None:
    global _stream_running, _stream_ticks
    started = asyncio.get_running_loop().time()
    try:
        while _stream_running:
            _stream_ticks += 1
            try:
                await run_telemetry_tick(_stream_ticks)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Error en tick de telemetría simulada", error=str(exc))

            if (asyncio.get_running_loop().time() - started) >= max_duration_sec:
                logger.info("Stream de telemetría detenido por límite máximo de seguridad", max_seconds=max_duration_sec)
                break
            await asyncio.sleep(interval_sec)
    except asyncio.CancelledError:
        pass
    finally:
        _stream_running = False


async def start_telemetry_stream(
    interval_sec: float = DEFAULT_STREAM_INTERVAL_SEC,
    max_duration_sec: float = DEFAULT_STREAM_MAX_SECONDS,
) -> dict[str, Any]:
    global _stream_task, _stream_running, _stream_started_at, _stream_ticks, _stream_interval_sec
    if _stream_running and _stream_task is not None and not _stream_task.done():
        return {
            "running": True,
            "interval_sec": _stream_interval_sec,
            "ticks": _stream_ticks,
            "started_at": _stream_started_at.isoformat() if _stream_started_at else None,
        }

    safe_interval = max(2.0, min(30.0, float(interval_sec)))
    safe_duration = max(10.0, min(900.0, float(max_duration_sec)))
    _stream_interval_sec = safe_interval
    _stream_running = True
    _stream_started_at = datetime.now(timezone.utc)
    _stream_ticks = 0
    _stream_task = asyncio.create_task(_stream_loop(safe_interval, safe_duration))
    await _safe_broadcast_ws("simulation_status", {"running": True, "interval_sec": safe_interval})
    return {
        "running": True,
        "interval_sec": safe_interval,
        "ticks": _stream_ticks,
        "started_at": _stream_started_at.isoformat(),
    }


async def stop_telemetry_stream() -> dict[str, Any]:
    global _stream_task, _stream_running
    _stream_running = False
    _stream_detection_ids.clear()
    task = _stream_task
    _stream_task = None
    if task is not None and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    await _safe_broadcast_ws("simulation_status", {"running": False, "ticks": _stream_ticks})
    return {"running": False, "ticks": _stream_ticks}


async def reset_simulation_data(
    db: AsyncSession,
    *,
    actor_username: str = "operator",
) -> dict[str, Any]:
    """Limpia detecciones/trayectorias/alertas de simulación y geocercas temporales del agente."""
    await stop_telemetry_stream()

    sim_det_ids = list(
        (
            await db.execute(
                select(Detection.id).where(Detection.notes.like(f"%{SIM_TAG}%"))
            )
        ).scalars().all()
    )

    alert_conds = [Alert.title.like(f"%{SIM_TAG}%"), Alert.notes.like(f"%{SIM_TAG}%")]
    if sim_det_ids:
        alert_conds.append(Alert.detection_id.in_(sim_det_ids))

    del_alerts = await db.execute(delete(Alert).where(or_(*alert_conds)))
    if sim_det_ids:
        await db.execute(delete(TrajectoryPoint).where(TrajectoryPoint.detection_id.in_(sim_det_ids)))
    del_dets = await db.execute(delete(Detection).where(Detection.notes.like(f"%{SIM_TAG}%")))
    del_temp_zones = await db.execute(delete(RestrictedZone).where(RestrictedZone.name.like("[AGENTE TEMP]%")))

    sensors = (await db.execute(select(Sensor))).scalars().all()
    restored_sensors = 0
    for s in sensors:
        if s.status != SensorStatus.ACTIVE:
            s.status = SensorStatus.ACTIVE
            restored_sensors += 1

    await db.flush()
    try:
        await log_audit(
            db=db,
            action="SIMULATION_DATA_RESET",
            resource="simulation",
            username=actor_username,
            details={
                "alerts_removed": int(del_alerts.rowcount or 0),
                "detections_removed": int(del_dets.rowcount or 0),
                "temp_zones_removed": int(del_temp_zones.rowcount or 0),
                "sensors_restored": restored_sensors,
            },
        )
    except Exception:
        await db.commit()

    await _safe_broadcast_ws("zone_update", {"reset": True})
    for s in sensors:
        await _safe_broadcast_ws("sensor", _serialize_sensor(s))

    return {
        "alerts_removed": int(del_alerts.rowcount or 0),
        "detections_removed": int(del_dets.rowcount or 0),
        "temp_zones_removed": int(del_temp_zones.rowcount or 0),
        "sensors_restored": restored_sensors,
    }


async def get_simulation_status(db: Optional[AsyncSession]) -> dict[str, Any]:
    counts = {"zones": 0, "sensors": 0, "active_detections": 0, "open_alerts": 0}
    if db is not None:
        counts["zones"] = int(
            (await db.execute(select(func.count()).select_from(RestrictedZone).where(RestrictedZone.is_active.is_(True)))).scalar_one()
        )
        counts["sensors"] = int((await db.execute(select(func.count()).select_from(Sensor))).scalar_one())
        counts["active_detections"] = int(
            (await db.execute(select(func.count()).select_from(Detection).where(Detection.status == DetectionStatus.ACTIVE))).scalar_one()
        )
        counts["open_alerts"] = int(
            (await db.execute(select(func.count()).select_from(Alert).where(Alert.status.in_([AlertStatus.OPEN, AlertStatus.ASSIGNED])))).scalar_one()
        )

    return {
        "stream_running": bool(_stream_running and _stream_task is not None and not _stream_task.done()),
        "interval_sec": _stream_interval_sec,
        "ticks": _stream_ticks,
        "started_at": _stream_started_at.isoformat() if _stream_started_at else None,
        "counts": counts,
        "scenarios": [{"id": k, "description": v} for k, v in SCENARIO_CATALOG.items()],
    }
