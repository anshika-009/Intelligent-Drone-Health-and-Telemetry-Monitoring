"""Pick the detector and validate packaged model metadata before loading."""

from __future__ import annotations

import json
import math
from pathlib import Path

from app.services.ai.detector import Detector, IForestDetector, RobustZDetector
from ml.features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION

REQUIRED_META = (
    "feature_names",
    "feature_schema_version",
    "sklearn_version",
    "threshold",
    "trained_on",
)

_BACKEND_ROOT = Path(__file__).resolve().parents[3]


class ModelLoadError(Exception):
    pass


def validate_meta(meta: dict) -> None:
    """Raise ModelLoadError if a model's metadata does not match this code."""
    missing = [k for k in REQUIRED_META if k not in meta]
    if missing:
        raise ModelLoadError(f"model_meta.json is missing {missing}")
    if meta["feature_schema_version"] != FEATURE_SCHEMA_VERSION:
        raise ModelLoadError(
            f"model uses feature schema v{meta['feature_schema_version']}, "
            f"this backend computes v{FEATURE_SCHEMA_VERSION}"
        )
    feature_names = meta["feature_names"]
    if not isinstance(feature_names, list) or not feature_names:
        raise ModelLoadError("model feature_names must be a non-empty list")
    unknown = [n for n in feature_names if n not in FEATURE_NAMES]
    if unknown:
        raise ModelLoadError(f"model needs unknown features {unknown}")
    threshold = meta["threshold"]
    if not isinstance(threshold, (int, float)) or not math.isfinite(float(threshold)):
        raise ModelLoadError(f"invalid threshold {threshold!r}")


def _resolve_model_dir(model_dir: str | Path) -> Path:
    path = Path(model_dir)
    if path.is_absolute():
        return path
    candidate = (_BACKEND_ROOT / path).resolve()
    return candidate if candidate.exists() else path.resolve()


def load_detector(model_dir: str | None) -> tuple[Detector, str | None]:
    """Return (detector, note). Never raises: any problem falls back to the
    baseline and the reason is returned as ``note`` for the status block."""
    baseline = RobustZDetector()
    if not model_dir:
        return baseline, None
    try:
        from ml.models.iforest_v2 import load_model

        resolved = _resolve_model_dir(model_dir)
        meta_path = resolved / "model_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        validate_meta(meta)
        model, meta = load_model(resolved)
        return IForestDetector(model, meta), None
    except ModelLoadError as exc:
        return baseline, f"using baseline: {exc}"
    except Exception as exc:  # unreadable file, bad JSON, missing model.joblib, sklearn mismatch
        return baseline, f"using baseline: cannot read model ({exc})"
