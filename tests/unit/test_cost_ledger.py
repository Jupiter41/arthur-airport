"""Real handlers and transaction orchestration; live tests also use Neo4j/Kafka."""

import asyncio
from copy import deepcopy
import importlib
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from tests.conftest import import_service_module

FIXTURES = Path(__file__).resolve().parents[2] / "services/cost-service/fixtures"


def departed(event_id="synthetic-departure"):
    return {"event_id": event_id, "event_type": "FlightStatusChanged",
            "sim_time": "2026-01-01T12:30:00Z",
            "payload": {"flight_id": "synthetic-flight", "new_status": "departed", "day_of_sim": 1}}


class Result:
    def __init__(self, rows=()):
        self.rows = list(rows)

    async def single(self):
        return self.rows[0] if self.rows else None

    async def consume(self):
        pass

    async def data(self):
        return self.rows

    def __aiter__(self):
        async def iterate():
            for row in self.rows:
                yield row
        return iterate()


class Driver:
    def __init__(self):
        self.db = {"document": None, "revision": 0, "inbox": set(),
                   "cost": [], "carbon": [], "outbox": {}, "pending": {}}
        self.fail_once = None
        self.lose_commit_ack = False

    def session(self):
        driver = self

        class Session:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            async def execute_write(self, callback):
                candidate = deepcopy(driver.db)
                result = await callback(Tx(driver, candidate))
                driver.db = candidate
                if driver.lose_commit_ack:
                    driver.lose_commit_ack = False
                    return await self.execute_write(callback)
                return result

            async def run(self, query, **params):
                return await Tx(driver, driver.db).run(query, **params)

        return Session()


class Tx:
    def __init__(self, driver, db):
        self.driver, self.db = driver, db

    async def run(self, query, **params):
        if self.driver.fail_once and self.driver.fail_once in query:
            self.driver.fail_once = None
            raise RuntimeError("Injected storage failure")
        db = self.db
        if "MATCH (p:CostPendingInput) " in query:
            return Result(list(db["pending"].values())[:500])
        if "MATCH (p:CostPendingInput {id:$id}) RETURN" in query:
            return Result([{"id": params["id"]}] if params["id"] in db["pending"] else [])
        if "MERGE (p:CostPendingInput" in query:
            db["pending"][params["id"]] = dict(params)
            db["outbox"][params["fact_id"]] = {"document": params["fact"]}
            return Result()
        if "MATCH (p:CostPendingInput {id:$id}) DELETE p" in query:
            db["pending"].pop(params["id"], None)
            return Result()
        if "MERGE (s:CostRuntime" in query:
            db["revision"] += 1
            return Result([{"document": db["document"], "revision": db["revision"]}])
        if "MATCH (i:CostInbox" in query:
            return Result([{"id": params["id"]}] if params["id"] in db["inbox"] else [])
        if "CREATE (i:CostInbox" in query:
            db["document"] = params["document"]
            db["inbox"].add(params["id"])
        elif "SET s.document" in query:
            db["document"] = params["document"]
        elif "RETURN s.document AS document" in query:
            return Result([{"document": db["document"]}])
        elif "UNWIND $rows" in query:
            db["cost" if "CostRecord" in query else "carbon"].extend(params["rows"])
        elif query.startswith("CREATE (e:CostOutbox"):
            db["outbox"][params["id"]] = dict(params)
        elif "UNWIND $events" in query:
            db["outbox"].update({row["id"]: row for row in params["events"]})
        elif "MATCH (e:CostOutbox) RETURN" in query:
            return Result(db["outbox"].values())
        elif "DELETE e" in query:
            db["outbox"].pop(params["id"], None)
        elif "MATCH (c:CostRecord)" in query:
            return Result([row["record"] for row in db["cost"]
                           if "day" not in params or row["record"]["sim_day"] == params["day"]])
        elif "MATCH (c:CarbonRecord)" in query:
            return Result([row["record"] for row in db["carbon"]
                           if "day" not in params or row["record"]["sim_day"] == params["day"]])
        else:
            raise AssertionError(query)
        return Result()


