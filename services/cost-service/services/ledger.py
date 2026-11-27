"""Atomic financial inbox, ledger, calculation checkpoint and event outbox."""

from __future__ import annotations

import json
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Awaitable, Callable
from uuid import uuid4

from neo4j import AsyncManagedTransaction
from pydantic import BaseModel, Field, field_validator
from _common.sim_time import parse_sim_time

from _common.financial_rates import load_default_rates, rates_version
from _common.accounting import ACCOUNTING_POLICY, add_amount, empty_totals


class FinancialEnvelope(BaseModel):
    event_id: str = Field(min_length=1, strict=True)
    event_type: str
    sim_time: datetime
    payload: dict

    @field_validator("sim_time")
    @classmethod
    def normalize_sim_time(cls, value: datetime) -> datetime:
        return parse_sim_time(value)


@dataclass
class LedgerBatch:
    state: dict
    tx: AsyncManagedTransaction
    billing_day: int | None = None
    costs: list[dict] = field(default_factory=list)
    carbon: list[dict] = field(default_factory=list)


current_batch: ContextVar[LedgerBatch | None] = ContextVar("financial_batch", default=None)


def empty_day(day: int) -> dict:
    return {
        "cost": {**empty_totals(), "sim_day": day, "last_updated": None},
        "carbon": {"sim_day": day, "total_kg": 0.0, "by_source": {}, "last_updated": None},
    }


def add_record(state: dict, record: dict, kind: str) -> None:
    day = int(record["sim_day"])
    totals = state["days"].setdefault(str(day), empty_day(day))[kind]
    totals["last_updated"] = record["sim_time"]
    if kind == "carbon":
        kg = record["co2_kg"]
        totals["total_kg"] += kg
        source = record["source"]
        totals["by_source"][source] = totals["by_source"].get(source, 0) + kg
    else:
        add_amount(totals, record["category"], record["amount_eur"], record["is_revenue"])


async def _locked_state(tx: AsyncManagedTransaction) -> tuple[dict, int]:
    result = await tx.run(
        "MERGE (s:CostRuntime {id: 'latest'}) "
        "SET s.revision = coalesce(s.revision, 0) + 1 "
        "RETURN s.document AS document, s.revision AS revision"
    )
    row = await result.single()
    if row["document"]:
        state = json.loads(row["document"])
        if "rates" not in state:
            state["rates"] = load_default_rates()
            state["rates_version"] = rates_version(state["rates"])
        await _migrate_accounting(tx, state, row["revision"])
        return state, row["revision"]

    # One-time migration, under the same lock: preserve existing ledger totals.
    state = {"sim_day": 1, "gate_starts": {}, "last_staffing_hour": None, "days": {}}
    state["rates"] = load_default_rates()
    state["rates_version"] = rates_version(state["rates"])
    costs = await tx.run(
        "MATCH (c:CostRecord) RETURN c.sim_day AS sim_day, c.category AS category, "
        "c.is_revenue AS is_revenue, sum(c.amount_eur) AS amount_eur, max(c.sim_time) AS sim_time"
    )
    async for record in costs:
        add_record(state, dict(record), "cost")
    carbon = await tx.run(
        "MATCH (c:CarbonRecord) RETURN c.sim_day AS sim_day, c.source AS source, "
        "sum(c.co2_kg) AS co2_kg, max(c.sim_time) AS sim_time"
    )
    async for record in carbon:
        add_record(state, dict(record), "carbon")
    state["sim_day"] = max([int(day) for day in state["days"]] or [1])
    if not state["days"]:
        state["accounting_policy"] = ACCOUNTING_POLICY
    await _migrate_accounting(tx, state, row["revision"])
    return state, row["revision"]


