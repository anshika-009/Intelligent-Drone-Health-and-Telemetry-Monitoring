import math
import random

import pytest

from app.services.telemetry.scenario_source import ScenarioSource
from ml.features import (
    FEATURE_NAMES, G, PHASES, FeatureWindow, apply_baseline,
    compute_window_features, fill_missing, fit_baseline, flight_features,
)


def _window(n=10, **fields):
    """n samples at 1 Hz; each field is a constant or a callable(i)."""
    rows = []
    for i in range(n):
        row = {"t": float(i)}
        for k, v in fields.items():
            row[k] = v(i) if callable(v) else v
        rows.append(row)
    return rows


def test_all_feature_names_always_present():
    f = compute_window_features(_window(n=1), cells=3)
    assert list(f) == FEATURE_NAMES
    assert f["n_samples"] == 1.0
    assert math.isnan(f["cell_voltage_mean"])  # too few samples
    f = compute_window_features(_window(battery_voltage=12.0), cells=3)
    assert list(f) == FEATURE_NAMES


def test_vibration_strips_gravity():
    still = _window(ax=0.0, ay=0.0, az=G)
    assert compute_window_features(still, 3)["vibration_g"] == pytest.approx(0.0)

    # Tilted drone: constant non-zero axes are not vibration either.
    tilted = _window(ax=2.0, ay=-1.0, az=9.5)
    assert compute_window_features(tilted, 3)["vibration_g"] == pytest.approx(0.0)


def test_vibration_catches_single_axis_shake():
    # Zero-mean shake on x only: |a| barely changes, per-axis std does.
    shake = _window(ax=lambda i: 3.0 * (-1) ** i, ay=0.0, az=G)
    f = compute_window_features(shake, 3)
    assert f["vibration_g"] == pytest.approx(3.0 / G, rel=1e-6)
    assert f["vibration_axis_max_g"] == pytest.approx(3.0 / G, rel=1e-6)


def test_missing_stays_nan_not_zero():
    f = compute_window_features(_window(battery_voltage=12.0), cells=3)
    assert math.isnan(f["vibration_g"])
    assert f["valid_imu"] == 0.0
    assert math.isnan(f["temperature_mean"])
    assert f["valid_temperature"] == 0.0
    assert f["valid_battery"] == 1.0

    # None values inside a signal are ignored, and reduce the valid fraction.
    rows = _window(temperature=lambda i: None if i < 5 else 40.0)
    f = compute_window_features(rows, 3)
    assert f["temperature_mean"] == pytest.approx(40.0)
    assert f["valid_temperature"] == pytest.approx(0.5)


def test_voltage_is_per_cell():
    f3 = compute_window_features(_window(battery_voltage=11.1), cells=3)
    f4 = compute_window_features(_window(battery_voltage=14.8), cells=4)
    assert f3["cell_voltage_mean"] == pytest.approx(3.7)
    assert f4["cell_voltage_mean"] == pytest.approx(3.7)


def test_slopes_are_per_minute():
    rows = _window(n=10, battery_voltage=lambda i: 12.0 - 0.03 * i,
                   temperature=lambda i: 30.0 + 0.1 * i)
    f = compute_window_features(rows, cells=3)
    assert f["cell_voltage_slope_per_min"] == pytest.approx(-0.01 * 60, rel=1e-6)
    assert f["temperature_slope_per_min"] == pytest.approx(6.0, rel=1e-6)


def test_internal_resistance_recovered_from_load_steps():
    rng = random.Random(1)
    currents = [10 + 15 * rng.random() for _ in range(12)]
    rows = [{"t": float(i), "battery_current": c,
             "battery_voltage": 3 * (4.0 - 0.012 * c)}
            for i, c in enumerate(currents)]
    f = compute_window_features(rows, cells=3)
    assert f["internal_resistance_ohm"] == pytest.approx(0.012, rel=1e-6)

    # Constant load: not estimable, so NaN (not a made-up number).
    flat = _window(battery_current=20.0, battery_voltage=11.5)
    assert math.isnan(compute_window_features(flat, 3)["internal_resistance_ohm"])


def test_phase_codes():
    def phase(**kw):
        return PHASES[int(compute_window_features(_window(**kw), 3)["phase_code"])]

    assert phase(altitude=0.2, ground_speed=0.0, vertical_speed=0.0) == "ground"
    assert phase(altitude=20.0, ground_speed=2.0, vertical_speed=4.0) == "climb"
    assert phase(altitude=20.0, ground_speed=2.0, vertical_speed=-3.0) == "descent"
    assert phase(altitude=20.0, ground_speed=0.3, vertical_speed=0.0) == "hover"
    assert phase(altitude=20.0, ground_speed=8.0, vertical_speed=0.0) == "cruise"
    assert math.isnan(
        compute_window_features(_window(altitude=20.0), 3)["phase_code"])


def _scenario_flight(scenario, seconds, seed=3):
    src = ScenarioSource(scenario=scenario, seed=seed, sample_hz=1.0, speed=1.0)
    rows = []
    for i in range(1, seconds + 1):
        s = src.step(1.0)
        s["t"] = float(i)
        rows.append(s)
    return rows


def test_batch_and_streaming_features_are_identical():
    """The training path and the serving path must agree (no skew)."""
    flight = _scenario_flight("multi_fault", 120)
    batch = {r["t_end"]: r for r in flight_features(flight, cells=3)}
    assert batch

    win = FeatureWindow(cells=3)
    checked = 0
    for s in flight:
        win.push(s, s["t"])
        if s["t"] in batch:
            live = win.features()
            for name in FEATURE_NAMES:
                a, b = live[name], batch[s["t"]][name]
                assert (math.isnan(a) and math.isnan(b)) or a == pytest.approx(b), name
            checked += 1
    assert checked == len(batch)


def test_streaming_window_returns_none_until_warm():
    win = FeatureWindow(cells=3, min_samples=3)
    win.push({"battery_voltage": 12.0}, 0.0)
    win.push({"battery_voltage": 12.0}, 1.0)
    assert win.features() is None
    win.push({"battery_voltage": 12.0}, 2.0)
    assert win.features() is not None


def test_features_react_to_scenario_faults():
    normal = flight_features(_scenario_flight("normal", 300), cells=3)
    low = flight_features(_scenario_flight("low_battery", 300), cells=3)
    vib = flight_features(_scenario_flight("motor_vibration", 300), cells=3)

    assert low[-1]["cell_voltage_mean"] < normal[-1]["cell_voltage_mean"] - 0.2
    assert vib[-1]["vibration_g"] > 2 * normal[-1]["vibration_g"]
    # Healthy flight: no false drift in the normal run.
    assert abs(normal[-1]["cell_voltage_slope_per_min"]) < 0.2


def test_baseline_z_scores_and_fill_missing():
    rows = [{"vibration_g": 0.10 + 0.01 * (i % 5)} for i in range(20)]
    base = fit_baseline(rows)
    assert "vibration_g" in base and "temperature_mean" not in base

    z_normal = apply_baseline({"vibration_g": 0.12}, base)["vibration_g_z"]
    z_bad = apply_baseline({"vibration_g": 0.60}, base)["vibration_g_z"]
    assert abs(z_normal) < 2 and z_bad > 10
    assert math.isnan(
        apply_baseline({"vibration_g": math.nan}, base)["vibration_g_z"])

    filled = fill_missing({"a": math.nan, "b": 2.0}, {"a": 7.0})
    assert filled == {"a": 7.0, "b": 2.0}