@pytest.fixture
def cost_ctx(monkeypatch):
    consumer = import_service_module("cost", "kafka.consumer")
    engine = importlib.import_module("services.cost_engine")
    carbon = importlib.import_module("services.carbon_tracker")
    db = importlib.import_module("db.neo4j")
    driver = Driver()
    initial_rates = consumer.ledger.load_default_rates()
    driver.db["document"] = json.dumps({
        "sim_day": 1, "clock_date": "2026-01-01T12:30:00",
        "gate_starts": {}, "last_staffing_hour": None, "days": {},
        "rates": initial_rates, "rates_version": consumer.ledger.rates_version(initial_rates),
        "accounting_policy": consumer.ledger.ACCOUNTING_POLICY,
    })
    monkeypatch.setattr(db, "get_driver", lambda: driver)
    flight = {"id": "synthetic-flight", "aircraft_type": "A320", "pax_count": 100,
              "direction": "departure", "flight_number": "ZZ001", "distance_km": 1200}
    monkeypatch.setattr(engine, "get_flight_info", AsyncMock(return_value=flight))
    monkeypatch.setattr(db, "get_flight_info", AsyncMock(return_value=flight))
    monkeypatch.setattr(engine, "get_holding_flights", AsyncMock(return_value=[]))
    consumer.set_carbon_factors(json.loads((FIXTURES / "carbon_factors.json").read_text()))
    engine.init_running_totals({})
    engine.reset_daily_history()
    engine._gate_occupancy_starts.clear()
    carbon.init_carbon_totals({})
    return consumer, engine, carbon, driver


def test_redelivery_and_cache_loss_use_durable_inbox(cost_ctx):
    consumer, engine, carbon, driver = cost_ctx
    assert asyncio.run(consumer.process_envelope(departed())) is True
    saved_cost, saved_carbon = engine.get_running_totals(), carbon.get_carbon_totals()
    assert saved_cost["airline_cost_eur"] > 0 and saved_carbon["total_kg"] > 0
    assert len(driver.db["cost"]) == 3 and len(driver.db["carbon"]) == 3
    engine.init_running_totals({})
    carbon.init_carbon_totals({})
    assert asyncio.run(consumer.process_envelope(departed())) is False
    assert engine.get_running_totals() == saved_cost
    assert carbon.get_carbon_totals() == saved_carbon
    assert len(driver.db["cost"]) == len(driver.db["carbon"]) == 3


@pytest.mark.parametrize("failure", ["CREATE (i:CostInbox", "UNWIND $events", "CREATE (c:CarbonRecord)"])
def test_partial_writes_roll_back_and_same_id_can_retry(cost_ctx, failure):
    consumer, engine, carbon, driver = cost_ctx
    before = deepcopy(driver.db)
    driver.fail_once = failure
    with pytest.raises(RuntimeError, match="Injected"):
        asyncio.run(consumer.process_envelope(departed()))
    assert driver.db == before
    assert engine.get_running_totals()["total_cost_eur"] == 0
    assert carbon.get_carbon_totals()["total_kg"] == 0
    assert asyncio.run(consumer.process_envelope(departed())) is True
    assert len(driver.db["cost"]) == len(driver.db["carbon"]) == 3
    assert len(driver.db["outbox"]) == 7


def test_lost_commit_ack_recovers_cache_without_second_charge(cost_ctx):
    consumer, engine, _, driver = cost_ctx
    driver.lose_commit_ack = True
    assert asyncio.run(consumer.process_envelope(departed())) is False
    assert engine.get_running_totals()["airline_cost_eur"] > 0
    assert len(driver.db["cost"]) == 3


def test_gate_window_and_staffing_hour_survive_checkpoint_reload(cost_ctx):
    consumer, engine, _, driver = cost_ctx
    boarding = departed("boarding")
    boarding["sim_time"] = "2026-01-01T11:30:00Z"
    boarding["payload"]["new_status"] = "boarding"
    asyncio.run(consumer.process_envelope(boarding))
    engine._gate_occupancy_starts.clear()
    asyncio.run(consumer.ledger.initialize())
    assert "synthetic-flight" in engine._gate_occupancy_starts
    asyncio.run(consumer.process_envelope(departed()))
    assert sum(row["record"]["category"] == "gate_fee" for row in driver.db["cost"]) == 2
    tick = {"event_id": "clock-one", "event_type": "SimClockTick", "sim_time": "2026-01-01T12:40:00Z",
            "payload": {"day_of_sim": 1, "tick_number": 1}}
    asyncio.run(consumer.process_envelope(tick))
    staffing_count = sum(row["record"]["category"] == "staffing" for row in driver.db["cost"])
    assert staffing_count > 0
    asyncio.run(consumer.ledger.initialize())
    tick["event_id"] = "clock-two"
    asyncio.run(consumer.process_envelope(tick))
    assert sum(row["record"]["category"] == "staffing" for row in driver.db["cost"]) == staffing_count


