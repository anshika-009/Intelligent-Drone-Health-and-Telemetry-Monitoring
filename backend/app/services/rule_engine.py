"""
Edge rule engine (battery voltage + vibration).

Fixes compared with the previous version:

  * Battery bands are CONTIGUOUS. Before, 11.00-11.10 V and 10.50-10.80 V
    fell through every branch and were reported as "STABLE".
  * Thresholds are per-cell, so the pack size is configuration
    (BATTERY_CELLS, default 3) instead of a hard-coded 3S assumption.
  * Vibration is computed from the fluctuation of the accelerometer
    magnitude (gravity removed), not from the raw |a| which is ~9.8 m/s^2
    even on a motionless aircraft.
"""

from __future__ import annotations

import os
from collections import deque

from app.services.health.vibration import VibrationEstimator

# Per-cell LiPo bands (3S equivalents in brackets).
CELL_NORMAL_ABOVE = 3.70      # (11.10 V)
CELL_WARNING_ABOVE = 3.60     # (10.80 V)
CELL_CRITICAL_ABOVE = 3.40    # (10.20 V)
# at or below CELL_CRITICAL_ABOVE -> EMERGENCY

VIBRATION_CRITICAL_G = 0.65


class IDHTMRuleEngine:
    def __init__(self, telemetry_rate_hz: int = 5, cells: int | None = None) -> None:
        # 2 seconds of samples for the moving-average voltage filter.
        self.voltage_window: deque[float] = deque(maxlen=2 * telemetry_rate_hz)
        self.cells = cells or int(os.environ.get("BATTERY_CELLS", "3"))
        self.vibration = VibrationEstimator(window=5 * telemetry_rate_hz * 2)

    def get_filtered_voltage(self, current_voltage: float) -> float:
        self.voltage_window.append(current_voltage)
        return sum(self.voltage_window) / len(self.voltage_window)

    def evaluate_battery_state(self, current_voltage: float) -> dict:
        avg_vpack = self.get_filtered_voltage(current_voltage)
        per_cell = avg_vpack / self.cells

        if per_cell > CELL_NORMAL_ABOVE:
            status, action = "NORMAL", "Normal flight operations"
        elif per_cell > CELL_WARNING_ABOVE:
            status, action = "WARNING", "Restrict high-throttle climbs"
        elif per_cell > CELL_CRITICAL_ABOVE:
            status, action = "CRITICAL", "Trigger automated RTL"
        else:
            status, action = "EMERGENCY", "Immediate emergency landing"

        return {
            "status": status,
            "action": action,
            "pack_voltage": round(avg_vpack, 3),
            "cell_voltage": round(per_cell, 3),
        }

    def evaluate_motor_health(self, ax, ay, az) -> dict:
        vibration_g = self.vibration.update(ax, ay, az)

        if vibration_g is None:
            return {
                "vibration_alert": False,
                "rms_value": None,
                "risk": "Insufficient data",
            }

        if vibration_g > VIBRATION_CRITICAL_G:
            return {
                "vibration_alert": True,
                "rms_value": vibration_g,
                "risk": "Severe mechanical failure risk",
            }

        return {"vibration_alert": False, "rms_value": vibration_g, "risk": "Normal"}