async def _migrate_accounting(tx: AsyncManagedTransaction, state: dict, revision: int) -> None:
    if state.get("accounting_policy") == ACCOUNTING_POLICY:
        return
    days = {int(key) for key in state["days"]} | {state["sim_day"]}
    state["days"] = {}
    for day in sorted(days):
        await _restore_day(tx, state, day)
    state["accounting_policy"] = ACCOUNTING_POLICY
    result = await tx.run("MATCH (s:CostRuntime {id: 'latest'}) SET s.document = $document",
                          document=json.dumps(state, allow_nan=False))
    await result.consume()
    fact = event("FinancialAccountingUpdated", state.get("clock_date", "2026-01-01T00:00:00Z"),
                 {"accounting_policy": ACCOUNTING_POLICY})
    result = await tx.run(
        "CREATE (e:CostOutbox {id: $id, document: $document, revision: $revision, position: -1})",
        id=fact["event_id"], document=json.dumps(fact, allow_nan=False), revision=revision,
    )
    await result.consume()


def event(kind: str, clock: str, payload: dict) -> dict:
    return {
        "event_id": str(uuid4()), "event_type": kind, "schema_version": "1.0",
        "producer": "cost-service", "produced_at": datetime.now(timezone.utc).isoformat(),
        "sim_time": clock, "payload": payload,
    }


async def _write_records(tx: AsyncManagedTransaction, rows: list[dict], kind: str, source_id: str) -> None:
    # Labels and relationship types are fixed by internal callers, never input.
    label = "CostRecord" if kind == "cost" else "CarbonRecord"
    result = await tx.run(
        f"UNWIND $rows AS row CREATE (c:{label}) SET c = row.record, c.source_event_id = $source_id "
        "WITH c, row OPTIONAL MATCH (f:Flight {id: row.flight_id}) "
        "FOREACH (_ IN CASE WHEN f IS NULL THEN [] ELSE [1] END | MERGE (c)-[:FOR_FLIGHT]->(f)) "
        "WITH c, row OPTIONAL MATCH (t:Terminal {id: row.terminal_id}) "
        "FOREACH (_ IN CASE WHEN t IS NULL THEN [] ELSE [1] END | MERGE (c)-[:FOR_TERMINAL]->(t)) "
        "WITH c, row OPTIONAL MATCH (i:Incident {id: row.incident_id}) "
        "FOREACH (_ IN CASE WHEN i IS NULL THEN [] ELSE [1] END | MERGE (c)-[:CAUSED_BY]->(i)) "
        "WITH c, row OPTIONAL MATCH (a:Airport) "
        "FOREACH (_ IN CASE WHEN a IS NULL THEN [] ELSE [1] END | "
        "MERGE (c)-[:FOR_DAY {day: row.record.sim_day}]->(a))",
        rows=rows, source_id=source_id,
    )
    await result.consume()


async def _write_effects(tx: AsyncManagedTransaction, batch: LedgerBatch, envelope: dict, revision: int) -> None:
    # Restore before writing this event's records, so DB aggregates exclude the
    # effects that add_record will apply below. Cache eviction is not ledger loss.
    days = {batch.state["sim_day"]}
    days.update(row["record"]["sim_day"] for row in batch.costs + batch.carbon)
    for day in days:
        await _restore_day(tx, batch.state, day)
    events = []
    for kind, rows in (("cost", batch.costs), ("carbon", batch.carbon)):
        for row in rows:
            row["record"]["rates_version"] = batch.state["rates_version"]
        if rows:
            await _write_records(tx, rows, kind, envelope["event_id"])
        for row in rows:
            record = row["record"]
            add_record(batch.state, record, kind)
            payload = dict(record, flight_id=row.get("flight_id"))
            payload["cost_record_id" if kind == "cost" else "carbon_record_id"] = payload.pop("id")
            if kind == "cost":
                payload["incident_id"] = row.get("incident_id")
            events.append(event("CostRecorded" if kind == "cost" else "CarbonRecorded", record["sim_time"], payload))
    if envelope["event_type"] == "SimClockTick" and envelope["payload"].get("tick_number", 0) % 5 == 0:
        day = batch.state["sim_day"]
        totals = batch.state["days"][str(day)]["cost"]
        categories = totals["by_category"]
        events.append(event("CostSignalSnapshot", envelope["sim_time"], {
            "eu261_exposure": round(totals["eu261_exposure"], 2),
            "holding_fuel": round(categories.get("holding_fuel", 0.0), 2),
            "ground_handling": round(categories.get("ground_handling", 0.0), 2),
            "total_cost_eur": round(totals["total_cost_eur"], 2),
            "at": envelope["sim_time"], "sim_day": day,
            "rates_version": batch.state["rates_version"],
            "source_event_id": envelope["event_id"],
        }))
    events.append(event("FinancialEventProcessed", envelope["sim_time"], {
        "source_event_id": envelope["event_id"], "event_type": envelope["event_type"],
        "sim_day": batch.billing_day if batch.billing_day is not None else batch.state["sim_day"],
        "cost_record_ids": [r["record"]["id"] for r in batch.costs],
        "carbon_record_ids": [r["record"]["id"] for r in batch.carbon],
    }))
    # Pin the selected day, even when another fact is billed far in the future.
    _trim_days(batch.state)
    document = json.dumps(batch.state, allow_nan=False)
    result = await tx.run(
        "MATCH (s:CostRuntime {id: 'latest'}) SET s.document = $document "
        "CREATE (i:CostInbox {id: $id, sim_time: $sim_time, seen_at: timestamp()})",
        document=document, id=envelope["event_id"], sim_time=envelope["sim_time"],
    )
    await result.consume()
    result = await tx.run(
        "UNWIND $events AS row CREATE (e:CostOutbox {id: row.id, document: row.document, "
        "revision: $revision, position: row.position})",
        events=[{"id": e["event_id"], "document": json.dumps(e, allow_nan=False), "position": n}
                for n, e in enumerate(events)], revision=revision,
    )
    await result.consume()


