"""Neo4j async driver and Incident persistence for incident-service."""

import logging
from datetime import datetime

from _common import neo4j_client, retention
from _common.transaction_scope import TransactionDriver, current

logger = logging.getLogger(__name__)

CONSTRAINTS = [
    "CREATE CONSTRAINT incidentruntime_id IF NOT EXISTS FOR (n:IncidentRuntime) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT incidentoutbox_id IF NOT EXISTS FOR (n:IncidentOutbox) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT incidentinbox_id IF NOT EXISTS FOR (n:IncidentInbox) REQUIRE n.id IS UNIQUE",
    "CREATE CONSTRAINT incident_id IF NOT EXISTS FOR (i:Incident) REQUIRE i.id IS UNIQUE",
]

INDEXES = [
    "CREATE INDEX incident_delivery IF NOT EXISTS FOR (n:IncidentOutbox) ON (n.revision, n.position)",
    "CREATE INDEX incident_type IF NOT EXISTS FOR (i:Incident) ON (i.type)",
    "CREATE INDEX incident_status IF NOT EXISTS FOR (i:Incident) ON (i.status)",
] + retention.inbox_indexes("IncidentInbox")


async def init_neo4j() -> None:
    await neo4j_client.init_driver()


async def close_neo4j() -> None:
    await neo4j_client.close_driver()


def get_driver():
    scope = current.get()
    return TransactionDriver(scope) if scope else neo4j_client.get_driver()


async def check_neo4j() -> bool:
    return await neo4j_client.check_connectivity()


async def wait_for_neo4j(max_attempts: int = 12, delay_s: float = 5) -> None:
    await neo4j_client.wait_for_driver(max_attempts=max_attempts, delay_s=delay_s)


async def create_constraints_and_indexes() -> None:
    async with get_driver().session() as session:
        for stmt in CONSTRAINTS + INDEXES:
            await session.run(stmt)
    logger.info("Neo4j constraints and indexes created")


# ── Incident CRUD ──────────────────────────────────────────────


async def create_incident_node(incident: dict) -> None:
    """Create an Incident node in Neo4j."""
    async with get_driver().session() as session:
        await session.run(
            """
            CREATE (i:Incident {
                id: $id,
                type: $type,
                severity: $severity,
                status: $status,
                trigger: $trigger,
                title: $title,
                location: $location,
                description: $description,
                protocol: $protocol,
                started_at: $started_at,
                resolved_at: $resolved_at,
                contained_at: $contained_at,
                ttr_minutes: $ttr_minutes,
                ttr_remaining: $ttr_remaining,
                cascade_depth: $cascade_depth,
                subtype: $subtype
            })
            """,
            id=incident["id"],
            type=incident["type"],
            severity=incident["severity"],
            status=incident["status"],
            trigger=incident["trigger"],
            title=incident.get("title", ""),
            location=incident["location"],
            description=incident.get("description", ""),
            protocol=incident.get("protocol", ""),
            started_at=incident["started_at"],
            resolved_at=incident.get("resolved_at"),
            contained_at=incident.get("contained_at"),
            ttr_minutes=incident.get("ttr_minutes"),
            ttr_remaining=incident.get("ttr_remaining"),
            cascade_depth=incident.get("cascade_depth", 0),
            subtype=incident.get("subtype", ""),
        )


async def create_spawned_relationship(
    parent_id: str, child_id: str, reason: str, sim_time: datetime
) -> None:
    """Create (:Incident)-[:SPAWNED]->(:Incident) relationship."""
    async with get_driver().session() as session:
        await session.run(
            """
            MATCH (parent:Incident {id: $parent_id})
            MATCH (child:Incident {id: $child_id})
            CREATE (parent)-[:SPAWNED {reason: $reason, at: $at}]->(child)
            """,
            parent_id=parent_id,
            child_id=child_id,
            reason=reason,
            at=sim_time.isoformat(),
        )


_ALLOWED_AFFECTS_LABELS = frozenset({"Flight", "Gate", "Runway"})


