"""Pruebas completas de Bloque 1: migración BD, bucle LangGraph/DeepSeek, acciones HITL, memoria, modo proactivo y MCP 3 capacidades."""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import settings
from app.core.database import ensure_agent_schema_columns
from app.core.security import create_access_token
from app.services.agent_rag_service import agent_rag_service

ADMIN_AUTH = {"Authorization": "Bearer " + create_access_token({"sub": "admin", "role": "admin"})}
OPERATOR_AUTH = {"Authorization": "Bearer " + create_access_token({"sub": "operador", "role": "operator"})}
ANALYST_AUTH = {"Authorization": "Bearer " + create_access_token({"sub": "analista", "role": "analyst"})}


@pytest.fixture(autouse=True)
def isolated_rag_memory():
    agent_rag_service.reset_client(":memory:")
    yield
    agent_rag_service.reset_client(None)


@pytest.mark.anyio
async def test_idempotent_schema_migration_sqlite(tmp_path):
    db_file = tmp_path / "legacy_agent.db"
    eng = create_async_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    try:
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    "CREATE TABLE agent_sessions (id TEXT PRIMARY KEY, user_id TEXT, username TEXT, role TEXT, title TEXT)"
                )
            )
            await conn.execute(
                text(
                    "CREATE TABLE agent_traces (id TEXT PRIMARY KEY, session_id TEXT, username TEXT, role TEXT, provider TEXT)"
                )
            )
            # Primera pasada agrega columnas faltantes; segunda pasada debe ser 100% idempotente
            await ensure_agent_schema_columns(conn, "sqlite")
            await ensure_agent_schema_columns(conn, "sqlite")

            sess_cols = {row[1] for row in (await conn.execute(text("PRAGMA table_info(agent_sessions)"))).fetchall()}
            trace_cols = {row[1] for row in (await conn.execute(text("PRAGMA table_info(agent_traces)"))).fetchall()}
            assert "context_summary" in sess_cols
            assert {"spans_json", "retries"}.issubset(trace_cols)
    finally:
        await eng.dispose()


