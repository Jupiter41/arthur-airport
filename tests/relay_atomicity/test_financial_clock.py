"""Real broker inputs and independent-process financial clock acceptance."""
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from neo4j import GraphDatabase
import pytest

from tests.relay_atomicity.test_closeout import BROKER, URI, ROOT, send

pytestmark = pytest.mark.skipif(os.getenv("RC1819_DISPOSABLE") != "1", reason="isolated project required")


def test_future_quarantine_delayed_replay_clock_recovery_and_graph_epoch_restore():
    driver = GraphDatabase.driver(URI, auth=("neo4j", "art-digital-twin"))
    group = "rc17-" + uuid4().hex

    def query(text, **params):
        return [row.data() for row in driver.execute_query(text, parameters_=params).records]

    def worker(topic=None, offset=None, drain=False):
        args = {"topic": topic, "offset": offset, "group": group, "broker": BROKER, "drain": drain}
        proc = subprocess.run([sys.executable, str(Path(__file__).with_name("cost_clock_worker.py"))],
            cwd=ROOT, input=json.dumps(args), capture_output=True, text=True, timeout=60,
            env={**os.environ, "NEO4J_URI": URI, "KAFKA_BROKERS": BROKER})
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def deliver(topic, kind, at, payload):
        offset, identity = send(topic, kind, at, payload)
        worker(topic, offset)
        return identity

    query("MERGE (:Airport {icao:'RC17'})")
    deliver("sim.clock", "SimClockTick", "2024-06-15T10:00:00Z", {"day_of_sim": 1})
    checkpoint = query("MATCH(s:CostRuntime) RETURN s.document AS document")[0]["document"]
    query("CREATE (:Flight {id:$id, aircraft_type:'A320', pax_count:100, direction:'departure', distance_km:1200})", id=group)
    payload = {"flight_id": group, "new_status": "departed"}
    future = deliver("flights.events", "FlightStatusChanged", "2030-01-01T12:00:00Z", payload)
    assert not query("MATCH(i:CostInbox {id:$id}) RETURN i", id=future)
    assert not query("MATCH(c:CostRecord {source_event_id:$id}) RETURN c", id=future)
    assert query("MATCH(f:ConsumerFailure {consumer_group:$group}) RETURN f", group=group)
    delayed = deliver("flights.events", "FlightStatusChanged", "2024-06-15T11:59:00+02:00", payload)
    assert query("MATCH(i:CostInbox {id:$id}) RETURN i", id=delayed)
    early = deliver("flights.events", "FlightStatusChanged", "2024-06-15T10:01:00Z", payload)
    assert query("MATCH(p:CostPendingInput {id:$id}) RETURN p", id=early)
    assert not query("MATCH(i:CostInbox {id:$id}) RETURN i", id=early)
    deliver("sim.clock", "SimClockTick", "2024-06-15T03:01:00-07:00", {"day_of_sim": 1})
    worker(drain=True)
    assert query("MATCH(i:CostInbox {id:$id}) RETURN i", id=early)
    assert not query("MATCH(p:CostPendingInput {id:$id}) RETURN p", id=early)
    counts = query("MATCH(c:CostRecord {source_event_id:$id}) RETURN count(c) AS n", id=early)
    assert counts[0]["n"] > 0
    worker(drain=True)
    assert query("MATCH(c:CostRecord {source_event_id:$id}) RETURN count(c) AS n", id=early) == counts
    labels = ["CostRuntime", "CostInbox", "CostPendingInput", "CostRecord", "CarbonRecord", "CostOutbox"]
    snapshot = {label: query(f"MATCH(n:{label}) RETURN properties(n) AS props") for label in labels}
    # Exercise the reset's removal and snapshot restore of all financial owner state.
    for label in labels:
        query(f"MATCH(n:{label}) DETACH DELETE n")
    deliver("sim.clock", "SimClockTick", "2025-01-01T10:00:00Z", {"day_of_sim": 1})
    foreign = deliver("flights.events", "FlightStatusChanged", "2024-06-15T10:00:00Z", payload)
    assert not query("MATCH(i:CostInbox {id:$id}) RETURN i", id=foreign)
    for label in labels:
        query(f"MATCH(n:{label}) DETACH DELETE n")
        for node in snapshot[label]:
            query(f"CREATE(n:{label}) SET n=$props", props=node["props"])
    worker(drain=True)
    assert query("MATCH(i:CostInbox {id:$id}) RETURN i", id=early)
    assert query("MATCH(c:CostRecord {source_event_id:$id}) RETURN count(c) AS n", id=early) == counts
    # A restored runtime is the authoritative clock for subsequent acceptance.
    query("MATCH(s:CostRuntime) SET s.document=$document", document=checkpoint)
    worker(drain=True)
    assert json.loads(query("MATCH(s:CostRuntime) RETURN s.document AS d")[0]["d"])["clock_date"] == "2024-06-15T10:00:00"
    driver.close()
