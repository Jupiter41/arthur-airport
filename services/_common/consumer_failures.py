"""RC16 durable transport quarantine; no operational domain writes."""
from __future__ import annotations

import asyncio
import base64
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Callable
from uuid import uuid4

from neo4j.exceptions import ClientError
from _common.sim_time import parse_sim_time


class InvalidEnvelope(ValueError):
    """A raw input cannot represent a domain/command envelope."""


@dataclass(frozen=True)
class BrokerInput:
    topic: str
    partition: int
    offset: int
    raw_document: str

    @classmethod
    def capture(cls, message: Any) -> BrokerInput:
        def encoded(value: bytes | None) -> str | None:
            return None if value is None else base64.b64encode(value).decode("ascii")
        document = {
            "value": encoded(message.value()), "key": encoded(message.key()),
            "headers": [[name, encoded(value)] for name, value in (message.headers() or [])],
            "timestamp": list(message.timestamp()),
        }
        return cls(message.topic(), message.partition(), message.offset(),
                   json.dumps(document, sort_keys=True))

    def identity(self, group: str) -> str:
        return hashlib.sha256(json.dumps([group, self.topic, self.partition, self.offset]).encode()).hexdigest()

    def decode(self) -> dict:
        try:
            raw = json.loads(self.raw_document)["value"]
            envelope = json.loads(base64.b64decode(raw).decode("utf-8")) if raw is not None else None
            if not isinstance(envelope, dict) or not isinstance(envelope.get("payload"), dict):
                raise ValueError("An object envelope and object payload are required")
            if "command_type" in envelope:
                if not self.topic.endswith(".commands"):
                    raise ValueError("Commands must originate on a command topic")
                if not all(isinstance(envelope.get(key), str) and envelope[key]
                           for key in ("command_type", "command_id")):
                    raise ValueError("command_type and command_id are required")
            else:
                if self.topic.endswith(".commands"):
                    raise ValueError("Command topics require a command envelope")
                if not isinstance(envelope.get("event_type"), str) or not envelope["event_type"]:
                    raise ValueError("event_type is required")
                if not isinstance(envelope.get("sim_time"), str):
                    raise ValueError("sim_time is required")
                parse_sim_time(envelope["sim_time"])
                if envelope["event_type"] == "SimClockTick" and self.topic != "sim.clock":
                    raise ValueError("Clock inputs must originate on sim.clock")
            if "command_type" not in envelope:
                if not envelope.get("event_id"):
                    envelope["event_id"] = f"kafka:{self.topic}:{self.partition}:{self.offset}"
                elif not isinstance(envelope["event_id"], str):
                    raise ValueError("event_id must be a string")
            return envelope
        except (ValueError, TypeError, KeyError, UnicodeError) as exc:
            raise InvalidEnvelope(str(exc)) from exc

    def identifiers(self) -> dict[str, str | None]:
        try:
            raw = json.loads(self.raw_document)["value"]
            envelope = json.loads(base64.b64decode(raw).decode("utf-8"))
            return {"original_" + key: value if isinstance(value, str) else None
                    for key in ["event_id", "command_id"] for value in [envelope.get(key)]}
        except (ValueError, TypeError, KeyError, AttributeError, UnicodeError):
            return {"original_event_id": None, "original_command_id": None}

    def source_time(self) -> str | None:
        try:
            value = json.loads(self.raw_document)["value"]
            envelope = json.loads(base64.b64decode(value).decode("utf-8"))
            at = envelope.get("sim_time")
            if not isinstance(at, str):
                return None
            datetime.fromisoformat(at.replace("Z", "+00:00"))
            return at
        except (ValueError, TypeError, KeyError, AttributeError, UnicodeError):
            return None


current_input: ContextVar[BrokerInput | None] = ContextVar("consumer_input", default=None)


