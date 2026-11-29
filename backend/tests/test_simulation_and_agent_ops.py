"""Pruebas de integración del Simulador Operativo, Autonomía Dual, Cero Alucinación BD y MCP 18 herramientas."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.database import Base
from app.core.security import create_access_token
from app.services.agent_graph_service import agent_graph_service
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
async def test_empty_db_anti_hallucination():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with sessions() as db:
            res = await agent_graph_service.run_query(
                query="Resume las detecciones activas y alertas abiertas del sistema actual.",
                user_id="qa-admin",
                username="qa_admin",
                user_role="admin",
                force_deterministic=True,
                db=db,
            )
            assert res["status"] == "completed"
            assert "list_active_detections" in res["tools_called"]
            assert "list_open_alerts" in res["tools_called"]
            assert res["tool_outputs"]["list_active_detections"]["count"] == 0
            assert res["tool_outputs"]["list_open_alerts"]["count"] == 0
            summary_low = (res["output"]["summary"] or "").lower()
            assert "0 detecciones" in summary_low or "sin datos inventados" in summary_low
            assert "det-" not in summary_low
    finally:
        await engine.dispose()


def test_simulation_lifecycle_and_scenarios(isolated_client: TestClient):
    try:
        # 1. Bootstrap idempotente de 5 zonas + 5 sensores
        b1 = isolated_client.post("/api/v1/simulation/bootstrap", headers=ADMIN_AUTH)
        assert b1.status_code == 200
        d1 = b1.json()["data"]
        assert d1["total_zones"] >= 5
        assert d1["total_sensors"] >= 5

        b2 = isolated_client.post("/api/v1/simulation/bootstrap", headers=ADMIN_AUTH)
        assert b2.status_code == 200
        assert b2.json()["data"]["created_zones"] == 0
        assert b2.json()["data"]["created_sensors"] == 0

        # RBAC: operador no tiene zones:write para bootstrap
        forb = isolated_client.post("/api/v1/simulation/bootstrap", headers=OPERATOR_AUTH)
        assert forb.status_code == 403

        # 2. Inyección de los 4 escenarios tácticos + rechazo 422 en inválido
        bad = isolated_client.post("/api/v1/simulation/scenario/escenario_inexistente", headers=OPERATOR_AUTH)
        assert bad.status_code == 422

        sc_crit = isolated_client.post("/api/v1/simulation/scenario/critical_airport_intrusion", headers=OPERATOR_AUTH)
        assert sc_crit.status_code == 200
        assert len(sc_crit.json()["data"]["detections_created"]) == 1
        assert len(sc_crit.json()["data"]["alerts_created"]) == 1

        sc_bird = isolated_client.post("/api/v1/simulation/scenario/bird_false_positive", headers=OPERATOR_AUTH)
        assert sc_bird.status_code == 200
        assert sc_bird.json()["data"]["detections_created"][0]["is_drone"] is False

        sc_utm = isolated_client.post("/api/v1/simulation/scenario/authorized_utm_flight", headers=OPERATOR_AUTH)
        assert sc_utm.status_code == 200
        assert sc_utm.json()["data"]["detections_created"][0]["threat_level"] == "medium"
        assert sc_utm.json()["data"]["alerts_created"][0]["severity"] == "low"

        sc_wave = isolated_client.post("/api/v1/simulation/scenario/multi_threat_wave", headers=OPERATOR_AUTH)
        assert sc_wave.status_code == 200
        assert len(sc_wave.json()["data"]["detections_created"]) == 3
        assert len(sc_wave.json()["data"]["sensors_updated"]) == 1

        # 3. Stream start + stop + status + reset conservando zonas y sensores base
        st_on = isolated_client.post(
            "/api/v1/simulation/stream/start",
            json={"interval_sec": 5, "max_duration_sec": 60},
            headers=OPERATOR_AUTH,
        )
        assert st_on.status_code == 200
        assert st_on.json()["data"]["running"] is True

        st_off = isolated_client.post("/api/v1/simulation/stream/stop", headers=OPERATOR_AUTH)
        assert st_off.status_code == 200
        assert st_off.json()["data"]["running"] is False

        status_res = isolated_client.get("/api/v1/simulation/status", headers=ANALYST_AUTH)
        assert status_res.status_code == 200
        assert status_res.json()["data"]["counts"]["active_detections"] >= 6

        rst = isolated_client.post("/api/v1/simulation/reset", headers=OPERATOR_AUTH)
        assert rst.status_code == 200
        assert rst.json()["data"]["detections_removed"] >= 6

        post_status = isolated_client.get("/api/v1/simulation/status", headers=ANALYST_AUTH)
        assert post_status.status_code == 200
        assert post_status.json()["data"]["counts"]["zones"] >= 5
        assert post_status.json()["data"]["counts"]["sensors"] >= 5
    finally:
        isolated_client.post("/api/v1/simulation/stream/stop", headers=OPERATOR_AUTH)
        isolated_client.post("/api/v1/simulation/reset", headers=OPERATOR_AUTH)


def test_dual_autonomy_supervised_vs_autonomous_and_ops_actions(isolated_client: TestClient):
    try:
        isolated_client.post("/api/v1/simulation/bootstrap", headers=ADMIN_AUTH)
        sc = isolated_client.post("/api/v1/simulation/scenario/critical_airport_intrusion", headers=OPERATOR_AUTH)
        assert sc.status_code == 200
        det_lat = sc.json()["data"]["detections_created"][0]["latitude"]

        # Verificar RBAC de /agent/autonomy (operador 403, admin 200)
        g_auto = isolated_client.get("/api/v1/agent/autonomy", headers=ANALYST_AUTH)
        assert g_auto.status_code == 200
        assert g_auto.json()["data"]["mode"] == "supervised"

        forb_put = isolated_client.put("/api/v1/agent/autonomy", json={"mode": "autonomous"}, headers=OPERATOR_AUTH)
        assert forb_put.status_code == 403

        # Modo supervisado: create_temp_geofence genera propuesta HITL usando coords reales de BD
        sup_q = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": "Inspecciona la detección crítica activa y propón una geocerca temporal de contención."},
            headers=ADMIN_AUTH,
        )
        assert sup_q.status_code == 200
        sup_data = sup_q.json()["data"]
        assert sup_data["autonomy_mode"] == "supervised"
        assert "inspect_detection_full" in sup_data["tools_called"]
        assert any(p["action_type"] == "create_temp_geofence" for p in sup_data["proposed_actions"])
        geo_prop = next(p for p in sup_data["proposed_actions"] if p["action_type"] == "create_temp_geofence")
        assert abs(float(geo_prop["payload"]["latitude"]) - det_lat) < 0.01

        # Cambiar a modo autónomo total
        put_auto = isolated_client.put("/api/v1/agent/autonomy", json={"mode": "autonomous"}, headers=ADMIN_AUTH)
        assert put_auto.status_code == 200
        assert put_auto.json()["data"]["mode"] == "autonomous"

        zones_before = len(isolated_client.get("/api/v1/zones", headers=ADMIN_AUTH).json())

        auto_q = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": "Analiza la amenaza activa y crea una geocerca temporal inmediata."},
            headers=ADMIN_AUTH,
        )
        assert auto_q.status_code == 200
        auto_data = auto_q.json()["data"]
        assert auto_data["autonomy_mode"] == "autonomous"
        assert len(auto_data["proposed_actions"]) == 0
        assert any(
            e["action_type"] == "create_temp_geofence" and e.get("decided_by") == "agente-autonomo"
            for e in auto_data["executed_actions"]
        )

        zones_after = len(isolated_client.get("/api/v1/zones", headers=ADMIN_AUTH).json())
        assert zones_after == zones_before + 1

        # Resolución de detección + actualización de sensor + creación directa de alerta
        al_create = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": "Crea una alerta operativa high por sobrevuelo confirmado sobre Palonegro."},
            headers=OPERATOR_AUTH,
        )
        assert al_create.status_code == 200
        assert "create_operational_alert" in al_create.json()["data"]["tools_called"]
        assert any(e["action_type"] == "create_operational_alert" for e in al_create.json()["data"]["executed_actions"])

        sen_q = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": "Pon el sensor ACO-BOGOTA-04 en mantenimiento."},
            headers=ADMIN_AUTH,
        )
        assert sen_q.status_code == 200
        assert any(e["action_type"] == "update_sensor_status" for e in sen_q.json()["data"]["executed_actions"])

        res_det = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": "Resuelve la detección activa tras verificación en campo."},
            headers=OPERATOR_AUTH,
        )
        assert res_det.status_code == 200
        assert any(e["action_type"] == "resolve_detection" for e in res_det.json()["data"]["executed_actions"])

        # Herramienta #19: trigger_simulation_scenario + ui_effects
        sim_q = isolated_client.post(
            "/api/v1/agent/query",
            json={"query": "Simula una intrusión de dron en Palonegro para probar el agente."},
            headers=OPERATOR_AUTH,
        )
        assert sim_q.status_code == 200
        sim_data = sim_q.json()["data"]
        assert "trigger_simulation_scenario" in sim_data["tools_called"]
        assert "detections" in sim_data["ui_effects"]["refresh_targets"]
        assert sim_data["ui_effects"]["focus_coords"] is not None
        assert len(sim_data["ui_effects"]["action_proofs"]) >= 1
    finally:
        isolated_client.put("/api/v1/agent/autonomy", json={"mode": "supervised"}, headers=ADMIN_AUTH)
        isolated_client.post("/api/v1/simulation/reset", headers=OPERATOR_AUTH)


def test_mcp_exposes_all_19_operational_tools(isolated_client: TestClient):
    res = isolated_client.post(
        "/api/v1/agent/mcp",
        json={"jsonrpc": "2.0", "id": 99, "method": "tools/list", "params": {}},
        headers=ANALYST_AUTH,
    )
    assert res.status_code == 200
    tools = res.json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert len(names) == 19
    assert {
        "list_active_detections",
        "list_open_alerts",
        "list_sensors_health",
        "inspect_detection_full",
        "create_operational_alert",
        "resolve_detection",
        "update_sensor_status",
        "trigger_simulation_scenario",
    }.issubset(names)
