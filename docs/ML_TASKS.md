# ML task list: anomaly detector v2

Owner: Tanish. Reviewer: whoever opens the PR with you.

## Why we are redoing the model

The current `drone_health_iforest.pkl` was trained on 1,000 rows from
`np.random.normal` (see `ml_engine/train_isolation_forest.py`): three
independent bell curves with means we picked by hand. It has never seen a
flight. It flags whatever is far from those numbers (a 4S pack, a fast flight,
vibration in g), cannot see GPS, signal or temperature, and its file fails to
load on newer scikit-learn versions. The idea (Isolation Forest as the first
detector) is right. The data and the wiring are what change.

Start from `main` after Step 1 and Step 2 are merged (new branch, e.g.
`ml/iforest-v2`). Do not build on the old `feat/ml-isolation-forest` branch.

## What is already done for you

* `backend/ml/schema.py`: the CSV column layout every loader must write.
* `backend/ml/export_db.py`: exports recorded flights to that layout.
* `backend/ml/features.py` (+ `tests/test_features.py`): windowed features,
  per-cell voltage, gravity-free vibration, per-drone baselines. It is the only
  place features are computed. Do not re-implement any of it in a notebook.

Install training libraries with `pip install -r backend/requirements-ml.txt`.

## Tasks, in order

### 1. Real-data loader (`backend/ml/loaders/kios.py`)
* Download the KIOS CSV (https://zenodo.org/records/7643456, CC BY 4.0) into
  `backend/data/raw/` (gitignored). Open it first and write down its column
  names, units and sampling rate in the module docstring.
* Convert it to the `ml/schema.py` layout: one row per sample, `flight_id`,
  `t` in seconds, battery voltage and current, IMU axes in m/s^2, and so on.
  Leave a signal empty (NaN) if the dataset does not have it. Never fill with 0.
* Set `source="kios"`, `flight_kind="normal"`, `battery_cells` from the aircraft
  (check the paper). Record the licence and the URL in the loader.
* Test: a tiny fixture CSV in `tests/` proves the column mapping and units.

### 2. Build the training table
* `backend/ml/build_features.py`: read one or more schema CSVs, run
  `flight_features(...)` per flight (window 10 s, stride 5 s), write a Parquet
  or CSV of feature rows with `flight_id`, `t_end`, `split`.
* Assign train / val / test per FLIGHT (the exporter's hash split is fine).
  Never split by row.
* Windows with `valid_battery`, `valid_imu` below 0.8 are kept, not dropped,
  and handled in step 3.

### 3. Train (`backend/ml/train_iforest.py`)
* Train on NORMAL flights, train split only. No generated data inside the
  script; it reads files and takes `--seed`.
* Inputs: the numeric features from `FEATURE_NAMES` except `n_samples`. Fill
  NaN with the training medians (`fill_missing`) and keep the `valid_*`
  columns so the model can see what was missing. Save the medians.
* `IsolationForest(n_estimators=200+, random_state=seed)`. Do not hardcode
  `contamination=0.05`: pick the alert threshold from validation flights
  instead (step 4) and store it.
* Convert `score_samples` to a 0..1 anomaly score (higher = more anomalous).

### 4. Evaluate honestly (`backend/ml/evaluate.py`)
Report in `docs/ML_RESULTS.md`:
* False alarms per flight hour on held-out NORMAL flights, at the chosen
  threshold. Choose the threshold on the validation split, report on test.
* Detection rate and time-to-detect per fault type on fault flights. Until the
  SITL fault runs exist, say plainly that this section is "not measured yet".
* The same numbers for the existing rule engine and for the old placeholder
  model, side by side. If v2 is not better on something, the table says so.
* A line stating what the model was trained on (datasets, number of flights,
  number of windows).

### 5. Package it so the backend can load it safely
Save into `backend/ml/models/iforest_v2/`:
* `model.joblib`
* `model_meta.json` with at least these keys (the backend rejects the model and
  falls back to the baseline if any is missing or wrong, see
  `app/services/ai/registry.py::validate_meta`): `feature_names` (subset of
  `ml.features.FEATURE_NAMES`), `feature_schema_version` (must equal
  `FEATURE_SCHEMA_VERSION`), `sklearn_version`, `threshold` (on the 0..1 score),
  `trained_on`. Also store: training medians, numpy version, number of flights
  and windows, seed, date, git commit.
* Pin scikit-learn exactly in `requirements-ml.txt` for the saved model, or
  export to ONNX. A model that only loads on one version must say so.
* No `joblib.load` at import time. A `load_model(path)` function that builds
  the path from `Path(__file__)`, never the working directory.
* The backend slot: implement the `Detector` interface from
  `backend/app/services/ai/detector.py` (`info` dict, `reset()`,
  `score(feats) -> {"ready": True, "score": 0..1, "top": [...]}`) and return it
  from `registry.load_detector` when `AI_MODEL_DIR` points at your folder.
  `RobustZDetector` in the same file is the working example. Add scikit-learn
  to a runtime requirements file only in that PR.

### 6. Tests (run in CI, no model file or dataset needed)
* Loader fixture test (step 1).
* A tiny trained model on synthetic fixtures loads, scores, and rejects a
  `model_meta.json` whose feature list or schema version does not match.
* Anything you add to `features.py` gets a test in `tests/test_features.py`.

## Rules that do not change

* The ML score can add warnings. It never suppresses or lowers a rule alert.
* If the model fails to load, times out, or its input window is stale, the
  backend falls back to the rules. Wiring this into `main.py` is a separate
  PR (Step 4), reviewed together.
* The UI and docs describe the model as "trained on <your datasets>".
  Do not call a model trained on generated numbers a health model.
* Keep large data and models out of git unless they are small (< 5 MB).

## Done means

1. `python -m ml.train_iforest --seed 1` reproduces the saved model from the
   data files, on a clean checkout.
2. `docs/ML_RESULTS.md` has the table from step 4.
3. `pytest -q` passes.
4. The PR description says what is real data, what is not measured, and what
   the model cannot see.

## Already built by the lead

* The AI hook: `backend/app/services/ai/` (rolling window, 1 Hz scoring,
  shadow mode, fallback to rules), the `ai` block in the WebSocket payload,
  `GET /api/ai/status`, `GET /api/ai/predictions`, an `ai_predictions` table,
  and the "AI Insights" panel on the dashboard. It currently runs a
  statistical baseline (`RobustZDetector`) that your model replaces.

## Coming from the lead (in parallel)

* A SITL campaign runner producing normal and fault flights in the same
  schema (needed for the detection-rate numbers in step 4).