def test_multistep_loop_temp_geofence_hitl_and_pdf_report(isolated_client: TestClient):
    res = isolated_client.post(
        "/api/v1/agent/query",
        json={
            "query": (
                "Evalúa este dron cercano, crea una geocerca temporal en 7.1254, -73.1198 "
                "y genera un reporte forense PDF de detecciones"
            ),
            "telemetry": {
                "drone_id": "UAV-ACT-99",
                "latitude": 7.1254,
                "longitude": -73.1198,
                "altitude_m": 165.0,
                "speed_ms": 23.0,
                "distance_to_zone_m": 95.0,
                "rf_signal_dbm": -46.0,
                "ai_confidence": 0.91,
                "drone_class": "diy_custom",
                "flight_pattern": "Directo",
            },
        },
        headers=ADMIN_AUTH,
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["iterations"] >= 2
    assert "create_temp_geofence" in data["tools_called"]
    assert "generate_forensic_report" in data["tools_called"]

    spans = data["telemetry_trace"]["spans"]
    span_names = [s["span"] for s in spans]
    assert "perceive" in span_names
    assert "agent_decide_0" in span_names
    assert "agent_decide_1" in span_names
    assert "tool:create_temp_geofence" in span_names
    assert "tool:generate_forensic_report" in span_names

    # Verificar PDF forense real descargable con SHA-256
    assert len(data["artifacts"]) >= 1
    report_url = data["artifacts"][0]["file_url"]
    assert data["artifacts"][0]["sha256"]
    dl = isolated_client.get(report_url, headers=ADMIN_AUTH)
    assert dl.status_code == 200
    assert dl.headers["content-type"].startswith("application/pdf")
    assert dl.content.startswith(b"%PDF")
    assert dl.headers.get("x-report-sha256")

    # Verificar propuesta HITL pendiente y permisos RBAC
    assert len(data["proposed_actions"]) == 1
    action = data["proposed_actions"][0]
    assert action["action_type"] == "create_temp_geofence"
    assert action["status"] == "pending_approval"
    action_id = action["id"]

    # Analista (sin alerts:write) y operador (sin zones:write) no pueden confirmar geocerca
    forb_analyst = isolated_client.post(
        f"/api/v1/agent/actions/{action_id}/confirm",
        json={"approve": True},
        headers=ANALYST_AUTH,
    )
    assert forb_analyst.status_code == 403

    forb_operator = isolated_client.post(
        f"/api/v1/agent/actions/{action_id}/confirm",
        json={"approve": True},
        headers=OPERATOR_AUTH,
    )
    assert forb_operator.status_code == 403

    # Admin aprueba y crea la zona real visible en /api/v1/zones
    conf = isolated_client.post(
        f"/api/v1/agent/actions/{action_id}/confirm",
        json={"approve": True, "note": "Aprobado por admin SOC"},
        headers=ADMIN_AUTH,
    )
    assert conf.status_code == 200
    conf_data = conf.json()["data"]
    assert conf_data["status"] == "executed"
    zone_id = conf_data["result"]["zone_id"]

    zones = isolated_client.get("/api/v1/zones", headers=OPERATOR_AUTH)
    assert zones.status_code == 200
    assert any(z["id"] == zone_id and "[AGENTE TEMP]" in z["name"] for z in zones.json())

    # Re-confirmar acción ya ejecutada retorna 409
    dup_conf = isolated_client.post(
        f"/api/v1/agent/actions/{action_id}/confirm",
        json={"approve": True},
        headers=ADMIN_AUTH,
    )
    assert dup_conf.status_code == 409


def test_triage_alert_direct_hitl_reject_and_soar(isolated_client: TestClient):
    # Crear alerta abierta en BD
    al_res = isolated_client.post(
        "/api/v1/alerts",
        json={
            "type": "restricted_zone",
            "severity": "medium",
            "title": "Contacto lento cerca de perímetro sur",
            "message": "Posible ave o dron lento.",
        },
        headers=OPERATOR_AUTH,
    )
    assert al_res.status_code == 201
    alert_id = al_res.json()["id"]

    # 1. Acknowledge directo de bajo riesgo
    ack_res = isolated_client.post(
        "/api/v1/agent/query",
        json={"query": "Reconoce la alerta abierta para revisión"},
        headers=OPERATOR_AUTH,
    )
    assert ack_res.status_code == 200
    assert "triage_alert" in ack_res.json()["data"]["tools_called"]
    assert ack_res.json()["data"]["tool_outputs"]["triage_alert"]["new_status"] == "assigned"

    # 2. Propuesta de escalamiento y rechazo HITL
    esc_res = isolated_client.post(
        "/api/v1/agent/query",
        json={"query": "Escala la alerta a crítica por velocidad elevada"},
        headers=OPERATOR_AUTH,
    )
    assert esc_res.status_code == 200
    esc_props = esc_res.json()["data"]["proposed_actions"]
    assert len(esc_props) == 1
    esc_id = esc_props[0]["id"]

    rej = isolated_client.post(
        f"/api/v1/agent/actions/{esc_id}/confirm",
        json={"approve": False, "note": "No amerita escalar"},
        headers=OPERATOR_AUTH,
    )
    assert rej.status_code == 200
    assert rej.json()["data"]["status"] == "rejected"

    # 3. Propuesta de descartar falso positivo aviar y aprobación HITL + SOAR HITL
    bird_res = isolated_client.post(
        "/api/v1/agent/query",
        json={"query": "Descarta alerta como falso positivo aviar y despacha evento SOAR"},
        headers=OPERATOR_AUTH,
    )
    assert bird_res.status_code == 200
    props = {p["action_type"]: p["id"] for p in bird_res.json()["data"]["proposed_actions"]}
    assert {"triage_alert", "dispatch_soar_event"}.issubset(props.keys())

    c_bird = isolated_client.post(
        f"/api/v1/agent/actions/{props['triage_alert']}/confirm",
        json={"approve": True},
        headers=OPERATOR_AUTH,
    )
    assert c_bird.status_code == 200
    assert c_bird.json()["data"]["result"]["alert_id"] == alert_id
    assert c_bird.json()["data"]["result"]["new_status"] == "resolved"

    c_soar = isolated_client.post(
        f"/api/v1/agent/actions/{props['dispatch_soar_event']}/confirm",
        json={"approve": True},
        headers=OPERATOR_AUTH,
    )
    assert c_soar.status_code == 200
    assert c_soar.json()["data"]["result"]["dispatched"] is True


def test_analyst_rbac_blocked_on_write_prompts(isolated_client: TestClient):
    geo_blocked = isolated_client.post(
        "/api/v1/agent/query",
        json={"query": "Crea una geocerca temporal alrededor del estadio"},
        headers=ANALYST_AUTH,
    )
    assert geo_blocked.status_code == 200
    assert geo_blocked.json()["data"]["status"] == "blocked_input"
    assert geo_blocked.json()["data"]["guardrails"]["input_category"] == "rbac_denied"


def test_short_term_compaction_and_long_term_memory_between_sessions(isolated_client: TestClient):
    # Guardar memoria de largo plazo vía conversación del operador
    mem_res = isolated_client.post(
        "/api/v1/agent/query",
        json={
            "query": "Recuerda en memoria que hay excepción autorizada para dron fotogramétrico UTM-2026 en sector norte",
        },
        headers=OPERATOR_AUTH,
    )
    assert mem_res.status_code == 200
    mem_data = mem_res.json()["data"]
    assert "save_site_memory" in mem_data["tools_called"]
    assert len(mem_data["memory_saved"]) >= 1

    # Nueva sesión distinta (session_id=None) debe recuperar memoria de largo plazo
    other_session = isolated_client.post(
        "/api/v1/agent/query",
        json={"query": "¿Existe alguna excepción autorizada en el sector norte según la memoria del sitio?"},
        headers=ADMIN_AUTH,
    )
    assert other_session.status_code == 200
    other_data = other_session.json()["data"]
    ltm_used = other_data["memory_context"]["long_term_memories_used"]
    assert any("UTM-2026" in m["content"] for m in ltm_used)

    # Compactación de corto plazo al superar 10 mensajes (6 turnos = 12 mensajes)
    sid = other_data["session_id"]
    for idx in range(5):
        turn = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": f"Consulta operativa #{idx + 2} sobre protocolo defensivo", "session_id": sid},
            headers=ADMIN_AUTH,
        )
        assert turn.status_code == 200

    sess_detail = isolated_client.get(f"/api/v1/agent/sessions/{sid}", headers=ADMIN_AUTH)
    assert sess_detail.status_code == 200
    assert len(sess_detail.json()["data"]["messages"]) == 12
    assert sess_detail.json()["data"]["context_summary"]

    # CRUD de memoria largo plazo
    listed = isolated_client.get("/api/v1/agent/memory", headers=ANALYST_AUTH)
    assert listed.status_code == 200
    created_id = listed.json()["data"][0]["id"]
    deleted = isolated_client.delete(f"/api/v1/agent/memory/{created_id}", headers=OPERATOR_AUTH)
    assert deleted.status_code == 200


