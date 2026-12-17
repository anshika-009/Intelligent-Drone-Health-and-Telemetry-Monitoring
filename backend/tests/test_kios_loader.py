"""CI tests for KIOS loader and feature table builder (uses tiny fixture, no full dataset)."""

import csv
import math
from pathlib import Path

import pytest

from ml.build_features import build_feature_table
from ml.features import compute_window_features
from ml.loaders.kios import (
    KIOS_BATTERY_CELLS,
    KIOS_LICENCE,
    KIOS_URL,
    assign_flight_splits,
    convert_kios_dataset,
    load_kios_csv,
)
from ml.schema import COLUMNS

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "kios_sample.csv"


def test_kios_loader_maps_units_and_leaves_absent_signals_empty(tmp_path):
    rows = load_kios_csv(FIXTURE)
    assert len(rows) == 5
    assert list(rows[0]) == COLUMNS

    r0 = rows[0]
    assert r0["flight_id"] == "kios-1"
    assert r0["t"] == 0.0
    assert r0["source"] == "kios"
    assert r0["flight_kind"] == "normal"
    assert r0["battery_cells"] == KIOS_BATTERY_CELLS == 12
    assert r0["flight_mode"] == "ASCEND"

    # Unit conversions: mV -> V, mA -> A, position_y/x -> lat/lon, position_z -> alt
    assert r0["battery_voltage"] == pytest.approx(51.515)
    assert r0["battery_current"] == pytest.approx(0.825)
    assert r0["latitude"] == pytest.approx(35.145733)
    assert r0["longitude"] == pytest.approx(33.415287)
    assert r0["altitude"] == pytest.approx(10.0)
    assert r0["ground_speed"] == pytest.approx(5.0)
    assert r0["vertical_speed"] == pytest.approx(1.5)
    assert r0["ax"] == pytest.approx(0.1)
    assert r0["ay"] == pytest.approx(-0.2)
    assert r0["az"] == pytest.approx(0.3)

    # Yaw radians -> heading degrees [0, 360)
    assert rows[1]["heading"] == pytest.approx(270.0, abs=0.05)
    assert rows[3]["heading"] == pytest.approx(90.0, abs=0.05)
    assert rows[1]["t"] == pytest.approx(0.1)
    assert rows[3]["flight_id"] == "kios-2"
    assert rows[3]["flight_mode"] == "DESCEND"

    # Signals absent from KIOS must stay None (never filled with 0)
    for absent in (
        "airspeed", "battery_percentage", "signal_strength",
        "gps_fix", "gps_satellites", "vibration", "temperature",
        "motor_1", "motor_2", "motor_3", "motor_4",
    ):
        assert r0[absent] is None

    # Normal labels
    assert r0["is_anomalous"] == 0 and r0["fault_severity"] == 0.0

    # Windowed features preserve missingness (NaN, valid_* == 0.0)
    feats = compute_window_features(rows[:3], cells=KIOS_BATTERY_CELLS)
    assert feats["valid_battery"] == 1.0
    assert feats["valid_imu"] == 1.0
    assert feats["valid_signal"] == 0.0 and math.isnan(feats["signal_mean"])
    assert feats["valid_gps"] == 0.0 and math.isnan(feats["gps_sats_min"])
    assert feats["valid_temperature"] == 0.0 and math.isnan(feats["temperature_mean"])
    assert feats["valid_motors"] == 0.0 and math.isnan(feats["motor_mean"])

    # Manifest writes licence and URL
    manifest = convert_kios_dataset(FIXTURE, tmp_path)
    assert manifest["url"] == KIOS_URL and manifest["licence"] == KIOS_LICENCE
    with open(tmp_path / "telemetry.csv", newline="", encoding="utf-8") as handle:
        written = list(csv.DictReader(handle))
    assert written[0]["signal_strength"] == ""


def test_assign_flight_splits_covers_all_splits_per_flight():
    splits = assign_flight_splits([f"kios-{i}" for i in range(1, 8)])
    assert len(splits) == 7
    assert set(splits.values()) == {"train", "val", "test"}
    # Deterministic on repeated calls
    assert splits == assign_flight_splits([f"kios-{i}" for i in range(1, 8)])


def test_build_feature_table_keeps_low_validity_windows(tmp_path):
    # Create a 25s flight where half the battery/IMU samples are missing (<0.8 valid)
    csv_path = tmp_path / "sparse.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        for i in range(25):
            row = {c: "" for c in COLUMNS}
            row.update(
                flight_id="sparse-1",
                t=float(i),
                timestamp=f"2026-01-01T00:00:{i:02d}+00:00",
                split="train",
                source="kios",
                flight_kind="normal",
                battery_cells=12,
                battery_voltage=48.0 if i % 2 == 0 else "",
                ax=0.1 if i % 2 == 0 else "",
                ay=0.0 if i % 2 == 0 else "",
                az=0.0 if i % 2 == 0 else "",
                is_anomalous=0,
                fault_severity=0.0,
            )
            writer.writerow(row)

    df = build_feature_table([csv_path], window_s=10.0, stride_s=5.0)
    assert len(df) > 0
    assert (df["valid_battery"] < 0.8).any()
    assert (df["valid_imu"] < 0.8).any()
    assert set(df["split"]) == {"train"}
