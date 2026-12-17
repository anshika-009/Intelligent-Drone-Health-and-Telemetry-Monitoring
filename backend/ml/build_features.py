"""Build windowed feature tables from one or more ml/schema.py CSVs.

Usage:
    python -m ml.build_features --in data/kios_v1/telemetry.csv --out data/kios_v1/features.parquet
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from ml.export_db import split_for
from ml.features import FEATURE_NAMES, flight_features

DEFAULT_IN = Path(__file__).resolve().parents[1] / "data" / "kios_v1" / "telemetry.csv"
DEFAULT_OUT = Path(__file__).resolve().parents[1] / "data" / "kios_v1" / "features.parquet"

META_COLUMNS = [
    "flight_id",
    "t_end",
    "split",
    "source",
    "flight_kind",
    "battery_cells",
    "is_anomalous",
    "fault_severity",
]


def _window_label(samples: list[dict], key: str, default: float = math.nan) -> float:
    vals = []
    for s in samples:
        v = s.get(key)
        if v is None:
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv):
            vals.append(fv)
    return float(max(vals)) if vals else default


def build_feature_table(
    csv_paths: Iterable[Path],
    window_s: float = 10.0,
    stride_s: float = 5.0,
    min_samples: int = 3,
) -> pd.DataFrame:
    """Read schema CSVs and compute windowed feature rows per flight.

    Splits are always assigned per flight (never per row). Windows with low
    ``valid_battery`` or ``valid_imu`` (< 0.8) are kept and handled at
    training / scoring time.
    """
    frames = [pd.read_csv(p, low_memory=False) for p in csv_paths]
    if not frames:
        raise ValueError("No input CSV paths provided")
    df = pd.concat(frames, ignore_index=True)

    rows_out: list[dict] = []
    for flight_id, grp in df.groupby("flight_id", sort=False):
        grp = grp.sort_values("t", kind="mergesort")
        records = grp.to_dict("records")
        if not records:
            continue

        # Per-flight split: keep existing split if single-valued, else hash by flight_id.
        splits = {
            str(s).strip()
            for s in grp["split"].dropna().unique()
            if str(s).strip() in {"train", "val", "test"}
        }
        split = next(iter(splits)) if len(splits) == 1 else split_for(str(flight_id))

        source = str(grp["source"].dropna().iloc[0]) if grp["source"].notna().any() else "unknown"
        flight_kind = (
            str(grp["flight_kind"].dropna().iloc[0])
            if grp["flight_kind"].notna().any()
            else "unlabeled"
        )
        cells = (
            int(round(float(grp["battery_cells"].dropna().iloc[0])))
            if grp["battery_cells"].notna().any()
            else 3
        )

        # Compute features strictly via ml.features.flight_features (10s window, 5s stride).
        feat_rows = flight_features(
            records, cells=cells, window_s=window_s, stride_s=stride_s, min_samples=min_samples
        )
        t_arr = np.array([float(r["t"]) for r in records])

        for feat in feat_rows:
            t_end = feat["t_end"]
            lo = int(np.searchsorted(t_arr, t_end - window_s, side="right"))
            hi = int(np.searchsorted(t_arr, t_end, side="right"))
            win_samples = records[lo:hi]

            default_anom = 0.0 if flight_kind == "normal" else math.nan
            out = {
                "flight_id": str(flight_id),
                "t_end": float(t_end),
                "split": split,
                "source": source,
                "flight_kind": flight_kind,
                "battery_cells": cells,
                "is_anomalous": _window_label(win_samples, "is_anomalous", default=default_anom),
                "fault_severity": _window_label(win_samples, "fault_severity", default=default_anom),
            }
            out.update({k: feat[k] for k in FEATURE_NAMES})
            rows_out.append(out)

    cols = META_COLUMNS + list(FEATURE_NAMES)
    return pd.DataFrame(rows_out, columns=cols)


def write_feature_table(df: pd.DataFrame, out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.suffix.lower() == ".csv":
        df.to_csv(out_path, index=False)
    else:
        df.to_parquet(out_path, index=False)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--in", dest="inputs", nargs="+", type=Path, default=[DEFAULT_IN],
        help="One or more ml/schema.py CSV files",
    )
    parser.add_argument(
        "--out", dest="out_path", type=Path, default=DEFAULT_OUT,
        help="Output .parquet or .csv feature table path",
    )
    parser.add_argument("--window", type=float, default=10.0)
    parser.add_argument("--stride", type=float, default=5.0)
    args = parser.parse_args()

    df = build_feature_table(args.inputs, window_s=args.window, stride_s=args.stride)
    write_feature_table(df, args.out_path)
    counts = df["split"].value_counts().to_dict() if len(df) else {}
    print(
        f"Built {len(df):,} feature windows from {df['flight_id'].nunique() if len(df) else 0} "
        f"flights -> {args.out_path} (splits: {counts})"
    )


if __name__ == "__main__":
    main()
