"""Train Isolation Forest v2 on normal flights and package it for backend loading.

Usage:
    python -m ml.train_iforest --seed 1
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import joblib
import numpy as np
import pandas as pd
import sklearn
from sklearn.ensemble import IsolationForest

from ml.build_features import build_feature_table, write_feature_table
from ml.features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION, fill_missing
from ml.loaders.kios import DEFAULT_OUT_DIR as KIOS_OUT_DIR
from ml.loaders.kios import DEFAULT_RAW_DIR as KIOS_RAW_DIR
from ml.loaders.kios import convert_kios_dataset, find_kios_raw_files

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FEATURES_PATH = BACKEND_ROOT / "data" / "kios_v1" / "features.parquet"
DEFAULT_MODEL_DIR = BACKEND_ROOT / "ml" / "models" / "iforest_v2"

MODEL_FEATURES = [f for f in FEATURE_NAMES if f != "n_samples"]


def _git_commit() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(BACKEND_ROOT.parent),
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip() or "unknown"
    except Exception:
        return "unknown"


def _compute_medians_and_stats(
    df: pd.DataFrame, feature_names: Sequence[str]
) -> tuple[dict[str, float], dict[str, dict[str, float]]]:
    medians: dict[str, float] = {}
    stats: dict[str, dict[str, float]] = {}
    for name in feature_names:
        col = pd.to_numeric(df[name], errors="coerce").to_numpy(dtype=float)
        finite = col[np.isfinite(col)]
        if len(finite) == 0:
            medians[name] = 0.0
            continue
        med = float(np.median(finite))
        medians[name] = med
        if not name.startswith("valid_") and len(finite) >= 5:
            mad = float(np.median(np.abs(finite - med))) * 1.4826
            if mad > 1e-9:
                stats[name] = {"median": med, "scale": mad}
            else:
                std = float(np.std(finite))
                if std > 1e-9:
                    stats[name] = {"median": med, "scale": std}
    return medians, stats


def _build_matrix(
    df: pd.DataFrame,
    feature_names: Sequence[str],
    medians: Mapping[str, float],
) -> np.ndarray:
    rows = []
    for rec in df[list(feature_names)].to_dict("records"):
        filled = fill_missing(rec, medians)
        rows.append([filled[f] for f in feature_names])
    return np.asarray(rows, dtype=float)


def raw_to_score(raw_neg_samples: np.ndarray, raw_low: float, raw_high: float) -> np.ndarray:
    """Map ``-score_samples(X)`` to a bounded 0..1 anomaly score (higher = more anomalous)."""
    span = max(raw_high - raw_low, 1e-6)
    return np.clip((raw_neg_samples - raw_low) / span, 0.0, 1.0)


def fit_calibration(raw_train: np.ndarray) -> dict[str, float]:
    raw_low = float(np.percentile(raw_train, 5))
    raw_high = max(raw_low + 0.25, float(np.max(raw_train)) + 0.08)
    return {"raw_low": round(raw_low, 6), "raw_high": round(raw_high, 6)}


def choose_validation_threshold(val_scores: np.ndarray) -> float:
    """Choose alert threshold on the 0..1 score using validation normal windows."""
    if len(val_scores) == 0:
        return 0.65
    # 99.5th percentile on held-out normal validation windows targets <=0.5% FPR.
    thresh = float(np.percentile(val_scores, 99.5))
    return round(min(0.95, max(0.35, thresh)), 4)


def train_from_dataframe(
    df: pd.DataFrame,
    out_dir: Path,
    seed: int = 1,
    n_estimators: int = 200,
    trained_on: str | None = None,
) -> dict[str, Any]:
    """Train IsolationForest on NORMAL train rows, calibrate threshold on val, save package."""
    normal = df[df["flight_kind"] == "normal"].copy()
    train_df = normal[normal["split"] == "train"].copy()
    val_df = normal[normal["split"] == "val"].copy()
    if len(train_df) == 0:
        raise ValueError("No normal training windows found (split == 'train', flight_kind == 'normal')")

    medians, feature_stats = _compute_medians_and_stats(train_df, MODEL_FEATURES)
    X_train = _build_matrix(train_df, MODEL_FEATURES, medians)

    model = IsolationForest(n_estimators=n_estimators, random_state=seed)
    model.fit(X_train)

    raw_train = -model.score_samples(X_train)
    calibration = fit_calibration(raw_train)

    if len(val_df) > 0:
        X_val = _build_matrix(val_df, MODEL_FEATURES, medians)
        raw_val = -model.score_samples(X_val)
        val_scores = raw_to_score(raw_val, calibration["raw_low"], calibration["raw_high"])
    else:
        val_scores = np.array([], dtype=float)

    threshold = choose_validation_threshold(val_scores)

    sources = sorted({str(s) for s in train_df["source"].dropna().unique()}) if "source" in train_df else ["unknown"]
    n_train_flights = int(train_df["flight_id"].nunique()) if "flight_id" in train_df else 0
    n_val_flights = int(val_df["flight_id"].nunique()) if "flight_id" in val_df and len(val_df) else 0
    dataset_label = trained_on or (
        f"{', '.join(sources)} normal flights ({n_train_flights} train / {n_val_flights} val flights, "
        f"{len(train_df)} train windows)"
    )

    out_dir.mkdir(parents=True, exist_ok=True)
    model_path = out_dir / "model.joblib"
    joblib.dump(model, model_path)

    meta: dict[str, Any] = {
        "model_name": "iforest-v2",
        "model_version": "2.0.0",
        "feature_names": MODEL_FEATURES,
        "feature_schema_version": FEATURE_SCHEMA_VERSION,
        "sklearn_version": sklearn.__version__,
        "numpy_version": np.__version__,
        "threshold": threshold,
        "trained_on": dataset_label,
        "sources": sources,
        "n_estimators": n_estimators,
        "n_flights": n_train_flights + n_val_flights,
        "n_train_flights": n_train_flights,
        "n_val_flights": n_val_flights,
        "n_windows": int(len(train_df)),
        "n_val_windows": int(len(val_df)),
        "seed": int(seed),
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "git_commit": _git_commit(),
        "score_calibration": calibration,
        "medians": {k: round(float(v), 6) if math.isfinite(v) else 0.0 for k, v in medians.items()},
        "feature_stats": {
            k: {"median": round(v["median"], 6), "scale": round(v["scale"], 6)}
            for k, v in feature_stats.items()
        },
        "limits": [
            f"requires scikit-learn=={sklearn.__version__}",
            "trained only on KIOS normal flights (lacks GPS, RF signal, temperature, and motor channels)",
        ],
    }
    meta_path = out_dir / "model_meta.json"
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def ensure_features_table(features_path: Path) -> pd.DataFrame:
    """Load features table, or build it from schema/raw KIOS files if missing."""
    if features_path.exists():
        if features_path.suffix.lower() == ".csv":
            return pd.read_csv(features_path, low_memory=False)
        return pd.read_parquet(features_path)

    kios_csv = KIOS_OUT_DIR / "telemetry.csv"
    if not kios_csv.exists():
        if not find_kios_raw_files(KIOS_RAW_DIR):
            raise FileNotFoundError(
                f"Neither {features_path} nor raw data in {KIOS_RAW_DIR} exists."
            )
        convert_kios_dataset(KIOS_RAW_DIR, KIOS_OUT_DIR)

    df = build_feature_table([kios_csv])
    write_feature_table(df, features_path)
    return df


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--features", type=Path, default=DEFAULT_FEATURES_PATH)
    parser.add_argument("--out", type=Path, default=DEFAULT_MODEL_DIR)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--n-estimators", type=int, default=200)
    args = parser.parse_args()

    df = ensure_features_table(args.features)
    meta = train_from_dataframe(
        df, out_dir=args.out, seed=args.seed, n_estimators=args.n_estimators
    )
    print(
        f"Saved Isolation Forest v2 to {args.out} "
        f"(windows={meta['n_windows']}, threshold={meta['threshold']}, "
        f"sklearn={meta['sklearn_version']}, seed={meta['seed']})"
    )


if __name__ == "__main__":
    main()