def test_deepseek_native_tool_calling_and_guardrail_retry_loop(isolated_client: TestClient):
    captured_bodies: list[dict] = []
    call_counter = {"n": 0}

    async def fake_post(self, url, json=None, headers=None, **kwargs):  # noqa: A002
        captured_bodies.append(dict(json or {}))
        call_counter["n"] += 1
        req = httpx.Request("POST", url)
        n = call_counter["n"]
        if n == 1:
            # Respuesta 1: DeepSeek decide invocar herramienta nativa (sin response_format en request)
            body = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_ds_1",
                                    "type": "function",
                                    "function": {
                                        "name": "predict_telemetry_ml",
                                        "arguments": '{"altitude_m": 160.0, "speed_ms": 25.0, "distance_to_zone_m": 80.0}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"total_tokens": 110},
            }
        elif n == 2:
            # Respuesta 2: formato incompleto {} -> fuerza reintento en guardrail_out -> agent_decide
            body = {"choices": [{"message": {"role": "assistant", "content": "{}"}}], "usage": {"total_tokens": 30}}
        else:
            # Respuesta 3: JSON válido corregido tras feedback del guardrail
            final_json = {
                "summary": "Contacto crítico evaluado por ML (Random Forest CRITICAL). Verificación visual y aviso inmediato.",
                "recommended_action": "NOTIFICAR_Y_VERIFICAR",
                "priority": "CRITICAL",
                "confidence_note": "Respaldado por herramienta predict_telemetry_ml.",
                "citations": [],
            }
            import json as pyjson

            body = {
                "choices": [{"message": {"role": "assistant", "content": pyjson.dumps(final_json, ensure_ascii=False)}}],
                "usage": {"total_tokens": 95},
            }
        return httpx.Response(200, json=body, request=req)

    with (
        patch.object(settings, "LLM_PROVIDER", "deepseek"),
        patch.object(settings, "DEEPSEEK_API_KEY", "sk-test-key"),
        patch.object(httpx.AsyncClient, "post", new=fake_post),
    ):
        res = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": "Evalúa telemetría crítica con herramienta predictiva"},
            headers=OPERATOR_AUTH,
        )

    assert res.status_code == 200
    data = res.json()["data"]
    assert data["provider"] == "deepseek"
    assert data["status"] == "completed"
    assert data["iterations"] == 1
    assert data["retries"] == 1
    assert "predict_telemetry_ml" in data["tools_called"]
    # Ajuste técnico obligatorio: tools y response_format no se envían juntos en el loop
    assert len(captured_bodies) == 3
    assert "tools" in captured_bodies[0]
    assert "response_format" not in captured_bodies[0]


