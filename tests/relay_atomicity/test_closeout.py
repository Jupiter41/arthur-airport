"""RC18/19 regression gates. Run only against the isolated loopback Compose project."""
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

from confluent_kafka import Consumer, Producer, TopicPartition
from neo4j import GraphDatabase
import pytest

ROOT = Path(__file__).resolve().parents[2]
BROKER = "127.0.0.1:49092"
URI = "bolt://127.0.0.1:47687"
pytestmark = pytest.mark.skipif(os.getenv("RC1819_DISPOSABLE") != "1", reason="isolated RC1819 project required")


def send(topic, kind, at, payload):
    event = {"event_type": kind, "event_id": str(uuid4()), "sim_time": at, "payload": payload}
    return send_envelope(topic, event), event["event_id"]


def send_envelope(topic, event):
    producer = Producer({"bootstrap.servers": BROKER})
    offsets = []

    def delivered(error, msg):
        assert error is None
        offsets.append(msg.offset())

    producer.produce(topic, partition=0, value=json.dumps(event), callback=delivered)
    assert producer.flush(10) == 0
    return offsets[0]


def worker(owner, phase, *args, code=0):
    proc = subprocess.run([sys.executable, str(Path(__file__).with_name("owner_worker.py")),
                           owner, phase, *map(str, args)], cwd=ROOT, capture_output=True,
                          text=True, timeout=60, env={**os.environ, "NEO4J_URI": URI,
                          "KAFKA_BROKERS": BROKER, "WEATHER_SOURCE": "simulated",
                          "PROB_SYSTEM_FAILURE_PER_HR": "0", "PROB_SECURITY_BREACH_PER_HR": "0",
                          "PROB_RUNWAY_INCURSION_PER_HR": "0", "PROB_BAGGAGE_FIRE_PER_HR": "0"})
    assert proc.returncode == code, proc.stdout + proc.stderr


def test_gateway_restart_with_committed_backlog():
    subprocess.run(["node", "scripts/verify-relay-restart.cjs"], cwd=ROOT / "services/api-gateway",
                   env={**os.environ, "KAFKA_BROKERS": BROKER}, timeout=90, check=True)


@pytest.mark.parametrize("owner", ["weather", "incident"])
def test_owner_crashes_and_broker_replay(owner):
    driver = GraphDatabase.driver(URI, auth=("neo4j", "art-digital-twin"))
    group = "rc19-" + uuid4().hex
    label = owner.title()
    output_topics = ["weather.events"] if owner == "weather" else ["incidents.events", "incidents.alerts"]

    def rows(query, **params):
        return [record.data() for record in driver.execute_query(query, parameters_=params).records]

    def pending():
        return [json.loads(row["document"]) for row in rows(
            f"MATCH (e:{label}Outbox) RETURN e.document AS document ORDER BY e.revision, e.position")]

    def snapshot():
        return rows(f"MATCH (s:{label}Runtime) RETURN s.document AS document, s.revision AS revision")

    rows("MERGE (:Airport {icao:'TEST'})")
    # Use a later tick on reruns so the durable checkpoint does not fence the test itself.
    previous = snapshot()
    last = None
    if previous and previous[0]["document"]:
        encoded = json.loads(previous[0]["document"])["state"]["value"]
        last = dict(encoded).get("sim_time")
    clock = (datetime.fromisoformat(last["value"]) + timedelta(days=1) if last else datetime(2024, 7, 1, 6))
    clock = clock.replace(minute=30)

    if owner == "incident":
        topic = "incidents.inject"
        offset, event_id = send(topic, "InjectIncident", clock.isoformat(),
                                {"type": "system_failure", "severity": "low", "location": group})
        for phase, code in [("rollback", 0), ("before-commit", 41)]:
            worker(owner, phase, topic, offset, group, code=code)
            assert not rows("MATCH (i:Incident {location:$loc}) RETURN i.id", loc=group)
            assert not rows("MATCH (i:IncidentInbox {id:$id}) RETURN i.id", id=event_id)
            assert not pending()
        worker(owner, "after-commit", topic, offset, group, code=42)
        created = pending()
        assert {r["envelope"]["event_type"] for r in created} == {"IncidentCreated", "IncidentAlert"}
        worker(owner, "replay", topic, offset, group)
        assert pending() == created
        assert len(rows("MATCH (i:Incident {location:$loc}) RETURN i.id", loc=group)) == 1
        assert len(rows("MATCH (i:IncidentInbox {id:$id}) RETURN i.id", id=event_id)) == 1
        worker(owner, "deliver")
    topic = "sim.clock"
    offset, _ = send(topic, "SimClockTick", clock.isoformat(), {"step_minutes": 180})
    original = snapshot()
    count = rows("MATCH (w:WeatherState) RETURN count(w) AS n")

    for phase, code in [("rollback", 0), ("before-commit", 41)]:
        worker(owner, phase, topic, offset, group, code=code)
        assert not pending()
        assert (snapshot() or [{}])[0].get("document") == (original or [{}])[0].get("document")
        if owner == "weather":
            assert rows("MATCH (w:WeatherState) RETURN count(w) AS n") == count
        else:
            [incident] = rows("MATCH (i:Incident {location:$loc}) RETURN properties(i) AS i", loc=group)
            assert incident["i"]["status"] == "active" and incident["i"]["ttr_remaining"] > 0
    worker(owner, "after-commit", topic, offset, group, code=42)
    staged = pending()
    kinds = {row["envelope"]["event_type"] for row in staged}
    if owner == "weather":
        assert "METARIssued" in kinds
        if not original or not original[0].get("document"):
            assert "WeatherStateChanged" in kinds
        assert rows("MATCH (:Airport)-[:CURRENT_WEATHER]->(w:WeatherState) RETURN w.id")
    else:
        assert {"IncidentTTRChanged", "IncidentStatusChanged", "IncidentAlert"} <= kinds
        assert rows("MATCH (i:Incident {location:$loc}) RETURN i.status AS s, i.ttr_remaining AS t",
                    loc=group) == [{"s": "resolved", "t": 0}]
    after = snapshot()
    worker(owner, "replay", topic, offset, group)
    assert pending() == staged and snapshot() == after

    reader = Consumer({"bootstrap.servers": BROKER, "group.id": group + "-audit"})
    partitions = [TopicPartition(t, n) for t in output_topics
                  for n in reader.list_topics(t, timeout=10).topics[t].partitions]
    for part in partitions:
        part.offset = reader.get_watermark_offsets(part, timeout=10)[1]
    reader.assign(partitions)
    worker(owner, "deliver-before-ack", code=43)
    assert pending() == staged
    worker(owner, "deliver")
    assert not pending()
    expected = {row["envelope"]["event_id"]: row for row in staged}
    counts = dict.fromkeys(expected, 0)
    deadline = time.monotonic() + 15
    while min(counts.values()) < 2 and time.monotonic() < deadline:
        message = reader.poll(0.5)
        if message and not message.error():
            envelope = json.loads(message.value())
            if envelope["event_id"] in expected:
                row = expected[envelope["event_id"]]
                assert (message.topic(), message.key(), envelope) == (
                    row["topic"], row["key"].encode() if row["key"] else None, row["envelope"])
                counts[envelope["event_id"]] += 1
    assert set(counts.values()) == {2}, counts
    reader.close()
    driver.close()

