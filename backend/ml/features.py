"""Windowed features shared by training and serving.

One function, ``compute_window_features``, turns a short window of telemetry
samples into a fixed set of numbers. Training calls it through
``flight_features`` (many windows per recorded flight) and the live backend
calls it through ``FeatureWindow`` (one rolling window). Because both paths
use the same function there is no train/serve skew; tests/test_features.py
checks that the two paths agree.

Conventions
-----------
* Missing is NaN, never 0 and never a "neutral" value. ``valid_*`` features
  give the fraction of usable samples per sensor group so a model can tell
  "reads zero" from "no data".
* Battery voltage is converted to volts PER CELL, so 3S and 4S packs share
  one scale. Pass the pack's cell count.
* Vibration is recomputed from the IMU axes with gravity removed (per-axis
  standard deviation inside the window, in g). It does not use the raw
  acceleration magnitude, which is ~9.8 m/s^2 at rest.
* Slopes are per minute. Windows are time-based: (end - window_s, end].

Bump FEATURE_SCHEMA_VERSION when a feature is added, removed or redefined,
and store it next to any trained model.
"""

from __future__ import annotations

import math
from collections import deque
from typing import Iterator, Mapping, Optional, Sequence

import numpy as np

FEATURE_SCHEMA_VERSION = 1
G = 9.80665

PHASES = ("ground", "climb", "hover", "cruise", "descent")
MOTOR_KEYS = ("motor_1", "motor_2", "motor_3", "motor_4")

FEATURE_NAMES = [
    "n_samples",
    # battery
    "cell_voltage_mean", "cell_voltage_min", "cell_voltage_slope_per_min",
    "battery_current_mean", "battery_current_std",
    "battery_pct_slope_per_min", "internal_resistance_ohm",
    # vibration / motors
    "vibration_g", "vibration_axis_max_g", "vibration_reported_mean",
    "motor_mean", "motor_spread",
    # motion
    "ground_speed_mean", "ground_speed_std", "vertical_speed_mean",
    "phase_code",
    # thermal
    "temperature_mean", "temperature_slope_per_min",
    # links
    "signal_mean", "signal_min", "signal_slope_per_min",
    "gps_sats_min", "gps_fix_frac",
    # fraction of usable samples per sensor group (0..1)
    "valid_battery", "valid_imu", "valid_motors",
    "valid_signal", "valid_gps", "valid_temperature",
]

# Features whose normal level differs per airframe: used for per-drone
# baselines (see fit_baseline / apply_baseline).
BASELINE_FEATURES = [
    "vibration_g", "internal_resistance_ohm", "temperature_mean",
    "motor_spread", "battery_current_mean",
]


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def normalize_sample(sample: Mapping) -> dict:
    """Return a flat copy: expands a ``motor_outputs`` list (live state) into
    motor_1..motor_4 (CSV / DB layout)."""
    out = dict(sample)
    motors = out.get("motor_outputs")
    if motors is not None and "motor_1" not in out:
        for key, value in zip(MOTOR_KEYS, motors):
            out[key] = value
    return out


def _col(samples: Sequence[Mapping], key: str) -> np.ndarray:
    """Column as float array, NaN where missing/None/non-finite."""
    out = np.full(len(samples), np.nan)
    for i, s in enumerate(samples):
        v = s.get(key)
        if v is None:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(f):
            out[i] = f
    return out


def _valid_frac(*cols: np.ndarray) -> float:
    if not cols or len(cols[0]) == 0:
        return 0.0
    ok = np.ones(len(cols[0]), dtype=bool)
    for c in cols:
        ok &= np.isfinite(c)
    return float(ok.mean())


def _nanmean(x: np.ndarray) -> float:
    x = x[np.isfinite(x)]
    return float(x.mean()) if len(x) else math.nan


def _nanstd(x: np.ndarray, min_n: int = 2) -> float:
    x = x[np.isfinite(x)]
    return float(x.std()) if len(x) >= min_n else math.nan


def _nanmin(x: np.ndarray) -> float:
    x = x[np.isfinite(x)]
    return float(x.min()) if len(x) else math.nan


def _slope_per_min(t: np.ndarray, y: np.ndarray, min_n: int = 3) -> float:
    ok = np.isfinite(y) & np.isfinite(t)
    if ok.sum() < min_n or np.ptp(t[ok]) <= 0:
        return math.nan
    return float(np.polyfit(t[ok], y[ok], 1)[0] * 60.0)


