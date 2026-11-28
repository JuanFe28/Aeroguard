"""
AeroGuard — Servidor MCP (Model Context Protocol) Completo vía JSON-RPC 2.0

Expone las 3 capacidades oficiales MCP bajo control RBAC:
1. Tools (`tools/list`, `tools/call`): consulta + acciones reales/HITL de AeroGuard.
2. Resources (`resources/list`, `resources/read`): protocolos C-UAS (`aeroguard://knowledge/*`),
   zonas activas (`aeroguard://zones/active`), trazas LLMOps (`aeroguard://traces/recent`)
   y memoria de largo plazo (`aeroguard://memory/site`).
3. Prompts (`prompts/list`, `prompts/get`): plantillas operativas listas para triaje,
   briefing de turno y auditoría de falsos positivos.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.security import has_permission
from app.models.models import AgentTrace, RestrictedZone
from app.services.agent_memory_service import list_site_memories
from app.services.agent_rag_service import agent_rag_service
from app.services.agent_tools import OPENAI_TOOL_DEFINITIONS, execute_tool_call

MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS: list[dict[str, Any]] = [
    {
        "name": t["function"]["name"],
        "description": t["function"]["description"],
        "inputSchema": t["function"]["parameters"],
    }
    for t in OPENAI_TOOL_DEFINITIONS
]

MCP_PROMPTS: list[dict[str, Any]] = [
    {
        "name": "triage_critical_intrusion",
        "description": "Plantilla táctica para evaluar una intrusión crítica, consultar protocolo C-UAS y proponer geocerca temporal HITL.",
        "arguments": [
            {"name": "drone_id", "description": "Identificador del contacto aéreo", "required": True},
            {"name": "distance_m", "description": "Distancia al perímetro protegido en metros", "required": True},
            {"name": "altitude_m", "description": "Altitud AGL en metros", "required": True},
        ],
    },
    {
        "name": "shift_briefing",
        "description": "Resumen de relevo de turno con estado operativo, memoria de sitio y pico ARIMA esperado.",
        "arguments": [
            {"name": "city_zone", "description": "Ciudad o zona de cobertura (opcional)", "required": False},
        ],
    },
    {
        "name": "false_positive_audit",
        "description": "Auditoría defensiva para verificar posibles falsos positivos aviares con respaldo ML y propuesta HITL.",
        "arguments": [
            {"name": "drone_class", "description": "Clase estimada (por ejemplo bird_false_pos)", "required": False},
        ],
    },
]


def list_mcp_tools() -> list[dict[str, Any]]:
    return MCP_TOOLS


def list_mcp_resources() -> list[dict[str, Any]]:
    resources: list[dict[str, Any]] = [
        {
            "uri": "aeroguard://zones/active",
            "name": "Zonas Restringidas Activas",
            "description": "Listado en tiempo real de geocercas activas registradas en AeroGuard.",
            "mimeType": "application/json",
        },
        {
            "uri": "aeroguard://traces/recent",
            "name": "Trazas LLMOps Recientes",
            "description": "Últimas ejecuciones del grafo agéntico con latencias y spans por nodo.",
            "mimeType": "application/json",
        },
        {
            "uri": "aeroguard://memory/site",
            "name": "Memoria Operativa de Largo Plazo",
            "description": "Hechos del sitio, excepciones autorizadas y preferencias persistidas.",
            "mimeType": "application/json",
        },
    ]

    corpus_dir: Path = agent_rag_service.corpus_dir
    if corpus_dir.is_dir():
        for md_path in sorted(corpus_dir.glob("*.md")):
            resources.append(
                {
                    "uri": f"aeroguard://knowledge/{md_path.name}",
                    "name": f"Base C-UAS: {md_path.stem}",
                    "description": f"Documento técnico indexado en Qdrant ({md_path.name}).",
                    "mimeType": "text/markdown",
                }
            )
    return resources


def list_mcp_prompts() -> list[dict[str, Any]]:
    return MCP_PROMPTS


async def read_mcp_resource(
    uri: str,
    *,
    user_role: Any,
    db: Optional[AsyncSession] = None,
) -> dict[str, Any]:
    role_val = user_role.value if hasattr(user_role, "value") else str(user_role)
    if not has_permission(role_val, "alerts:read"):
        return {"isError": True, "error": "Permiso RBAC alerts:read requerido para leer recursos MCP."}

    clean_uri = (uri or "").strip()
    if clean_uri.startswith("aeroguard://knowledge/"):
        filename = clean_uri.removeprefix("aeroguard://knowledge/").strip()
        if not filename or "/" in filename or "\\" in filename or ".." in filename:
            return {"isError": True, "error": "Nombre de recurso documental inválido."}
        base_dir = agent_rag_service.corpus_dir.resolve()
        target = (base_dir / filename).resolve()
        if target.parent != base_dir or not target.is_file():
            return {"isError": True, "error": f"Recurso documental no encontrado: {clean_uri}"}
        return {
            "isError": False,
            "contents": [
                {
                    "uri": clean_uri,
                    "mimeType": "text/markdown",
                    "text": target.read_text(encoding="utf-8"),
                }
            ],
        }

    if clean_uri == "aeroguard://zones/active":
        if not has_permission(role_val, "zones:read"):
            return {"isError": True, "error": "Permiso RBAC zones:read requerido."}
        zones_payload: list[dict[str, Any]] = []
        if db is not None:
            rows = (
                await db.execute(
                    select(RestrictedZone).where(RestrictedZone.is_active.is_(True)).limit(50)
                )
            ).scalars().all()
            zones_payload = [
                {
                    "id": z.id,
                    "name": z.name,
                    "threat_level": z.threat_level.value if hasattr(z.threat_level, "value") else str(z.threat_level),
                    "max_altitude": z.max_altitude,
                    "coordinates": z.coordinates,
                }
                for z in rows
            ]
        return {
            "isError": False,
            "contents": [
                {
                    "uri": clean_uri,
                    "mimeType": "application/json",
                    "text": json.dumps({"zones": zones_payload}, ensure_ascii=False),
                }
            ],
        }

    if clean_uri == "aeroguard://traces/recent":
        traces_payload: list[dict[str, Any]] = []
        if db is not None:
            rows = (
                await db.execute(select(AgentTrace).order_by(desc(AgentTrace.created_at)).limit(10))
            ).scalars().all()
            traces_payload = [
                {
                    "id": t.id,
                    "provider": t.provider,
                    "engine": t.engine,
                    "status": t.status,
                    "tools_called": t.tools_called,
                    "spans": t.spans_json or [],
                    "total_latency_ms": t.total_latency_ms,
                }
                for t in rows
            ]
        return {
            "isError": False,
            "contents": [
                {
                    "uri": clean_uri,
                    "mimeType": "application/json",
                    "text": json.dumps({"traces": traces_payload}, ensure_ascii=False),
                }
            ],
        }

    if clean_uri == "aeroguard://memory/site":
        memories = await list_site_memories(db, limit=30)
        return {
            "isError": False,
            "contents": [
                {
                    "uri": clean_uri,
                    "mimeType": "application/json",
                    "text": json.dumps({"memories": memories}, ensure_ascii=False),
                }
            ],
        }

    return {"isError": True, "error": f"Recurso MCP no encontrado: {clean_uri}"}


def get_mcp_prompt(name: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    args = dict(arguments or {})
    if name == "triage_critical_intrusion":
        drone_id = str(args.get("drone_id") or "UAV-CRIT-01")
        distance_m = str(args.get("distance_m") or "80")
        altitude_m = str(args.get("altitude_m") or "165")
        return {
            "isError": False,
            "description": "Evaluación táctica ante intrusión crítica y propuesta de geocerca temporal.",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Evalúa el contacto {drone_id} detectado a {distance_m} m del perímetro y "
                            f"{altitude_m} m AGL. Consulta el protocolo defensivo C-UAS, recuerda excepciones "
                            "autorizadas del sitio y propón una geocerca temporal más un reporte forense PDF si aplica."
                        ),
                    },
                }
            ],
        }

    if name == "shift_briefing":
        city_zone = str(args.get("city_zone") or "Bucaramanga y Bogotá")
        return {
            "isError": False,
            "description": "Briefing operativo de relevo de turno en el SOC AeroGuard.",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Genera el briefing de relevo de turno para {city_zone}: resume estado operativo "
                            "actual, memorias activas del sitio y pronóstico ARIMA de picos para los próximos 14 días."
                        ),
                    },
                }
            ],
        }

    if name == "false_positive_audit":
        drone_class = str(args.get("drone_class") or "bird_false_pos")
        return {
            "isError": False,
            "description": "Auditoría de falsos positivos aviares y recomendación de triaje seguro.",
            "messages": [
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": (
                            f"Audita alertas recientes asociadas a clase '{drone_class}', verifica los criterios "
                            "CRISP-DM de descarte de aves y propón resolución HITL si corresponde."
                        ),
                    },
                }
            ],
        }

    return {"isError": True, "error": f"Prompt MCP desconocido: {name}"}


async def call_mcp_tool(
    name: str,
    arguments: Mapping[str, Any],
    user_role: Any,
    db: Optional[AsyncSession] = None,
    *,
    username: str = "mcp-client",
    user_id: str = "mcp-client",
) -> dict[str, Any]:
    outcome = await execute_tool_call(
        name,
        arguments,
        db=db,
        user_id=user_id,
        username=username,
        user_role=user_role,
    )
    if not outcome.get("ok"):
        return {"isError": True, "error": str(outcome.get("error") or outcome.get("reason") or "Error invocando herramienta MCP.")}
    return {"isError": False, "result": outcome}


async def handle_mcp_jsonrpc(
    payload: Mapping[str, Any],
    user_role: Any,
    db: Optional[AsyncSession] = None,
    *,
    username: str = "mcp-client",
    user_id: str = "mcp-client",
) -> dict[str, Any]:
    rpc_id = payload.get("id")
    method = str(payload.get("method", ""))
    params = payload.get("params") or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "serverInfo": {"name": "aeroguard-mcp", "version": settings.APP_VERSION},
                "capabilities": {
                    "tools": {"listChanged": False},
                    "resources": {"subscribe": False, "listChanged": False},
                    "prompts": {"listChanged": False},
                },
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": list_mcp_tools()}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        args = params.get("arguments") or {}
        outcome = await call_mcp_tool(
            tool_name,
            args,
            user_role=user_role,
            db=db,
            username=username,
            user_id=user_id,
        )
        if outcome.get("isError"):
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32602, "message": str(outcome.get("error", "Error MCP"))},
            }
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {"content": [{"type": "json", "json": outcome["result"]}]},
        }

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"resources": list_mcp_resources()}}

    if method == "resources/read":
        uri = str(params.get("uri", ""))
        outcome = await read_mcp_resource(uri, user_role=user_role, db=db)
        if outcome.get("isError"):
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32602, "message": str(outcome.get("error", "Error leyendo recurso MCP"))},
            }
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"contents": outcome["contents"]}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"prompts": list_mcp_prompts()}}

    if method == "prompts/get":
        prompt_name = str(params.get("name", ""))
        args = params.get("arguments") or {}
        outcome = get_mcp_prompt(prompt_name, args)
        if outcome.get("isError"):
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32602, "message": str(outcome.get("error", "Prompt no encontrado"))},
            }
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "description": outcome["description"],
                "messages": outcome["messages"],
            },
        }

    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Método MCP no soportado: {method}"},
    }