class FailureStore:
    def __init__(self, group: str, service: str, get_driver: Callable[[], Any]):
        self.group, self.service, self.get_driver = group, service, get_driver

    async def initialize(self) -> None:
        statements = [
            "CREATE CONSTRAINT consumer_failure_runtime_id IF NOT EXISTS FOR (n:ConsumerFailureRuntime) REQUIRE n.id IS UNIQUE",
            "CREATE CONSTRAINT consumer_failure_id IF NOT EXISTS FOR (n:ConsumerFailure) REQUIRE n.id IS UNIQUE",
            "CREATE CONSTRAINT consumer_failure_action_id IF NOT EXISTS FOR (n:ConsumerFailureAction) REQUIRE n.id IS UNIQUE",
            "CREATE CONSTRAINT consumer_failure_outbox_id IF NOT EXISTS FOR (n:ConsumerFailureOutbox) REQUIRE n.id IS UNIQUE",
            "CREATE INDEX consumer_failure_open IF NOT EXISTS FOR (n:ConsumerFailure) ON (n.consumer_group,n.status)",
            "CREATE INDEX consumer_failure_history IF NOT EXISTS FOR (n:ConsumerFailure) ON (n.consumer_group,n.id)",
            "CREATE INDEX consumer_failure_outbox IF NOT EXISTS FOR (n:ConsumerFailureOutbox) ON (n.consumer_group,n.sequence)",
        ]
        async with self.get_driver().session() as session:
            for statement in statements:
                async def create(tx: Any) -> None:
                    await (await tx.run(statement)).consume()
                # Other owners initialize this shared transport schema concurrently.
                # Managed writes retry Neo4j's transient schema-lock/deadlock failures.
                for attempt in range(3):
                    try:
                        await session.execute_write(create)
                        break
                    except ClientError as exc:
                        # Concurrent IF NOT EXISTS can lose the schema creation race.
                        # Reissuing checks the committed schema; unrelated errors fail closed.
                        if exc.code != "Neo.ClientError.Schema.EquivalentSchemaRuleAlreadyExists" or attempt == 2:
                            raise
                        await asyncio.sleep(0.1 * (attempt + 1))

    async def _stage(self, tx: Any, event_id: str, kind: str, failure: dict, **details: Any) -> None:
        # Wall time is transport metadata only. Invalid input never acquires an invented sim clock.
        document = {"event_id": event_id, "event_type": kind, "schema_version": "1.0",
                    "produced_at": datetime.now(timezone.utc).isoformat(),
                    "sim_time": failure.get("sim_time"), "producer": self.service,
                    "payload": {key: failure.get(key) for key in (
                        "id", "consumer_group", "topic", "partition", "offset", "event_id",
                        "original_event_id", "original_command_id", "category", "error")}}
        document["payload"].update(details)
        counter = await (await tx.run(
            "MERGE(s:ConsumerFailureRuntime {id:$group}) "
            "SET s.sequence=coalesce(s.sequence,0)+1 RETURN s.sequence AS sequence", group=self.group,
        )).single()
        await (await tx.run(
            "CREATE (e:ConsumerFailureOutbox {id:$id,consumer_group:$group,document:$document,sequence:$sequence})",
            id=event_id, group=self.group, document=json.dumps(document), sequence=counter["sequence"],
        )).consume()

    async def quarantine(self, source: BrokerInput, error: Exception, attempts: int, phase: str = "dispatch") -> dict:
        identity = source.identity(self.group)
        digest = hashlib.sha256(source.raw_document.encode()).hexdigest()
        category = "malformed" if isinstance(error, InvalidEnvelope) else "rejected" if isinstance(error, ValueError) else "retry_exhausted"
        try:
            event_id = source.decode().get("event_id")
        except InvalidEnvelope:
            event_id = None
        async def apply(tx: Any) -> dict:
            row = await (await tx.run(
                "MERGE (q:ConsumerFailure {id:$id}) ON CREATE SET q += $values, q.recorded_at=timestamp() "
                "SET q._lock=true REMOVE q._lock RETURN properties(q) AS q",
                id=identity, values={"consumer_group": self.group, "service": self.service,
                    "topic": source.topic, "partition": source.partition, "offset": source.offset,
                    "raw_document": source.raw_document, "raw_sha256": digest, "event_id": event_id, **source.identifiers(),
                    "sim_time": source.source_time(), "status": "open", "category": category,
                    "error": f"{type(error).__name__}: {error}"[:2000], "attempts": attempts, "phase": phase},
            )).single()
            failure = row["q"]
            if failure["raw_sha256"] != digest:
                raise RuntimeError("Kafka position reused with different bytes; explicit new group/epoch required")
            if not failure.get("alerted"):
                await self._stage(tx, identity + ":quarantined", "ConsumerInputQuarantined", failure)
                await (await tx.run("MATCH(q:ConsumerFailure {id:$id}) SET q.alerted=true", id=identity)).consume()
            return failure
        async with self.get_driver().session() as session:
            return await session.execute_write(apply)

    async def records(self, status: str | None = "open", limit: int = 1000) -> list[dict]:
        async with self.get_driver().session() as session:
            result = await session.run(
                "MATCH(q:ConsumerFailure {consumer_group:$group}) "
                "WHERE q.status=$status "
                "RETURN properties(q) AS q ORDER BY q.id LIMIT $limit",
                group=self.group, status=status, limit=limit,
            )
            return [row["q"] for row in await result.data()]

    async def get(self, identity: str) -> dict | None:
        async with self.get_driver().session() as session:
            row = await (await session.run(
                "MATCH(q:ConsumerFailure {id:$id,consumer_group:$group}) RETURN properties(q) AS q",
                id=identity, group=self.group,
            )).single()
            return row["q"] if row else None

    async def request(self, identity: str, action: str, actor: str, reason: str, request_id: str | None = None) -> dict:
        if action not in {"retry", "reject"} or not actor.strip() or not reason.strip():
            raise ValueError("retry/reject and nonempty actor/reason are required")
        request_id = request_id or str(uuid4())
        async def apply(tx: Any) -> dict:
            row = await (await tx.run(
                "MATCH(q:ConsumerFailure {id:$id,consumer_group:$group}) "
                "SET q._lock=true REMOVE q._lock RETURN properties(q) AS q",
                id=identity, group=self.group,
            )).single()
            if row is None:
                raise LookupError("Failure not found")
            failure = row["q"]
            existing = await (await tx.run(
                "MATCH(a:ConsumerFailureAction {id:$id}) RETURN properties(a) AS a", id=request_id,
            )).single()
            if existing:
                action_row = existing["a"]
                if (action_row["failure_id"], action_row["action"], action_row["actor"], action_row["reason"]) != (identity, action, actor, reason):
                    raise ValueError("Request ID belongs to a different action")
                return action_row
            if failure["status"] != "open" or failure.get("request_id"):
                raise ValueError("Failure is resolved or already has a pending action")
            if action == "reject" and failure["category"] != "malformed":
                raise ValueError("Valid domain/financial inputs require repair and retry, never rejection")
            values = {"failure_id": identity, "consumer_group": self.group, "action": action,
                      "actor": actor, "reason": reason, "state": "queued"}
            await (await tx.run(
                "CREATE(a:ConsumerFailureAction {id:$request}) SET a += $values, a.requested_at=timestamp() "
                "WITH a MATCH(q:ConsumerFailure {id:$id}) SET q.request_id=$request",
                request=request_id, values=values, id=identity,
            )).consume()
            await self._stage(tx, request_id + ":requested", "ConsumerRecoveryRequested", failure,
                              request_id=request_id, action=action, actor=actor, reason=reason)
            return {"id": request_id, **values}
        async with self.get_driver().session() as session:
            return await session.execute_write(apply)

    async def pending(self, request_id: str) -> dict:
        async with self.get_driver().session() as session:
            row = await (await session.run(
                "MATCH(a:ConsumerFailureAction {id:$id,consumer_group:$group}) RETURN properties(a) AS a",
                id=request_id, group=self.group,
            )).single()
            return row["a"]

    async def complete(self, failure: dict, action: dict, error: Exception | None, attempts: int) -> None:
        async def apply(tx: Any) -> None:
            row = await (await tx.run(
                "MATCH(q:ConsumerFailure {id:$id,consumer_group:$group}) "
                "SET q._lock=true REMOVE q._lock RETURN properties(q) AS q",
                id=failure["id"], group=self.group,
            )).single()
            if row["q"].get("request_id") != action["id"]:
                return
            status = "open" if error else "rejected" if action["action"] == "reject" else "recovered"
            description = f"{type(error).__name__}: {error}"[:2000] if error else None
            await (await tx.run(
                "MATCH(q:ConsumerFailure {id:$id}) SET q.status=$status, "
                "q.attempts=q.attempts+$attempts, q.last_retry_error=$error, q.updated_at=timestamp() "
                "REMOVE q.request_id WITH q MATCH(a:ConsumerFailureAction {id:$request}) "
                "SET a.state=$state,a.error=$error,a.completed_at=timestamp()",
                id=failure["id"], status=status, attempts=attempts, error=description,
                request=action["id"], state="retry_failed" if error else status,
            )).consume()
            kind = "ConsumerRetryFailed" if error else "ConsumerInputRejected" if status == "rejected" else "ConsumerInputRecovered"
            await self._stage(tx, action["id"] + ":result", kind, failure,
                              request_id=action["id"], actor=action["actor"], reason=action["reason"], error=description)
        async with self.get_driver().session() as session:
            await session.execute_write(apply)

    async def outbox(self) -> list[dict]:
        async with self.get_driver().session() as session:
            return await (await session.run(
                "MATCH(e:ConsumerFailureOutbox {consumer_group:$group}) "
                "RETURN e.id AS id,e.document AS document ORDER BY e.sequence LIMIT 200", group=self.group,
            )).data()

    async def delivered(self, ids: list[str]) -> None:
        async with self.get_driver().session() as session:
            await (await session.run(
                "UNWIND $ids AS id MATCH(e:ConsumerFailureOutbox {id:id,consumer_group:$group}) DELETE e",
                ids=ids, group=self.group,
            )).consume()

    async def stats(self) -> dict:
        async with self.get_driver().session() as session:
            row = await (await session.run(
                "MATCH(q:ConsumerFailure {consumer_group:$group,status:'open'}) "
                "RETURN count(q) AS quarantined", group=self.group,
            )).single()
            pending = await (await session.run(
                "MATCH(e:ConsumerFailureOutbox {consumer_group:$group}) RETURN count(e) AS pending_alerts", group=self.group,
            )).single()
            return {**dict(row), **dict(pending)}


policies: dict[str, Any] = {}


def health_snapshot() -> dict:
    return {group: policy.status for group, policy in policies.items()}


async def ready() -> bool:
    for policy in policies.values():
        if not policy.initialized:
            return False
        stats = await policy.store.stats()
        if stats["quarantined"] or stats["pending_alerts"]:
            return False
    return True
