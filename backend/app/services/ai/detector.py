"""Detectors that plug into the AI slot.

A detector turns one feature dict (ml/features.py) into an anomaly result.
``RobustZDetector`` is a statistical baseline, NOT a trained model: it learns
what "normal" looks like from the first seconds of the CURRENT flight and
scores how far later windows drift from it. Its limits are stated in ``info``
and shown in the UI. A trained model (Isolation Forest v2, see
docs/ML_TASKS.md) replaces it by implementing the same interface.

Result dict returned by ``score``:
    ready      False while still learning the baseline
    progress   0..1 warm-up progress (only meaningful when not ready)
    score      0..1 anomaly score (only when ready)
    top        up to 3 {feature, value, baseline, z} by |z| (only when ready)
"""

from __future__ import annotations

import math
from typing import Mapping, Protocol

import numpy as np


class Detector(Protocol):
    info: dict

    def reset(self) -> None: ...

    def score(self, feats: Mapping[str, float]) -> dict: ...


# Smallest deviation (in the feature's own unit) that counts as real change.
# Engineering judgement about sensor noise, NOT fitted to data. They stop a
# very quiet warm-up from turning ordinary noise into a huge z-score.
NOISE_FLOORS = {
    "vibration_g": 0.03,
    "motor_spread": 1.5,
    "temperature_slope_per_min": 1.0,
    "signal_mean": 4.0,
    "cell_voltage_mean": 0.15,
    "cell_voltage_slope_per_min": 0.03,
    "battery_current_mean": 3.0,
    "gps_sats_min": 1.5,
    "ground_speed_mean": 1.0,
}


class RobustZDetector:
    """Per-flight median/MAD baseline from the first ``warmup`` windows."""

    def __init__(self, warmup: int = 30, floors: Mapping[str, float] | None = None):
        self.warmup = warmup
        self.floors = dict(floors or NOISE_FLOORS)
        self.info = {
            "name": "robust-z-baseline",
            "kind": "statistical baseline (not a trained model)",
            "version": "0.1",
            "trained_on": "nothing: baseline is learned from the first "
                          f"{warmup} windows of each flight",
            "limits": [
                "a fault present from take-off becomes the baseline",
                "reports change from the start of the flight, not absolute health",
            ],
        }
        self.reset()

    def reset(self) -> None:
        self._seen: list[dict[str, float]] = []
        self._baseline: dict[str, tuple[float, float]] | None = None

    def _fit(self) -> None:
        base = {}
        for name, floor in self.floors.items():
            x = np.array([r.get(name, math.nan) for r in self._seen], dtype=float)
            x = x[np.isfinite(x)]
            if len(x) < 10:
                continue  # not enough valid values: feature is not scored
            med = float(np.median(x))
            mad = float(np.median(np.abs(x - med))) * 1.4826
            base[name] = (med, max(mad, floor))
        self._baseline = base

    def score(self, feats: Mapping[str, float]) -> dict:
        if self._baseline is None:
            self._seen.append({k: feats.get(k, math.nan) for k in self.floors})
            if len(self._seen) < self.warmup:
                return {"ready": False, "progress": len(self._seen) / self.warmup}
            self._fit()
            return {"ready": False, "progress": 1.0}

        zs = []
        for name, (med, scale) in self._baseline.items():
            v = feats.get(name, math.nan)
            if v is not None and math.isfinite(v):
                zs.append((name, float(v), med, (v - med) / scale))
        if not zs:
            return {"ready": True, "score": 0.0, "top": []}

        zs.sort(key=lambda r: abs(r[3]), reverse=True)
        z_max = abs(zs[0][3])
        # 0 up to |z|=2, 0.63 at 6, 0.86 at 10.
        score = 1.0 - math.exp(-max(0.0, z_max - 2.0) / 4.0)
        top = [
            {"feature": n, "value": round(v, 4), "baseline": round(m, 4),
             "z": round(z, 2)}
            for n, v, m, z in zs[:3]
        ]
        return {"ready": True, "score": round(score, 4), "top": top}


class IForestDetector:
    """Trained scikit-learn Isolation Forest v2 wrapper implementing ``Detector``."""

    def __init__(self, model: object, meta: Mapping) -> None:
        self._model = model
        self._meta = dict(meta)
        self._feature_names: list[str] = list(meta["feature_names"])
        self._medians: dict[str, float] = {
            k: float(v) for k, v in (meta.get("medians") or {}).items()
        }
        self._stats: dict[str, dict[str, float]] = dict(meta.get("feature_stats") or {})
        cal = meta.get("score_calibration") or {}
        self._raw_low = float(cal.get("raw_low", 0.35))
        self._raw_high = float(cal.get("raw_high", 0.78))
        self.threshold = float(meta["threshold"])

        limits = list(meta.get("limits") or [])
        if not limits:
            limits = [f"requires scikit-learn=={meta['sklearn_version']}"]

        self.info = {
            "name": str(meta.get("model_name", "iforest-v2")),
            "kind": "trained Isolation Forest",
            "version": str(meta.get("model_version", "2.0.0")),
            "trained_on": str(meta["trained_on"]),
            "threshold": self.threshold,
            "limits": limits,
        }

    def reset(self) -> None:
        # Stateless per-window scoring; nothing per-flight to clear.
        return None

    def _raw_to_score(self, raw_neg: float) -> float:
        span = max(self._raw_high - self._raw_low, 1e-6)
        return float(max(0.0, min(1.0, (raw_neg - self._raw_low) / span)))

    def score(self, feats: Mapping[str, float]) -> dict:
        from ml.features import fill_missing

        subset = {name: feats.get(name, math.nan) for name in self._feature_names}
        filled = fill_missing(subset, self._medians)
        vec = np.asarray([[filled[name] for name in self._feature_names]], dtype=float)
        raw_neg = float(-self._model.score_samples(vec)[0])
        score = self._raw_to_score(raw_neg)

        zs = []
        for name, st in self._stats.items():
            v = feats.get(name, math.nan)
            if v is None or not math.isfinite(float(v)):
                continue
            med = float(st["median"])
            scale = max(float(st["scale"]), 1e-6)
            zs.append((name, float(v), med, (float(v) - med) / scale))
        zs.sort(key=lambda r: abs(r[3]), reverse=True)
        top = [
            {"feature": n, "value": round(v, 4), "baseline": round(m, 4), "z": round(z, 2)}
            for n, v, m, z in zs[:3]
        ]
        return {"ready": True, "score": round(score, 4), "top": top}
