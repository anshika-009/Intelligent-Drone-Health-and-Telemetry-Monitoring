"""
Scenario telemetry source
-------------------------

A deterministic, physically-consistent telemetry generator that is used
when no MAVLink pipeline is available (or TELEMETRY_SOURCE=scenario).

It exposes the same small interface main.py uses on PipelineRunner:

    is_active, start(), stop(), poll_available() -> int, get_state() -> dict

and ALSO emits a ground-truth label (`sim_fault_label`) for every sample.
Those labels are what the later ML steps train and evaluate against.

Fault profiles live in app/simulator/scenarios/*.json:

    {
      "id": "low_battery", "label": "...", "description": "...",
      "faults": [
        {"label": "battery_depletion", "signal": "battery_percentage",
         "type": "ramp", "start_s": 10, "end_s": 90, "to": 12},
        {"label": "gps_degradation", "signal": "gps_fix",
         "type": "set", "start_s": 40, "value": false}
      ]
    }

Fault types
  ramp : the signal drifts away from its nominal trend, reaching `to`
         (the nominal value at end_s is the reference) at end_s, and then
         keeps following the nominal trend with that constant offset - so
         a depleted battery keeps draining, a hot motor keeps warming.
  set  : from start_s onwards the value is forced to `value`.

Each sample also carries `sim_fault_severity` (0..1): how far the faulted
signals have actually deviated from what they would have been without the
fault, normalised per signal (SEVERITY_SCALE). A fault that has *started*
(it is in `sim_fault_label`) can still have severity ~0, so training labels
should be derived from severity, not from the label string.

Randomised flights (see backend/ml/generate_dataset.py) pass `spec` (an
ad-hoc scenario dict) and `params` (nominal-flight variation) instead of a
scenario id.

Derived signals stay consistent with the faults: pack voltage follows
the (possibly faulted) battery percentage with load sag, accelerometer
noise scales with the (possibly faulted) vibration level, and so on.
"""

from __future__ import annotations

import json
import math
import os
import random
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

G = 9.80665
SCENARIO_DIR = Path(__file__).resolve().parents[2] / "simulator" / "scenarios"

# How much deviation counts as "fully faulted" for each signal.
SEVERITY_SCALE = {
    "battery_percentage": 40.0,
    "signal_strength": 50.0,
    "vibration": 0.6,
    "temperature": 25.0,
    "gps_satellites": 8.0,
}

DEFAULT_PARAMS = {
    "battery_start": 96.0,     # % at t=0
    "drain_per_s": 0.03,       # % per second
    "signal_base": 92.0,
    "vib_base": 0.12,          # g
    "temp_base": 38.0,         # deg C at t=0
    "temp_rise": 7.0,          # deg C added as the airframe warms up
    "noise_scale": 1.0,
}

# State-of-charge -> open-circuit cell voltage (LiPo, piecewise linear).
_OCV = [(0, 3.30), (10, 3.50), (20, 3.62), (50, 3.78), (80, 3.98), (100, 4.20)]


def load_scenarios(directory: Path = SCENARIO_DIR) -> dict[str, dict]:
    scenarios: dict[str, dict] = {}
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text())
        scenarios[data["id"]] = data
    return scenarios


def _ocv(soc: float) -> float:
    soc = max(0.0, min(100.0, soc))
    for (x0, y0), (x1, y1) in zip(_OCV, _OCV[1:]):
        if soc <= x1:
            return y0 + (y1 - y0) * (soc - x0) / (x1 - x0)
    return _OCV[-1][1]


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


