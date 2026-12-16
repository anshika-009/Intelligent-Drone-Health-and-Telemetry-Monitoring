"""
Vibration estimation from raw accelerometer samples.

Why this exists
---------------
Raw accelerometer values are NOT vibration: a motionless drone reads
1 g from gravity. Vibration is the *fluctuation* around the mean.

Method (same idea as ArduPilot's VIBE metric): keep a short sliding window
per axis, remove each axis' mean (this strips gravity and slow tilt), and
combine the per-axis standard deviations:

    vibration = sqrt(var_x + var_y + var_z) / g

Per-axis (not |a|) on purpose: a zero-mean shake along one axis barely
changes the acceleration *magnitude*, so a magnitude-based estimate would
miss it.

Units: input m/s^2, output g (thresholds in rules.py: 0.48 g warning,
0.65 g critical).
"""

from __future__ import annotations

import math
from collections import deque
from typing import Optional

G = 9.80665


def _variance(values: deque[float]) -> float:
    mean = sum(values) / len(values)
    return sum((v - mean) ** 2 for v in values) / len(values)


class VibrationEstimator:
    def __init__(self, window: int = 50, min_samples: int = 10) -> None:
        self._axes = tuple(deque(maxlen=window) for _ in range(3))
        self._min_samples = min_samples

    def reset(self) -> None:
        for axis in self._axes:
            axis.clear()

    def update(
        self,
        ax: Optional[float],
        ay: Optional[float],
        az: Optional[float],
    ) -> Optional[float]:
        """Add one sample (m/s^2). Returns vibration in g, or None while the
        window is warming up or an axis is unavailable."""

        if ax is None or ay is None or az is None:
            return None

        for axis, value in zip(self._axes, (ax, ay, az)):
            axis.append(value)

        if len(self._axes[0]) < self._min_samples:
            return None

        return math.sqrt(sum(_variance(a) for a in self._axes)) / G
