"""
AeroGuard — Endpoints del Agente IA (LangGraph + RAG Qdrant + HITL + Memoria + MCP + LLMOps)
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import require_permission
from app.core.validation import StrictJsonRoute, UUIDText, valid_uuid
from app.models.models import AgentMessage, AgentSession, AgentTrace
from app.services.agent_actions_service import (
    confirm_action,
    get_autonomy_mode,
    get_kill_switch_state,
    list_actions,
    set_autonomy_mode,
    set_kill_switch_state,
)
from app.services.agent_eval_service import (
    get_latest_eval_report_from_db,
    list_eval_history,
    run_agent_eval_suite,
)
from app.services.agent_graph_service import (
    agent_graph_service,
    run_proactive_critical_response,
)
from app.services.agent_llmops import get_llmops_summary, record_trace_feedback
from app.services.agent_memory_service import (
    deactivate_site_memory,
    list_site_memories,
    save_site_memory,
)
from app.services.agent_rag_service import agent_rag_service
from app.services.mcp_server import handle_mcp_jsonrpc
from app.services.sentinel_agent_service import (
    evaluate_and_route,
    get_team_overview,
    list_sentinel_events,
    run_team_demo_flow,
    set_sentinel_auto_mode,
)

router = APIRouter(route_class=StrictJsonRoute)


class AgentTelemetryContext(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    drone_id: str = Field(default="UAV-QUERY-01", min_length=1, max_length=64)
    latitude: Optional[float] = Field(default=None, ge=-90.0, le=90.0)
    longitude: Optional[float] = Field(default=None, ge=-180.0, le=180.0)
    altitude_m: float = Field(ge=0.0, le=1500.0)
    speed_ms: float = Field(ge=0.0, le=100.0)
    distance_to_zone_m: float = Field(default=250.0, ge=0.0, le=25000.0)
    rf_signal_dbm: float = Field(default=-72.0, ge=-130.0, le=-10.0)
    ai_confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    drone_class: Literal["quadcopter", "fixed_wing", "hexacopter", "diy_custom", "bird_false_pos"] = "quadcopter"
    flight_pattern: Literal["Directo", "Erratico", "Estacionario", "Patrullaje", "Evasivo"] = "Directo"


class AgentZoneContext(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    name: str = Field(default="Zona Operativa", min_length=1, max_length=128)
    max_allowed_altitude_m: float = Field(default=120.0, ge=0.0, le=15000.0)


class AgentQuerySchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    query: str = Field(min_length=1, max_length=4000)
    session_id: Optional[UUIDText] = None
    telemetry: Optional[AgentTelemetryContext] = None
    zone: Optional[AgentZoneContext] = None
    dispatch_event: bool = False


class AgentActionConfirmSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    approve: bool
    note: Optional[str] = Field(default=None, max_length=500)


class AgentMemoryCreateSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    key: str = Field(min_length=2, max_length=120)
    content: str = Field(min_length=4, max_length=1500)
    category: Literal["site_fact", "authorized_exception", "operator_preference"] = "site_fact"
    scope: str = Field(default="site", min_length=2, max_length=64)


class ProactiveSimulateSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    drone_id: str = Field(default="UAV-SIM-CRIT-01", min_length=2, max_length=64)
    latitude: float = Field(default=7.1254, ge=-90.0, le=90.0)
    longitude: float = Field(default=-73.1198, ge=-180.0, le=180.0)
    altitude_m: float = Field(default=185.0, ge=0.0, le=1500.0)
    speed_ms: float = Field(default=27.0, ge=0.0, le=100.0)
    distance_to_zone_m: float = Field(default=75.0, ge=0.0, le=25000.0)


class McpRpcSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    jsonrpc: str = "2.0"
    id: Optional[Any] = 1
    method: str = Field(min_length=1, max_length=128)
    params: dict[str, Any] = Field(default_factory=dict)


class AgentAutonomySchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    mode: Literal["supervised", "autonomous"]


class AgentKillSwitchSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    active: bool
    reason: Optional[str] = Field(default=None, max_length=300)


class AgentTraceFeedbackSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    vote: Literal["up", "down"]
    note: Optional[str] = Field(default=None, max_length=500)


class SentinelEvaluateSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    detection_id: Optional[UUIDText] = None
    telemetry: Optional[AgentTelemetryContext] = None
    zone: Optional[AgentZoneContext] = None
    trigger_handoff: bool = True


class SentinelAutoModeSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    enabled: bool


class TeamDemoFlowSchema(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)

    scenario: Literal["noise_bird", "critical_handoff"] = "critical_handoff"


@router.post("/query", summary="Consultar al agente IA LangGraph con RAG, herramientas y guardrails")
async def query_agent(
    body: AgentQuerySchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    result = await agent_graph_service.run_query(
        query=body.query,
        session_id=body.session_id,
        user_id=str(getattr(current_user, "id", current_user.username)),
        username=current_user.username,
        user_role=role_val,
        telemetry=body.telemetry.model_dump() if body.telemetry else None,
        zone=body.zone.model_dump() if body.zone else None,
        dispatch_event=body.dispatch_event,
        db=db,
    )
    return {"status": "success", "data": result}


@router.get("/actions", summary="Listar propuestas Human-in-the-Loop y acciones agénticas")
async def list_agent_actions(
    status: Optional[str] = Query(default=None),
    limit: int = Query(30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    rows = await list_actions(db, status=status, limit=limit)
    return {"status": "success", "data": rows}


@router.post("/actions/{action_id}/confirm", summary="Aprobar o rechazar una acción propuesta por el agente (HITL)")
async def confirm_agent_action(
    action_id: str,
    body: AgentActionConfirmSchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:write")),
):
    aid = valid_uuid(action_id)
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    outcome, data = await confirm_action(
        db,
        action_id=aid,
        approve=body.approve,
        actor_username=current_user.username,
        actor_role=role_val,
        actor_user_id=str(getattr(current_user, "id", "")),
        note=body.note,
    )
    if outcome == "not_found":
        raise HTTPException(status_code=404, detail=data["detail"])
    if outcome == "forbidden":
        raise HTTPException(status_code=403, detail=data["detail"])
    if outcome == "conflict":
        raise HTTPException(status_code=409, detail=data["detail"])
    if outcome == "locked":
        raise HTTPException(status_code=423, detail=data["detail"])
    if outcome == "error":
        raise HTTPException(status_code=422, detail=data["detail"])
    return {"status": "success", "data": data}


@router.get("/memory", summary="Listar memorias operativas de largo plazo del agente")
async def list_agent_memory(
    limit: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    items = await list_site_memories(db, limit=limit)
    return {"status": "success", "data": items}


@router.post("/memory", summary="Registrar hecho operativo o excepción autorizada en memoria de largo plazo")
async def create_agent_memory(
    body: AgentMemoryCreateSchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:write")),
):
    res = await save_site_memory(
        db,
        key=body.key,
        content=body.content,
        category=body.category,
        username=current_user.username,
        user_id=str(getattr(current_user, "id", "")),
        scope=body.scope,
    )
    if not res.get("saved"):
        raise HTTPException(status_code=422, detail=str(res.get("reason", "No se pudo guardar memoria.")))
    return {"status": "success", "data": res["memory"]}


@router.delete("/memory/{memory_id}", summary="Desactivar una memoria de largo plazo")
async def delete_agent_memory(
    memory_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:write")),
):
    mid = valid_uuid(memory_id)
    item = await deactivate_site_memory(
        db,
        memory_id=mid,
        username=current_user.username,
        user_id=str(getattr(current_user, "id", "")),
    )
    if item is None:
        raise HTTPException(status_code=404, detail="Memoria no encontrada.")
    return {"status": "success", "data": item}


@router.post("/proactive/simulate", summary="Simular incursión CRITICAL y disparar respuesta proactiva del agente")
async def simulate_proactive_incident(
    body: ProactiveSimulateSchema,
    current_user=Depends(require_permission("alerts:write")),
):
    result = await run_proactive_critical_response(
        {
            "source": "simulacion_operador",
            "drone_id": body.drone_id,
            "latitude": body.latitude,
            "longitude": body.longitude,
            "altitude_m": body.altitude_m,
            "speed_ms": body.speed_ms,
            "distance_to_zone_m": body.distance_to_zone_m,
            "ai_confidence": 0.94,
        }
    )
    if result is None:
        raise HTTPException(status_code=503, detail="El modo proactivo del agente está deshabilitado.")
    if result.get("status") == "blocked_kill_switch":
        raise HTTPException(status_code=423, detail=result.get("reason", "Kill Switch de emergencia activo."))
    return {"status": "success", "data": result}


@router.get("/sessions", summary="Listar sesiones de memoria del agente IA")
async def list_agent_sessions(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    q = select(AgentSession).order_by(desc(AgentSession.updated_at)).limit(limit)
    if role_val != "admin":
        q = q.where(AgentSession.user_id == str(getattr(current_user, "id", current_user.username)))
    rows = (await db.execute(q)).scalars().all()
    counts_map: dict[str, int] = {}
    sess_ids = [s.id for s in rows]
    if sess_ids:
        cnt_rows = (
            await db.execute(
                select(AgentMessage.session_id, func.count())
                .where(AgentMessage.session_id.in_(sess_ids))
                .group_by(AgentMessage.session_id)
            )
        ).all()
        counts_map = {str(sid): int(cnt) for sid, cnt in cnt_rows}
    return {
        "status": "success",
        "data": [
            {
                "id": s.id,
                "username": s.username,
                "role": s.role,
                "title": s.title,
                "context_summary": s.context_summary,
                "message_count": counts_map.get(s.id, 0),
                "created_at": s.created_at.isoformat() if s.created_at else None,
                "updated_at": s.updated_at.isoformat() if s.updated_at else None,
            }
            for s in rows
        ],
    }


@router.get("/sessions/{session_id}", summary="Consultar mensajes persistidos de una sesión agéntica")
async def get_agent_session_detail(
    session_id: str,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    sid = valid_uuid(session_id)
    sess = await db.get(AgentSession, sid)
    if sess is None:
        raise HTTPException(status_code=404, detail="Sesión agéntica no encontrada.")
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    if role_val != "admin" and sess.user_id != str(getattr(current_user, "id", current_user.username)):
        raise HTTPException(status_code=403, detail="No autorizado para consultar la sesión de otro usuario.")

    msgs = (
        await db.execute(
            select(AgentMessage).where(AgentMessage.session_id == sid).order_by(AgentMessage.created_at)
        )
    ).scalars().all()
    return {
        "status": "success",
        "data": {
            "id": sess.id,
            "username": sess.username,
            "role": sess.role,
            "title": sess.title,
            "context_summary": sess.context_summary,
            "messages": [
                {
                    "id": m.id,
                    "sender": m.sender,
                    "content": m.content,
                    "metadata": m.metadata_json,
                    "created_at": m.created_at.isoformat() if m.created_at else None,
                }
                for m in msgs
            ],
        },
    }


@router.get("/traces", summary="Listar trazas recientes LLMOps con spans")
async def list_agent_traces(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    q = select(AgentTrace).order_by(desc(AgentTrace.created_at)).limit(limit)
    if role_val != "admin":
        q = q.where(AgentTrace.username == current_user.username)
    rows = (await db.execute(q)).scalars().all()
    return {
        "status": "success",
        "data": [
            {
                "id": t.id,
                "session_id": t.session_id,
                "username": t.username,
                "role": t.role,
                "prompt_version": t.prompt_version,
                "provider": t.provider,
                "model_name": t.model_name,
                "engine": t.engine,
                "guardrail_in_passed": t.guardrail_in_passed,
                "guardrail_out_passed": t.guardrail_out_passed,
                "blocked_reason": t.blocked_reason,
                "rag_hits": t.rag_hits,
                "tools_called": t.tools_called,
                "node_latencies_ms": t.node_latencies_ms,
                "spans_json": t.spans_json or [],
                "retries": int(t.retries or 0),
                "total_latency_ms": t.total_latency_ms,
                "estimated_tokens": t.estimated_tokens,
                "estimated_cost_usd": round(float(t.estimated_cost_usd or 0.0), 6),
                "feedback_vote": t.feedback_vote,
                "feedback_note": t.feedback_note,
                "feedback_by": t.feedback_by,
                "feedback_at": t.feedback_at.isoformat() if t.feedback_at else None,
                "status": t.status,
                "created_at": t.created_at.isoformat() if t.created_at else None,
            }
            for t in rows
        ],
    }


@router.post("/traces/{trace_id}/feedback", summary="Registrar voto de satisfacción del operador (👍 up / 👎 down)")
async def submit_agent_trace_feedback(
    trace_id: str,
    body: AgentTraceFeedbackSchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    tid = valid_uuid(trace_id)
    updated = await record_trace_feedback(
        db,
        trace_id=tid,
        vote=body.vote,
        username=current_user.username,
        user_id=str(getattr(current_user, "id", "")),
        note=body.note,
    )
    if updated is None:
        raise HTTPException(status_code=404, detail="Traza agéntica no encontrada.")
    return {"status": "success", "data": updated}


@router.get("/kill-switch", summary="Consultar estado del Kill Switch de emergencia del agente")
async def get_agent_kill_switch(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    return {"status": "success", "data": await get_kill_switch_state(db)}


@router.put("/kill-switch", summary="Activar o desactivar el Kill Switch de emergencia (solo administrador)")
async def update_agent_kill_switch(
    body: AgentKillSwitchSchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("config:write")),
):
    data = await set_kill_switch_state(
        db,
        active=body.active,
        reason=body.reason,
        actor_username=current_user.username,
        actor_user_id=str(getattr(current_user, "id", "")),
    )
    return {"status": "success", "data": data}


@router.get("/autonomy", summary="Consultar el modo de autonomía activo del agente (supervised o autonomous)")
async def get_agent_autonomy_mode(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    mode = await get_autonomy_mode(db)
    return {"status": "success", "data": {"mode": mode}}


@router.put("/autonomy", summary="Cambiar el modo de autonomía del agente (solo administrador)")
async def update_agent_autonomy_mode(
    body: AgentAutonomySchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("config:write")),
):
    data = await set_autonomy_mode(
        db,
        mode=body.mode,
        actor_username=current_user.username,
        actor_user_id=str(getattr(current_user, "id", "")),
    )
    return {"status": "success", "data": data}


@router.get("/llmops/summary", summary="Resumen de observabilidad LLMOps y estado RAG Qdrant")
async def agent_llmops_summary(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    summary = await get_llmops_summary(db)
    summary["rag_status"] = agent_rag_service.status()
    summary["autonomy_mode"] = await get_autonomy_mode(db)
    summary["kill_switch"] = await get_kill_switch_state(db)
    return {"status": "success", "data": summary}


@router.post("/rag/reindex", summary="Re-indexar manualmente el corpus C-UAS en Qdrant")
async def reindex_rag_corpus(current_user=Depends(require_permission("config:write"))):
    info = agent_rag_service.reindex_corpus()
    return {"status": "success", "data": info}


@router.get("/eval/latest", summary="Consultar último reporte de evaluación automatizada LLMOps")
async def get_agent_eval_latest(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    return {"status": "success", "data": await get_latest_eval_report_from_db(db)}


@router.get("/eval/history", summary="Listar histórico de corridas de Eval Suite y comparativa entre versiones")
async def get_agent_eval_history(
    limit: int = Query(20, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    rows = await list_eval_history(db, limit=limit)
    return {"status": "success", "data": rows}


@router.post("/eval/run", summary="Ejecutar Eval Suite LLMOps (28 casos en entorno aislado con comparativa histórica)")
async def trigger_agent_eval(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:write")),
):
    report = await run_agent_eval_suite(db=db, run_by=current_user.username)
    return {"status": "success", "data": report}


@router.post("/mcp", summary="Adaptador JSON-RPC 2.0 MCP completo (Tools + Resources + Prompts)")
async def mcp_rpc_endpoint(
    body: McpRpcSchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    return await handle_mcp_jsonrpc(
        body.model_dump(),
        user_role=role_val,
        db=db,
        username=current_user.username,
        user_id=str(getattr(current_user, "id", current_user.username)),
    )


@router.get("/team/overview", summary="Estado unificado del equipo de 2 agentes conectados (Centinela + Comandante)")
async def get_agent_team_overview(
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    return {"status": "success", "data": await get_team_overview(db)}


@router.get("/sentinel/events", summary="Listar evaluaciones recientes del Agente 1 (Centinela) y handoffs")
async def get_sentinel_events(
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    return {"status": "success", "data": await list_sentinel_events(db, limit=limit)}


@router.post("/sentinel/evaluate", summary="Evaluar detección o telemetría directamente con Agente 1 (Centinela)")
async def evaluate_with_sentinel(
    body: SentinelEvaluateSchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:read")),
):
    if body.detection_id is None and body.telemetry is None:
        raise HTTPException(
            status_code=422,
            detail="Debes proporcionar detection_id o telemetry para evaluar con el Agente 1.",
        )
    det_id = valid_uuid(body.detection_id) if body.detection_id else None
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    try:
        res = await evaluate_and_route(
            db,
            telemetry=body.telemetry.model_dump() if body.telemetry else None,
            zone=body.zone.model_dump() if body.zone else None,
            trigger_source="manual_eval",
            actor_username=current_user.username,
            actor_user_id=str(getattr(current_user, "id", current_user.username)),
            actor_role=role_val,
            detection_id=det_id,
            allow_handoff=body.trigger_handoff,
            use_background_proactive=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    return {"status": "success", "data": res}


@router.put("/sentinel/auto-mode", summary="Activar o pausar el triaje automático del Agente 1 (Centinela)")
async def update_sentinel_auto_mode(
    body: SentinelAutoModeSchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:write")),
):
    data = await set_sentinel_auto_mode(
        db,
        enabled=body.enabled,
        actor_username=current_user.username,
        actor_user_id=str(getattr(current_user, "id", "")),
    )
    return {"status": "success", "data": data}


@router.post("/team/demo-flow", summary="Ejecutar demo de flujo solo Agente 1 (ave) o conexión completa Agente 1 -> Agente 2")
async def run_agent_team_demo(
    body: TeamDemoFlowSchema,
    db: AsyncSession = Depends(get_db),
    current_user=Depends(require_permission("alerts:write")),
):
    role_val = current_user.role.value if hasattr(current_user.role, "value") else str(current_user.role)
    data = await run_team_demo_flow(
        db,
        scenario=body.scenario,
        actor_username=current_user.username,
        actor_user_id=str(getattr(current_user, "id", current_user.username)),
        actor_role=role_val,
    )
    return {"status": "success", "data": data}