def test_invalid_identity_rejected_and_distinct_events_remain_distinct(cost_ctx):
    consumer, engine, _, driver = cost_ctx
    with pytest.raises(ValidationError):
        asyncio.run(consumer.process_envelope(departed("")))
    assert not driver.db["inbox"]
    asyncio.run(consumer.process_envelope(departed("one")))
    first = engine.get_running_totals()["airline_cost_eur"]
    asyncio.run(consumer.process_envelope(departed("two")))
    assert engine.get_running_totals()["airline_cost_eur"] == pytest.approx(first * 2)


def test_broker_failure_retains_outbox_and_retries_identical_event_ids(cost_ctx, monkeypatch):
    consumer, _, _, driver = cost_ctx
    outbox = importlib.import_module("services.outbox")
    asyncio.run(consumer.process_envelope(departed()))
    seen = []

    def fail(event):
        seen.append(event["event_id"])
        raise RuntimeError("Broker unavailable")

    monkeypatch.setattr(outbox, "publish_confirmed", fail)
    with pytest.raises(RuntimeError):
        asyncio.run(outbox.publish_pending())
    assert len(driver.db["outbox"]) == 7
    monkeypatch.setattr(outbox, "publish_confirmed", lambda event: seen.append(event["event_id"]))
    assert asyncio.run(outbox.publish_pending()) == 7
    assert seen[0] == seen[1]
    assert not driver.db["outbox"]


def test_initial_checkpoint_preserves_legacy_ledger_and_eu261_exposure(cost_ctx):
    consumer, engine, carbon, driver = cost_ctx
    driver.db["document"] = None
    driver.db["cost"] = [{"record": {"sim_day": 3, "category": "eu261_compensation",
                                     "is_revenue": False, "amount_eur": 500, "sim_time": "2026-01-03T12:00:00Z"}}]
    driver.db["carbon"] = [{"record": {"sim_day": 3, "source": "terminal", "co2_kg": 8,
                                       "sim_time": "2026-01-03T12:00:00Z"}}]
    asyncio.run(consumer.ledger.initialize())
    assert engine.get_running_totals()["total_cost_eur"] == 0
    assert engine.get_running_totals()["airline_cost_eur"] == 500
    assert engine.get_running_totals()["eu261_exposure"] == 500
    assert carbon.get_carbon_totals()["total_kg"] == 8
    asyncio.run(consumer.ledger.initialize())
    assert engine.get_running_totals()["total_cost_eur"] == 0
    assert engine.get_running_totals()["airline_cost_eur"] == 500


def test_late_fact_is_charged_to_its_day_without_rewinding_current_summary(cost_ctx):
    consumer, engine, _, driver = cost_ctx
    tick = {"event_id": "day-three", "event_type": "SimClockTick", "sim_time": "2026-01-03T12:00:00Z",
            "payload": {"day_of_sim": 3, "tick_number": 1}}
    asyncio.run(consumer.process_envelope(tick))
    current = engine.get_running_totals()
    delayed = departed()
    delayed["payload"].pop("day_of_sim")
    delayed["sim_time"] = "2026-01-02T12:00:00Z"
    asyncio.run(consumer.process_envelope(delayed))
    assert all(row["record"]["sim_day"] == 2 for row in driver.db["cost"] if row["flight_id"])
    assert engine.get_running_totals() == current
    lifecycle = [json.loads(row["document"]) for row in driver.db["outbox"].values()]
    receipt = next(event for event in lifecycle if event["event_type"] == "FinancialEventProcessed"
                   and event["payload"]["source_event_id"] == delayed["event_id"])
    assert receipt["payload"]["sim_day"] == 2


