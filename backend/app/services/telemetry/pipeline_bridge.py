"""
Telemetry Pipeline Bridge
-------------------------

The main FastAPI application owns ONE PipelineRunner.

This bridge only converts the already-running pipeline state
into the backend telemetry format.

IMPORTANT:

    Do NOT create another PipelineRunner here.

Otherwise two independent MAVLink consumers may read from
the same UDP stream.
"""

import sys
from pathlib import Path
from typing import Any


REPOSITORY_ROOT = Path(__file__).resolve().parents[4]
PIPELINE_ROOT = REPOSITORY_ROOT / "telemetry_pipeline"

if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))
if str(PIPELINE_ROOT) not in sys.path:
    sys.path.insert(0, str(PIPELINE_ROOT))

try:
    from telemetry_pipeline.src.integration.backend_adapter import (
        adapt_to_backend,
    )
except ImportError:  # telemetry_pipeline/ not present: scenario mode only
    adapt_to_backend = None


# The PipelineRunner is injected by main.py.
_pipeline_runner = None


def set_pipeline_runner(runner: Any) -> None:
    """
    Registers the single PipelineRunner owned by FastAPI.
    """

    global _pipeline_runner

    _pipeline_runner = runner


def get_latest_telemetry() -> dict[str, Any]:
    """
    Returns the latest state from the shared telemetry pipeline.

    This function does NOT poll MAVLink.

    The background telemetry loop in main.py is responsible
    for polling the pipeline.
    """

    if _pipeline_runner is None:
        raise RuntimeError(
            "Telemetry pipeline has not been initialized."
        )

    state = _pipeline_runner.get_state()

    if adapt_to_backend is None:
        # Scenario source already emits the backend format.
        return dict(state)

    return adapt_to_backend(state)
