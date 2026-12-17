"""Export flights recorded in Postgres to the same CSV schema (ml/schema.py) that
SITL runs and public-dataset loaders will also write.

    python -m ml.export_db --out data/db_v1 [--user-id user_xxx]

Labels:
  * flights recorded in scenario-simulator mode (source='simulator') carry
    ground truth. The DB keeps only the MAX severity and the label string,
    so every fault named in the label gets that max severity (approximate
    when several faults overlap).
  * real MAVLink flights have NO labels: label columns stay empty. They are
    useful as unlabeled "normal-ish" data for the anomaly detector only
    after an operator has reviewed them - never assume a flight is healthy.

Splits are a stable hash of the flight id, so a flight never changes split
between exports.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

from ml.schema import (
    ANOMALY_SEVERITY_THRESHOLD,
    COLUMNS,
    FAULT_TYPES,
    SCHEMA_VERSION,
    SIGNAL_COLUMNS,
    label_columns_from_severities,
)


def split_for(flight_id: str) -> str:
    bucket = int(hashlib.md5(flight_id.encode()).hexdigest(), 16) % 100
    return "train" if bucket < 70 else "val" if bucket < 85 else "test"


def _severities_from_label(label: str | None, severity: float | None) -> dict[str, float]:
    if not label or label == "normal":
        return {}
    return {name: float(severity or 0.0) for name in label.split("+") if name in FAULT_TYPES}


def rows_from_db(flight: dict, samples: list[dict], cells: int) -> list[dict]:
    """Convert one flight's DB rows into dataset rows."""
    if not samples:
        return []
    flight_id = f"db-{flight['id']}"
    split = split_for(flight_id)
    first = samples[0]["timestamp"]
    simulated = any(s.get("source") == "simulator" for s in samples)
    kinds = {s.get("sim_fault_label") for s in samples if s.get("sim_fault_label")}
    kinds.discard("normal")
    flight_kind = (
        "unlabeled" if not simulated
        else "normal" if not kinds
        else "multi"
    )

    rows = []
    for s in samples:
        ts = s["timestamp"]
        row = {column: None for column in COLUMNS}
        row.update(
            flight_id=flight_id,
            t=round((ts - first).total_seconds(), 3),
            timestamp=ts.isoformat() if isinstance(ts, datetime) else ts,
            split=split,
            source="db-simulator" if simulated else "db-mavlink",
            flight_kind=flight_kind,
            battery_cells=cells,
        )
        for column in SIGNAL_COLUMNS:
            if column.startswith("motor_"):
                continue
            row[column] = s.get(column)
        if row["gps_fix"] is not None:
            row["gps_fix"] = int(bool(row["gps_fix"]))
        motors = s.get("motor_outputs")
        if isinstance(motors, str):
            motors = json.loads(motors)
        for i in range(4):
            row[f"motor_{i + 1}"] = motors[i] if motors and i < len(motors) else None
        if simulated:
            row.update(label_columns_from_severities(
                _severities_from_label(s.get("sim_fault_label"), s.get("sim_fault_severity"))
            ))
        rows.append(row)
    return rows


def fetch_flights(user_id: str | None = None) -> list[tuple[dict, list[dict]]]:
    from app.database.session import _run          # imported lazily: needs Postgres

    query = "SELECT id, user_id, drone_id, scenario, started_at FROM flights"
    params: tuple = ()
    if user_id:
        query += " WHERE user_id = %s"
        params = (user_id,)
    flights = _run(query + " ORDER BY id", params, fetch="all") or []
    out = []
    for flight in flights:
        samples = _run(
            "SELECT * FROM flight_telemetry WHERE flight_id = %s ORDER BY timestamp",
            (flight["id"],), fetch="all",
        ) or []
        out.append((flight, samples))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, default=Path("data/db_v1"))
    parser.add_argument("--user-id")
    parser.add_argument("--cells", type=int, default=int(os.environ.get("BATTERY_CELLS", "3")))
    parser.add_argument("--min-rows", type=int, default=30, help="skip very short flights")
    args = parser.parse_args()

    rows: list[dict] = []
    skipped = 0
    for flight, samples in fetch_flights(args.user_id):
        if len(samples) < args.min_rows:
            skipped += 1
            continue
        rows.extend(rows_from_db(flight, samples, args.cells))

    args.out.mkdir(parents=True, exist_ok=True)
    with open(args.out / "telemetry.csv", "w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "synthetic": False,
        "rows": len(rows),
        "flights": len({r["flight_id"] for r in rows}),
        "skipped_short_flights": skipped,
        "anomaly_severity_threshold": ANOMALY_SEVERITY_THRESHOLD,
        "note": "Real MAVLink flights are unlabeled; see ml/export_db.py docstring.",
        "columns": COLUMNS,
    }
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(f"Exported {len(rows):,} rows from {manifest['flights']} flights to {args.out}/")


if __name__ == "__main__":
    main()