async def create_affects_relationship(
    incident_id: str, entity_label: str, entity_id: str, impact: str
) -> None:
    """Create (:Incident)-[:AFFECTS]->(Entity) relationship."""
    if entity_label not in _ALLOWED_AFFECTS_LABELS:
        raise ValueError(f"Invalid entity label: {entity_label}")
    async with get_driver().session() as session:
        await session.run(
            f"""
            MATCH (i:Incident {{id: $incident_id}})
            MATCH (e:{entity_label} {{id: $entity_id}})
            MERGE (i)-[r:AFFECTS]->(e)
            SET r.impact = $impact
            """,
            incident_id=incident_id,
            entity_id=entity_id,
            impact=impact,
        )


async def get_flights_at_gate(gate_id: str) -> list[str]:
    """Return flight IDs currently assigned to a gate."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH (f:Flight)-[:ASSIGNED_TO]->(g:Gate {id: $gate_id})
            WHERE NOT f.status IN ['departed', 'airborne', 'cancelled']
            RETURN f.id AS id
            """,
            gate_id=gate_id,
        )
        return [r["id"] async for r in result]


async def get_flights_on_runway(runway_id: str) -> list[str]:
    """Return flight IDs currently using a runway."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH (f:Flight)-[:USES_RUNWAY]->(r:Runway {id: $runway_id})
            WHERE f.status IN ['approach', 'landed', 'taxiing', 'departed']
            RETURN f.id AS id
            """,
            runway_id=runway_id,
        )
        return [r["id"] async for r in result]


async def get_incident_by_id(incident_id: str) -> dict | None:
    """Get a single incident by ID."""
    async with get_driver().session() as session:
        result = await session.run(
            "MATCH (i:Incident {id: $id}) RETURN i",
            id=incident_id,
        )
        record = await result.single()
        if not record:
            return None
        return dict(record["i"])


async def get_incidents(
    status: str | None = None,
    type_filter: str | None = None,
    severity: str | None = None,
    limit: int = 20,
) -> list[dict]:
    """Get filtered list of incidents."""
    conditions = []
    params: dict = {"limit": limit}

    if status:
        statuses = [s.strip() for s in status.split(",")]
        if len(statuses) == 1:
            conditions.append("i.status = $status")
            params["status"] = statuses[0]
        else:
            conditions.append("i.status IN $statuses")
            params["statuses"] = statuses
    if type_filter:
        conditions.append("i.type = $type_filter")
        params["type_filter"] = type_filter
    if severity:
        conditions.append("i.severity = $severity")
        params["severity"] = severity

    where_clause = " AND ".join(conditions)
    if where_clause:
        where_clause = "WHERE " + where_clause

    query = f"""
        MATCH (i:Incident)
        {where_clause}
        RETURN i
        ORDER BY i.started_at DESC
        LIMIT $limit
    """

    async with get_driver().session() as session:
        result = await session.run(query, **params)
        records = await result.data()
        return [dict(r["i"]) for r in records]


async def get_active_incidents_with_ttr() -> list[dict]:
    """Containment limits impact; finite recovery timers must keep running."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH (i:Incident)
            WHERE i.status IN ['active', 'contained']
            RETURN i
            """
        )
        records = await result.data()
        # Filter in application layer to avoid Neo4j property-existence warnings
        return [
            dict(r["i"]) for r in records
            if r["i"].get("ttr_remaining") is not None
        ]


async def update_ttr_remaining(incident_id: str, ttr_remaining: int, sim_time: datetime) -> None:
    """Update TTR remaining for an incident."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH (i:Incident {id: $id})
            WHERE i.status IN ['active', 'contained']
            SET i.ttr_remaining = $ttr_remaining
            RETURN i.id AS id
            """,
            id=incident_id,
            ttr_remaining=ttr_remaining,
        )
        if not await result.single():
            return
    from _common.outbox import capture_event
    capture_event("incidents.events", incident_id, "IncidentTTRChanged", sim_time,
                  {"incident_id": incident_id, "ttr_remaining": ttr_remaining}, "incident-service")