@pytest.mark.parametrize("abort", [False, True])
def test_consumer_retries_before_batch_commit_and_never_commits_unfinished_batch(cost_ctx, monkeypatch, abort):
    consumer, _, _, driver = cost_ctx
    event = departed("")  # Broker position supplies stable identity.
    from tests.unit.consumer_helpers import BrokerMetadata, memory_policy
    memory_policy(monkeypatch, consumer)
    committed, attempts = [], []

    class Message:
        def key(self): return None
        def headers(self): return []
        def timestamp(self): return (1, 123)

        def error(self):
            return None

        def value(self):
            return json.dumps(event).encode()

        def topic(self):
            return "flights.events"

        def partition(self):
            return 1

        def offset(self):
            return 42

    class Broker(BrokerMetadata):
        fetched = False

        def subscribe(self, topics):
            pass

        def consume(self, *args, **kwargs):
            if self.fetched:
                consumer.stop_consumer()
                return []
            self.fetched = True
            return [Message(), Message()]

        def commit(self, *, offsets, asynchronous):
            assert [(p.topic,p.partition,p.offset) for p in offsets] == [("flights.events",1,43)]
            assert len(driver.db["cost"]) == 3
            assert driver.db["inbox"] == {"kafka:flights.events:1:42"}
            committed.append(True)

        def close(self):
            pass

    real_process = consumer.process_envelope

    async def process(envelope):
        attempts.append(envelope["event_id"])
        if abort:
            consumer.stop_consumer()
            raise RuntimeError("Shutdown during failed transaction")
        return await real_process(envelope)

    driver.fail_once = "UNWIND $events"
    monkeypatch.setattr(consumer, "make_consumer", Broker)
    monkeypatch.setattr(consumer, "process_envelope", process)
    asyncio.run(consumer.run_consumer())
    assert committed == ([] if abort else [True])
    assert len(attempts) == (1 if abort else 3)


def test_rate_patch_and_outbox_roll_back_together_and_survive_cache_loss(cost_ctx):
    consumer, engine, _, driver = cost_ctx
    rates = importlib.import_module("services.rates")
    from _common.financial_rates import rates_version
    before = deepcopy(driver.db)
    driver.fail_once = "UNWIND $events"
    with pytest.raises(RuntimeError, match="Injected"):
        asyncio.run(rates.update({"airport_fees": {"passenger_departure_fee_eur": 31}}))
    assert driver.db == before
    committed = asyncio.run(rates.update({"airport_fees": {"passenger_departure_fee_eur": 31}}))
    assert asyncio.run(rates.read()) == committed
    fact = json.loads(next(iter(driver.db["outbox"].values()))["document"])
    assert fact["event_type"] == "CostRatesUpdated"
    assert fact["payload"]["version"] == rates_version(committed)
    asyncio.run(consumer.process_envelope(departed()))
    pax = [r["record"] for r in driver.db["cost"] if r["record"]["category"] == "passenger_fee"]
    assert len(pax) == 2 and all(r["amount_eur"] == 3100 for r in pax)
    assert all(r["rates_version"] == rates_version(committed) for r in pax)
    asyncio.run(consumer.ledger.initialize())
    assert asyncio.run(rates.read()) == committed


def test_invalid_patch_after_valid_field_leaves_durable_state_and_outbox_unchanged(cost_ctx):
    _, _, _, driver = cost_ctx
    rates = importlib.import_module("services.rates")
    asyncio.run(rates.update({"airport_fees": {"passenger_departure_fee_eur": 31}}))
    before = deepcopy(driver.db)
    with pytest.raises(ValueError):
        asyncio.run(rates.update({"airport_fees": {"passenger_departure_fee_eur": 99,
                                                 "landing_rate_per_tonne_eur": False}}))
    assert driver.db == before


def test_rate_update_has_a_stable_kafka_routing_key(cost_ctx, monkeypatch):
    producer = importlib.import_module("kafka.producer")
    sent = []

    class Broker:
        def produce(self, **message):
            sent.append(message)
            message["callback"](None, None)

    monkeypatch.setattr(producer, "_producer", Broker())
    fact = {"event_type": "CostRatesUpdated", "payload": {"rates": {}, "version": "synthetic"}}
    producer.publish_confirmed(fact)
    assert sent[0]["key"] == b"financial-rates"
    assert json.loads(sent[0]["value"]) == fact


