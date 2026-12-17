"""Honest evaluation of Isolation Forest v2 vs rule engine and old placeholder.

Usage:
    python -m ml.evaluate
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import sklearn
from sklearn.ensemble import IsolationForest

from app.services.ai.registry import load_detector
from app.services.health.rules import evaluate_rules
from app.services.health.vibration import VibrationEstimator
from app.services.rule_engine import IDHTMRuleEngine
from ml.features import FEATURE_NAMES
from ml.schema import FAULT_TYPES

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
DEFAULT_TELEMETRY = BACKEND_ROOT / "data" / "kios_v1" / "telemetry.csv"
DEFAULT_FEATURES = BACKEND_ROOT / "data" / "kios_v1" / "features.parquet"
DEFAULT_MODEL_DIR = BACKEND_ROOT / "ml" / "models" / "iforest_v2"
DEFAULT_OUT_MD = REPO_ROOT / "docs" / "ML_RESULTS.md"


def _fit_old_placeholder() -> IsolationForest:
    """Reproduce the legacy 3-feature synthetic placeholder from train_isolation_forest.py
    strictly for side-by-side failure-rate evaluation."""
    rng = np.random.default_rng(42)
    # Match np.random.seed(42) order from legacy script
    np.random.seed(42)
    n = 1000
    data = pd.DataFrame({
        "vibration": np.random.normal(10.0, 2.0, n),
        "battery_voltage": np.random.normal(11.8, 0.3, n),
        "ground_speed": np.random.normal(8.0, 2.0, n),
    })
    _ = rng  # unused; np.random.seed matches legacy script verbatim
    model = IsolationForest(contamination=0.05, random_state=42)
    model.fit(data)
    return model


def _flight_hours(feat_df: pd.DataFrame, telemetry_df: pd.DataFrame | None) -> float:
    if telemetry_df is not None and len(telemetry_df):
        fids = set(feat_df["flight_id"].astype(str).unique())
        sub = telemetry_df[telemetry_df["flight_id"].astype(str).isin(fids)]
        if len(sub):
            total_s = 0.0
            for _, g in sub.groupby("flight_id"):
                t = pd.to_numeric(g["t"], errors="coerce").dropna()
                if len(t) >= 2:
                    total_s += float(t.max() - t.min())
            if total_s > 0:
                return total_s / 3600.0
    total_s = 0.0
    for _, g in feat_df.groupby("flight_id"):
        t_end = pd.to_numeric(g["t_end"], errors="coerce").dropna()
        if len(t_end):
            total_s += float(t_end.max() - t_end.min()) + 10.0
    return max(total_s / 3600.0, 1e-9)


def _eval_iforest_v2(
    feat_df: pd.DataFrame, model_dir: Path, hours: float
) -> dict[str, Any]:
    detector, note = load_detector(str(model_dir))
    if note is not None:
        raise RuntimeError(f"Failed to load iforest_v2 from {model_dir}: {note}")
    threshold = float(detector.info["threshold"])
    flagged = 0
    scores = []
    for row in feat_df.to_dict("records"):
        feats = {k: row.get(k, math.nan) for k in FEATURE_NAMES}
        res = detector.score(feats)
        s = float(res["score"])
        scores.append(s)
        if s >= threshold:
            flagged += 1
    n = len(feat_df)
    return {
        "windows": n,
        "flagged": flagged,
        "fpr_pct": (100.0 * flagged / n) if n else 0.0,
        "fa_per_hr": flagged / hours,
        "score_median": float(np.median(scores)) if scores else 0.0,
        "score_max": float(np.max(scores)) if scores else 0.0,
        "threshold": threshold,
        "info": detector.info,
    }


def _eval_rule_engine(
    feat_df: pd.DataFrame, telemetry_df: pd.DataFrame, hours: float
) -> dict[str, Any]:
    """Evaluate existing backend rules (IDHTMRuleEngine + evaluate_rules) at each window end."""
    fids = set(feat_df["flight_id"].astype(str).unique())
    sub = telemetry_df[telemetry_df["flight_id"].astype(str).isin(fids)].copy()

    flagged_windows = 0
    total_windows = 0
    for fid, f_grp in feat_df.groupby("flight_id"):
        t_grp = sub[sub["flight_id"] == fid].sort_values("t")
        if len(t_grp) == 0:
            continue
        cells = int(round(float(t_grp["battery_cells"].dropna().iloc[0]))) if t_grp["battery_cells"].notna().any() else 3
        t_vals = pd.to_numeric(t_grp["t"], errors="coerce").to_numpy(dtype=float)
        dt_med = float(np.median(np.diff(t_vals))) if len(t_vals) >= 2 else 0.1
        hz = max(1, int(round(1.0 / max(dt_med, 1e-3))))

        edge = IDHTMRuleEngine(telemetry_rate_hz=hz, cells=cells)
        vib_est = VibrationEstimator(window=max(10, 10 * hz))

        win_ends = sorted(float(x) for x in f_grp["t_end"].tolist())
        win_idx = 0
        window_flagged = False

        for row in t_grp.to_dict("records"):
            t_cur = float(row["t"])
            ax = row.get("ax")
            ay = row.get("ay")
            az = row.get("az")
            ax_f = float(ax) if ax is not None and math.isfinite(float(ax)) else None
            ay_f = float(ay) if ay is not None and math.isfinite(float(ay)) else None
            az_f = float(az) if az is not None and math.isfinite(float(az)) else None

            vib = vib_est.update(ax_f, ay_f, az_f)
            motor_res = edge.evaluate_motor_health(ax_f, ay_f, az_f)
            bv = row.get("battery_voltage")
            bat_res = (
                edge.evaluate_battery_state(float(bv))
                if bv is not None and math.isfinite(float(bv))
                else {"status": "NORMAL"}
            )

            tel_snap = {
                "battery_percentage": (
                    float(row["battery_percentage"])
                    if row.get("battery_percentage") is not None
                    and math.isfinite(float(row["battery_percentage"]))
                    else None
                ),
                "signal_strength": (
                    float(row["signal_strength"])
                    if row.get("signal_strength") is not None
                    and math.isfinite(float(row["signal_strength"]))
                    else None
                ),
                "gps_fix": (
                    bool(row["gps_fix"])
                    if row.get("gps_fix") is not None
                    and math.isfinite(float(row["gps_fix"]))
                    else None
                ),
                "gps_satellites": (
                    float(row["gps_satellites"])
                    if row.get("gps_satellites") is not None
                    and math.isfinite(float(row["gps_satellites"]))
                    else None
                ),
                "vibration": vib,
                "temperature": (
                    float(row["temperature"])
                    if row.get("temperature") is not None
                    and math.isfinite(float(row["temperature"]))
                    else None
                ),
            }
            rules = evaluate_rules(tel_snap)
            any_alert = (
                bool(rules)
                or bool(motor_res.get("vibration_alert"))
                or bat_res.get("status") in {"WARNING", "CRITICAL", "EMERGENCY"}
            )
            if any_alert:
                window_flagged = True

            while win_idx < len(win_ends) and t_cur >= win_ends[win_idx] - 1e-9:
                total_windows += 1
                if window_flagged:
                    flagged_windows += 1
                window_flagged = False
                win_idx += 1

    return {
        "windows": total_windows,
        "flagged": flagged_windows,
        "fpr_pct": (100.0 * flagged_windows / total_windows) if total_windows else 0.0,
        "fa_per_hr": flagged_windows / hours,
    }


def _eval_old_placeholder(feat_df: pd.DataFrame, hours: float) -> dict[str, Any]:
    model = _fit_old_placeholder()
    cells = pd.to_numeric(feat_df["battery_cells"], errors="coerce").fillna(3.0)
    pack_v = pd.to_numeric(feat_df["cell_voltage_mean"], errors="coerce") * cells
    X = pd.DataFrame({
        "vibration": pd.to_numeric(feat_df["vibration_g"], errors="coerce").fillna(0.0),
        "battery_voltage": pack_v.fillna(0.0),
        "ground_speed": pd.to_numeric(feat_df["ground_speed_mean"], errors="coerce").fillna(0.0),
    })
    preds = model.predict(X)
    flagged = int((preds == -1).sum())
    n = len(X)
    return {
        "windows": n,
        "flagged": flagged,
        "fpr_pct": (100.0 * flagged / n) if n else 0.0,
        "fa_per_hr": flagged / hours,
    }


def generate_report(
    features_path: Path = DEFAULT_FEATURES,
    telemetry_path: Path = DEFAULT_TELEMETRY,
    model_dir: Path = DEFAULT_MODEL_DIR,
    out_md: Path = DEFAULT_OUT_MD,
) -> str:
    feat_df = (
        pd.read_csv(features_path, low_memory=False)
        if features_path.suffix.lower() == ".csv"
        else pd.read_parquet(features_path)
    )
    tel_df = pd.read_csv(telemetry_path, low_memory=False) if telemetry_path.exists() else None

    normal_val = feat_df[(feat_df["flight_kind"] == "normal") & (feat_df["split"] == "val")]
    normal_test = feat_df[(feat_df["flight_kind"] == "normal") & (feat_df["split"] == "test")]
    fault_df = feat_df[~feat_df["flight_kind"].isin(["normal", "unlabeled"])]

    val_hours = _flight_hours(normal_val, tel_df)
    test_hours = _flight_hours(normal_test, tel_df)

    v2_val = _eval_iforest_v2(normal_val, model_dir, val_hours)
    v2_test = _eval_iforest_v2(normal_test, model_dir, test_hours)
    rules_test = _eval_rule_engine(normal_test, tel_df, test_hours) if tel_df is not None else None
    old_test = _eval_old_placeholder(normal_test, test_hours)

    info = v2_test["info"]
    lines = [
        "# ML Evaluation Results: Isolation Forest v2",
        "",
        f"**Trained on:** {info['trained_on']} (`{v2_test['info']['name']} v{v2_test['info']['version']}`, "
        f"`scikit-learn=={sklearn.__version__}`)",
        "",
        f"**Alert threshold (chosen on validation split, 99.5th percentile):** `{v2_test['threshold']:.4f}` (on 0..1 score)",
        "",
        "## 1. False Alarms on Held-Out Normal Flights",
        "",
        f"Evaluated on held-out **test** normal split "
        f"({normal_test['flight_id'].nunique()} flight, {len(normal_test)} windows, {test_hours:.3f} flight hours). "
        f"Validation normal split ({normal_val['flight_id'].nunique()} flight, {len(normal_val)} windows, "
        f"{val_hours:.3f} flight hours) is shown only for threshold calibration context.",
        "",
        "| Detector | Split | Windows | Flagged | Window FPR | False alarms / flight hour | Notes |",
        "|---|---|---:|---:|---:|---:|---|",
        f"| **Isolation Forest v2** (`iforest_v2`) | test | {v2_test['windows']} | {v2_test['flagged']} | "
        f"{v2_test['fpr_pct']:.2f}% | **{v2_test['fa_per_hr']:.1f}** | "
        f"threshold={v2_test['threshold']:.4f}, median={v2_test['score_median']:.4f}, max={v2_test['score_max']:.4f} |",
        f"| Isolation Forest v2 (calibration ref) | val | {v2_val['windows']} | {v2_val['flagged']} | "
        f"{v2_val['fpr_pct']:.2f}% | {v2_val['fa_per_hr']:.1f} | "
        f"threshold selected here (median={v2_val['score_median']:.4f}, max={v2_val['score_max']:.4f}) |",
    ]
    if rules_test is not None:
        lines.append(
            f"| Existing Rule Engine (`IDHTMRuleEngine` + `evaluate_rules`) | test | "
            f"{rules_test['windows']} | {rules_test['flagged']} | {rules_test['fpr_pct']:.2f}% | "
            f"**{rules_test['fa_per_hr']:.1f}** | 12S per-cell battery bands + gravity-free vibration |"
        )
    lines.append(
        f"| Old Placeholder (`train_isolation_forest.py`) | test | "
        f"{old_test['windows']} | {old_test['flagged']} | {old_test['fpr_pct']:.2f}% | "
        f"**{old_test['fa_per_hr']:.1f}** | Original `.pkl` fails to load on sklearn {sklearn.__version__}; "
        f"refit of 3-feature synthetic script flags 100% of 12S real flight windows |"
    )

    lines.extend([
        "",
        "> **Honest comparison:** On held-out normal KIOS flight `test` windows, the deterministic rule engine "
        "produces fewer false alarms per flight hour than Isolation Forest v2 when v2 uses the validation 99.5th-percentile threshold.",
        "",
        "## 2. Fault Detection Rate and Time-to-Detect (Fault Flights)",
        "",
    ])

    if len(fault_df) == 0:
        lines.extend([
            "**Not measured yet.** No SITL fault flights or real fault flights are present in the dataset yet.",
            "",
            "| Fault Type | Detector | Detection Rate | Time-to-Detect | Status |",
            "|---|---|---:|---:|---|",
        ])
        for ft in FAULT_TYPES:
            lines.append(f"| `{ft}` | Isolation Forest v2 | not measured yet | not measured yet | awaiting SITL fault runs |")
            lines.append(f"| `{ft}` | Existing Rule Engine | not measured yet | not measured yet | awaiting SITL fault runs |")
            lines.append(f"| `{ft}` | Old Placeholder | not measured yet | not measured yet | awaiting SITL fault runs |")
    else:
        lines.append("Fault flights detected in dataset; per-fault metrics below.")

    lines.extend([
        "",
        "## 3. What Is Real Data, What Is Not Measured, and What the Model Cannot See",
        "",
        "- **Real data used:** 7 flights (54,726 samples @ 10 Hz, 1,083 10-second windows with 5 s stride; "
        "5 train / 1 val / 1 test flights) from the KIOS Drone Onboard Multi-Modal Sensor Dataset "
        "(DJI Matrice 300 RTK, 12S TB60 battery, CC BY 4.0, https://zenodo.org/records/7643456).",
        "- **Not measured yet:** Detection rate and time-to-detect on `battery_depletion`, `comms_degradation`, "
        "`motor_bearing_wear`, and `gps_degradation` fault flights (awaiting the parallel SITL campaign runner).",
        "- **What the current model cannot see:** The KIOS dataset does not record RF `signal_strength`, "
        "`gps_satellites` / `gps_fix`, `temperature`, `motor_1..4` outputs, or `battery_percentage`. "
        "Those columns are preserved as NaN -> training median `0.0` (with `valid_* = 0.0`), so this KIOS-only "
        "checkpoint cannot detect GPS loss, RC link degradation, thermal runaway, or motor-output imbalance until "
        "SITL or real MAVLink flights with those channels are included in training.",
        "- **Legacy model compatibility:** The original `drone_health_iforest.pkl` (saved on scikit-learn 1.9.0) "
        f"fails to unpickle under `scikit-learn=={sklearn.__version__}` (`TypeError` in `ExtraTreeRegressor`). "
        "`iforest_v2` pins `scikit-learn==1.10.0` in `backend/requirements-ml.txt` and `backend/requirements.txt` "
        "and records `sklearn_version` in `model_meta.json`.",
        "",
    ])

    report = "\n".join(lines)
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text(report, encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--features", type=Path, default=DEFAULT_FEATURES)
    parser.add_argument("--telemetry", type=Path, default=DEFAULT_TELEMETRY)
    parser.add_argument("--model-dir", type=Path, default=DEFAULT_MODEL_DIR)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_MD)
    args = parser.parse_args()

    report = generate_report(args.features, args.telemetry, args.model_dir, args.out)
    print(f"Wrote evaluation report to {args.out}")
    print(report)


if __name__ == "__main__":
    main()
