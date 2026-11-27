"""Independent RC16 crash/replay driver; uses baked owner code and real Kafka."""
import asyncio
from datetime import datetime
import json
import os
import sys
from uuid import uuid4

sys.path.insert(0, "/app")
from db import neo4j as db  # noqa: E402
from _common.consumer_failures import BrokerInput, FailureStore  # noqa: E402
from _common.durable_consumer import FailurePolicy, run_durable_loop  # noqa: E402
from confluent_kafka import Consumer, Producer, TopicPartition  # noqa: E402

ARGS = json.load(sys.stdin)
OWNER = ARGS.get("owner", "passenger")
GROUP = ARGS.get("group", "rc16-test")
SERVICE = OWNER + "-service"


async def query(statement, **params):
    async with db.get_driver().session() as session:
        return await (await session.run(statement, **params)).data()


def envelope(number):
    return {"event_id": f"g1-rc16-input-{number}", "event_type": "FlightStatusChanged",
            "sim_time": "2100-01-01T12:00:00", "payload": {
                "flight_id": f"g1-rc16-flight-{number}", "previous_status": "scheduled",
                "new_status": "airborne" if OWNER == "passenger" else "departed",
                "direction": "arrival" if OWNER == "passenger" else "departure",
                "aircraft_type": "A320", "pax_count": 1, "delay_minutes": 0}}