def clock_tick(event_id="snapshot-tick", day=1):
    return {"event_id": event_id, "event_type": "SimClockTick",
            "sim_time": f"2026-01-{day:02d}T12:30:00Z",
            "payload": {"day_of_sim": day, "tick_number": 10}}


def snapshots(driver):
    return [event for row in driver.db["outbox"].values()
            if (event := json.loads(row["document"]))["event_type"] == "CostSignalSnapshot"]


def test_cost_snapshot_uses_committed_day_and_current_tick_charges(cost_ctx):
    consumer, engine, _, driver = cost_ctx
    asyncio.run(consumer.process_envelope(departed()))
    # A stale replica/cache must never be the source for the financial snapshot.
    engine.init_running_totals({"total_cost_eur": 999999})
    asyncio.run(consumer.process_envelope(clock_tick()))
    signal, = snapshots(driver)
    state = json.loads(driver.db["document"])
    total = state["days"]["1"]["cost"]
    assert signal["payload"]["total_cost_eur"] == round(total["total_cost_eur"], 2)
    assert total["by_category"]["staffing"] > 0
    assert signal["payload"]["sim_day"] == 1
    assert signal["payload"]["rates_version"] == state["rates_version"]
    assert signal["payload"]["source_event_id"] == "snapshot-tick"
    assert signal["payload"]["at"] == signal["sim_time"]
    assert asyncio.run(consumer.process_envelope(clock_tick())) is False
    assert snapshots(driver) == [signal]
    asyncio.run(consumer.process_envelope(clock_tick("day-two", day=2)))
    day_two = snapshots(driver)[-1]["payload"]
    assert day_two["sim_day"] == 2
    assert day_two["total_cost_eur"] == round(engine.get_running_totals()["total_cost_eur"], 2)
    assert day_two["total_cost_eur"] == state["days"]["1"]["cost"]["by_category"]["staffing"]
    assert state["days"]["1"]["cost"]["airline_cost_eur"] > 0


def test_cost_snapshot_rolls_back_then_retries_via_acknowledged_outbox(cost_ctx, monkeypatch):
    consumer, _, _, driver = cost_ctx
    producer = importlib.import_module("kafka.producer")
    outbox = importlib.import_module("services.outbox")
    sent = []

    class Broker:
        def produce(self, **message):
            sent.append(message)
            message["callback"](None, None)

        def poll(self, timeout):
            pass

    monkeypatch.setattr(producer, "_producer", Broker())
    before = deepcopy(driver.db)
    driver.fail_once = "UNWIND $events"
    with pytest.raises(RuntimeError, match="Injected"):
        asyncio.run(consumer.process_envelope(clock_tick()))
    assert driver.db == before
    assert sent == []  # no uncommitted publication inside the transaction callback
    asyncio.run(consumer.process_envelope(clock_tick()))
    signal, = snapshots(driver)
    failed_ids = []

    def fail(event):
        failed_ids.append(event["event_id"])
        raise RuntimeError("Broker unavailable")

    monkeypatch.setattr(outbox, "publish_confirmed", fail)
    with pytest.raises(RuntimeError, match="Broker"):
        asyncio.run(outbox.publish_pending())
    assert snapshots(driver) == [signal]
    monkeypatch.setattr(outbox, "publish_confirmed", producer.publish_confirmed)
    asyncio.run(outbox.publish_pending())
    assert not driver.db["outbox"]
    delivered = [m for m in sent if json.loads(m["value"])["event_type"] == "CostSignalSnapshot"]
    assert len(delivered) == 1 and delivered[0]["key"] == b"cost-signal"
    assert json.loads(delivered[0]["value"]) == signal


def test_invalid_snapshot_clock_rejects_without_effects(cost_ctx):
    consumer, _, _, driver = cost_ctx
    envelope = clock_tick()
    envelope["sim_time"] = "invalid"
    with pytest.raises(ValidationError):
        asyncio.run(consumer.process_envelope(envelope))
    assert not driver.db["inbox"] and not driver.db["outbox"]


