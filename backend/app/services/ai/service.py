"""AIService: feeds telemetry into a rolling window, scores it at ~1 Hz and
exposes the result as the `ai` block of the WebSocket payload.

Guardrails (by design, tested):
  * shadow mode: the block is informational. This module never touches the
    rule engine, alerts or the health score.
  * stale input, not enough data, or any detector error -> status says so and
    `fallback_to_rules` is true; the rules keep working unchanged.
"""

from __future__ import annotations

import threading
from collections import deque
from datetime import datetime, timezone
from typing import Mapping, Optional

from app.services.ai.detector import Detector, RobustZDetector
from ml.features import FeatureWindow

WATCH_AT = 0.40
ANOMALY_AT = 0.70


def level_for(score: float) -> str:
    if score >= ANOMALY_AT:
        return "anomaly"
    if score >= WATCH_AT:
        return "watch"
    return "normal"


class AIService:
    def __init__(
        self,
        cells: int = 3,
        detector: Optional[Detector] = None,
        mode: str = "shadow",
        window_s: float = 10.0,
        push_hz: float = 5.0,
        stale_after_s: float = 3.0,
        history: int = 300,
        note: str | None = None,
    ) -> None:
        self.enabled = mode != "off"
        self.mode = mode
        self.detector = detector or RobustZDetector()
        self._window = FeatureWindow(cells=cells, window_s=window_s)
        self._push_gap = 1.0 / push_hz
        self._stale_after = stale_after_s
        self._note = note
        self._lock = threading.Lock()
        self._history: deque[dict] = deque(maxlen=history)
        self._reset_locked()

    # -- lifecycle ---------------------------------------------------------
    def _reset_locked(self) -> None:
        self._window.reset()
        self.detector.reset()
        self._last_push = -1e9
        self._last_seen: float | None = None
        self._latest = self._block("no_data")

    def reset(self) -> None:
        """New flight / scenario change: forget the window and the baseline."""
        with self._lock:
            self._reset_locked()
            self._history.clear()

    # -- feeding (cheap; called from the 50 Hz loop) ------------------------
    def observe(self, sample: Mapping, now: float) -> None:
        if not self.enabled:
            return
        with self._lock:
            self._last_seen = now
            if now - self._last_push >= self._push_gap:
                self._window.push(sample, now)
                self._last_push = now

    # -- inference (1 Hz, run off the event loop) ---------------------------
    def infer(self, now: float) -> dict:
        if not self.enabled:
            with self._lock:
                self._latest = self._block("disabled")
                return self._latest
        with self._lock:
            try:
                self._latest = self._infer_locked(now)
            except Exception as exc:  # detector bug must never break telemetry
                self._latest = self._block("error", error=f"{type(exc).__name__}: {exc}")
            self._record(self._latest)
            return self._latest

    def mark_error(self, message: str) -> None:
        with self._lock:
            self._latest = self._block("error", error=message)

    def _infer_locked(self, now: float) -> dict:
        if self._last_seen is None:
            return self._block("no_data")
        if now - self._last_seen > self._stale_after:
            return self._block("stale")
        feats = self._window.features()
        if feats is None:
            return self._block("warming_up", progress=0.0)
        res = self.detector.score(feats)
        if not res.get("ready"):
            return self._block("warming_up", progress=res.get("progress", 0.0))
        return self._block(
            "ok", score=res["score"], level=level_for(res["score"]),
            top=res.get("top", []),
            window={"samples": int(feats["n_samples"]),
                    "valid_imu": feats["valid_imu"],
                    "valid_battery": feats["valid_battery"]},
        )

    # -- output ---------------------------------------------------------------
    def _block(self, status: str, **extra) -> dict:
        block = {
            "enabled": self.enabled,
            "mode": self.mode,
            "status": status,
            "fallback_to_rules": status != "ok",
            "model": self.detector.info,
            "score": None,
            "level": None,
            "top_features": [],
            "warmup_progress": None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "note": self._note,
            "error": None,
        }
        if "score" in extra:
            block["score"], block["level"] = extra["score"], extra["level"]
            block["top_features"] = extra.get("top", [])
            block["window"] = extra.get("window")
        if "progress" in extra:
            block["warmup_progress"] = round(extra["progress"], 3)
        if "error" in extra:
            block["error"] = extra["error"]
        return block

    def _record(self, block: dict) -> None:
        self._history.append({
            "t": block["updated_at"], "status": block["status"],
            "score": block["score"], "level": block["level"],
            "top_features": block["top_features"],
        })

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self._latest)

    def recent(self, limit: int = 120) -> list[dict]:
        with self._lock:
            return list(self._history)[-limit:]
