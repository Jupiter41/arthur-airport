"""RC16 real broker offsets, process death, owner effects and durable alerts."""
import base64
from collections import Counter
import json
import os
import subprocess
from uuid import uuid4

import pytest

from tests.live_transactions.test_domain_transactions import ROOT

pytestmark = pytest.mark.skipif(os.getenv("G1_DISPOSABLE_STACK") != "1", reason="Disposable G1 stack required")


def worker(mode, *, owner="passenger", code=0, **args):
    result = subprocess.run([
        "docker", "compose", "run", "--rm", "-T", "--no-deps",
        "-v", f"{ROOT}/tests/live_transactions:/g1-tests:ro", owner + "-service",
        "python", "/g1-tests/rc16_worker.py",
    ], input=json.dumps({"mode": mode, "owner": owner, **args}), cwd=ROOT,
        capture_output=True, text=True, timeout=120)
    assert result.returncode == code, result.stdout + result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1]) if code == 0 else None


@pytest.mark.parametrize("exit_point", ["during-quarantine", "before-ack", "after-ack"])
def test_malformed_quarantine_survives_process_exit_and_releases_ordered_work_only_after_audited_rejection(exit_point):
    group = "rc16-" + uuid4().hex
    worker("seed", group=group)
    positions = worker("publish", group=group, malformed=True)
    worker("consume", group=group, positions=positions, exit=exit_point, code={"during-quarantine": 35, "before-ack": 31, "after-ack": 32}[exit_point])
    snapshot = worker("snapshot", group=group)
    if exit_point == "during-quarantine":
        assert snapshot["failures"] == [] and snapshot["pending_alerts"] == []
        assert worker("offsets", group=group)["0"] < 0
        worker("consume", group=group, positions=positions)
        snapshot = worker("snapshot", group=group)
    [failure] = snapshot["failures"]
    assert failure["offset"] == positions["first"]["offset"]
    raw = json.loads(failure["raw_document"])
    assert base64.b64decode(raw["value"]) == b"\xffRC16 malformed"
    assert raw["headers"] == [["binary", "/w=="]]
    assert raw["key"] == "AHN5bnRoZXRpYw=="
    if exit_point == "before-ack":
        worker("consume", group=group, positions=positions)
    blocked = worker("snapshot", group=group)
    assert [row["status"] for row in blocked["passengers"]] == ["booked", "airborne", "booked"]
    offsets = worker("offsets", group=group)
    assert offsets["0"] == positions["first"]["offset"] + 1
    assert offsets["1"] == positions["other"]["offset"] + 1
    request = worker("request", group=group, action="reject", request_id=group + "-reject")
    assert worker("request", group=group, action="reject", request_id=request["id"])["id"] == request["id"]
    worker("consume", group=group, positions=positions)
    final = worker("snapshot", group=group)
    assert not final["failures"] and final["all"][0]["status"] == "rejected"
    assert [row["status"] for row in final["passengers"]] == ["booked", "airborne", "airborne"]
    assert len(final["passenger_facts"]) == 2
    worker("drain", group=group)
    events = worker("alerts", group=group)
    assert {event["event_type"] for event in events} == {
        "ConsumerInputQuarantined", "ConsumerRecoveryRequested", "ConsumerInputRejected"}
    assert all(event["sim_time"] is None for event in events)


@pytest.mark.parametrize(("owner", "fault"), [("passenger", "reject"), ("cost", "after-commit")])
def test_valid_owner_fact_is_retained_and_retried_without_duplicate_domain_or_financial_effects(owner, fault):
    group = "rc16-" + uuid4().hex
    worker("seed", owner=owner, group=group)
    positions = worker("publish", owner=owner, group=group)
    worker("consume", owner=owner, group=group, positions=positions, fault=fault)
    before = worker("snapshot", owner=owner, group=group)
    assert before["failures"][0]["category"] == "rejected"
    # Valid inputs have no discard operation; repair and replay is the only resolution.
    assert "never rejection" in worker("request", owner=owner, group=group, action="reject", expect_refusal=True)["refused"]
    if owner == "passenger":
        worker("request", owner=owner, group=group, action="retry")
        worker("consume", owner=owner, group=group, positions=positions, fault="reject", stop_after_retry=True)
        failed = worker("snapshot", owner=owner, group=group)["failures"][0]
        assert failed["status"] == "open" and not failed.get("request_id")
        assert "ValueError" in failed["last_retry_error"]
    worker("request", owner=owner, group=group, action="retry")
    if owner == "passenger":
        worker("consume", owner=owner, group=group, positions=positions, recovery_crash=True, code=34)
        pending = worker("snapshot", owner=owner, group=group)
        assert pending["failures"][0].get("request_id")
        assert len(pending["passenger_facts"]) == 2
    worker("consume", owner=owner, group=group, positions=positions)
    after = worker("snapshot", owner=owner, group=group)
    assert not after["failures"] and after["all"][0]["status"] == "recovered"
    if owner == "passenger":
        assert [row["status"] for row in after["passengers"]] == ["airborne"] * 3
        assert len(after["passenger_facts"]) == 3
    else:
        original = next(row for row in before["costs"] if row["source"] == "g1-rc16-input-0")
        recovered = next(row for row in after["costs"] if row["source"] == "g1-rc16-input-0")
        assert original["n"] > 0 and set(original["ids"]) == set(recovered["ids"])
        assert {row["source"] for row in after["costs"]} == {f"g1-rc16-input-{n}" for n in range(3)}


def test_transient_dispatch_errors_retry_then_commit_without_quarantine():
    group = "rc16-" + uuid4().hex
    worker("seed", group=group)
    positions = worker("publish", group=group)
    result = worker("consume", group=group, positions=positions, fault="transient")
    assert result["calls"] == 3
    assert worker("snapshot", group=group)["failures"] == []


def test_quarantine_and_alert_rollback_together_then_alert_ack_gap_redelivers_stable_ids():
    group = "rc16-" + uuid4().hex
    worker("seed", group=group)
    assert worker("rollback", group=group)["rolled_back"]
    positions = worker("publish", group=group, malformed=True)
    worker("consume", group=group, positions=positions)
    pending = worker("snapshot", group=group)["pending_alerts"]
    worker("drain", group=group, ack_gap=True, code=33)
    assert worker("snapshot", group=group)["pending_alerts"] == pending
    worker("drain", group=group)
    counts = Counter(event["event_id"] for event in worker("alerts", group=group))
    assert counts and all(count >= 2 for count in counts.values())
    assert worker("snapshot", group=group)["pending_alerts"] == []


def test_independent_consumers_initialize_shared_failure_schema_concurrently():
    from concurrent.futures import ThreadPoolExecutor
    worker("seed")
    worker("drop-schema")
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: worker("initialize"), range(6)))
    assert all(result["initialized"] for result in results)
