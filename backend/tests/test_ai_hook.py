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
    detector, note = load_detector(str(tmp_path))            # valid meta, missing model.joblib
    assert detector.info["name"] == "robust-z-baseline" and "cannot read model" in note


def test_validate_meta_rejects_mismatches():
    validate_meta(good_meta())
    with pytest.raises(ModelLoadError):
        validate_meta({k: v for k, v in good_meta().items() if k != "threshold"})
    with pytest.raises(ModelLoadError):
        validate_meta(good_meta(feature_names=["made_up_feature"]))
    with pytest.raises(ModelLoadError):
        validate_meta(good_meta(feature_names=[]))
    with pytest.raises(ModelLoadError):
        validate_meta(good_meta(feature_schema_version=FEATURE_SCHEMA_VERSION + 1))


def test_trained_iforest_fixture_loads_scores_and_rejects_mismatch(tmp_path, monkeypatch):
    import importlib
    import joblib
    import numpy as np
    import pandas as pd
    from ml.train_iforest import MODEL_FEATURES, train_from_dataframe

    # Verify importing the model package never invokes joblib.load at import time.
    called = []
    orig_load = joblib.load
    monkeypatch.setattr(joblib, "load", lambda *a, **kw: called.append(a))
    import ml.models.iforest_v2 as pkg
    importlib.reload(pkg)
    assert called == []
    monkeypatch.setattr(joblib, "load", orig_load)

    rng = np.random.default_rng(7)
    rows = []
    for split, fid, count in [("train", "f-tr", 40), ("val", "f-val", 20)]:
        for i in range(count):
            row = {
                "flight_id": fid,
                "t_end": float(10 + 5 * i),
                "split": split,
                "source": "fixture",
                "flight_kind": "normal",
                "battery_cells": 3,
                "is_anomalous": 0,
                "fault_severity": 0.0,
                "n_samples": 10.0,
                "cell_voltage_mean": float(3.85 + rng.normal(0, 0.03)),
                "cell_voltage_min": float(3.82 + rng.normal(0, 0.03)),
                "cell_voltage_slope_per_min": float(-0.02 + rng.normal(0, 0.01)),
                "battery_current_mean": float(15.0 + rng.normal(0, 1.0)),
                "battery_current_std": float(0.4 + abs(rng.normal(0, 0.1))),
                "vibration_g": float(0.12 + abs(rng.normal(0, 0.02))),
                "vibration_axis_max_g": float(0.09 + abs(rng.normal(0, 0.02))),
                "ground_speed_mean": float(6.0 + rng.normal(0, 0.5)),
                "ground_speed_std": float(0.5 + abs(rng.normal(0, 0.1))),
                "vertical_speed_mean": float(rng.normal(0, 0.1)),
                "phase_code": 3.0,
                "valid_battery": 1.0,
                "valid_imu": 1.0,
                "valid_motors": 0.0,
                "valid_signal": 0.0,
                "valid_gps": 0.0,
                "valid_temperature": 0.0,
            }
            for f in MODEL_FEATURES:
                row.setdefault(f, float("nan"))
            rows.append(row)

    df = pd.DataFrame(rows)
    model_dir = tmp_path / "iforest_fixture"
    meta = train_from_dataframe(df, out_dir=model_dir, seed=1, n_estimators=50, trained_on="fixture")
    assert meta["feature_schema_version"] == FEATURE_SCHEMA_VERSION

    detector, note = load_detector(str(model_dir))
    assert note is None
    assert detector.info["name"] == "iforest-v2"

    normal_feats = {f: rows[0][f] for f in FEATURE_NAMES}
    res_norm = detector.score(normal_feats)
    assert res_norm["ready"] is True
    assert 0.0 <= res_norm["score"] <= 1.0
    assert isinstance(res_norm["top"], list) and len(res_norm["top"]) <= 3

    extreme_feats = dict(normal_feats)
    extreme_feats["vibration_g"] = 2.5
    extreme_feats["cell_voltage_mean"] = 2.8
    res_anom = detector.score(extreme_feats)
    assert res_anom["ready"] is True
    assert res_anom["score"] > res_norm["score"]

    # Works inside AIService without warming up
    ai = AIService(cells=3, detector=detector, push_hz=5.0)
    blocks = run_scenario("normal", seconds=20, service=ai)
    assert blocks[-1]["status"] == "ok" and blocks[-1]["model"]["name"] == "iforest-v2"

    # Reject mismatched feature list or schema version
    bad_feat_dir = tmp_path / "bad_feat"
    bad_feat_dir.mkdir()
    (bad_feat_dir / "model.joblib").write_bytes((model_dir / "model.joblib").read_bytes())
    (bad_feat_dir / "model_meta.json").write_text(
        json.dumps({**meta, "feature_names": ["nonexistent_feature"]})
    )
    fallback_det, fallback_note = load_detector(str(bad_feat_dir))
    assert fallback_det.info["name"] == "robust-z-baseline"
    assert "unknown features" in fallback_note

    bad_ver_dir = tmp_path / "bad_ver"
    bad_ver_dir.mkdir()
    (bad_ver_dir / "model.joblib").write_bytes((model_dir / "model.joblib").read_bytes())
    (bad_ver_dir / "model_meta.json").write_text(
        json.dumps({**meta, "feature_schema_version": FEATURE_SCHEMA_VERSION + 99})
    )
    fallback_det2, fallback_note2 = load_detector(str(bad_ver_dir))
    assert fallback_det2.info["name"] == "robust-z-baseline"
    assert "feature schema" in fallback_note2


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