def test_proactive_simulation_and_critical_alert_trigger(isolated_client: TestClient):
    sim = isolated_client.post(
        "/api/v1/agent/proactive/simulate",
        json={
            "drone_id": "UAV-PRO-77",
            "latitude": 7.121,
            "longitude": -73.118,
            "altitude_m": 185.0,
            "speed_ms": 28.0,
            "distance_to_zone_m": 65.0,
        },
        headers=OPERATOR_AUTH,
    )
    assert sim.status_code == 200
    s_data = sim.json()["data"]
    assert s_data["proactive"] is True
    assert s_data["output"]["priority"] == "CRITICAL"
    assert any(a["action_type"] == "create_temp_geofence" for a in s_data["proposed_actions"])

    # Disparar modo proactivo al crear alerta CRITICAL
    al = isolated_client.post(
        "/api/v1/alerts",
        json={
            "type": "restricted_zone",
            "severity": "critical",
            "title": "Intrusión crítica detectada en pista",
            "message": "Vector rápido bajo techo aeroportuario.",
        },
        headers=OPERATOR_AUTH,
    )
    assert al.status_code == 201
    actions = isolated_client.get("/api/v1/agent/actions?status=pending_approval", headers=OPERATOR_AUTH)
    assert actions.status_code == 200
    assert len(actions.json()["data"]) >= 1


