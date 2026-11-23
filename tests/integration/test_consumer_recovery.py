"""Actual owner quarantine/readiness and audited partition release on built images."""
import base64
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import pytest
import requests

PASSENGER = os.getenv("PASSENGER_SVC_URL", "http://localhost:8002")
ROOT = Path(__file__).resolve().parents[2]


def wait_for(check, timeout=40):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.1)
    raise AssertionError("Owner recovery did not converge")


def test_poison_command_is_durable_degraded_and_ordered_until_audited_recovery():
    try:
        requests.get(PASSENGER + "/ready", timeout=10).raise_for_status()
    except requests.RequestException:
        if os.getenv("REQUIRE_LIVE_STACK") == "1":
            pytest.fail("Passenger owner unavailable")
        pytest.skip("Live stack unavailable")
    from neo4j import GraphDatabase
    lanes = requests.get(PASSENGER + "/api/v1/flow/configuration", timeout=10).json()["values"]["lanes_b"]
    command_id = "rc16-http-" + uuid4().hex
    bad_value = b"\xff" + command_id.encode()
    command = {"command_id": command_id, "command_type": "OpenSecurityLane", "payload": {"terminal": "B", "lanes_open": lanes}}
    publish = '''
import json,sys
from confluent_kafka import Producer
value=json.load(sys.stdin)
p=Producer({'bootstrap.servers':'kafka:9092','enable.idempotence':True})
positions=[]
def ack(error,message):
    assert not error
    positions.append(message.offset())
p.produce('passengers.commands',partition=0,value=json.dumps(dict(value,command_id=value['command_id']+'-prefix')),callback=ack)
p.produce('passengers.commands',partition=0,value=b'\\xff'+value['command_id'].encode(),callback=ack)
p.produce('passengers.commands',partition=0,value=json.dumps(value),callback=ack)
assert p.flush(15)==0 and len(positions)==3
print(json.dumps(positions))
'''
    result = subprocess.run(["docker", "compose", "exec", "-T", "passenger-service", "python", "-c", publish],
        cwd=ROOT, input=json.dumps(command), text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    _, first_offset, _ = json.loads(result.stdout.strip().splitlines()[-1])
    driver = GraphDatabase.driver(os.getenv("NEO4J_URI", "bolt://localhost:7687"), auth=(
        os.getenv("NEO4J_USER", "neo4j"), os.getenv("NEO4J_PASSWORD", "art-digital-twin")))
    endpoint = PASSENGER + "/internal/consumer-failures"
    failure = None

    def receipt(identity=command_id):
        with driver.session() as session:
            row = session.run("MATCH(r:CommandReceipt {id:$id}) RETURN r.event_type AS kind", id=identity).single()
            return row["kind"] if row else None

    try:
        def quarantined():
            response = requests.get(endpoint, timeout=10)
            response.raise_for_status()
            return next((row for row in response.json()["failures"]
                         if row["topic"] == "passengers.commands" and row["offset"] == first_offset), None)
        failure = wait_for(quarantined)
        assert base64.b64decode(json.loads(failure["raw_document"])["value"]) == bad_value
        assert requests.get(PASSENGER + "/ready", timeout=10).status_code == 503
        health = requests.get(PASSENGER + "/health", timeout=10).json()["consumer"]["failures"]
        assert health["pax-commands-svc"]["degraded"]
        wait_for(lambda: 'consumer_quarantined_inputs{consumer_group="pax-commands-svc"} 1.0'
                 in requests.get(PASSENGER + "/metrics", timeout=10).text)
        assert receipt(command_id + "-prefix") == "CommandExecuted"
        assert receipt() is None, "Later command overtook quarantined partition input"
        action_url = endpoint + "/" + failure["id"] + "/actions"
        response = requests.post(action_url, json={"action": "retry", "actor": "integration-operator",
            "reason": "RC16 proves failed retry remains quarantined"}, timeout=10)
        assert response.status_code == 202, response.text
        def retry_failed():
            row = requests.get(endpoint + "/" + failure["id"], timeout=10).json()
            return row if row["status"] == "open" and not row.get("request_id") and row.get("last_retry_error") else None
        assert wait_for(retry_failed)["attempts"] >= 2
        assert receipt() is None
        body = {"action": "reject", "actor": "integration-operator", "reason": "RC16 malformed bytes retained as audited history",
                "request_id": command_id + "-reject"}
        response = requests.post(action_url, json=body, timeout=10)
        assert response.status_code == 202, response.text
        assert wait_for(receipt) == "CommandExecuted"
        wait_for(lambda: requests.get(PASSENGER + "/ready", timeout=10).status_code == 200)
        retained = requests.get(endpoint + "/" + failure["id"], timeout=10).json()
        assert retained["status"] == "rejected" and retained["raw_document"] == failure["raw_document"]
        repeated = requests.post(action_url, json=body, timeout=10)
        assert repeated.status_code == 202 and repeated.json()["state"] == "rejected"
    finally:
        if failure:
            current = requests.get(endpoint + "/" + failure["id"], timeout=10).json()
            if current["status"] == "open" and not current.get("request_id"):
                requests.post(endpoint + "/" + failure["id"] + "/actions", json={"action": "reject",
                    "actor": "integration-cleanup", "reason": "Retain malformed fixture and release validation partition"}, timeout=10).raise_for_status()
        driver.close()