async def main():
    await db.wait_for_neo4j(max_attempts=1)
    if ARGS["mode"] not in {"initialize", "drop-schema"}:
        await db.create_constraints_and_indexes()
    assert (await query("MATCH(f:Flight) WHERE NOT f.id STARTS WITH 'g1-' RETURN count(f) AS n"))[0]["n"] == 0
    store = FailureStore(GROUP, SERVICE, db.get_driver)
    mode = ARGS["mode"]
    if mode == "drop-schema":
        for kind, names in [("CONSTRAINT", ["consumer_failure_runtime_id", "consumer_failure_id", "consumer_failure_action_id", "consumer_failure_outbox_id"]),
                            ("INDEX", ["consumer_failure_open", "consumer_failure_history", "consumer_failure_outbox"])]:
            for name in names:
                await query(f"DROP {kind} {name} IF EXISTS")
        await db.close_neo4j()
        print(json.dumps({"dropped": True}), flush=True)
        return
    await store.initialize()
    result = None
    if mode == "initialize":
        result = {"initialized": True}
    elif mode == "seed":
        await query("MATCH(n) WHERE n.id STARTS WITH 'g1-' DETACH DELETE n")
        for label in ["PassengerRuntime", "PassengerInbox", "PassengerOutbox", "CostRuntime", "CostInbox",
                      "CostOutbox", "CostRecord", "CarbonRecord", "CostPendingInput"]:
            await query(f"MATCH(n:{label}) DETACH DELETE n")
        await query("MATCH(n) WHERE n.consumer_group STARTS WITH 'rc16-' DETACH DELETE n")
        await db.create_constraints_and_indexes()
        await query("UNWIND range(0,2) AS n CREATE(f:Flight {id:'g1-rc16-flight-'+toString(n), "
            "direction:$direction,status:$status,flight_number:'ZZ001',aircraft_type:'A320',pax_count:1,"
            "delay_minutes:0,distance_km:1000,flight_type:'domestic',scheduled_time:'2100-01-01T12:00:00'}) "
            "CREATE(p:Passenger {id:'g1-rc16-pax-'+toString(n),name:'Synthetic Claimant',status:'booked', "
            "location_zone:'remote-origin',special_assistance:false,connection:false})-[:ON_FLIGHT]->(f)",
            direction="arrival" if OWNER == "passenger" else "departure",
            status="airborne" if OWNER == "passenger" else "departed")
        if OWNER == "cost":
            from services import ledger

            async def no_effects(event):
                pass

            await ledger.process({"event_id": "g1-rc16-clock", "event_type": "SimClockTick",
                "sim_time": "2100-01-01T12:00:00", "payload": {"day_of_sim": 1}}, no_effects)
        result = {"seeded": True}
    elif mode == "publish":
        producer = Producer({"bootstrap.servers": "kafka:9092", "enable.idempotence": True})
        positions = {}
        for name, partition, raw in [
            ("first", 0, b"\xffRC16 malformed" if ARGS.get("malformed") else json.dumps(envelope(0)).encode()),
            ("queued", 0, json.dumps(envelope(2)).encode()),
            ("other", 1, json.dumps(envelope(1)).encode()),
        ]:
            def ack(error, message, name=name):
                assert not error
                positions[name] = {"partition": message.partition(), "offset": message.offset()}
            producer.produce("flights.events", partition=partition, value=raw, key=b"\x00synthetic",
                             headers=[("binary", b"\xff")], callback=ack)
        assert producer.flush(15) == 0 and len(positions) == 3
        result = positions
    elif mode == "snapshot":
        result = {"failures": await store.records(limit=100), "all": [],
                  "stats": await store.stats(),
                  "passengers": await query("MATCH(p:Passenger) WHERE p.id STARTS WITH 'g1-rc16' RETURN p.id AS id,p.status AS status ORDER BY id"),
                  "costs": await query("MATCH(c:CostRecord) RETURN c.source_event_id AS source,count(c) AS n,collect(c.id) AS ids ORDER BY source"),
                  "passenger_facts": await query("MATCH(e:PassengerOutbox) RETURN e.id AS id ORDER BY id"),
                  "pending_alerts": await store.outbox()}
        for status in ["recovered", "rejected"]:
            result["all"].extend(await store.records(status))
    elif mode == "request":
        rows = await store.records()
        assert len(rows) == 1
        try:
            result = await store.request(rows[0]["id"], ARGS["action"], "synthetic-operator", "RC16 recovery validation", ARGS.get("request_id"))
        except ValueError as error:
            if not ARGS.get("expect_refusal"):
                raise
            result = {"refused": str(error)}
    elif mode == "consume":
        from kafka import consumer as owner
        if OWNER == "cost":
            from services import ledger
            await ledger.initialize()
            actual_dispatch = owner.process_envelope
        else:
            from _common.flight_view import VIEW, bootstrap
            await bootstrap(VIEW, db.get_driver, None, datetime(2100, 1, 1, 12))
            actual_dispatch = owner._dispatch
        client = Consumer({"bootstrap.servers": "kafka:9092", "group.id": GROUP,
                           "enable.auto.commit": False, "auto.offset.reset": "earliest"})
        positions = ARGS["positions"]
        starts = []
        for key in ["first", "other"]:
            point = positions[key]
            tp = TopicPartition("flights.events", point["partition"])
            offset = client.committed([tp], timeout=10)[0].offset
            starts.append(TopicPartition(tp.topic, tp.partition, offset if offset >= 0 else point["offset"]))
        client.assign(starts)
        running = True
        observed = []
        calls = 0
        policy = FailurePolicy(GROUP, SERVICE, db.get_driver, store=store)
        original_stage = store._stage
        async def stage(*args, **kwargs):
            await original_stage(*args, **kwargs)
            if ARGS.get("exit") == "during-quarantine":
                os._exit(35)
        store._stage = stage
        original_complete = store.complete
        async def complete(*args):
            nonlocal running
            await original_complete(*args)
            if ARGS.get("stop_after_retry"):
                running = False
        store.complete = complete
        original_quarantine = store.quarantine
        async def quarantine(*args):
            value = await original_quarantine(*args)
            if ARGS.get("exit") == "before-ack":
                os._exit(31)
            return value
        store.quarantine = quarantine
        async def dispatch(document):
            nonlocal calls
            if document["event_id"] == "g1-rc16-input-0":
                calls += 1
                if ARGS.get("fault") == "reject":
                    raise ValueError("RC16 valid inbound fact rejected by owner")
                if ARGS.get("fault") == "transient" and calls < 3:
                    raise OSError("RC16 transient dependency interruption")
            await actual_dispatch(document)
            if document["event_id"] == "g1-rc16-input-0" and ARGS.get("recovery_crash"):
                os._exit(34)
            observed.append(document["event_id"])
            if document["event_id"] == "g1-rc16-input-0" and ARGS.get("fault") == "after-commit":
                raise ValueError("RC16 crash window after owner commit")
        class Broker:
            def __getattr__(self, key): return getattr(client, key)
            def commit(self, **kwargs):
                nonlocal running
                client.commit(**kwargs)
                if (policy.barriers and "g1-rc16-input-1" in observed) or (
                    not policy.barriers and "g1-rc16-input-2" in observed):
                    if ARGS.get("exit") == "after-ack":
                        os._exit(32)
                    running = False
        await asyncio.wait_for(run_durable_loop(Broker(), dispatch, lambda: running, None, policy,
            batch_size=200, timeout=0.1, coalesce_ticks=False, publish_alerts=False), timeout=30)
        result = {"observed": observed, "calls": calls, "status": policy.status}
    elif mode == "offsets":
        client = Consumer({"bootstrap.servers": "kafka:9092", "group.id": GROUP, "enable.auto.commit": False})
        result = {str(tp.partition): tp.offset for tp in client.committed(
            [TopicPartition("flights.events", p) for p in [0, 1]], timeout=10)}
        client.close()
    elif mode == "drain":
        policy = FailurePolicy(GROUP, SERVICE, db.get_driver, store=store)
        stop = asyncio.Event()
        if ARGS.get("ack_gap"):
            async def delivered(ids):
                os._exit(33)
            store.delivered = delivered
        task = asyncio.create_task(policy.publish(stop))
        try:
            for _ in range(150):
                if not await store.outbox():
                    break
                await asyncio.sleep(0.1)
            else:
                raise AssertionError("Alert outbox did not drain")
        finally:
            stop.set()
            await task
        result = {"pending": await store.outbox()}
    elif mode == "alerts":
        client = Consumer({"bootstrap.servers": "kafka:9092", "group.id": str(uuid4()), "enable.auto.commit": False})
        client.assign([TopicPartition("consumer.failures", 0, 0)])
        high = client.get_watermark_offsets(TopicPartition("consumer.failures", 0), timeout=10)[1]
        found = []
        import time
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and high:
            message = client.poll(0.1)
            if message is None or message.error():
                continue
            document = json.loads(message.value())
            if document["payload"]["consumer_group"] == GROUP:
                found.append(document)
            if message.offset() >= high - 1:
                break
        client.close()
        result = found
    elif mode == "rollback":
        source = BrokerInput("flights.events", 0, 999999, json.dumps({"value": "eA==", "key": None, "headers": [], "timestamp": [1, 123]}))
        original = store._stage
        async def fail(*args, **kwargs):
            await original(*args, **kwargs)
            raise RuntimeError("RC16 injected after alert staging")
        store._stage = fail
        try:
            await store.quarantine(source, ValueError("synthetic"), 1)
            raise AssertionError("Expected quarantine rollback")
        except RuntimeError as error:
            assert "RC16 injected" in str(error)
        assert await store.get(source.identity(GROUP)) is None
        assert await store.outbox() == []
        result = {"rolled_back": True}
    else:
        raise AssertionError(mode)
    await db.close_neo4j()
    print(json.dumps(result), flush=True)


asyncio.run(main())