async def update_incident_status(
    incident_id: str,
    new_status: str,
    sim_time: datetime,
    note: str = "",
) -> dict | None:
    """Update incident status (contain or resolve)."""
    time_field = "resolved_at" if new_status == "resolved" else "contained_at"

    # Extract resolution reason from note prefix [reason] if present
    resolution_reason = "manual"
    if note.startswith("[") and "]" in note:
        resolution_reason = note[1:note.index("]")]

    async with get_driver().session() as session:
        result = await session.run(
            f"""
            MATCH (i:Incident {{id: $id}})
            SET i.status = $status,
                i.{time_field} = $at,
                i.resolution_note = $note,
                i.resolution_reason = $reason
            RETURN i
            """,
            id=incident_id,
            status=new_status,
            at=sim_time.isoformat(),
            note=note,
            reason=resolution_reason,
        )
        record = await result.single()
        return dict(record["i"]) if record else None


async def get_cascade_tree(incident_id: str) -> list[dict]:
    """Get full cascade tree for an incident via SPAWNED relationships."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH path = (root:Incident {id: $incident_id})-[:SPAWNED*0..5]->(child:Incident)
            RETURN child, length(path) AS depth
            ORDER BY depth
            """,
            incident_id=incident_id,
        )
        records = await result.data()
        return [{"depth": r["depth"], **dict(r["child"])} for r in records]


async def get_cascade_children(incident_id: str) -> list[dict]:
    """Get direct children of an incident."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH (parent:Incident {id: $id})-[:SPAWNED]->(child:Incident)
            RETURN child
            """,
            id=incident_id,
        )
        records = await result.data()
        return [dict(r["child"]) for r in records]


async def get_affected_flights(incident_id: str) -> list[dict]:
    """Get flights affected by an incident (and its cascade children)."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH (root:Incident {id: $id})-[:SPAWNED*0..5]->(i:Incident)
            MATCH (i)-[:AFFECTS]->(f:Flight)
            RETURN DISTINCT f.id AS id, f.flight_number AS flight_number,
                   f.delay_minutes AS delay_minutes, f.status AS status
            """,
            id=incident_id,
        )
        records = await result.data()
        return records


async def count_incidents(status: str | None = None) -> int:
    """Count incidents, optionally filtered by status."""
    if status:
        statuses = [s.strip() for s in status.split(",")]
        if len(statuses) == 1:
            query = "MATCH (i:Incident {status: $status}) RETURN count(i) AS total"
            params: dict = {"status": statuses[0]}
        else:
            query = "MATCH (i:Incident) WHERE i.status IN $statuses RETURN count(i) AS total"
            params = {"statuses": statuses}
    else:
        query = "MATCH (i:Incident) RETURN count(i) AS total"
        params = {}

    async with get_driver().session() as session:
        result = await session.run(query, **params)
        record = await result.single()
        return record["total"] if record else 0


async def get_all_active_incidents() -> list[dict]:
    """Get all active incidents."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH (i:Incident)
            WHERE i.status IN ['active', 'contained']
            RETURN i
            ORDER BY i.started_at DESC
            """
        )
        records = await result.data()
        return [dict(r["i"]) for r in records]


async def find_active_incident_by_type_and_location(
    incident_type: str, location: str
) -> dict | None:
    """Find an active incident of a given type at a specific location."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH (i:Incident {type: $type, location: $location})
            WHERE i.status IN ['active', 'contained']
            RETURN i
            LIMIT 1
            """,
            type=incident_type,
            location=location,
        )
        record = await result.single()
        return dict(record["i"]) if record else None


async def resolve_children(incident_id: str, sim_time: datetime) -> list[str]:
    """Resolve all children of an incident recursively."""
    async with get_driver().session() as session:
        result = await session.run(
            """
            MATCH (root:Incident {id: $id})-[:SPAWNED*1..5]->(child:Incident)
            WHERE child.status <> 'resolved'
            SET child.status = 'resolved',
                child.resolved_at = $at
            RETURN child.id AS child_id
            """,
            id=incident_id,
            at=sim_time.isoformat(),
        )
        records = await result.data()
        return [r["child_id"] for r in records]