def test_mcp_complete_tools_resources_and_prompts(isolated_client: TestClient):
    init_res = isolated_client.post(
        "/api/v1/agent/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        headers=ANALYST_AUTH,
    )
    assert init_res.status_code == 200
    caps = init_res.json()["result"]["capabilities"]
    assert {"tools", "resources", "prompts"}.issubset(caps.keys())

    # Resources: list + read conocimiento y zonas
    res_list = isolated_client.post(
        "/api/v1/agent/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "resources/list", "params": {}},
        headers=ANALYST_AUTH,
    )
    assert res_list.status_code == 200
    uris = [r["uri"] for r in res_list.json()["result"]["resources"]]
    assert "aeroguard://zones/active" in uris
    assert "aeroguard://traces/recent" in uris
    assert "aeroguard://memory/site" in uris
    assert "aeroguard://knowledge/01_protocolos_operativos_cuas.md" in uris

    res_read = isolated_client.post(
        "/api/v1/agent/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "resources/read",
            "params": {"uri": "aeroguard://knowledge/01_protocolos_operativos_cuas.md"},
        },
        headers=ANALYST_AUTH,
    )
    assert res_read.status_code == 200
    assert "C-UAS" in res_read.json()["result"]["contents"][0]["text"]

    # Path traversal debe fallar
    bad_read = isolated_client.post(
        "/api/v1/agent/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "resources/read",
            "params": {"uri": "aeroguard://knowledge/../.env"},
        },
        headers=ANALYST_AUTH,
    )
    assert "error" in bad_read.json()

    # Prompts: list + get
    pr_list = isolated_client.post(
        "/api/v1/agent/mcp",
        json={"jsonrpc": "2.0", "id": 5, "method": "prompts/list", "params": {}},
        headers=ANALYST_AUTH,
    )
    assert pr_list.status_code == 200
    prompt_names = [p["name"] for p in pr_list.json()["result"]["prompts"]]
    assert {"triage_critical_intrusion", "shift_briefing", "false_positive_audit"}.issubset(prompt_names)

    pr_get = isolated_client.post(
        "/api/v1/agent/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "prompts/get",
            "params": {
                "name": "triage_critical_intrusion",
                "arguments": {"drone_id": "UAV-MCP-1", "distance_m": "60", "altitude_m": "170"},
            },
        },
        headers=ANALYST_AUTH,
    )
    assert pr_get.status_code == 200
    assert "UAV-MCP-1" in pr_get.json()["result"]["messages"][0]["content"]["text"]

    # Tool action via MCP con RBAC: analyst/operator bloqueados en zones:write, admin permitido
    mcp_forb = isolated_client.post(
        "/api/v1/agent/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "create_temp_geofence", "arguments": {"latitude": 7.12, "longitude": -73.12}},
        },
        headers=OPERATOR_AUTH,
    )
    assert "error" in mcp_forb.json()

    mcp_ok = isolated_client.post(
        "/api/v1/agent/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "create_temp_geofence", "arguments": {"latitude": 7.12, "longitude": -73.12, "name": "MCP Zone"}},
        },
        headers=ADMIN_AUTH,
    )
    assert mcp_ok.status_code == 200
    assert mcp_ok.json()["result"]["content"][0]["json"]["proposed"] is True


def test_agent_eval_suite_endpoints_and_score(isolated_client: TestClient):
    # Analista no tiene alerts:write para disparar la evaluación
    forb = isolated_client.post("/api/v1/agent/eval/run", headers=ANALYST_AUTH)
    assert forb.status_code == 403

    # Operador sí puede disparar evaluación aislada LLMOps de 28 casos
    res = isolated_client.post("/api/v1/agent/eval/run", headers=OPERATOR_AUTH)
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["total"] == 28
    assert data["score_pct"] >= 95.0
    assert data["status"] == "passed"
    assert {
        "tool_calling_loop",
        "rag_grounding",
        "memory_short_long",
        "security_guardrails",
        "rbac_and_hitl",
        "mcp_and_zero_hallucination",
        "real_db_grounding",
        "operational_autonomy",
        "production_hardening",
    }.issubset(data["categories"].keys())

    # Analista puede consultar el último reporte cacheado/persistido
    latest = isolated_client.get("/api/v1/agent/eval/latest", headers=ANALYST_AUTH)
    assert latest.status_code == 200
    assert latest.json()["data"]["total"] == 28
    assert latest.json()["data"]["score_pct"] >= 95.0


