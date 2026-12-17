"""Pick the detector. Trained-model loading is validated here, but the
sklearn/ONNX detector itself arrives with the Isolation Forest v2 PR."""

from __future__ import annotations

import json
from pathlib import Path

from app.services.ai.detector import Detector, RobustZDetector
from ml.features import FEATURE_NAMES, FEATURE_SCHEMA_VERSION

REQUIRED_META = ("feature_names", "feature_schema_version", "sklearn_version",
                 "threshold", "trained_on")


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
            f"this backend computes v{FEATURE_SCHEMA_VERSION}")
    unknown = [n for n in meta["feature_names"] if n not in FEATURE_NAMES]
    if unknown:
        raise ModelLoadError(f"model needs unknown features {unknown}")


def load_detector(model_dir: str | None) -> tuple[Detector, str | None]:
    """Return (detector, note). Never raises: any problem falls back to the
    baseline and the reason is returned as ``note`` for the status block."""
    baseline = RobustZDetector()
    if not model_dir:
        return baseline, None
    try:
        meta_path = Path(model_dir) / "model_meta.json"
        validate_meta(json.loads(meta_path.read_text()))
        raise ModelLoadError(
            "trained-model detector not implemented yet; metadata is valid")
    except ModelLoadError as exc:
        return baseline, f"using baseline: {exc}"
    except Exception as exc:  # unreadable file, bad JSON, ...
        return baseline, f"using baseline: cannot read model ({exc})"
