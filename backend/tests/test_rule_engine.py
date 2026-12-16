import random

from app.services.health.vibration import G, VibrationEstimator
from app.services.rule_engine import IDHTMRuleEngine


def status_at(voltage: float) -> str:
    return IDHTMRuleEngine(cells=3).evaluate_battery_state(voltage)["status"]


def test_battery_bands_have_no_gaps():
    # These two voltages used to fall through every branch ("STABLE").
    assert status_at(11.05) == "WARNING"
    assert status_at(10.65) == "CRITICAL"
    assert status_at(11.40) == "NORMAL"
    assert status_at(10.30) == "CRITICAL"
    assert status_at(10.10) == "EMERGENCY"


def test_battery_bands_scale_with_cell_count():
    six_s = IDHTMRuleEngine(cells=6)
    assert six_s.evaluate_battery_state(23.8)["status"] == "NORMAL"      # 3.97 V/cell
    assert IDHTMRuleEngine(cells=6).evaluate_battery_state(21.0)["status"] == "CRITICAL"


def test_gravity_alone_is_not_vibration():
    est = VibrationEstimator()
    values = [est.update(0, 0, G) for _ in range(30)]
    assert values[-1] < 1e-9


def test_tilted_but_steady_aircraft_is_not_vibration():
    est = VibrationEstimator()
    last = None
    for _ in range(30):
        last = est.update(G * 0.3, 0, G * 0.95)   # tilted, constant
    assert last < 1e-6


def test_real_vibration_is_detected():
    rng = random.Random(0)
    engine = IDHTMRuleEngine()
    result = None
    for _ in range(60):
        result = engine.evaluate_motor_health(
            rng.gauss(0, 1.0 * G), rng.gauss(0, 1.0 * G), G + rng.gauss(0, 1.0 * G)
        )
    assert result["vibration_alert"] is True


def test_warmup_reports_insufficient_data():
    r = IDHTMRuleEngine().evaluate_motor_health(0, 0, G)
    assert r["risk"] == "Insufficient data" and r["rms_value"] is None


def test_missing_axis_returns_none():
    assert VibrationEstimator().update(None, 0, G) is None