@pytest.mark.parametrize("mode", ["restart", "rewind", "late"])
def test_evicted_days_rebuild_from_ledger_without_losing_or_doubling_charges(cost_ctx, mode):
    consumer, engine, carbon, driver = cost_ctx
    asyncio.run(consumer.process_envelope(departed()))
    original_cost = engine.get_running_totals()["airline_cost_eur"]
    original_carbon = carbon.get_carbon_totals()["total_kg"]

    async def select_day(day):
        async def no_effects(event):
            pass
        await consumer.ledger.process({"event_id": f"synthetic-select-{day}-{mode}",
            "event_type": "SimClockTick", "sim_time": f"2026-01-{day:02d}T12:00:00Z",
            "payload": {"day_of_sim": day}}, no_effects)

    for day in range(2, 11):
        asyncio.run(select_day(day))
    assert "1" not in json.loads(driver.db["document"])["days"]
    if mode == "rewind":
        state = json.loads(driver.db["document"])
        state["clock_date"] = "2026-01-01T11:00:00"
        driver.db["document"] = json.dumps(state)
        asyncio.run(select_day(1))
    elif mode == "restart":
        state = json.loads(driver.db["document"])
        state["sim_day"] = 1
        state["days"]["1"] = consumer.ledger.empty_day(1)  # damaged legacy projection
        driver.db["document"] = json.dumps(state)
        asyncio.run(consumer.ledger.initialize())
    else:
        late = departed("synthetic-late-after-eviction")
        asyncio.run(consumer.process_envelope(late))
        state = json.loads(driver.db["document"])
        state["clock_date"] = "2026-01-01T11:00:00"
        driver.db["document"] = json.dumps(state)
        asyncio.run(select_day(1))
    multiplier = 2 if mode == "late" else 1
    assert engine.get_running_totals()["airline_cost_eur"] == original_cost * multiplier
    assert carbon.get_carbon_totals()["total_kg"] == original_carbon * multiplier
    assert len(json.loads(driver.db["document"])["days"]) <= 8


@pytest.mark.parametrize("rollback", [False, True])
def test_mixed_checkpoint_migrates_all_cached_days_once_atomically(cost_ctx, rollback):
    consumer, engine, _, driver = cost_ctx
    asyncio.run(consumer.process_envelope(departed()))
    original_records = deepcopy(driver.db["cost"])
    state = json.loads(driver.db["document"])
    state.pop("accounting_policy")
    state["days"]["1"]["cost"]["total_cost_eur"] = 999999
    state["days"]["2"] = consumer.ledger.empty_day(2)
    state["days"]["2"]["cost"]["total_cost_eur"] = 999999
    driver.db["document"] = json.dumps(state)
    if rollback:
        before = deepcopy(driver.db)
        driver.fail_once = "CREATE (e:CostOutbox"
        with pytest.raises(RuntimeError, match="Injected"):
            asyncio.run(consumer.ledger.initialize())
        assert driver.db == before
    asyncio.run(consumer.ledger.initialize())
    asyncio.run(consumer.ledger.initialize())
    migrated = json.loads(driver.db["document"])
    assert migrated["accounting_policy"] == "airport-v1"
    assert migrated["days"]["1"]["cost"]["total_cost_eur"] == 0
    assert migrated["days"]["2"]["cost"]["total_cost_eur"] == 0
    assert engine.get_running_totals()["airline_cost_eur"] > 0
    assert driver.db["cost"] == original_records
    facts = [json.loads(row["document"]) for row in driver.db["outbox"].values()]
    assert sum(fact["event_type"] == "FinancialAccountingUpdated" for fact in facts) == 1


@pytest.mark.parametrize("at", ["2030-01-01T12:00:00Z", "2025-12-31T23:59:59Z"])
def test_clock_policy_rejects_foreign_epoch_or_far_future_before_financial_acceptance(cost_ctx, at):
    consumer, _, _, driver = cost_ctx
    before = deepcopy(driver.db)
    fact = dict(departed(), sim_time=at)
    with pytest.raises(ValueError, match="Financial input"):
        asyncio.run(consumer.process_envelope(fact))
    assert driver.db == before


