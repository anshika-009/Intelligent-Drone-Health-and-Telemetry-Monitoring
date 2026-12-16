"""API tests that run without Postgres, MAVLink hardware or Clerk."""

import time

import pytest
from fastapi.testclient import TestClient

import app.main as m


@pytest.fixture
def client(monkeypatch):
    store: list[dict] = []

    def fake_create(user_id, data):
        item = {"id": f"MNT-{len(store) + 1:03d}", "status": "Pending", **data}
        store.append(item)
        return item

    def fake_update(user_id, item_id, changes):
        for item in store:
            if item["id"] == item_id:
                item.update(changes)
                return item
        return None

    monkeypatch.setattr(m, "initialize", lambda: None)
    monkeypatch.setattr(m, "close_open_flights", lambda: None)
    monkeypatch.setattr(m, "list_maintenance", lambda user_id: list(store))
    monkeypatch.setattr(m, "create_maintenance", fake_create)
    monkeypatch.setattr(m, "update_maintenance", fake_update)
    m.app.dependency_overrides[m.get_current_user] = lambda: "user_test"

    with TestClient(m.app) as c:
        yield c

    m.app.dependency_overrides.clear()
    m.latest_telemetry_state.clear()
    m._pipeline_should_run = False


def wait_for_telemetry(timeout: float = 5.0) -> None:
    m._pipeline_should_run = True
    deadline = time.time() + timeout
    while not m.latest_telemetry_state and time.time() < deadline:
        time.sleep(0.05)
    assert m.latest_telemetry_state, "simulator produced no telemetry"


def test_boots_in_simulator_mode_without_telemetry_pipeline(client):
    assert isinstance(m.pipeline_runner, m.ScenarioSource)
    assert client.get("/api/healthcheck").status_code == 200


def test_protected_endpoints_require_auth(client):
    m.app.dependency_overrides.clear()        # drop the fake login
    for path in ["/api/alerts", "/api/health", "/api/maintenance",
                 "/api/reports", "/api/connections", "/api/telemetry/latest",
                 "/api/telemetry/scenarios"]:
        assert client.get(path).status_code == 401, path
    assert client.get("/api/healthcheck").status_code == 200   # stays public


def test_scenarios_list_and_apply(client):
    ids = {s["id"] for s in client.get("/api/telemetry/scenarios").json()}
    assert {"normal", "low_battery", "gps_loss", "signal_degradation",
            "motor_vibration", "multi_fault"} <= ids

    ok = client.post("/api/telemetry/scenario", json={"scenario": "low_battery"})
    assert ok.status_code == 200 and ok.json()["status"] == "applied"
    assert m.pipeline_runner.scenario == "low_battery"
    assert client.post("/api/telemetry/scenario", json={"scenario": "bogus"}).status_code == 404


def test_telemetry_health_and_alerts_flow(client):
    client.post("/api/telemetry/scenario", json={"scenario": "normal"})
    wait_for_telemetry()
    telemetry = client.get("/api/telemetry/latest").json()
    assert telemetry["source"] == "simulator"
    health = client.get("/api/health").json()
    assert 0 <= health["score"] <= 100 and health["scenario"] == "normal"
    assert set(health["components"]) >= {"battery", "motors", "gps", "sensors", "communication"}
    assert isinstance(client.get("/api/alerts").json(), list)


def test_fault_scenario_raises_rule_alerts(client):
    client.post("/api/telemetry/scenario", json={"scenario": "multi_fault"})
    m.pipeline_runner.speed = 200.0          # compress ~100 s of flight
    wait_for_telemetry()
    deadline = time.time() + 5
    while time.time() < deadline and not client.get("/api/alerts").json():
        time.sleep(0.1)
    ids = {a["id"] for a in client.get("/api/alerts").json()}
    assert ids, "multi_fault produced no alerts"


def test_maintenance_crud_and_validation(client):
    created = client.post("/api/maintenance", json={
        "component": "Motor 2", "issue": "Bearing wear", "severity": "High"})
    assert created.status_code == 201
    item_id = created.json()["id"]
    assert client.patch(f"/api/maintenance/{item_id}", json={"status": "Completed"}).json()["status"] == "Completed"
    assert client.patch("/api/maintenance/MNT-999", json={"status": "Completed"}).status_code == 404
    assert client.post("/api/maintenance", json={"component": "x", "issue": "y", "severity": "Extreme"}).status_code == 422
    assert len(client.get("/api/maintenance").json()) == 1


def test_websocket_streams_telemetry_health_and_alerts(client, monkeypatch):
    async def fake_ws_auth(websocket):
        return "user_test"

    monkeypatch.setattr(m, "get_current_user_ws", fake_ws_auth)
    wait_for_telemetry()
    with client.websocket_connect("/ws/telemetry") as socket:
        payload = socket.receive_json()
    assert payload["telemetry"]["drone_id"] == "DRONE-01"
    assert "health_score" in payload["telemetry"]
    assert isinstance(payload["alerts"], list)
