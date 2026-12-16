import os
import sys
from pathlib import Path

# Tests never need MAVLink hardware or telemetry_pipeline/.
os.environ["TELEMETRY_SOURCE"] = "scenario"
os.environ.setdefault("SIM_SPEED", "20")

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