def test_future_fact_waits_for_consumed_clock_and_survives_restart(cost_ctx):
    consumer, engine, _, driver = cost_ctx
    fact = dict(departed(), sim_time="2026-01-01T12:31:00Z")
    assert asyncio.run(consumer.process_envelope(fact)) is False
    assert fact["event_id"] not in driver.db["inbox"]
    assert not driver.db["cost"]
    assert len(driver.db["pending"]) == 1
    staged = deepcopy(driver.db["outbox"])
    asyncio.run(consumer.drain_pending())
    assert len(driver.db["pending"]) == 1
    assert asyncio.run(consumer.process_envelope(fact)) is False
    assert driver.db["outbox"] == staged
    asyncio.run(consumer.ledger.initialize())
    asyncio.run(consumer.process_envelope({"event_id": "recovery-clock", "event_type": "SimClockTick",
        "sim_time": "2026-01-01T14:31:00+02:00", "payload": {"day_of_sim": 1}}))
    asyncio.run(consumer.drain_pending())
    assert not driver.db["pending"]
    assert fact["event_id"] in driver.db["inbox"]
    saved = engine.get_running_totals()
    assert saved["airline_cost_eur"] > 0
    assert asyncio.run(consumer.process_envelope(fact)) is False
    assert engine.get_running_totals() == saved


def test_no_clock_defers_financial_effects_and_old_clock_cannot_rewind(cost_ctx):
    consumer, _, _, driver = cost_ctx
    state = json.loads(driver.db["document"])
    state.pop("clock_date")
    driver.db["document"] = json.dumps(state)
    fact = departed()
    assert asyncio.run(consumer.process_envelope(fact)) is False
    assert not driver.db["cost"] and not driver.db["inbox"]
    asyncio.run(consumer.process_envelope({"event_id": "first-clock", "event_type": "SimClockTick",
        "sim_time": "2026-01-01T12:30:00Z", "payload": {"day_of_sim": 1}}))
    asyncio.run(consumer.drain_pending())
    assert not driver.db["pending"]
    assert asyncio.run(consumer.process_envelope({"event_id": "stale-clock", "event_type": "SimClockTick",
        "sim_time": "2026-01-01T12:00:00Z", "payload": {"day_of_sim": 1}})) is False
    assert json.loads(driver.db["document"])["clock_date"] == "2026-01-01T12:30:00"


def test_legacy_offset_checkpoint_uses_utc_date_for_late_billing(cost_ctx):
    consumer, _, _, driver = cost_ctx
    state = json.loads(driver.db["document"])
    state["clock_date"] = "2026-01-02T00:30:00+02:00"
    state["sim_day"] = 1
    driver.db["document"] = json.dumps(state)
    fact = departed("legacy-offset-billing")
    fact["sim_time"] = "2026-01-01T22:00:00Z"
    fact["payload"].pop("day_of_sim")
    assert asyncio.run(consumer.process_envelope(fact))
    assert {row["record"]["sim_day"] for row in driver.db["cost"]} == {1}


def test_restart_drains_more_than_one_pending_batch_without_another_tick(cost_ctx):
    consumer, _, _, driver = cost_ctx
    for index in range(501):
        fact = departed(f"queued-{index}")
        driver.db["pending"][fact["event_id"]] = {
            "document": json.dumps(fact), "source": None, "sim_time": fact["sim_time"],
        }
    asyncio.run(consumer.drain_pending())
    assert not driver.db["pending"]
    assert len(driver.db["inbox"]) == 501


@pytest.mark.parametrize("stored", ["2026-01-01T11:30:00Z", "2026-01-01T13:30:00+02:00",
                                   "2026-01-01T04:30:00-07:00"])
def test_legacy_gate_window_and_new_normalized_fact_share_one_utc_instant(cost_ctx, stored):
    consumer, _, _, driver = cost_ctx
    state = json.loads(driver.db["document"])
    state["gate_starts"]["synthetic-flight"] = stored
    driver.db["document"] = json.dumps(state)
    assert asyncio.run(consumer.process_envelope(departed()))
    fees = [row["record"] for row in driver.db["cost"] if row["record"]["category"] == "gate_fee"]
    assert len(fees) == 2
    assert "60 min occupancy" in fees[0]["description"]