class ScenarioSource:
    def __init__(
        self,
        scenario: str = "normal",
        seed: int | None = None,
        sample_hz: float = 5.0,
        speed: float | None = None,
        cells: int | None = None,
        spec: dict | None = None,
        params: dict | None = None,
        start_time: datetime | None = None,
    ) -> None:
        self.scenarios = load_scenarios()
        if spec is not None:
            self.scenarios[spec["id"]] = spec
            scenario = spec["id"]
        if scenario not in self.scenarios:
            raise KeyError(scenario)

        self.params = {**DEFAULT_PARAMS, **(params or {})}
        # Fixed start makes generated timestamps reproducible (datasets).
        self.start_time = start_time

        self.scenario_id = scenario
        self.seed = int(os.environ.get("SIM_SEED", "42")) if seed is None else seed
        self.sample_hz = sample_hz
        self.speed = float(os.environ.get("SIM_SPEED", "1.0")) if speed is None else speed
        self.cells = cells or int(os.environ.get("BATTERY_CELLS", "3"))

        self.home_lat = float(os.environ.get("SIM_HOME_LAT", "37.7749"))
        self.home_lon = float(os.environ.get("SIM_HOME_LON", "-122.4194"))
        self.radius_m = 150.0
        self.period_s = 120.0

        self._active = False
        self._last_wall = 0.0
        self._acc_dt = 0.0
        self._started_at = datetime.now(timezone.utc)
        self._reset_state()

    # ------------------------------------------------------------------
    # PipelineRunner-compatible interface
    # ------------------------------------------------------------------
    @property
    def is_active(self) -> bool:
        return self._active

    def start(self) -> None:
        self._reset_state()
        self._active = True
        self._last_wall = time.monotonic()

    def stop(self) -> None:
        self._active = False

    def poll_available(self) -> int:
        """Advance by wall-clock time. Returns 1 when a new sample was
        produced, 0 otherwise (called at ~50 Hz by main.py)."""
        if not self._active:
            return 0
        now = time.monotonic()
        self._acc_dt += (now - self._last_wall) * self.speed
        self._last_wall = now
        step = 1.0 / self.sample_hz
        if self._acc_dt < step:
            return 0
        n = int(self._acc_dt // step)
        self._acc_dt -= n * step
        self.step(n * step)
        return 1

    def get_state(self) -> dict[str, Any]:
        return dict(self._state)

    # ------------------------------------------------------------------
    # Scenario control
    # ------------------------------------------------------------------
    @property
    def scenario(self) -> str:
        return self.scenario_id

    def set_scenario(self, scenario: str) -> None:
        if scenario not in self.scenarios:
            raise KeyError(scenario)
        self.scenario_id = scenario
        self._reset_state()

    def list_scenarios(self) -> list[dict[str, str]]:
        return [
            {"id": s["id"], "label": s["label"], "description": s["description"]}
            for s in self.scenarios.values()
        ]

    # ------------------------------------------------------------------
    # Simulation
    # ------------------------------------------------------------------
    def _reset_state(self) -> None:
        self.t = 0.0
        self._rng = random.Random(f"{self.seed}:{self.scenario_id}")
        self._started_at = self.start_time or datetime.now(timezone.utc)
        self._state: dict[str, Any] = {}

    def _nominal(self, t: float) -> dict[str, float]:
        rng = self._rng
        p = self.params
        n = p["noise_scale"]
        load = 0.55 + 0.10 * math.sin(t / 7.0)
        return {
            "battery_percentage": p["battery_start"] - p["drain_per_s"] * t,
            "signal_strength": p["signal_base"] + 3.0 * math.sin(t / 11.0) + rng.gauss(0, 0.8 * n),
            "gps_satellites": 13.0 + rng.choice([-1, 0, 0, 1]),
            "vibration": max(
                0.02,
                p["vib_base"] + 0.03 * (load - 0.55) / 0.1 + rng.gauss(0, 0.01 * n),
            ),
            "temperature": p["temp_base"]
            + p["temp_rise"] * (1 - math.exp(-t / 120.0))
            + rng.gauss(0, 0.2 * n),
            "gps_fix": True,
            "_load": load,
        }

    def _nominal_mean(self, t: float, signal: str) -> float:
        """Noise-free nominal value of a signal at time t (used as the
        reference a ramp fault is measured against)."""
        p = self.params
        load = 0.55 + 0.10 * math.sin(t / 7.0)
        if signal == "battery_percentage":
            return p["battery_start"] - p["drain_per_s"] * t
        if signal == "signal_strength":
            return p["signal_base"] + 3.0 * math.sin(t / 11.0)
        if signal == "vibration":
            return p["vib_base"] + 0.03 * (load - 0.55) / 0.1
        if signal == "temperature":
            return p["temp_base"] + p["temp_rise"] * (1 - math.exp(-t / 120.0))
        if signal == "gps_satellites":
            return 13.0
        raise KeyError(signal)

    def _apply_faults(
        self, values: dict[str, Any], t: float
    ) -> tuple[list[str], dict[str, float]]:
        """Apply active faults in place. Returns (active labels, severity
        per label in 0..1 measured as deviation from the unfaulted value)."""
        severities: dict[str, float] = {}
        for fault in self.scenarios[self.scenario_id]["faults"]:
            start = fault["start_s"]
            if t < start:
                continue
            signal = fault["signal"]
            before = values[signal]
            if fault["type"] == "ramp":
                end = fault["end_s"]
                progress = _clamp((t - start) / max(end - start, 1e-9), 0.0, 1.0)
                offset = fault["to"] - self._nominal_mean(end, signal)
                after = before + offset * progress
            elif fault["type"] == "set":
                after = fault["value"]
            else:
                raise ValueError(f"unknown fault type {fault['type']!r}")
            values[signal] = after

            if signal == "gps_fix":
                deviation = 1.0 if (before and not after) else 0.0
            else:
                deviation = min(1.0, abs(after - before) / SEVERITY_SCALE[signal])
            label = fault["label"]
            severities[label] = max(severities.get(label, 0.0), deviation)
        return sorted(severities), severities

    def step(self, dt: float) -> dict[str, Any]:
        """Advance the simulation by dt seconds and return the new sample."""
        self.t += dt
        t = self.t
        rng = self._rng

        v = self._nominal(t)
        labels, severities = self._apply_faults(v, t)
        load = v.pop("_load")

        battery = _clamp(v["battery_percentage"], 0.0, 100.0)
        signal = _clamp(v["signal_strength"], 0.0, 100.0)
        vibration = max(0.0, v["vibration"])
        temperature = v["temperature"]
        satellites = int(_clamp(round(v["gps_satellites"]), 0, 30))
        gps_fix = bool(v["gps_fix"]) and satellites >= 4

        # Battery: voltage follows SoC with load sag.
        current = 25.0 * load + rng.gauss(0, 0.4)
        cell_v = _ocv(battery) - 0.004 * current
        voltage = self.cells * cell_v

        # Flight path: climb, then circle around home.
        angle = 2 * math.pi * t / self.period_s
        altitude = min(60.0, 6.0 * t)
        d_lat = self.radius_m * math.cos(angle) / 111_320.0
        d_lon = (
            self.radius_m * math.sin(angle)
            / (111_320.0 * math.cos(math.radians(self.home_lat)))
        )
        speed = 2 * math.pi * self.radius_m / self.period_s
        heading = (math.degrees(angle) + 90.0) % 360.0

        # IMU: gravity on z, noise on all axes (m/s^2). Per-axis sigma is
        # vibration*g/sqrt(3) so that VibrationEstimator (which combines the
        # three axes) recovers `vibration` in g.
        sigma = vibration * G / math.sqrt(3.0)
        ax = rng.gauss(0, sigma)
        ay = rng.gauss(0, sigma)
        az = G + rng.gauss(0, sigma)

        # Motors: base throttle, motor 2 compensates for imbalance.
        base = load * 100.0
        motors = [base + rng.gauss(0, 0.6) for _ in range(4)]
        motors[1] += max(0.0, (vibration - 0.12) * 20.0)
        motors = [round(_clamp(m, 0.0, 100.0), 1) for m in motors]

        remaining_min = int(max(0.0, battery * 0.21))

        self._state = {
            "timestamp": (self._started_at + timedelta(seconds=t)).isoformat(),
            "drone_id": "DRONE-01",
            "flight_id": "FLT-SIM-01",
            "source": "simulator",
            "latitude": self.home_lat + d_lat,
            "longitude": self.home_lon + d_lon,
            "altitude": round(altitude, 2),
            "ground_speed": round(speed, 2),
            "airspeed": round(speed + rng.gauss(0, 0.2), 2),
            "vertical_speed": 6.0 if altitude < 60.0 else round(rng.gauss(0, 0.1), 2),
            "heading": round(heading, 1),
            "flight_mode": "AUTO",
            "battery_percentage": round(battery, 2),
            "battery_voltage": round(voltage, 3),
            "battery_current": round(current, 2),
            "estimated_remaining_flight_time": remaining_min,
            "signal_strength": round(signal, 1),
            "gps_fix": gps_fix,
            "gps_satellites": satellites,
            "ax": round(ax, 4),
            "ay": round(ay, 4),
            "az": round(az, 4),
            "vibration": round(vibration, 4),
            "temperature": round(temperature, 2),
            "motor_outputs": motors,
            # Ground truth for ML training / evaluation (not a real sensor).
            "sim_scenario": self.scenario_id,
            "sim_fault_label": "+".join(labels) if labels else "normal",
            "sim_fault_severity": round(max(severities.values(), default=0.0), 4),
            "sim_fault_severities": {k: round(x, 4) for k, x in severities.items()},
        }
        return dict(self._state)
