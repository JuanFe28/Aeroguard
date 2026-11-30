"""Pruebas de arquitectura multi-agente (Agente 1 Centinela <-> Agente 2 Comandante)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.security import create_access_token
from app.services.agent_rag_service import agent_rag_service

ADMIN_AUTH = {"Authorization": "Bearer " + create_access_token({"sub": "admin", "role": "admin"})}
OPERATOR_AUTH = {"Authorization": "Bearer " + create_access_token({"sub": "operador", "role": "operator"})}
ANALYST_AUTH = {"Authorization": "Bearer " + create_access_token({"sub": "analista", "role": "analyst"})}


def _isolated_rag_reset():
    agent_rag_service.reset_client(":memory:")


def test_sentinel_auto_dismisses_bird_noise_zero_tokens(isolated_client: TestClient, monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deterministic")
    _isolated_rag_reset()
    try:
        res = isolated_client.post(
            "/api/v1/agent/team/demo-flow",
            json={"scenario": "noise_bird"},
            headers=OPERATOR_AUTH,
        )
        assert res.status_code == 200
        data = res.json()["data"]
        assert data["scenario"] == "noise_bird"

        ev = data["event"]
        assert ev["decision"] == "auto_dismissed_noise"
        assert ev["threat_level"] == "LOW"
        assert ev["handoff_triggered"] is False
        assert ev["commander_trace_id"] is None
        assert ev["commander_session_id"] is None
        assert ev["latency_ms"] >= 0.0
        assert ev["goals_summary"]["noise_alerts_resolved"] >= 1
        assert data["commander_response"] is None
        assert len(data["goals_status"]) == 4

        events_res = isolated_client.get("/api/v1/agent/sentinel/events?limit=25", headers=ANALYST_AUTH)
        assert events_res.status_code == 200
        event_ids = [item["id"] for item in events_res.json()["data"]]
        assert ev["id"] in event_ids
    finally:
        isolated_client.post("/api/v1/simulation/reset", headers=OPERATOR_AUTH)
        agent_rag_service.reset_client(None)


def test_bidirectional_handoff_sentinel_to_commander_and_reverse_goal_check(
    isolated_client: TestClient, monkeypatch
):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deterministic")
    _isolated_rag_reset()
    try:
        # 1. Flujo directo Agente 1 -> Agente 2 (Handoff por violación crítica)
        demo_res = isolated_client.post(
            "/api/v1/agent/team/demo-flow",
            json={"scenario": "critical_handoff"},
            headers=ADMIN_AUTH,
        )
        assert demo_res.status_code == 200
        demo_data = demo_res.json()["data"]
        ev = demo_data["event"]
        assert ev["decision"] == "escalated_to_commander"
        assert ev["threat_level"] in {"HIGH", "CRITICAL"}
        assert ev["handoff_triggered"] is True
        assert ev["commander_trace_id"]
        assert ev["commander_session_id"]

        cmd = demo_data["commander_response"]
        assert isinstance(cmd, dict)
        assert cmd["handoff"]["direction"] == "sentinel_to_commander"
        assert cmd["handoff"]["from_agent"] == "Agente 1 · Centinela"
        assert cmd["handoff"]["to_agent"] == "Agente 2 · Comandante"
        assert cmd["handoff"]["sentinel_event_id"] == ev["id"]
        span_names = [sp["span"] for sp in cmd["telemetry_trace"]["spans"]]
        assert "handoff:sentinel->commander" in span_names

        # 2. Flujo inverso Agente 2 -> Agente 1 (Comandante invoca evaluate_goal_agent)
        rev_res = isolated_client.post(
            "/api/v1/agent/query",
            json={
                "query": "Evalúa las 4 metas tácticas de la telemetría reportada para confirmar el nivel de riesgo.",
                "telemetry": {
                    "drone_id": "UAV-REV-CHECK-01",
                    "altitude_m": 165.0,
                    "speed_ms": 22.0,
                    "distance_to_zone_m": 55.0,
                    "ai_confidence": 0.91,
                    "drone_class": "quadcopter",
                    "flight_pattern": "Directo",
                },
                "zone": {"name": "Aeropuerto Palonegro", "max_allowed_altitude_m": 120.0},
                "dispatch_event": False,
            },
            headers=OPERATOR_AUTH,
        )
        assert rev_res.status_code == 200
        rev_data = rev_res.json()["data"]
        assert "evaluate_goal_agent" in rev_data["tools_called"]
        assert rev_data["handoff"]["direction"] == "commander_to_sentinel"
        assert rev_data["handoff"]["to_agent"] == "Agente 1 · Centinela"
        goal_spans = [
            sp for sp in rev_data["telemetry_trace"]["spans"] if sp["span"] == "tool:evaluate_goal_agent"
        ]
        assert goal_spans
        assert "Agente 1 (Centinela) consultado" in goal_spans[0]["detail"]

        # 3. Resumen del equipo refleja ambos agentes conectados y aclara rol de n8n
        ov_res = isolated_client.get("/api/v1/agent/team/overview", headers=ANALYST_AUTH)
        assert ov_res.status_code == 200
        ov = ov_res.json()["data"]
        assert ov["agents_count"] == 2
        assert ov["agent_1_sentinel"]["route_hash"] == "#/agent?tab=sentinel"
        assert ov["agent_2_commander"]["route_hash"] == "#/agent?tab=commander"
        assert ov["agent_2_commander"]["tools_count"] == 19
        assert ov["connection"]["sentinel_to_commander_count"] >= 1
        assert ov["connection"]["commander_to_sentinel_count"] >= 1
        assert ov["connection"]["route_hash"] == "#/agent?tab=handoffs"
        assert ov["support_orchestrator"]["name"] == "n8n SOAR + RabbitMQ"
        assert "no es un tercer agente" in ov["support_orchestrator"]["role"].lower()
    finally:
        isolated_client.post("/api/v1/simulation/reset", headers=OPERATOR_AUTH)
        agent_rag_service.reset_client(None)


def test_kill_switch_blocks_sentinel_handoff_and_auto_mode_rbac_pause(
    isolated_client: TestClient, monkeypatch
):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deterministic")
    _isolated_rag_reset()
    try:
        # 1. Kill Switch activo congela el Handoff hacia Agente 2
        ks_on = isolated_client.put(
            "/api/v1/agent/kill-switch",
            json={"active": True, "reason": "Bloqueo de prueba multi-agente"},
            headers=ADMIN_AUTH,
        )
        assert ks_on.status_code == 200

        eval_ks = isolated_client.post(
            "/api/v1/agent/sentinel/evaluate",
            json={
                "telemetry": {
                    "drone_id": "UAV-KS-SENTINEL",
                    "altitude_m": 190.0,
                    "speed_ms": 27.0,
                    "distance_to_zone_m": 18.0,
                    "ai_confidence": 0.95,
                    "drone_class": "diy_custom",
                    "flight_pattern": "Directo",
                },
                "trigger_handoff": True,
            },
            headers=ADMIN_AUTH,
        )
        assert eval_ks.status_code == 200
        ks_data = eval_ks.json()["data"]
        assert ks_data["event"]["decision"] == "escalated_to_commander"
        assert ks_data["handoff_blocked_by_kill_switch"] is True
        assert ks_data["event"]["handoff_triggered"] is False
        assert ks_data["commander_response"] is None

        # Desactivar Kill Switch para probar auto-mode de Centinela
        ks_off = isolated_client.put(
            "/api/v1/agent/kill-switch",
            json={"active": False, "reason": "Normalizado"},
            headers=ADMIN_AUTH,
        )
        assert ks_off.status_code == 200

        # 2. RBAC en PUT /sentinel/auto-mode (analista 403, operador/admin 200)
        analyst_toggle = isolated_client.put(
            "/api/v1/agent/sentinel/auto-mode",
            json={"enabled": False},
            headers=ANALYST_AUTH,
        )
        assert analyst_toggle.status_code == 403

        pause_res = isolated_client.put(
            "/api/v1/agent/sentinel/auto-mode",
            json={"enabled": False},
            headers=OPERATOR_AUTH,
        )
        assert pause_res.status_code == 200
        assert pause_res.json()["data"]["enabled"] is False

        before_events = len(
            isolated_client.get("/api/v1/agent/sentinel/events?limit=100", headers=ANALYST_AUTH).json()["data"]
        )
        det_res = isolated_client.post(
            "/api/v1/detections",
            json={
                "latitude": 7.1255,
                "longitude": -73.1195,
                "altitude": 60.0,
                "speed": 18.0,
                "heading": 120.0,
                "threat_level": "low",
                "is_drone": False,
                "ai_confidence": 0.42,
            },
            headers=OPERATOR_AUTH,
        )
        assert det_res.status_code == 201

        after_events = len(
            isolated_client.get("/api/v1/agent/sentinel/events?limit=100", headers=ANALYST_AUTH).json()["data"]
        )
        assert after_events == before_events

        resume_res = isolated_client.put(
            "/api/v1/agent/sentinel/auto-mode",
            json={"enabled": True},
            headers=OPERATOR_AUTH,
        )
        assert resume_res.status_code == 200
        assert resume_res.json()["data"]["enabled"] is True
    finally:
        isolated_client.put("/api/v1/agent/kill-switch", json={"active": False}, headers=ADMIN_AUTH)
        isolated_client.put("/api/v1/agent/sentinel/auto-mode", json={"enabled": True}, headers=ADMIN_AUTH)
        isolated_client.put("/api/v1/agent/autonomy", json={"mode": "supervised"}, headers=ADMIN_AUTH)
        isolated_client.post("/api/v1/simulation/reset", headers=OPERATOR_AUTH)
        agent_rag_service.reset_client(None)


def test_sentinel_evaluate_validation_and_detection_id_lookup(
    isolated_client: TestClient, monkeypatch
):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deterministic")
    _isolated_rag_reset()
    try:
        # 1. Payload vacío -> 422
        empty_res = isolated_client.post("/api/v1/agent/sentinel/evaluate", json={}, headers=OPERATOR_AUTH)
        assert empty_res.status_code == 422

        # 2. detection_id inexistente -> 404
        missing_res = isolated_client.post(
            "/api/v1/agent/sentinel/evaluate",
            json={"detection_id": "00000000-0000-0000-0000-000000000099", "trigger_handoff": False},
            headers=OPERATOR_AUTH,
        )
        assert missing_res.status_code == 404

        # 3. detection_id existente -> 200
        isolated_client.post("/api/v1/simulation/bootstrap", headers=ADMIN_AUTH)
        det_create = isolated_client.post(
            "/api/v1/detections",
            json={
                "latitude": 7.1251,
                "longitude": -73.1191,
                "altitude": 48.0,
                "speed": 14.0,
                "heading": 45.0,
                "threat_level": "low",
                "is_drone": False,
                "ai_confidence": 0.41,
            },
            headers=OPERATOR_AUTH,
        )
        assert det_create.status_code == 201
        det_id = det_create.json()["id"]

        ok_res = isolated_client.post(
            "/api/v1/agent/sentinel/evaluate",
            json={"detection_id": det_id, "trigger_handoff": False},
            headers=OPERATOR_AUTH,
        )
        assert ok_res.status_code == 200
        ok_data = ok_res.json()["data"]
        assert ok_data["event"]["detection_id"] == det_id
        assert len(ok_data["goals_status"]) == 4
    finally:
        isolated_client.post("/api/v1/simulation/reset", headers=OPERATOR_AUTH)
        agent_rag_service.reset_client(None)
