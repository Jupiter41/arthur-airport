"""Safe offsets, bounded retries and lossless quarantine on the production loop."""
import asyncio
import base64
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services"))

from _common.consumer_failures import BrokerInput, InvalidEnvelope, policies  # noqa: E402
from _common.durable_consumer import FailurePolicy, run_durable_loop  # noqa: E402


class Message:
    def __init__(self, value, topic="flights.events", partition=0, offset=0):
        self.raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.coords = topic, partition, offset

    def value(self): return self.raw
    def key(self): return b"synthetic-key"
    def headers(self): return [("binary", b"\xff"), ("none", None)]
    def timestamp(self): return 1, 123456
    def topic(self): return self.coords[0]
    def partition(self): return self.coords[1]
    def offset(self): return self.coords[2]
    def error(self): return None


class Broker:
    def __init__(self, messages):
        self.messages = messages
        self.running = True
        self.closed = False
        self.commits = []
        self.pauses = []
        self.seeks = []

    def assignment(self):
        return [SimpleNamespace(topic=t, partition=p) for t, p in
                {(m.topic(), m.partition()) for m in self.messages}]

    def consume(self, *args, **kwargs):
        if self.messages:
            batch, self.messages = self.messages, []
            return batch
        self.running = False
        return []

    def pause(self, points): self.pauses.extend((p.topic, p.partition) for p in points)
    def seek(self, point): self.seeks.append((point.topic, point.partition, point.offset))
    def resume(self, points): pass
    def close(self): self.closed = True
    def commit(self, *, offsets, asynchronous):
        assert asynchronous is False
        self.commits.append({(p.topic, p.partition): p.offset for p in offsets})


class Store:
    def __init__(self, fail=False):
        self.rows = []
        self.fail = fail

    async def initialize(self): pass
    async def records(self): return self.rows
    async def stats(self): return {"quarantined": len(self.rows), "pending_alerts": 0}

    async def quarantine(self, source, error, attempts, phase):
        if self.fail:
            raise OSError("database unavailable")
        row = {"id": source.identity("test"), "topic": source.topic, "partition": source.partition,
               "offset": source.offset, "raw_document": source.raw_document, "status": "open",
               "category": "malformed" if isinstance(error, InvalidEnvelope) else "rejected",
               "attempts": attempts, "phase": phase}
        self.rows.append(row)
        return row


def event(kind="TestFact", **payload):
    return {"event_type": kind, "sim_time": "2100-01-01T12:00:00", "payload": payload}


@pytest.fixture(autouse=True)
def isolate_registry():
    old = dict(policies)
    policies.clear()
    yield
    policies.clear()
    policies.update(old)


def run(messages, dispatch, *, store=None, **kwargs):
    broker = Broker(messages)
    store = store or Store()
    policy = FailurePolicy("test", "test-service", lambda: None, store=store)
    asyncio.run(run_durable_loop(broker, dispatch, lambda: broker.running, None, policy,
                                publish_alerts=False, **kwargs))
    assert broker.closed
    return broker, store, policy


def test_malformed_bytes_retained_before_ack_other_partition_progresses_clock_waits():
    seen = []
    async def dispatch(envelope): seen.append(envelope["payload"]["id"])
    bad = Message(b"\xffbroken", offset=0)
    later = Message(event(id="later"), offset=1)
    healthy = Message(event(id="other"), partition=1)
    clock = Message(event("SimClockTick"), topic="sim.clock")
    broker, store, policy = run([bad, later, healthy, clock], dispatch)
    assert seen == ["other"]
    assert broker.commits == [{("flights.events", 0): 1, ("flights.events", 1): 1}]
    assert ("flights.events", 0, 1) in broker.seeks
    assert ("sim.clock", 0, 0) in broker.seeks
    raw = json.loads(store.rows[0]["raw_document"])
    assert base64.b64decode(raw["value"]) == b"\xffbroken"
    assert raw["headers"] == [["binary", "/w=="], ["none", None]]
    assert raw["timestamp"] == [1, 123456]
    assert policy.status["degraded"]


@pytest.mark.parametrize(("error", "count"), [(ValueError("valid but rejected"), 1), (RuntimeError("retryable"), 3)])
def test_handler_rejection_and_exhausted_retry_are_durable_barriers(error, count):
    attempts = []
    async def dispatch(envelope):
        attempts.append(envelope["event_id"])
        raise error
    broker, store, _ = run([Message(event())], dispatch)
    assert len(attempts) == count
    assert len(set(attempts)) == 1
    assert store.rows[0]["attempts"] == count
    assert broker.commits == [{("flights.events", 0): 1}]


def test_transient_failure_then_success_is_not_quarantined():
    attempts = []
    async def dispatch(envelope):
        attempts.append(envelope)
        if len(attempts) < 3:
            raise OSError("transient database interruption")
    broker, store, _ = run([Message(event())], dispatch)
    assert len(attempts) == 3 and not store.rows
    assert broker.commits == [{("flights.events", 0): 1}]


def test_storage_failure_cannot_ack_or_drop_the_failed_input():
    async def dispatch(envelope): raise ValueError("rejected")
    broker = Broker([Message(event())])
    policy = FailurePolicy("test", "test-service", lambda: None, store=Store(fail=True))
    with pytest.raises(OSError, match="database unavailable"):
        asyncio.run(run_durable_loop(broker, dispatch, lambda: broker.running, None, policy, publish_alerts=False))
    assert broker.closed and broker.commits == []


def test_invalid_clock_inside_coalesced_batch_cannot_erase_previous_valid_clock():
    seen = []
    async def dispatch(envelope): seen.append(envelope["sim_time"])
    first = Message(event("SimClockTick"), topic="sim.clock", offset=0)
    bad = Message(b"not json", topic="sim.clock", offset=1)
    last = Message(event("SimClockTick"), topic="sim.clock", offset=2)
    broker, store, _ = run([first, bad, last], dispatch)
    assert seen == ["2100-01-01T12:00:00"]
    assert store.rows[0]["offset"] == 1
    assert broker.commits == [{("sim.clock", 0): 2}]


@pytest.mark.parametrize("raw", [b"null", b"[]", b"{}", b'{"event_type":"X","sim_time":"bad","payload":{}}'])
def test_non_envelopes_are_malformed(raw):
    with pytest.raises(InvalidEnvelope):
        BrokerInput.capture(Message(raw)).decode()
