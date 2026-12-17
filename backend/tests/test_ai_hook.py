"""AI hook: detector behaviour, service guardrails, model-metadata checks,
prediction logging and the API/WebSocket contract. No Postgres, no model."""

import json
import time

import pytest
from fastapi.testclient import TestClient

import app.main as m
from app.database import session
from app.services.ai import AIService, RobustZDetector, load_detector
from app.services.ai.registry import ModelLoadError, validate_meta
from app.services.telemetry.scenario_source import ScenarioSource
from ml.features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION


def run_scenario(scenario, seed=1, seconds=300, service=None):
    """Feed a simulated flight (5 Hz samples, 1 Hz inference); return blocks."""
    src = ScenarioSource(scenario=scenario, seed=seed, sample_hz=5.0, speed=1.0)
    ai = service or AIService(cells=3, push_hz=5.0)
    blocks, t = [], 0.0
    for i in range(int(seconds * 5)):
        t += 0.2
        ai.observe(src.step(0.2), t)
        if i % 5 == 4:
            blocks.append(ai.infer(t))
    return blocks


def ok_scores(blocks):
    return [b["score"] for b in blocks if b["status"] == "ok"]


# ---------------------------------------------------------------- detector
def test_normal_flight_never_reaches_anomaly_level():
    for seed in (1, 2, 3):
        scores = ok_scores(run_scenario("normal", seed))
        assert scores, "detector never became ready"
        assert max(scores) < 0.7
        assert sum(s >= 0.4 for s in scores) / len(scores) < 0.10


@pytest.mark.parametrize("scenario", [
    "low_battery", "gps_loss", "signal_degradation", "motor_vibration", "multi_fault"])
def test_fault_scenarios_are_flagged(scenario):
    """On the simulator only: shows the plumbing works, not field accuracy."""
    scores = ok_scores(run_scenario(scenario))
    assert sum(s >= 0.4 for s in scores) / len(scores) > 0.5


def test_top_features_name_the_cause():
    block = run_scenario("motor_vibration")[-1]
    assert block["status"] == "ok" and block["level"] == "anomaly"
    assert block["top_features"][0]["feature"] == "vibration_g"
    assert block["top_features"][0]["z"] > 5


def test_baseline_declares_it_is_not_a_trained_model():
    info = RobustZDetector().info
    assert "not a trained model" in info["kind"]
    assert info["limits"]


# ----------------------------------------------------------------- service
def test_service_warms_up_then_scores():
    blocks = run_scenario("normal", seconds=60)
    assert blocks[0]["status"] == "warming_up"
    assert blocks[0]["fallback_to_rules"] is True
    assert blocks[-1]["status"] == "ok" and blocks[-1]["fallback_to_rules"] is False
    assert blocks[-1]["mode"] == "shadow"


def test_stale_input_falls_back_to_rules():
    ai = AIService(cells=3, push_hz=5.0)
    run_scenario("normal", seconds=60, service=ai)
    block = ai.infer(60.0 + 10.0)          # 10 s without a sample
    assert block["status"] == "stale"
    assert block["fallback_to_rules"] is True and block["score"] is None


def test_detector_exception_never_escapes():
    class Broken:
        info = {"name": "broken", "version": "0"}

        def reset(self):
            pass

        def score(self, feats):
            raise RuntimeError("boom")

    ai = AIService(cells=3, detector=Broken(), push_hz=5.0)
    blocks = run_scenario("normal", seconds=30, service=ai)
    assert blocks[-1]["status"] == "error"
    assert "boom" in blocks[-1]["error"]
    assert blocks[-1]["fallback_to_rules"] is True


def test_disabled_mode_and_reset():
    off = AIService(cells=3, mode="off")
    off.observe({"battery_voltage": 12.0}, 1.0)
    assert off.infer(2.0)["status"] == "disabled"

    ai = AIService(cells=3, push_hz=5.0)
    run_scenario("normal", seconds=60, service=ai)
    assert ai.recent()
    ai.reset()
    assert ai.snapshot()["status"] == "no_data" and ai.recent() == []


# ---------------------------------------------------------------- registry
def good_meta(**over):
    meta = {"feature_names": FEATURE_NAMES[1:5],
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "sklearn_version": "1.9.0", "threshold": 0.6,
            "trained_on": "KIOS (test)"}
    meta.update(over)
    return meta


def test_no_model_dir_uses_baseline_silently():
    detector, note = load_detector(None)
    assert detector.info["name"] == "robust-z-baseline" and note is None