async def _restore_day(tx: AsyncManagedTransaction, state: dict, day: int) -> None:
    if str(day) in state["days"]:
        return
    state["days"][str(day)] = empty_day(day)
    costs = await tx.run(
        "MATCH (c:CostRecord) WHERE c.sim_day = $day "
        "RETURN c.sim_day AS sim_day, c.category AS category, c.is_revenue AS is_revenue, "
        "sum(c.amount_eur) AS amount_eur, max(c.sim_time) AS sim_time", day=day,
    )
    async for record in costs:
        add_record(state, dict(record), "cost")
    carbon = await tx.run(
        "MATCH (c:CarbonRecord) WHERE c.sim_day = $day "
        "RETURN c.sim_day AS sim_day, c.source AS source, "
        "sum(c.co2_kg) AS co2_kg, max(c.sim_time) AS sim_time", day=day,
    )
    async for record in carbon:
        add_record(state, dict(record), "carbon")


def _trim_days(state: dict) -> None:
    current = str(state["sim_day"])
    others = sorted((key for key in state["days"] if key != current), key=int, reverse=True)[:7]
    state["days"] = {key: state["days"][key] for key in [current, *others]}


def publish_state(state: dict) -> None:
    from services import carbon_tracker, cost_engine

    day = state["sim_day"]
    current = state["days"].get(str(day), empty_day(day))
    cost_engine.init_running_totals(current["cost"])
    carbon_tracker.init_carbon_totals(current["carbon"])
    cost_engine._gate_occupancy_starts.clear()
    cost_engine._gate_occupancy_starts.update(state["gate_starts"])
    cost_engine.reset_daily_history()
    for key in sorted(state["days"], key=int):
        if int(key) >= day:
            continue
        cost = state["days"][key]["cost"]
        for signal in ("total_cost_eur", "total_revenue_eur", "eu261_exposure"):
            cost_engine._daily_history[signal].append(cost[signal])
        for category, amount in {**cost.get("airline_by_category", {}), **cost["by_category"]}.items():
            cost_engine._daily_history[f"by_category.{category}"].append(amount)


async def initialize() -> None:
    from db.neo4j import get_driver

    async def load(tx: AsyncManagedTransaction) -> dict:
        state, _ = await _locked_state(tx)
        # Repair older checkpoints too, without waiting for another clock tick.
        state["days"].pop(str(state["sim_day"]), None)
        await _restore_day(tx, state, state["sim_day"])
        _trim_days(state)
        result = await tx.run("MATCH (s:CostRuntime {id: 'latest'}) SET s.document = $document",
                              document=json.dumps(state, allow_nan=False))
        await result.consume()
        return state

    async with get_driver().session() as session:
        state = await session.execute_write(load)
    publish_state(state)


