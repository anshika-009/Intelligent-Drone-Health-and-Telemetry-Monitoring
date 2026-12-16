import pytest

from app.services.telemetry.scenario_source import ScenarioSource, load_scenarios

IDS = {"normal", "low_battery", "gps_loss", "signal_degradation", "motor_vibration", "multi_fault"}


def run(source: ScenarioSource, seconds: float, dt: float = 0.2) -> list[dict]:
    return [source.step(dt) for _ in range(int(seconds / dt))]


def test_all_six_scenarios_are_defined():
    assert set(load_scenarios()) == IDS


def test_same_seed_is_reproducible():
    a = run(ScenarioSource("multi_fault", seed=7), 30)
    b = run(ScenarioSource("multi_fault", seed=7), 30)
    assert [s["battery_voltage"] for s in a] == [s["battery_voltage"] for s in b]


def test_normal_flight_stays_healthy_and_unlabelled():
    samples = run(ScenarioSource("normal", seed=1), 120)
    assert {s["sim_fault_label"] for s in samples} == {"normal"}
    assert min(s["signal_strength"] for s in samples) > 80
    assert max(s["vibration"] for s in samples) < 0.3
    assert all(s["gps_fix"] for s in samples)


@pytest.mark.parametrize(
    "scenario, check",
    [
        ("low_battery", lambda last: last["battery_percentage"] < 20),
        ("gps_loss", lambda last: last["gps_fix"] is False),
        ("signal_degradation", lambda last: last["signal_strength"] < 25),
        ("motor_vibration", lambda last: last["vibration"] > 0.65 and last["temperature"] > 58),
    ],
)
def test_fault_scenarios_actually_inject_faults(scenario, check):
    samples = run(ScenarioSource(scenario, seed=3), 120)
    assert check(samples[-1]), samples[-1]
    assert samples[-1]["sim_fault_label"] != "normal"
    assert samples[0]["sim_fault_label"] == "normal"


def test_multi_fault_reports_all_active_labels():
    last = run(ScenarioSource("multi_fault", seed=3), 120)[-1]
    labels = set(last["sim_fault_label"].split("+"))
    assert labels == {"battery_depletion", "comms_degradation", "motor_bearing_wear", "gps_degradation"}


def test_voltage_follows_battery_percentage():
    src = ScenarioSource("low_battery", seed=5, cells=3)
    early, late = run(src, 5)[-1], run(src, 100)[-1]
    assert late["battery_voltage"] < early["battery_voltage"]
    assert 9.9 < late["battery_voltage"] < 11.2      # 3S near empty, with sag


def test_imu_noise_scales_with_vibration():
    import statistics

    calm = run(ScenarioSource("normal", seed=2), 20)
    shaky = run(ScenarioSource("motor_vibration", seed=2), 120)[-100:]
    assert statistics.pstdev(s["ax"] for s in shaky) > 3 * statistics.pstdev(s["ax"] for s in calm)


def test_set_scenario_restarts_and_rejects_unknown():
    src = ScenarioSource("normal")
    run(src, 10)
    src.set_scenario("gps_loss")
    assert src.step(0.2)["sim_scenario"] == "gps_loss" and src.t == pytest.approx(0.2)
    with pytest.raises(KeyError):
        src.set_scenario("nope")


def test_estimator_recovers_simulated_vibration_level():
    from app.services.health.vibration import VibrationEstimator

    src = ScenarioSource("motor_vibration", seed=4)
    run(src, 100)                                   # vibration ramps to 0.8 g
    est, vib = VibrationEstimator(window=100), None
    last = None
    for _ in range(100):
        last = src.step(0.2)
        vib = est.update(last["ax"], last["ay"], last["az"])
    assert vib == pytest.approx(last["vibration"], rel=0.25)
