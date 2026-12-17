"""Column layout shared by the DB exporter and (in later steps) the SITL/real-data
loaders, feature engineering and training. Bump SCHEMA_VERSION when a
column is added, removed or changes meaning."""

SCHEMA_VERSION = 1

FAULT_TYPES = [
    "battery_depletion",
    "comms_degradation",
    "motor_bearing_wear",
    "gps_degradation",
]

# A fault counts as "present" once its signals have deviated this much
# (fraction of the per-signal scale in scenario_source.SEVERITY_SCALE).
ANOMALY_SEVERITY_THRESHOLD = 0.15

ID_COLUMNS = [
    "flight_id",      # str, unique per flight ("sim-0001", "db-42")
    "t",              # seconds since the first sample of the flight
    "timestamp",      # ISO 8601 UTC
    "split",          # train | val | test - assigned per FLIGHT, never per row
    "source",         # simulator | db-simulator | db-mavlink
    "flight_kind",    # normal | <fault type> | multi  (used to stratify splits)
    "battery_cells",
]

SIGNAL_COLUMNS = [
    "latitude", "longitude", "altitude",
    "ground_speed", "airspeed", "vertical_speed", "heading", "flight_mode",
    "battery_percentage", "battery_voltage", "battery_current",
    "signal_strength", "gps_fix", "gps_satellites",
    "ax", "ay", "az", "vibration", "temperature",
    "motor_1", "motor_2", "motor_3", "motor_4",
]

LABEL_COLUMNS = [
    "fault_severity",                                  # max over faults, 0..1
    *[f"sev_{f}" for f in FAULT_TYPES],                # per-fault severity
    "is_anomalous",                                    # any y_* is 1
    *[f"y_{f}" for f in FAULT_TYPES],                  # severity >= threshold
]

COLUMNS = ID_COLUMNS + SIGNAL_COLUMNS + LABEL_COLUMNS

# Signals that must never be empty in simulator-generated data.
REQUIRED_SIM_SIGNALS = [
    "battery_percentage", "battery_voltage", "signal_strength",
    "gps_satellites", "ax", "ay", "az", "vibration", "temperature",
]


def label_columns_from_severities(severities: dict[str, float]) -> dict:
    """Per-fault severity dict -> the label columns of one row (in the same
    order as LABEL_COLUMNS)."""
    sev = {f: round(float(severities.get(f, 0.0)), 4) for f in FAULT_TYPES}
    hit = {f: int(sev[f] >= ANOMALY_SEVERITY_THRESHOLD) for f in FAULT_TYPES}

    out: dict = {"fault_severity": round(max(severities.values(), default=0.0), 4)}
    out.update({f"sev_{f}": sev[f] for f in FAULT_TYPES})
    out["is_anomalous"] = int(any(hit.values()))
    out.update({f"y_{f}": hit[f] for f in FAULT_TYPES})
    assert list(out) == LABEL_COLUMNS
    return out