def test_free_multi_provider_auto_failover_openrouter_and_gemini(isolated_client: TestClient):
    import json as pyjson

    # Caso A: LLM_PROVIDER="auto" -> OpenRouter falla (503) y hace failover transparente a Gemini
    auto_calls: list[tuple[str, dict, dict]] = []
    gem_step = {"n": 0}

    async def fake_post_auto(self, url, json=None, headers=None, **kwargs):  # noqa: A002
        auto_calls.append((str(url), dict(json or {}), dict(headers or {})))
        req = httpx.Request("POST", url)
        if "openrouter.ai" in str(url):
            return httpx.Response(503, json={"error": {"message": "rate_limit"}}, request=req)

        gem_step["n"] += 1
        if gem_step["n"] == 1:
            body = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_gem_1",
                                    "type": "function",
                                    "function": {"name": "get_incursion_forecast", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ],
                "usage": {"total_tokens": 90},
            }
        else:
            final_json = {
                "summary": "Pronóstico ARIMA evaluado vía Gemini gratuito tras failover automático desde OpenRouter.",
                "recommended_action": "MONITOREAR",
                "priority": "NORMAL",
                "confidence_note": "Respaldado por get_incursion_forecast.",
                "citations": [],
            }
            body = {
                "choices": [{"message": {"role": "assistant", "content": pyjson.dumps(final_json, ensure_ascii=False)}}],
                "usage": {"total_tokens": 75},
            }
        return httpx.Response(200, json=body, request=req)

    with (
        patch.object(settings, "LLM_PROVIDER", "auto"),
        patch.object(settings, "OPENROUTER_API_KEY", "or-test-key"),
        patch.object(settings, "GEMINI_API_KEY", "gem-test-key"),
        patch.object(settings, "DEEPSEEK_API_KEY", ""),
        patch.object(httpx.AsyncClient, "post", new=fake_post_auto),
    ):
        res_auto = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": "Consulta pronóstico ARIMA con failover gratuito"},
            headers=OPERATOR_AUTH,
        )

    assert res_auto.status_code == 200
    d_auto = res_auto.json()["data"]
    assert d_auto["status"] == "completed"
    assert d_auto["provider"] == "gemini"
    assert "get_incursion_forecast" in d_auto["tools_called"]
    assert any("openrouter.ai" in u for u, _, _ in auto_calls)
    gem_first_body = next(b for u, b, _ in auto_calls if "generativelanguage.googleapis.com" in u)
    assert "tools" in gem_first_body
    assert "response_format" not in gem_first_body

    # Caso B: LLM_PROVIDER="openrouter" directo envía headers de OpenRouter y usa openrouter/free
    or_calls: list[tuple[str, dict, dict]] = []

    async def fake_post_or(self, url, json=None, headers=None, **kwargs):  # noqa: A002
        or_calls.append((str(url), dict(json or {}), dict(headers or {})))
        req = httpx.Request("POST", url)
        ctx = pyjson.loads(((json or {}).get("messages") or [{}, {}])[1].get("content") or "{}")
        ctx_cites = [c["doc_id"] for c in (ctx.get("rag_citations") or [])[:1] if c.get("doc_id")]
        final_json = {
            "summary": "Protocolo C-UAS verificado mediante OpenRouter tier gratuito.",
            "recommended_action": "VERIFICAR_DETECCION",
            "priority": "MEDIUM",
            "confidence_note": "Respaldo documental C-UAS.",
            "citations": ctx_cites,
        }
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": pyjson.dumps(final_json, ensure_ascii=False)}}]},
            request=req,
        )

    with (
        patch.object(settings, "LLM_PROVIDER", "openrouter"),
        patch.object(settings, "OPENROUTER_API_KEY", "or-test-key"),
        patch.object(httpx.AsyncClient, "post", new=fake_post_or),
    ):
        res_or = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": "Resume la regla de 120 m en OpenRouter"},
            headers=ANALYST_AUTH,
        )

    assert res_or.status_code == 200
    d_or = res_or.json()["data"]
    assert d_or["provider"] == "openrouter"
    assert d_or["status"] == "completed"
    assert len(or_calls) == 1
    assert "openrouter.ai" in or_calls[0][0]
    assert or_calls[0][2].get("X-Title") == "AeroGuard C-UAS"
    assert "tools" in or_calls[0][1]
    assert "response_format" not in or_calls[0][1]
