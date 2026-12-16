"""
Real telemetry path -> corrected rule engine, without any socket.

The previous version of this test wrote a heartbeat-less .tlog and called
PipelineRunner.start(), whose connect() now blocks waiting for a HEARTBEAT,
so it hung forever. This version feeds MAVLink field dicts straight through
the pipeline's normalizer, aggregator and backend adapter instead.
"""

import sys
from pathlib import Path

import pytest

PIPELINE_ROOT = Path(__file__).resolve().parents[4] / "telemetry_pipeline"
sys.path.insert(0, str(PIPELINE_ROOT))

pytest.importorskip(
    "src.normalizer.mavlink_normalizer",
    reason="telemetry_pipeline/ is not present in this checkout",
)

from src.aggregator.state_aggregator import StateAggregator
from src.integration.backend_adapter import adapt_to_backend
from src.normalizer.mavlink_normalizer import MAVLinkNormalizer
from src.parser.mavlink_parser import ParsedMAVLinkMessage

from app.services.rule_engine import IDHTMRuleEngine


def feed(aggregator, normalizer, message_type: str, **fields) -> None:
    normalized = normalizer.normalize(ParsedMAVLinkMessage(message_type, fields))
    assert normalized
    aggregator.update(normalized)


def test_low_voltage_from_mavlink_is_critical():
    aggregator, normalizer = StateAggregator(), MAVLinkNormalizer()
    feed(aggregator, normalizer, "SYS_STATUS",
         voltage_battery=10300, current_battery=1500, battery_remaining=20)

    event = adapt_to_backend(aggregator.get_state())
    result = IDHTMRuleEngine(cells=3).evaluate_battery_state(event["battery_voltage"])

    assert event["battery_voltage"] == pytest.approx(10.3)
    assert result["status"] == "CRITICAL"
    assert result["action"] == "Trigger automated RTL"


def test_unknown_battery_remaining_stays_none_not_zero():
    aggregator, normalizer = StateAggregator(), MAVLinkNormalizer()
    feed(aggregator, normalizer, "SYS_STATUS",
         voltage_battery=12000, current_battery=-1, battery_remaining=-1)

    event = adapt_to_backend(aggregator.get_state())
    assert event["battery_percentage"] is None     # unknown must never become 0 %
    assert event["battery_current"] is None


def test_imu_stream_with_real_shaking_triggers_vibration_alert():
    aggregator, normalizer = StateAggregator(), MAVLinkNormalizer()
    engine = IDHTMRuleEngine()
    # +-2 g square wave on x, gravity on z (RAW_IMU units: milli-g-ish * 0.00981)
    result = None
    for i in range(60):
        xacc = 2039 if i % 2 else -2039
        feed(aggregator, normalizer, "RAW_IMU", xacc=xacc, yacc=0, zacc=1000, temperature=3500)
        e = adapt_to_backend(aggregator.get_state())
        result = engine.evaluate_motor_health(e["ax"], e["ay"], e["az"])
    assert result["vibration_alert"] is True


def test_steady_imu_stream_is_not_flagged():
    aggregator, normalizer = StateAggregator(), MAVLinkNormalizer()
    engine = IDHTMRuleEngine()
    result = None
    for _ in range(60):
        feed(aggregator, normalizer, "RAW_IMU", xacc=0, yacc=0, zacc=1000, temperature=3500)
        e = adapt_to_backend(aggregator.get_state())
        result = engine.evaluate_motor_health(e["ax"], e["ay"], e["az"])
    assert result["vibration_alert"] is False
