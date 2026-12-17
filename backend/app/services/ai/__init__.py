"""AI hook: windowed features -> detector -> `ai` block (shadow mode).

Nothing here creates, changes or suppresses a rule alert."""

from app.services.ai.detector import Detector, RobustZDetector
from app.services.ai.registry import ModelLoadError, load_detector
from app.services.ai.service import AIService

__all__ = [
    "AIService", "Detector", "ModelLoadError", "RobustZDetector", "load_detector",
]