def test_incident_command_receipt_and_children_share_resolution_transaction():
    owner = "incident"
    group = "rc19-command-" + uuid4().hex
    driver = GraphDatabase.driver(URI, auth=("neo4j", "art-digital-twin"))

    def query(text, **kwargs):
        return [record.data() for record in driver.execute_query(text, parameters_=kwargs).records]

    def facts():
        return [json.loads(row["doc"])["envelope"] for row in query(
            "MATCH (e:IncidentOutbox) RETURN e.document AS doc ORDER BY e.revision,e.position")]

    # A command is evaluated against the committed simulation clock.
    runtime = query("MATCH (s:IncidentRuntime) RETURN s.document AS doc")
    at = datetime(2024, 7, 1)
    if runtime and runtime[0]["doc"]:
        stored = dict(json.loads(runtime[0]["doc"])["state"]["value"]).get("sim_time")
        if stored:
            at = datetime.fromisoformat(stored["value"]) + timedelta(minutes=1)
    offset, _ = send("sim.clock", "SimClockTick", at.isoformat(), {"step_minutes": 1})
    worker(owner, "apply", "sim.clock", offset, group)
    worker(owner, "deliver")
    offset, _ = send("incidents.inject", "InjectIncident", at.isoformat(),
                     {"type": "runway_incursion", "severity": "high", "location": group})
    worker(owner, "apply", "incidents.inject", offset, group)
    [root] = query("MATCH (i:Incident {location:$loc, cascade_depth:0}) RETURN i.id AS id", loc=group)
    assert len(query("MATCH (:Incident {id:$id})-[:SPAWNED]->(c) RETURN c", id=root["id"])) == 1
    worker(owner, "deliver")
    command = {"command_type": "ResolveIncident", "command_id": group,
               "payload": {"incident_id": root["id"], "note": "test recovery"}}
    topic = "incidents.commands"
    offset = send_envelope(topic, command)
    for phase, code in [("rollback", 0), ("before-commit", 41)]:
        worker(owner, phase, topic, offset, group, code=code)
        assert not facts()
        assert not query("MATCH (r:CommandReceipt {id:$id}) RETURN r", id=group)
        assert query("MATCH (i:Incident {location:$loc}) RETURN DISTINCT i.status AS status",
                     loc=group) == [{"status": "active"}]
    worker(owner, "after-commit", topic, offset, group, code=42)
    staged = facts()
    assert sorted(f["event_type"] for f in staged) == sorted(
        ["IncidentStatusChanged", "IncidentAlert"] * 2 + ["CommandExecuted"])
    assert query("MATCH (i:Incident {location:$loc}) RETURN DISTINCT i.status AS status",
                 loc=group) == [{"status": "resolved"}]
    worker(owner, "apply", topic, offset, group)
    assert facts() == staged
    worker(owner, "deliver")
    offset = send_envelope(topic, command)
    worker(owner, "apply", topic, offset, group)
    assert [f["event_type"] for f in facts()] == ["CommandExecuted"]
    worker(owner, "deliver")
    # A queued descendant of a resolved parent must not appear after restart.
    offset, _ = send("sim.clock", "SimClockTick", (at + timedelta(minutes=3)).isoformat(),
                     {"step_minutes": 3})
    worker(owner, "apply", "sim.clock", offset, group)
    assert len(query("MATCH (i:Incident {location:$loc}) RETURN i.id", loc=group)) == 2
    worker(owner, "deliver")
    driver.close()
