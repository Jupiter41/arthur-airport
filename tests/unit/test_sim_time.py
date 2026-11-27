"""Offset-equivalent timestamps retain the same simulation instant."""
from datetime import datetime, timezone, timedelta

import pytest

from tests.conftest import import_service_module


@pytest.mark.parametrize("value", [
    "2024-06-15T10:00:00Z", "2024-06-15T12:00:00+02:00",
    "2024-06-15T03:00:00-07:00", "2024-06-15T10:00:00",
    datetime(2024, 6, 15, 12, tzinfo=timezone(timedelta(hours=2))),
])
def test_equivalent_instants_across_envelope_and_flight_view(value):
    import_service_module("flight", "services.state_machine")
    from _common.sim_time import parse_sim_time
    from _common.events import EventEnvelope
    from _common.flight_view import _iso

    expected = datetime(2024, 6, 15, 10)
    assert parse_sim_time(value) == expected
    assert _iso(value) == expected.isoformat()
    envelope = EventEnvelope(event_type="Test", sim_time=value, producer="test", payload={})
    assert envelope.sim_time == expected


def test_flight_view_fences_offset_replay_by_instant():
    import_service_module("flight", "services.state_machine")
    from _common.flight_view import FlightView

    view = FlightView()
    view.apply("FlightStatusChanged", {"flight_id": "offset-test", "new_status": "airborne"},
               "2024-06-15T12:00:00+02:00")
    assert not view.apply("FlightStatusChanged", {"flight_id": "offset-test", "new_status": "boarding"},
                          "2024-06-15T02:59:59-07:00")
    assert view.get("offset-test")["status"] == "airborne"


@pytest.mark.parametrize("owner", ["flight", "passenger", "baggage", "weather", "incident"])
@pytest.mark.parametrize("at", ["2024-06-15T12:00:00+02:00", "2024-06-15T03:00:00-07:00"])
def test_owner_ingestion_compares_the_utc_instant(owner, at, monkeypatch):
    import importlib
    import sys
    from types import ModuleType
    from unittest.mock import MagicMock

    import_service_module(owner, "db.neo4j")
    metrics = ModuleType("metrics")
    metrics.__getattr__ = lambda name: MagicMock()
    monkeypatch.setitem(sys.modules, "metrics", metrics)
    consumer = importlib.import_module("kafka.consumer")
    parsed = consumer._validate_envelope({
        "event_type": "SimClockTick", "sim_time": at, "payload": {},
    })
    assert parsed[0] == "SimClockTick"
    instant = parsed[1] if owner in {"passenger", "baggage"} else parsed[2]
    assert instant == datetime(2024, 6, 15, 10)
