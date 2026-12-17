# Step 2 (trimmed): store everything the models need

This step only prepares **storage and export**. The synthetic dataset generator
from the first Step 2 attempt was removed on purpose: its constants were
hand-picked. Training data will come from real public datasets and ArduPilot
SITL campaigns, with any synthetic generator fitted to them later.

## What changed

| Area | Change |
|---|---|
| `flight_telemetry` table | New nullable columns: `ax, ay, az, battery_current, motor_outputs (JSONB), source, sim_scenario, sim_fault_label, sim_fault_severity`. Added on startup with `ADD COLUMN IF NOT EXISTS`; no manual migration. |
| Persistence | `persist_telemetry` writes those columns. `main.py` also persists a sample when vibration moves by 0.02 g or temperature by 0.5 C, so slow ramps are not lost. |
| Scenario simulator | Ramp faults now keep following the nominal trend (a faulted battery no longer freezes, which a model could learn as "flat = fault"). Each sample carries `sim_fault_severity` (0..1). `spec`, `params` and `start_time` hooks are kept for tests and future use. |
| `ml/schema.py` | Single CSV column layout (signals, per-fault severities, binary labels) that SITL runs, public-dataset loaders and the DB exporter will all write. |
| `ml/export_db.py` | `python -m ml.export_db --out data/db_v1` exports recorded flights to that CSV. Real MAVLink flights are **unlabeled** by design. Splits are a stable hash of the flight id, so a flight never changes split. |

## Removed

`ml/generate_dataset.py`, `ml/faults.py` and their tests.

## Not verified

The migration and export query are tested with stubs, not a live Postgres.
Run the backend once against your real database and check for `[db]` errors.

## Added afterwards (Step 3 start)

* `backend/ml/features.py` + `tests/test_features.py`: shared windowed features
  (training and serving use the same function; a test checks they agree).
* `backend/requirements-ml.txt`: training-only libraries.
* `docs/ML_TASKS.md`: task list for the anomaly detector v2.
* `backend/app/services/ai/`, `tests/test_ai_hook.py`, `frontend/src/components/AiInsightsPanel.tsx`, `docs/AI_HOOK.md`: the shadow-mode AI hook.