def _phase_code(alt: float, vs: float, speed: float) -> float:
    """Coarse flight phase from window means. NaN if not enough signal."""
    if math.isnan(vs) and math.isnan(speed):
        return math.nan
    if not math.isnan(alt) and not math.isnan(speed) and alt < 1.0 and speed < 0.5:
        return float(PHASES.index("ground"))
    if not math.isnan(vs) and vs > 1.0:
        return float(PHASES.index("climb"))
    if not math.isnan(vs) and vs < -1.0:
        return float(PHASES.index("descent"))
    if not math.isnan(speed) and speed < 1.0:
        return float(PHASES.index("hover"))
    return float(PHASES.index("cruise"))


def _internal_resistance(cell_v: np.ndarray, current: np.ndarray) -> float:
    """Per-cell internal resistance (ohm) from the voltage-vs-current slope.

    Needs real load variation inside the window; otherwise the estimate is
    unreliable and NaN is returned. A non-negative slope is physically
    meaningless (noise) and also gives NaN.
    """
    ok = np.isfinite(cell_v) & np.isfinite(current)
    if ok.sum() < 5 or np.std(current[ok]) < 1.0:
        return math.nan
    slope = np.polyfit(current[ok], cell_v[ok], 1)[0]
    return float(-slope) if slope < 0 else math.nan


# --------------------------------------------------------------------------
# core
# --------------------------------------------------------------------------
def compute_window_features(
    samples: Sequence[Mapping],
    cells: int,
    min_samples: int = 3,
) -> dict[str, float]:
    """Features of one window. Every key of FEATURE_NAMES is always present.

    ``samples`` need a ``t`` (seconds) and any of the SIGNAL_COLUMNS in
    ml/schema.py (or the live state dict). Returns NaNs for everything but
    ``n_samples`` when the window has fewer than ``min_samples`` samples.
    """
    feats = {name: math.nan for name in FEATURE_NAMES}
    feats["n_samples"] = float(len(samples))
    if len(samples) < min_samples:
        return feats

    samples = [normalize_sample(s) for s in samples]
    t = _col(samples, "t")

    # battery
    cells = max(int(cells), 1)
    cell_v = _col(samples, "battery_voltage") / cells
    cur = _col(samples, "battery_current")
    feats["cell_voltage_mean"] = _nanmean(cell_v)
    feats["cell_voltage_min"] = _nanmin(cell_v)
    feats["cell_voltage_slope_per_min"] = _slope_per_min(t, cell_v)
    feats["battery_current_mean"] = _nanmean(cur)
    feats["battery_current_std"] = _nanstd(cur)
    feats["battery_pct_slope_per_min"] = _slope_per_min(
        t, _col(samples, "battery_percentage"))
    feats["internal_resistance_ohm"] = _internal_resistance(cell_v, cur)
    feats["valid_battery"] = _valid_frac(cell_v)

    # vibration from IMU, gravity removed by subtracting each axis' window mean
    ax, ay, az = (_col(samples, k) for k in ("ax", "ay", "az"))
    feats["valid_imu"] = _valid_frac(ax, ay, az)
    ok = np.isfinite(ax) & np.isfinite(ay) & np.isfinite(az)
    if ok.sum() >= min_samples:
        stds = np.array([ax[ok].std(), ay[ok].std(), az[ok].std()])
        feats["vibration_g"] = float(np.sqrt((stds ** 2).sum()) / G)
        feats["vibration_axis_max_g"] = float(stds.max() / G)
    feats["vibration_reported_mean"] = _nanmean(_col(samples, "vibration"))

    # motors
    motors = np.vstack([_col(samples, k) for k in MOTOR_KEYS])  # 4 x n
    feats["valid_motors"] = _valid_frac(*motors)
    if np.isfinite(motors).any():
        per_motor = np.array([_nanmean(m) for m in motors])
        feats["motor_mean"] = float(np.nanmean(per_motor))
        if np.isfinite(per_motor).sum() >= 2:
            feats["motor_spread"] = float(
                np.nanmax(per_motor) - np.nanmin(per_motor))

    # motion + phase
    speed = _col(samples, "ground_speed")
    vs = _col(samples, "vertical_speed")
    feats["ground_speed_mean"] = _nanmean(speed)
    feats["ground_speed_std"] = _nanstd(speed)
    feats["vertical_speed_mean"] = _nanmean(vs)
    feats["phase_code"] = _phase_code(
        _nanmean(_col(samples, "altitude")),
        feats["vertical_speed_mean"], feats["ground_speed_mean"])

    # thermal
    temp = _col(samples, "temperature")
    feats["temperature_mean"] = _nanmean(temp)
    feats["temperature_slope_per_min"] = _slope_per_min(t, temp)
    feats["valid_temperature"] = _valid_frac(temp)

    # links
    sig = _col(samples, "signal_strength")
    feats["signal_mean"] = _nanmean(sig)
    feats["signal_min"] = _nanmin(sig)
    feats["signal_slope_per_min"] = _slope_per_min(t, sig)
    feats["valid_signal"] = _valid_frac(sig)

    sats = _col(samples, "gps_satellites")
    fix = _col(samples, "gps_fix")
    feats["gps_sats_min"] = _nanmin(sats)
    feats["gps_fix_frac"] = _nanmean(fix)
    feats["valid_gps"] = _valid_frac(sats, fix)
    return feats


