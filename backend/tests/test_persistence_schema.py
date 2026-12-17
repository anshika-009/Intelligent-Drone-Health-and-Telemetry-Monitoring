"""The telemetry INSERT/DDL are checked against a recording stub (no Postgres)."""

import pytest

import app.main as m
from app.database import session


@pytest.fixture
def recorded(monkeypatch):
    calls = []

    def fake_run(sql, params=(), fetch=None):
        calls.append((" ".join(sql.split()), params))

    monkeypatch.setattr(session, "_run", fake_run)
    return calls


def test_insert_has_one_placeholder_per_column(recorded):
    session.persist_telemetry(1, {
        "timestamp": "2026-01-01T00:00:00+00:00", "ax": 0.1, "ay": 0.2, "az": 9.8,
        "battery_current": 12.5, "motor_outputs": [1, 2, 3, 4], "source": "simulator",
        "sim_scenario": "multi_fault", "sim_fault_label": "gps_degradation",
        "sim_fault_severity": 0.4, "gps_fix": 1,
    })
    sql, params = recorded[0]
    assert sql.count("%s") == len(params) == len(session.PERSIST_COLUMNS) == 27
    by_name = dict(zip(session.PERSIST_COLUMNS, params))
    assert by_name["ax"] == 0.1 and by_name["battery_current"] == 12.5
    assert by_name["sim_fault_severity"] == 0.4 and by_name["gps_fix"] is True
    assert by_name["motor_outputs"].obj == [1, 2, 3, 4]      # wrapped for JSONB


def test_real_mavlink_event_without_motors_or_labels_still_persists(recorded):
    session.persist_telemetry(1, {"timestamp": "2026-01-01T00:00:00+00:00", "motor_outputs": None})
    by_name = dict(zip(session.PERSIST_COLUMNS, recorded[0][1]))
    assert by_name["motor_outputs"] is None and by_name["sim_fault_label"] is None


def test_initialize_adds_every_ml_column_idempotently(recorded):
    session.initialize()
    statements = [sql for sql, _ in recorded]
    for column, sql_type in session.ML_TELEMETRY_COLUMNS:
        expected = f"ALTER TABLE flight_telemetry ADD COLUMN IF NOT EXISTS {column} {sql_type}"
        assert expected in statements, column


def test_slow_vibration_and_temperature_changes_are_now_recorded():
    base = {"vibration": 0.10, "temperature": 40.0}
    assert m._changed(base, {**base, "vibration": 0.15})
    assert m._changed(base, {**base, "temperature": 41.0})
    assert not m._changed(base, {**base, "vibration": 0.11, "temperature": 40.2})
