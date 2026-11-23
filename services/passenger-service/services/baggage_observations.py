"""Passenger-owned durable baggage observations; safe before passenger seeding."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from _common import outbox
from _common.kafka_runtime import build_envelope
from db.neo4j import get_driver, next_outbox_revision


async def observe(payload: dict, sim_time: datetime, event_id: str, *, allow_move: bool = True) -> list[dict]:
    """Commit the consumed observation and any lifecycle-valid move before ACK."""
    pid, status = payload.get("passenger_id"), payload.get("new_status")
    zone = str(payload.get("scan_zone") or "")
    if not pid or status not in ("on_carousel", "collected"):
        return []
    if status == "on_carousel" and not zone.startswith("arrival-belt-"):
        return []
    at = sim_time.isoformat()
    bid = payload.get("baggage_id")
    input_id = (f"baggage-observation:{bid}:{status}:{at}" if bid else
                event_id or f"baggage-observation:{pid}:{status}:{at}")
    carousel = "carousel-" + zone.rsplit("-", 1)[-1] if status == "on_carousel" else None

    async def apply(tx) -> list[dict]:
        if await outbox.inbox_seen(tx, "PassengerInbox", input_id):
            return []
        revision = await next_outbox_revision(tx)
        # Another replica can commit this same input while we wait for the
        # owner lock; recheck before creating its uniquely keyed outbox fact.
        if await outbox.inbox_seen(tx, "PassengerInbox", input_id):
            return []
        await (await tx.run(
            "MERGE (o:PassengerBaggageObservation {id:$pid}) "
            "SET o.flight_id = coalesce($fid, o.flight_id), "
            "o.observed_at = CASE WHEN o.observed_at IS NULL OR $at > o.observed_at "
            "THEN $at ELSE o.observed_at END "
            "FOREACH (_ IN CASE WHEN $status = 'collected' AND "
            "(o.collected_at IS NULL OR $at < o.collected_at) THEN [1] ELSE [] END | "
            "SET o.collected_at = $at) "
            "FOREACH (_ IN CASE WHEN $status = 'on_carousel' AND "
            "(o.carousel_at IS NULL OR $at >= o.carousel_at) THEN [1] ELSE [] END | "
            "SET o.carousel_at = $at, o.carousel_zone = $zone)",
            pid=pid, fid=payload.get("flight_id"), status=status, at=at, zone=carousel,
        )).consume()
        # Read the persisted observation, not the potentially stale input zone.
        moved = await (await tx.run(
            "MATCH (p:Passenger {id:$pid, status:'baggage_claim'}) "
            "MATCH (o:PassengerBaggageObservation {id:$pid}) "
            "WHERE $move = true AND $status = 'on_carousel' AND o.carousel_at <= $at "
            "AND coalesce(p.location_zone, '') <> o.carousel_zone "
            "WITH p, o, p.location_zone AS old_zone "
            "SET p.location_zone = o.carousel_zone "
            "RETURN p.id AS id, old_zone, p.location_zone AS zone",
            pid=pid, status=status, at=at, move=allow_move,
        )).data()
        document = build_envelope("PassengerBaggageObserved", sim_time, {
            "passenger_id": pid, "flight_id": payload.get("flight_id"),
            "status": status, "scan_zone": zone, "observed_at": at,
            "location_updates": moved,
        }, "passenger-service")
        document["event_id"] = f"{input_id}:observation:{pid}"
        await outbox.mark_inbox(tx, "PassengerInbox", input_id, at)
        await outbox.stage_outbox(tx, "PassengerOutbox", [
            {"id": document["event_id"], "document": document},
        ], revision)
        return moved

    async with get_driver().session() as session:
        return await session.execute_write(apply)


async def _bootstrap_batch(rows: list[dict]) -> int:
    """Recover a bounded scan cohort with the same inbox/projection/fact contract."""
    inputs = []
    for row in rows:
        zone = str(row.get("scan_zone") or "")
        if row["new_status"] == "on_carousel" and not zone.startswith("arrival-belt-"):
            continue
        at = datetime.fromisoformat(row["at"]).isoformat()
        inputs.append({**row, "at": at, "scan_zone": zone,
                       "carousel": "carousel-" + zone.rsplit("-", 1)[-1],
                       "input_id": f"baggage-observation:{row['baggage_id']}:{row['new_status']}:{at}"})
    if not inputs:
        return 0

    async def apply(tx: Any) -> int:
        # Lock the owner before deduplication, including competing startups.
        revision = await next_outbox_revision(tx)
        pending = await (await tx.run(
            "UNWIND $rows AS row OPTIONAL MATCH (i:PassengerInbox {id:row.input_id}) "
            "WITH row, i WHERE i.sim_time IS NULL RETURN DISTINCT row", rows=inputs,
        )).data()
        batch = [record["row"] for record in pending]
        if not batch:
            return 0
        await (await tx.run(
            "UNWIND $rows AS row MERGE (o:PassengerBaggageObservation {id:row.passenger_id}) "
            "SET o.flight_id = coalesce(row.flight_id, o.flight_id), "
            "o.observed_at = CASE WHEN o.observed_at IS NULL OR row.at > o.observed_at "
            "THEN row.at ELSE o.observed_at END "
            "FOREACH (_ IN CASE WHEN row.new_status = 'collected' AND "
            "(o.collected_at IS NULL OR row.at < o.collected_at) THEN [1] ELSE [] END | "
            "SET o.collected_at = row.at) "
            "FOREACH (_ IN CASE WHEN row.new_status = 'on_carousel' AND "
            "(o.carousel_at IS NULL OR row.at >= o.carousel_at) THEN [1] ELSE [] END | "
            "SET o.carousel_at = row.at, o.carousel_zone = row.carousel)", rows=batch,
        )).consume()
        await (await tx.run(
            "UNWIND $rows AS row MERGE (i:PassengerInbox {id:row.input_id}) "
            "SET i.sim_time = row.at, i.seen_at = coalesce(i.seen_at, timestamp())", rows=batch,
        )).consume()
        facts = []
        for row in batch:
            document = build_envelope("PassengerBaggageObserved", datetime.fromisoformat(row["at"]), {
                "passenger_id": row["passenger_id"], "flight_id": row["flight_id"],
                "status": row["new_status"], "scan_zone": row["scan_zone"],
                "observed_at": row["at"], "location_updates": [],
            }, "passenger-service")
            document["event_id"] = f"{row['input_id']}:observation:{row['passenger_id']}"
            facts.append({"id": document["event_id"], "document": document})
        await outbox.stage_outbox(tx, "PassengerOutbox", facts, revision)
        return len(batch)

    async with get_driver().session() as session:
        return await session.execute_write(apply)


async def bootstrap() -> int:
    """Startup-only timestamped snapshot for missed/expired collection inputs.

    Reads linked arrival identities once. No tick decision reads baggage-owner
    nodes; observation timestamps are fenced when the passenger tick uses them.
    """
    async with get_driver().session() as session:
        rows = await (await session.run(
            "MATCH (p:Passenger) WHERE p.status IN "
            "['booked','airborne','deplaning','customs','baggage_claim'] "
            "MATCH (p)-[:CARRIES]->(b)-[:LOADED_ON]->(f:Flight {direction:'arrival'}) "
            "WHERE (b:Baggage OR b:BaggageArchive) AND b.status IN ['on_carousel','collected'] "
            "AND b.last_scan_at IS NOT NULL "
            "OPTIONAL MATCH (o:PassengerBaggageObservation {id:p.id}) "
            "WITH p, b, f, o WHERE o IS NULL OR o.observed_at IS NULL "
            "OR o.observed_at < b.last_scan_at "
            "OR (b.status = 'collected' AND (o.collected_at IS NULL OR o.collected_at > b.last_scan_at)) "
            "OR (b.status = 'on_carousel' AND (o.carousel_at IS NULL OR o.carousel_at < b.last_scan_at "
            "OR (o.carousel_at = b.last_scan_at AND "
            "coalesce(o.carousel_zone, '') <> replace(b.last_scan_zone, 'arrival-belt-', 'carousel-')))) "
            "RETURN p.id AS passenger_id, f.id AS flight_id, b.id AS baggage_id, b.status AS new_status, "
            "b.last_scan_zone AS scan_zone, b.last_scan_at AS at",
        )).data()
    recovered = 0
    for start in range(0, len(rows), 500):
        recovered += await _bootstrap_batch(rows[start:start + 500])
    return recovered