# --------------------------------------------------------------------------
# training path: many windows per recorded flight
# --------------------------------------------------------------------------
def iter_windows(
    samples: Sequence[Mapping],
    window_s: float = 10.0,
    stride_s: float = 5.0,
) -> Iterator[tuple[float, list[Mapping]]]:
    """Yield (window_end_t, samples) for windows (end - window_s, end].

    ``samples`` must be sorted by ``t``. The first window ends at
    first_t + window_s so every window spans the full length.
    """
    if not samples:
        return
    t = np.array([float(s["t"]) for s in samples])
    end = t[0] + window_s
    while end <= t[-1] + 1e-9:
        lo = np.searchsorted(t, end - window_s, side="right")
        hi = np.searchsorted(t, end, side="right")
        yield float(end), list(samples[lo:hi])
        end += stride_s


def flight_features(
    samples: Sequence[Mapping],
    cells: int,
    window_s: float = 10.0,
    stride_s: float = 5.0,
    min_samples: int = 3,
) -> list[dict[str, float]]:
    """Feature rows for one flight. Each row also has ``t_end``."""
    rows = []
    for end, window in iter_windows(samples, window_s, stride_s):
        row = compute_window_features(window, cells, min_samples)
        row["t_end"] = end
        rows.append(row)
    return rows


# --------------------------------------------------------------------------
# serving path: one rolling window
# --------------------------------------------------------------------------
class FeatureWindow:
    """Rolling window for the live backend. ``push`` every sample (with its
    time in seconds), call ``features`` at the inference rate (1-2 Hz)."""

    def __init__(self, cells: int, window_s: float = 10.0,
                 min_samples: int = 3) -> None:
        self.cells = cells
        self.window_s = window_s
        self.min_samples = min_samples
        self._buf: deque[dict] = deque()

    def reset(self) -> None:
        self._buf.clear()

    def push(self, sample: Mapping, t: float) -> None:
        s = normalize_sample(sample)
        s["t"] = float(t)
        self._buf.append(s)
        self._prune(t)

    def _prune(self, now: float) -> None:
        while self._buf and self._buf[0]["t"] <= now - self.window_s:
            self._buf.popleft()

    def features(self) -> Optional[dict[str, float]]:
        """Features of the current window, or None until it has enough
        samples (callers should fall back to rules in that case)."""
        if len(self._buf) < self.min_samples:
            return None
        return compute_window_features(
            list(self._buf), self.cells, self.min_samples)


# --------------------------------------------------------------------------
# per-drone baselines and missing-value filling
# --------------------------------------------------------------------------
def fit_baseline(
    rows: Sequence[Mapping[str, float]],
    names: Sequence[str] = BASELINE_FEATURES,
) -> dict[str, dict[str, float]]:
    """Robust (median / MAD) baseline per feature from NORMAL flights of one
    airframe. Features with fewer than 5 valid values are skipped."""
    base: dict[str, dict[str, float]] = {}
    for name in names:
        x = np.array([r.get(name, math.nan) for r in rows], dtype=float)
        x = x[np.isfinite(x)]
        if len(x) < 5:
            continue
        med = float(np.median(x))
        mad = float(np.median(np.abs(x - med))) * 1.4826
        base[name] = {"median": med, "scale": max(mad, 1e-6)}
    return base


def apply_baseline(
    feats: Mapping[str, float],
    baseline: Mapping[str, Mapping[str, float]],
) -> dict[str, float]:
    """Add ``<name>_z`` (robust z-score vs this drone's own normal)."""
    out = dict(feats)
    for name, b in baseline.items():
        v = feats.get(name, math.nan)
        out[f"{name}_z"] = (
            (v - b["median"]) / b["scale"] if math.isfinite(v) else math.nan)
    return out


def fill_missing(
    feats: Mapping[str, float],
    fill: Mapping[str, float],
) -> dict[str, float]:
    """Replace NaN with training-set medians (``fill``) for models that
    cannot take NaN. The valid_* features still record what was missing."""
    return {
        k: (fill.get(k, 0.0) if not math.isfinite(v) else v)
        for k, v in feats.items()
    }
