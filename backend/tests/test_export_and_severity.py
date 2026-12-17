from datetime import datetime, timedelta, timezone

from app.services.telemetry.scenario_source import ScenarioSource
from ml.export_db import rows_from_db, split_for
from ml.schema import COLUMNS


# --- simulator realism regressions -------------------------------------------------

SPEC = {"id": "t", "label": "t", "description": "", "faults": [
    {"label": "battery_depletion", "signal": "battery_percentage", "type": "ramp",
     "start_s": 20, "end_s": 60, "to": 50}]}


def test_faulted_battery_keeps_draining_after_ramp_ends():
    """Regression: a faulted battery used to freeze at its target, which a
    model could learn as 'flat battery = fault'."""
    src = ScenarioSource(spec=SPEC, params={"noise_scale": 0.0}, sample_hz=1)
    samples = [src.step(1.0) for _ in range(200)]
    assert samples[69]["battery_percentage"] > samples[179]["battery_percentage"] + 2.5


def test_severity_rises_during_ramp_then_holds():
    src = ScenarioSource(spec=SPEC, sample_hz=1)
    sev = [src.step(1.0)["sim_fault_severity"] for _ in range(150)]
    assert sev[10] == 0.0                      # before onset
    assert sev[30] < sev[45] < sev[59]         # rising
    assert max(sev[70:]) - min(sev[70:]) < 0.05  # holds after the ramp
    assert sev[100] > 0.3


# --- DB exporter ----------------------------------------------------------------------

def _db_samples(n, source=None, label=None, severity=None):
    t0 = datetime(2026, 3, 1, tzinfo=timezone.utc)
    return [{
        "timestamp": t0 + timedelta(seconds=i), "latitude": 1.0, "longitude": 2.0,
        "battery_percentage": 80.0, "battery_voltage": 12.0, "gps_fix": True,
        "ax": 0.1, "ay": 0.0, "az": 9.8, "vibration": 0.1, "temperature": 40.0,
        "motor_outputs": [50, 51, 52, 53], "source": source,
        "sim_fault_label": label, "sim_fault_severity": severity,
    } for i in range(n)]


def test_export_real_flight_is_unlabeled():
    rows = rows_from_db({"id": 5}, _db_samples(40), cells=3)
    assert list(rows[0]) == COLUMNS and rows[0]["t"] == 0.0 and rows[-1]["t"] == 39.0
    assert rows[0]["source"] == "db-mavlink" and rows[0]["flight_kind"] == "unlabeled"
    assert rows[0]["is_anomalous"] is None and rows[0]["fault_severity"] is None
    assert rows[0]["motor_3"] == 52 and rows[0]["gps_fix"] == 1


def test_export_simulator_flight_derives_labels():
    rows = rows_from_db({"id": 6}, _db_samples(
        30, source="simulator", label="comms_degradation", severity=0.6), cells=4)
    r = rows[0]
    assert r["source"] == "db-simulator" and r["battery_cells"] == 4
    assert r["sev_comms_degradation"] == 0.6 and r["y_comms_degradation"] == 1
    assert r["y_battery_depletion"] == 0 and r["is_anomalous"] == 1


def test_export_split_is_stable_per_flight():
    assert split_for("db-1") == split_for("db-1")
    assert {split_for(f"db-{i}") for i in range(200)} == {"train", "val", "test"}
    assert rows_from_db({"id": 1}, [], cells=3) == []
