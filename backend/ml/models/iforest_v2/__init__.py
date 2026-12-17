"""Packaged Isolation Forest v2 model directory.

Never calls ``joblib.load`` at import time; callers invoke ``load_model()``
explicitly, which resolves paths relative to ``Path(__file__)``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import joblib

MODEL_DIR = Path(__file__).resolve().parent


def load_model(model_dir: str | Path | None = None) -> tuple[Any, dict[str, Any]]:
    """Load ``(estimator, model_meta)`` from ``model_dir`` (default: this folder)."""
    if model_dir is None:
        base = MODEL_DIR
    else:
        p = Path(model_dir)
        base = p if p.is_absolute() else (MODEL_DIR.parents[2] / p).resolve()
    meta_path = base / "model_meta.json"
    model_path = base / "model.joblib"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    model = joblib.load(model_path)
    return model, meta
