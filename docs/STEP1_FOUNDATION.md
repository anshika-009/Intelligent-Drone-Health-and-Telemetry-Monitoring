# Step 1 - Foundation fixes (prerequisite for the ML work)

## What changed

| Area | Before | Now |
|---|---|---|
| Scenarios | `set_scenario()` was a no-op; all six `scenarios/*.json` were empty | Real fault profiles drive `ScenarioSource` (`services/telemetry/scenario_source.py`); selecting a scenario restarts it at t=0 |
| Ground truth | none | every simulated sample carries `sim_fault_label` (e.g. `battery_depletion+gps_degradation`) - the labels Step 2/4 train on |
| Telemetry source | MAVLink only | `TELEMETRY_SOURCE=auto\|mavlink\|scenario` (auto = MAVLink when `telemetry_pipeline/` imports); falls back to the simulator if the pipeline cannot start |
| `rule_engine.py` | 11.00-11.10 V and 10.50-10.80 V reported "STABLE"; hard-coded 3S; RMS included gravity | contiguous per-cell bands, `BATTERY_CELLS` config, vibration = per-axis detrended std (`health/vibration.py`) |
| Maintenance | in-memory list, lost on restart, shared by everyone, accepted any dict | `maintenance_tasks` table in Postgres, per-user, validated Pydantic models |
| Auth | alerts, health, telemetry, reports, maintenance, connections were open | all require `get_current_user` (only `/api/healthcheck` and the WebSocket auth flow unchanged) |
| Dependencies | `python-dotenv` missing though `clerk_auth.py` imports it | added, plus `numpy`; `requirements-dev.txt` for pytest/httpx |
| Dead code | legacy `services/telemetry/simulator.py` (unused) | removed |
| Tests | 5 rule tests; `test_integration.py` called endpoints that don't exist; one test hung forever | 46 tests, ~7 s, no Postgres/hardware/Clerk needed |

## Run

    cd backend && pip install -r requirements-dev.txt
    python -m pytest -q tests app/services/telemetry

    # demo without hardware
    TELEMETRY_SOURCE=scenario SIM_SCENARIO=multi_fault uvicorn app.main:app --reload

Env: `TELEMETRY_SOURCE`, `SIM_SCENARIO`, `SIM_SEED`, `SIM_SPEED` (time compression), `BATTERY_CELLS`, `SIM_HOME_LAT/LON`.

## Known limits (deliberately left for later steps)

* `/api/reports` is still a hard-coded stub (Gen AI reports, Step 6).
* The frontend still keeps maintenance tasks in local React state; wire it to
  `/api/maintenance` when the Step 7 UI work starts.
* `flight_telemetry` still stores only 9 signals - extended in Step 2.
* The pipeline adapter's `vibration` is a single-sample proxy (|‖a‖ - g| / g);
  Step 3 replaces it with the windowed per-axis estimate.
* `sim_fault_label` is simulator ground truth, not a sensor; models trained only
  on it demonstrate the pipeline, not field accuracy.
* Postgres-backed code (maintenance SQL) is covered by fakes in tests, not run
  against a live database here.
