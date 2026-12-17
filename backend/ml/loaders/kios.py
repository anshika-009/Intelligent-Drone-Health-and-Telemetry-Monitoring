"""Loader for the KIOS Drone Onboard Multi-Modal Sensor Dataset.

Dataset
-------
* Title: Drone onboard multi-modal sensor dataset
* Source / URL: https://zenodo.org/records/7643456
* Authors: KIOS Research and Innovation Centre of Excellence (University of Cyprus)
* Licence: CC BY 4.0
* Platform: DJI Matrice 300 RTK equipped with a TB60 12S LiPo battery
  (``battery_cells = 12``), onboard NVIDIA Jetson Xavier NX, and TriSonica Mini
  weather sensor.

Raw CSV format
--------------
Semicolon-delimited (``;``), 10 Hz sampling rate (``seq`` increments by 1 every
0.1 s; ``timestamp`` is integer Unix epoch seconds).

Raw columns (32) and units:
* ``flight``: integer flight number (1..7)
* ``seq``: integer sample sequence counter within flight (1..N at 10 Hz)
* ``uid``: flight/record identifier (nullable)
* ``timestamp``: Unix epoch timestamp in integer seconds
* ``wind_speed``: m/s (TriSonica)
* ``wind_angle``: degrees 0..360 (TriSonica)
* ``battery_voltage``: millivolts (mV) -> converted to Volts (``/ 1000.0``)
* ``battery_current``: milliamperes (mA) -> converted to Amperes (``/ 1000.0``)
* ``position_x``: longitude in decimal degrees (~33.415 E, Cyprus)
* ``position_y``: latitude in decimal degrees (~35.145 N, Cyprus)
* ``position_z``: relative altitude AGL in metres
* ``altitude``: constant reference/home altitude in metres (200.0)
* ``orientation_x, orientation_y, orientation_z, orientation_w``: attitude quaternion
* ``velocity_x, velocity_y, velocity_z``: velocity in m/s (``ground_speed = hypot(vx, vy)``,
  ``vertical_speed = velocity_z``; positive during ASCEND, negative during DESCEND)
* ``angular_x, angular_y, angular_z``: angular velocity in rad/s
* ``linear_acceleration_x, linear_acceleration_y, linear_acceleration_z``:
  gravity-free linear acceleration in m/s^2 -> mapped to ``ax, ay, az``
* ``payload``: payload mass in kg
* ``yaw``: heading in radians [-pi, pi] -> converted to degrees ``[0, 360)``
* ``IDLE_HOVER, ASCEND, TURN, HMSL, DESCEND``: binary (0/1) flight-phase flags

Signals NOT present in KIOS (``airspeed``, ``battery_percentage``,
``signal_strength``, ``gps_fix``, ``gps_satellites``, ``vibration``,
``temperature``, ``motor_1..4``) are left empty (NaN), never filled with 0.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from ml.export_db import split_for
from ml.schema import COLUMNS, SCHEMA_VERSION, label_columns_from_severities

KIOS_URL = "https://zenodo.org/records/7643456"
KIOS_LICENCE = "CC BY 4.0"
KIOS_BATTERY_CELLS = 12
KIOS_SAMPLE_HZ = 10.0

DEFAULT_RAW_DIR = Path(__file__).resolve().parents[2] / "data" / "raw"
DEFAULT_OUT_DIR = Path(__file__).resolve().parents[2] / "data" / "kios_v1"

_MODE_FLAGS = ("ASCEND", "DESCEND", "TURN", "IDLE_HOVER", "HMSL")


def _parse_float(raw: str | None) -> float | None:
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        val = float(text)
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _parse_int(raw: str | None) -> int | None:
    val = _parse_float(raw)
    return int(round(val)) if val is not None else None


def _flight_mode_from_row(raw: dict[str, str]) -> str:
    for flag in _MODE_FLAGS:
        if _parse_int(raw.get(flag)) == 1:
            return flag
    return "AUTO"


def assign_flight_splits(flight_ids: Iterable[str]) -> dict[str, str]:
    """Assign train/val/test per FLIGHT (never per row).

    Uses ``ml.export_db.split_for`` directly when it populates all three splits.
    For small datasets (like the 7-flight KIOS release) where a random hash
    modulo leaves val or test empty, ranks flights deterministically by their
    MD5 digest and allocates ~70% train / ~15% val / ~15% test with at least
    one flight in val and test whenever >= 3 flights exist.
    """
    unique = sorted(set(flight_ids))
    if not unique:
        return {}
    splits = {fid: split_for(fid) for fid in unique}
    if len(unique) < 3 or set(splits.values()) == {"train", "val", "test"}:
        return splits

    ranked = sorted(
        unique,
        key=lambda fid: hashlib.md5(fid.encode()).hexdigest(),
    )
    n = len(ranked)
    n_test = max(1, round(0.15 * n))
    n_val = max(1, round(0.15 * n))
    n_train = max(1, n - n_val - n_test)
    while n_train + n_val + n_test > n:
        if n_train > 1:
            n_train -= 1
        elif n_val > 1:
            n_val -= 1
        else:
            n_test -= 1

    out: dict[str, str] = {}
    for i, fid in enumerate(ranked):
        if i < n_train:
            out[fid] = "train"
        elif i < n_train + n_val:
            out[fid] = "val"
        else:
            out[fid] = "test"
    return out


def _compute_times(raw_rows: list[dict[str, str]]) -> tuple[list[float], float]:
    """Return (t_seconds_list, base_unix_timestamp) for one sorted flight."""
    seqs = [_parse_int(r.get("seq")) for r in raw_rows]
    tss = [_parse_float(r.get("timestamp")) for r in raw_rows]
    base_ts = next((x for x in tss if x is not None), 0.0)

    if all(s is not None for s in seqs):
        s0 = seqs[0]  # type: ignore[index]
        # Verify monotonic seq; KIOS logs 10 Hz samples with integer timestamps.
        if all(seqs[i] >= seqs[i - 1] for i in range(1, len(seqs))):  # type: ignore[operator]
            return [round((s - s0) / KIOS_SAMPLE_HZ, 3) for s in seqs], base_ts  # type: ignore[operator]

    return [
        round((ts - base_ts) if ts is not None else (i / KIOS_SAMPLE_HZ), 3)
        for i, ts in enumerate(tss)
    ], base_ts


def _detect_delimiter(path: Path) -> str:
    first_line = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()[0]
    return ";" if first_line.count(";") >= first_line.count(",") else ","


def load_kios_csv(path: Path, cells: int = KIOS_BATTERY_CELLS) -> list[dict]:
    """Read one raw KIOS CSV and return rows in ``ml.schema.COLUMNS`` layout."""
    delimiter = _detect_delimiter(path)
    by_flight: dict[str, list[dict[str, str]]] = defaultdict(list)
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle, delimiter=delimiter)
        for raw in reader:
            flight_val = (raw.get("flight") or "").strip()
            if not flight_val:
                continue
            flight_id = flight_val if flight_val.startswith("kios-") else f"kios-{flight_val}"
            by_flight[flight_id].append(raw)

    splits = assign_flight_splits(by_flight.keys())
    normal_labels = label_columns_from_severities({})
    out_rows: list[dict] = []

    def _flight_sort_key(fid: str) -> tuple[int, str]:
        suffix = fid.removeprefix("kios-")
        return (0, f"{int(suffix):06d}") if suffix.isdigit() else (1, fid)

    for flight_id in sorted(by_flight.keys(), key=_flight_sort_key):
        flight_rows = by_flight[flight_id]
        # Preserve sequential sample order by seq (then timestamp)
        flight_rows.sort(
            key=lambda r: (
                _parse_int(r.get("seq")) or 0,
                _parse_float(r.get("timestamp")) or 0.0,
            )
        )
        times, base_ts = _compute_times(flight_rows)
        split = splits[flight_id]

        for raw, t_sec in zip(flight_rows, times):
            row: dict = {col: None for col in COLUMNS}
            ts_iso = datetime.fromtimestamp(base_ts + t_sec, tz=timezone.utc).isoformat()

            mv = _parse_float(raw.get("battery_voltage"))
            ma = _parse_float(raw.get("battery_current"))
            vx = _parse_float(raw.get("velocity_x"))
            vy = _parse_float(raw.get("velocity_y"))
            vz = _parse_float(raw.get("velocity_z"))
            yaw = _parse_float(raw.get("yaw"))

            ground_speed = (
                round(math.hypot(vx, vy), 4)
                if vx is not None and vy is not None
                else None
            )
            heading = (
                round(math.degrees(yaw) % 360.0, 2)
                if yaw is not None
                else None
            )

            row.update(
                flight_id=flight_id,
                t=t_sec,
                timestamp=ts_iso,
                split=split,
                source="kios",
                flight_kind="normal",
                battery_cells=cells,
                latitude=_parse_float(raw.get("position_y")),
                longitude=_parse_float(raw.get("position_x")),
                altitude=_parse_float(raw.get("position_z")),
                ground_speed=ground_speed,
                vertical_speed=vz,
                heading=heading,
                flight_mode=_flight_mode_from_row(raw),
                battery_voltage=round(mv / 1000.0, 4) if mv is not None else None,
                battery_current=round(ma / 1000.0, 4) if ma is not None else None,
                ax=_parse_float(raw.get("linear_acceleration_x")),
                ay=_parse_float(raw.get("linear_acceleration_y")),
                az=_parse_float(raw.get("linear_acceleration_z")),
            )
            row.update(normal_labels)
            out_rows.append(row)

    return out_rows


def find_kios_raw_files(raw_dir: Path = DEFAULT_RAW_DIR) -> list[Path]:
    """Return raw CSV files in ``raw_dir``."""
    if raw_dir.is_file():
        return [raw_dir]
    return sorted(raw_dir.glob("*.csv"))


def convert_kios_dataset(
    raw_path: Path = DEFAULT_RAW_DIR,
    out_dir: Path = DEFAULT_OUT_DIR,
    cells: int = KIOS_BATTERY_CELLS,
) -> dict:
    """Convert raw KIOS CSV(s) into ``out_dir/telemetry.csv`` + ``manifest.json``."""
    files = find_kios_raw_files(raw_path)
    if not files:
        raise FileNotFoundError(f"No KIOS CSV files found in {raw_path}")

    rows: list[dict] = []
    for fpath in files:
        rows.extend(load_kios_csv(fpath, cells=cells))

    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "telemetry.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    split_counts: dict[str, int] = {}
    for r in rows:
        split_counts[r["split"]] = split_counts.get(r["split"], 0) + 1

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "source": "kios",
        "url": KIOS_URL,
        "licence": KIOS_LICENCE,
        "aircraft": "DJI Matrice 300 RTK (TB60 12S LiPo)",
        "battery_cells": cells,
        "sample_hz": KIOS_SAMPLE_HZ,
        "raw_files": [f.name for f in files],
        "rows": len(rows),
        "flights": len({r["flight_id"] for r in rows}),
        "rows_per_split": split_counts,
        "columns": COLUMNS,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--in", dest="raw_path", type=Path, default=DEFAULT_RAW_DIR,
        help="Path to raw KIOS CSV file or directory (default: backend/data/raw)",
    )
    parser.add_argument(
        "--out", dest="out_dir", type=Path, default=DEFAULT_OUT_DIR,
        help="Output directory for schema telemetry.csv (default: backend/data/kios_v1)",
    )
    parser.add_argument("--cells", type=int, default=KIOS_BATTERY_CELLS)
    args = parser.parse_args()

    manifest = convert_kios_dataset(args.raw_path, args.out_dir, cells=args.cells)
    print(
        f"Converted {manifest['rows']:,} rows from {manifest['flights']} flights "
        f"to {args.out_dir / 'telemetry.csv'} (splits: {manifest['rows_per_split']})"
    )


if __name__ == "__main__":
    main()
