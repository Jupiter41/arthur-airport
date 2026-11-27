"""Commit an incident input, cascade state, receipts and facts as one owner revision."""
import asyncio
from copy import deepcopy
from datetime import datetime
from typing import Any, Awaitable, Callable, TypeVar

from _common.checkpoint import SnapshotCodec
from _common.outbox import inbox_seen, mark_inbox, stage_outbox
from _common.transaction_scope import TickScope, current


class IncidentConsumerState:
    """Runtime projections copied into the owner checkpoint at commit."""

    MAX_ALERTS = 200

    def __init__(self) -> None:
        self.sim_time: datetime | None = None
        self.last_tick_sim_time: datetime | None = None
        self.last_prob_hour: int = -1
        self.last_incident_times: dict[str, datetime] = {}
        self.current_weather_category: str = "CAVOK"
        self.max_cascade_depth: int = 0
        self.ws_broadcast: Callable[[dict], Awaitable[None]] | None = None
        self.cascaded_this_input: set[str] = set()
        self.pending_cascades: list[tuple[datetime, dict, dict]] = []
        self.protocols: dict[str, set[str]] = {}
        self.active_alerts: list[dict] = []

    def add_alert(self, alert: dict) -> None:
        self.active_alerts.insert(0, alert)
        if len(self.active_alerts) > self.MAX_ALERTS:
            self.active_alerts.pop()


_state = IncidentConsumerState()
_codec = SnapshotCodec([], [
    "sim_time", "last_tick_sim_time", "last_prob_hour", "last_incident_times",
    "current_weather_category", "max_cascade_depth", "active_alerts",
    "pending_cascades", "protocols",
])
_writer = asyncio.Lock()
Result = TypeVar("Result")


def state() -> IncidentConsumerState:
    scope = current.get()
    return scope.state if scope else _state


async def initialize() -> None:
    from db.neo4j import get_driver, get_all_active_incidents

    async with get_driver().session() as session:
        row = await (await session.run(
            "MERGE (s:IncidentRuntime {id:'latest'}) RETURN s.document AS document"
        )).single()
    if row["document"]:
        _codec.restore(_state, row["document"])
    else:
        for incident in await get_all_active_incidents():
            if protocol := incident.get("protocol"):
                _state.protocols.setdefault(protocol, set()).add(incident["id"])


async def mutate(operation: Callable[[], Awaitable[Result]], *, event_id: str = "",
                 at: datetime | None = None, tick: bool = False) -> Result | None:
    from db.neo4j import get_driver

    async def apply(tx: Any) -> tuple:
        row = await (await tx.run(
            "MERGE (s:IncidentRuntime {id:'latest'}) "
            "SET s._lock = true REMOVE s._lock "
            "RETURN s.document AS document"
        )).single()
        candidate = IncidentConsumerState()
        if row["document"]:
            _codec.restore(candidate, row["document"])
        else:
            candidate.protocols = deepcopy(_state.protocols)
        if tick and candidate.last_tick_sim_time and at <= candidate.last_tick_sim_time:
            return candidate, None, []
        if event_id and await inbox_seen(tx, "IncidentInbox", event_id):
            return candidate, None, []

        scope = TickScope(tx, candidate)

        async def defer(message: dict) -> None:
            scope.broadcasts.append(message)

        candidate.ws_broadcast = defer
        token = current.set(scope)
        try:
            result = await operation()
            if event_id:
                observed = at or candidate.sim_time
                await mark_inbox(tx, "IncidentInbox", event_id, observed.isoformat())
            row = await (await tx.run(
                "MATCH (s:IncidentRuntime {id:'latest'}) "
                "SET s.revision = coalesce(s.revision, 0) + 1, s.document = $document "
                "RETURN s.revision AS revision", document=_codec.dump(candidate)
            )).single()
            scope.flushing = True
            await stage_outbox(tx, "IncidentOutbox", scope.facts, row["revision"])
            return candidate, result, scope.broadcasts
        finally:
            current.reset(token)

    # Keep local publication in database commit order across REST and consumption.
    async with _writer:
        async with get_driver().session() as session:
            candidate, result, broadcasts = await session.execute_write(apply)
        for name in _codec.fields:
            setattr(_state, name, getattr(candidate, name))
        for message in broadcasts:
            if _state.ws_broadcast:
                await _state.ws_broadcast(message)
        return result
