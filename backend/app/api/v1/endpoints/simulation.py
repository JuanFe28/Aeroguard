"""
AeroGuard — Endpoints del Simulador Operativo Persistido en PostgreSQL/PostGIS
"""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.security import require_permission
from app.core.validation import StrictJsonRoute
from app.services.simulation_service import (
    DEFAULT_STREAM_INTERVAL_SEC,
    DEFAULT_STREAM_MAX_SECONDS,
    bootstrap_operational_infrastructure,
    get_simulation_status,
    inject_tactical_scenario,
    reset_simulation_data,
    start_telemetry_stream,
    stop_telemetry_stream,
)

router = APIRouter(route_class=StrictJsonRoute)


class StreamStartSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    interval_sec: float = Field(default=DEFAULT_STREAM_INTERVAL_SEC, ge=2.0, le=30.0)
    max_duration_sec: float = Field(default=DEFAULT_STREAM_MAX_SECONDS, ge=10.0, le=900.0)


@router.get("/status", summary="Estado del simulador de telemetría y conteos reales en BD")
async def simulation_status(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    data = await get_simulation_status(db)
    return {"status": "success", "data": data}


@router.post("/bootstrap", summary="Inicializar zonas críticas de Colombia y sensores operativos reales")
async def simulation_bootstrap(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("zones:write")),
):
    data = await bootstrap_operational_infrastructure(db, actor_username=current_user.username)
    return {"status": "success", "data": data}


@router.post("/scenario/{scenario_id}", summary="Inyectar escenario táctico realista persistido en PostgreSQL")
async def simulation_inject_scenario(
    scenario_id: str,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:write")),
):
    try:
        data = await inject_tactical_scenario(db, scenario_id, actor_username=current_user.username)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    proactive_ctxs = data.pop("proactive_contexts", [])
    if proactive_ctxs and settings.AGENT_ENABLED and settings.AGENT_PROACTIVE_ENABLED:
        from app.services.agent_graph_service import run_proactive_critical_response

        for ctx in proactive_ctxs[:1]:
            background_tasks.add_task(run_proactive_critical_response, ctx)
    data["proactive_queued"] = bool(proactive_ctxs and settings.AGENT_ENABLED and settings.AGENT_PROACTIVE_ENABLED)
    return {"status": "success", "data": data}


@router.post("/stream/start", summary="Iniciar flujo continuo de telemetría simulada en tiempo real")
async def simulation_stream_start(
    body: StreamStartSchema = StreamStartSchema(),
    current_user=Depends(require_permission("alerts:write")),
):
    data = await start_telemetry_stream(
        interval_sec=body.interval_sec,
        max_duration_sec=body.max_duration_sec,
    )
    return {"status": "success", "data": data}


@router.post("/stream/stop", summary="Detener flujo continuo de telemetría simulada")
async def simulation_stream_stop(current_user=Depends(require_permission("alerts:write"))):
    data = await stop_telemetry_stream()
    return {"status": "success", "data": data}


@router.post("/reset", summary="Limpiar incidentes simulados conservando zonas base y sensores")
async def simulation_reset(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:write")),
):
    data = await reset_simulation_data(db, actor_username=current_user.username)
    return {"status": "success", "data": data}