async def process(envelope: dict, dispatch: Callable[[dict], Awaitable[None]]) -> bool:
    from db.neo4j import get_driver

    envelope = dict(envelope, sim_time=parse_sim_time(envelope["sim_time"]).isoformat())

    async def apply(tx: AsyncManagedTransaction) -> tuple[bool, dict]:
        state, revision = await _locked_state(tx)
        seen = await (await tx.run("MATCH (i:CostInbox {id: $id}) RETURN i.id AS id", id=envelope["event_id"])).single()
        if seen:
            return False, state
        at = parse_sim_time(envelope["sim_time"])
        clock = parse_sim_time(state["clock_date"]) if state.get("clock_date") else None
        if envelope["event_type"] == "SimClockTick":
            if clock and at < clock:
                return False, state
            day = int(envelope["payload"].get("day_of_sim", state["sim_day"]))
            if not state.get("epoch_origin"):
                origin = (at - timedelta(days=day - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
                state["epoch_origin"] = origin.isoformat()
        else:
            origin = state.get("epoch_origin")
            if origin is None and clock:
                origin = (clock - timedelta(days=state["sim_day"] - 1)).replace(
                    hour=0, minute=0, second=0, microsecond=0).isoformat()
                state["epoch_origin"] = origin
            if origin and at < parse_sim_time(origin):
                raise ValueError("Financial input precedes the simulation epoch")
            if clock and at > clock + timedelta(days=1):
                raise ValueError("Financial input exceeds the one-day simulation clock boundary")
            if clock is None or at > clock:
                from _common.consumer_failures import current_input
                source = current_input.get()
                previous = await (await tx.run(
                    "MATCH (p:CostPendingInput {id:$id}) RETURN p.id AS id",
                    id=envelope["event_id"],
                )).single()
                if previous:
                    return False, state
                deferred_fact = event("FinancialInputDeferred", envelope["sim_time"],
                                      {"source_event_id": envelope["event_id"]})
                await (await tx.run(
                    "MERGE (p:CostPendingInput {id:$id}) "
                    "ON CREATE SET p.document=$document, p.sim_time=$sim_time, p.source=$source "
                    "CREATE (e:CostOutbox {id:$fact_id, document:$fact, revision:$revision, position:0})",
                    id=envelope["event_id"], document=json.dumps(envelope),
                    sim_time=envelope["sim_time"],
                    source=json.dumps(vars(source)) if source else None,
                    fact_id=deferred_fact["event_id"], fact=json.dumps(deferred_fact), revision=revision,
                )).consume()
                return False, state
        batch = LedgerBatch(state=state, tx=tx)
        token = current_batch.set(batch)
        try:
            if envelope["event_type"] == "SimClockTick":
                state["sim_day"] = int(envelope["payload"].get("day_of_sim", state["sim_day"]))
                state["clock_date"] = envelope["sim_time"]
            await dispatch(envelope)
            await _write_effects(tx, batch, envelope, revision)
            await (await tx.run("MATCH (p:CostPendingInput {id:$id}) DELETE p",
                               id=envelope["event_id"])).consume()
        finally:
            current_batch.reset(token)
        return True, state

    async with get_driver().session() as session:
        processed, state = await session.execute_write(apply)
    # No awaits here: publish a coherent committed snapshot, including on retry
    # after a commit whose acknowledgement was lost by the previous attempt.
    publish_state(state)
    return processed


async def pending_inputs() -> list[tuple[dict, str | None]]:
    """Read a bounded batch for clock-relative revalidation and recovery."""
    from db.neo4j import get_driver

    async with get_driver().session() as session:
        result = await session.run(
            "MATCH (s:CostRuntime {id:'latest'}) "
            "WITH s WHERE s.document IS NOT NULL RETURN s.document AS document"
        )
        row = await result.single()
        state = json.loads(row["document"]) if row else {}
        if not state.get("clock_date"):
            return []
        result = await session.run(
            "MATCH (p:CostPendingInput) "
            "RETURN p.document AS document, p.source AS source ORDER BY p.sim_time, p.id LIMIT 500",
        )
        return [(json.loads(row["document"]), row["source"]) async for row in result]