def test_bad_or_unusable_models_fall_back_with_a_reason(tmp_path):
    detector, note = load_detector(str(tmp_path))            # no metadata file
    assert detector.info["name"] == "robust-z-baseline" and "cannot read" in note

    (tmp_path / "model_meta.json").write_text(json.dumps(good_meta(feature_schema_version=999)))
    assert "feature schema" in load_detector(str(tmp_path))[1]

    (tmp_path / "model_meta.json").write_text("{not json")
    assert load_detector(str(tmp_path))[0].info["name"] == "robust-z-baseline"

    (tmp_path / "model_meta.json").write_text(json.dumps(good_meta()))
    detector, note = load_detector(str(tmp_path))            # valid meta, no loader yet
    assert detector.info["name"] == "robust-z-baseline" and "not implemented" in note


def test_validate_meta_rejects_mismatches():
    validate_meta(good_meta())
    with pytest.raises(ModelLoadError):
        validate_meta({k: v for k, v in good_meta().items() if k != "threshold"})
    with pytest.raises(ModelLoadError):
        validate_meta(good_meta(feature_names=["made_up_feature"]))


# ---------------------------------------------------------------------- DB
@pytest.fixture
def recorded(monkeypatch):
    calls = []
    monkeypatch.setattr(session, "_run",
                        lambda sql, params=(), fetch=None: calls.append((" ".join(sql.split()), params)))
    return calls


def test_prediction_insert_matches_its_columns(recorded):
    ai = AIService(cells=3, push_hz=5.0)
    block = run_scenario("motor_vibration", seconds=120, service=ai)[-1]
    session.log_ai_prediction(7, block)
    sql, params = recorded[0]
    assert sql.count("%s") == len(params) == 8
    assert params[0] == 7 and params[1] == "shadow" and params[2] == "robust-z-baseline"
    assert params[4] == "ok" and params[6] == "anomaly"
    assert params[7].obj[0]["feature"] == "vibration_g"


def test_initialize_creates_prediction_table(recorded):
    session.initialize()
    assert any("CREATE TABLE IF NOT EXISTS ai_predictions" in sql for sql, _ in recorded)


# --------------------------------------------------------------- API / WS
@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(m, "initialize", lambda: None)
    monkeypatch.setattr(m, "close_open_flights", lambda: None)
    m.app.dependency_overrides[m.get_current_user] = lambda: "user_test"
    with TestClient(m.app) as c:
        yield c
    m.app.dependency_overrides.clear()
    m.latest_telemetry_state.clear()
    m._pipeline_should_run = False


def wait_for(predicate, timeout=8.0):
    m._pipeline_should_run = True
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return False


def test_ai_endpoints_require_auth(client):
    m.app.dependency_overrides.clear()
    assert client.get("/api/ai/status").status_code == 401
    assert client.get("/api/ai/predictions").status_code == 401


def test_status_endpoint_and_websocket_carry_the_ai_block(client, monkeypatch):
    async def fake_ws_auth(websocket):
        return "user_test"

    monkeypatch.setattr(m, "get_current_user_ws", fake_ws_auth)
    assert wait_for(lambda: client.get("/api/ai/status").json()["status"] != "no_data")

    status = client.get("/api/ai/status").json()
    assert status["mode"] == "shadow" and status["model"]["name"] == "robust-z-baseline"
    assert "predictions" in client.get("/api/ai/predictions").json()

    with client.websocket_connect("/ws/telemetry") as socket:
        payload = socket.receive_json()
    assert payload["ai"]["mode"] == "shadow"
    assert {"status", "score", "level", "top_features", "fallback_to_rules"} <= set(payload["ai"])
    # existing contract is untouched
    assert {"telemetry", "health", "alerts", "recommendations"} <= set(payload)


def test_broken_ai_cannot_affect_rules_or_alerts(client):
    class Broken:
        info = {"name": "broken", "version": "0"}

        def reset(self):
            pass

        def score(self, feats):
            raise RuntimeError("model crashed")

    client.post("/api/telemetry/scenario", json={"scenario": "multi_fault"})
    m.ai_service.detector = Broken()
    m.pipeline_runner.speed = 200.0
    assert wait_for(lambda: client.get("/api/ai/status").json()["status"] == "error")
    assert client.get("/api/ai/status").json()["fallback_to_rules"] is True

    # rules and health keep working while the AI is broken
    assert wait_for(lambda: client.get("/api/alerts").json())
    assert 0 <= client.get("/api/health").json()["score"] <= 100
