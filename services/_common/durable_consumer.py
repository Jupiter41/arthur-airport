"""RC16 ordered Kafka polling with durable partition barriers and recovery."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Awaitable, Callable

from prometheus_client import Gauge

from _common.consumer_failures import BrokerInput, FailureStore, InvalidEnvelope, current_input, policies

logger = logging.getLogger(__name__)
Dispatch = Callable[[dict], Awaitable[Any]]
quarantined_inputs = Gauge("consumer_quarantined_inputs", "Durable unresolved consumer inputs", ["consumer_group"])
pending_failure_alerts = Gauge("consumer_failure_alerts_pending", "Unacknowledged durable consumer alerts", ["consumer_group"])


class FailurePolicy:
    def __init__(self, group: str, service: str, get_driver: Callable[[], Any], *, store: Any = None):
        self.store = store or FailureStore(group, service, get_driver)
        self.group, self.service = group, service
        self.initialized = False
        self.status: dict = {"initialized": False, "degraded": True}
        self.barriers: dict[tuple[str, int], dict] = {}
        self.last_refresh = 0.0
        policies[group] = self

    async def initialize(self) -> None:
        await self.store.initialize()
        await self.refresh()
        self.initialized = True

    async def refresh(self) -> None:
        rows = await self.store.records()
        self.barriers = {(row["topic"], row["partition"]): row for row in rows}
        stats = await self.store.stats()
        quarantined_inputs.labels(consumer_group=self.group).set(stats["quarantined"])
        pending_failure_alerts.labels(consumer_group=self.group).set(stats["pending_alerts"])
        self.status = {"initialized": True, **stats,
                       "degraded": bool(stats["quarantined"] or stats["pending_alerts"]),
                       "blocked_partitions": [{"topic": t, "partition": p, "failure_id": q["id"]}
                                              for (t, p), q in self.barriers.items()]}
        self.last_refresh = time.monotonic()

    async def attempt(self, source: BrokerInput, operation: Callable[[], Awaitable[Any]], should_run: Callable[[], bool]) -> tuple[Exception | None, int]:
        for number in range(1, 4):
            token = current_input.set(source)
            try:
                await operation()
                return None, number
            except Exception as exc:
                error = exc
                if isinstance(exc, ValueError) or number == 3 or not should_run():
                    return error, number
            finally:
                current_input.reset(token)
            await asyncio.sleep(0.1 * 2 ** (number - 1))
        raise AssertionError("Unreachable retry state")

    async def quarantine(self, source: BrokerInput, error: Exception, attempts: int, phase: str = "dispatch") -> dict:
        # Failure-store errors propagate: never acknowledge an input that was not retained.
        row = await self.store.quarantine(source, error, attempts, phase)
        if row["status"] == "open":
            self.barriers[(source.topic, source.partition)] = row
        await self.refresh()
        logger.error("Consumer input quarantined: group=%s topic=%s partition=%s offset=%s category=%s",
                     self.group, source.topic, source.partition, source.offset, row["category"])
        return row

    async def recover(self, dispatch: Dispatch, should_run: Callable[[], bool], after_batch: Callable[[], Awaitable[None]] | None) -> None:
        await self.refresh()
        for row in list(self.barriers.values()):
            if not should_run():
                break
            if not row.get("request_id"):
                continue
            action = await self.store.pending(row["request_id"])
            source = BrokerInput(row["topic"], row["partition"], row["offset"], row["raw_document"])
            async def replay() -> None:
                if action["action"] == "reject":
                    return
                if row.get("phase") != "after_batch":
                    await dispatch(source.decode())
                if after_batch is not None:
                    await after_batch()
            error, attempts = await self.attempt(source, replay, should_run)
            if should_run():
                await self.store.complete(row, action, error, attempts)
        await self.refresh()

    async def publish(self, stop: asyncio.Event) -> None:
        from _common import kafka_runtime
        producer = kafka_runtime.init_producer(self.service + "-consumer-failures")
        try:
            while not stop.is_set():
                try:
                    rows = await self.store.outbox()
                    if rows:
                        await asyncio.to_thread(kafka_runtime.publish_confirmed_batch, producer,
                            [json.loads(row["document"]) for row in rows],
                            lambda _: "consumer.failures", lambda _: self.group)
                        await self.store.delivered([row["id"] for row in rows])
                except Exception:
                    logger.exception("Failure alerts remain in the durable outbox: group=%s", self.group)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
        finally:
            producer.flush(timeout=1)


async def run_durable_loop(
    consumer: Any, dispatch: Dispatch, should_run: Callable[[], bool], health: Any,
    policy: FailurePolicy, *, batch_size: int = 200, timeout: float = 1.0,
    bootstrap_tick: Callable[[dict], None] | None = None,
    commands_ready: Callable[[], bool] | None = None,
    coalesce_ticks: bool = True,
    after_batch: Callable[[], Awaitable[None]] | None = None,
    publish_alerts: bool = True,
) -> None:
    from confluent_kafka import TopicPartition
    loop = asyncio.get_running_loop()
    paused: dict[tuple[str, int], int] = {}
    deferred: list[tuple] = []
    stop = asyncio.Event()
    publisher = None

    def hold(source: BrokerInput, offset: int) -> None:
        key = source.topic, source.partition
        if key not in paused:
            point = TopicPartition(source.topic, source.partition, offset)
            consumer.pause([point])
            consumer.seek(point)
            paused[key] = offset

    async def apply(source: BrokerInput, operation: Callable[[], Awaitable[Any]], phase: str = "dispatch") -> bool:
        error, attempts = await policy.attempt(source, operation, should_run)
        if not should_run():
            return False
        if error is not None:
            row = await policy.quarantine(source, error, attempts, phase)
            if row["status"] == "open":
                hold(source, source.offset + 1)
                key = source.topic, source.partition
                if paused[key] != source.offset + 1:
                    consumer.seek(TopicPartition(*key, source.offset + 1))
                    paused[key] = source.offset + 1
        return True  # succeeded or retained durably; a batch may now acknowledge this position

    try:
        await policy.initialize()
        if publish_alerts:
            publisher = asyncio.create_task(policy.publish(stop))
        while should_run():
            if time.monotonic() - policy.last_refresh >= 1 or not policy.initialized:
                await policy.recover(dispatch, should_run, after_batch)
            # Rebalance may revoke a paused partition. Only resume currently assigned partitions.
            assigned = {(tp.topic, tp.partition) for tp in consumer.assignment()}
            for key, offset in list(paused.items()):
                if key not in assigned:
                    del paused[key]
                    continue
                blocked = key in policy.barriers or (key[0] == "sim.clock" and bool(policy.barriers))
                waiting = commands_ready is not None and key[0].endswith(".commands") and not commands_ready()
                if not blocked and not waiting:
                    consumer.seek(TopicPartition(*key, offset))
                    consumer.resume([TopicPartition(*key)])
                    del paused[key]
            deferred_keys = {(entry[0].topic, entry[0].partition) for entry in deferred}
            messages = [] if deferred and commands_ready and commands_ready() else await loop.run_in_executor(
                None, lambda: consumer.consume(batch_size, timeout=timeout))
            entries, deferred = deferred, []
            for message in messages:
                if message is None or message.error():
                    continue
                source = BrokerInput.capture(message)
                try:
                    envelope, error = source.decode(), None
                except InvalidEnvelope as exc:
                    envelope, error = None, exc
                entries.append((source, envelope, error))
            safe: dict[tuple[str, int], int] = {}
            last_source = None
            clocks = [entry for entry in entries if entry[0].topic == "sim.clock"]
            retained_ticks = set()
            segment = {}
            for source, envelope, error in clocks:
                key = source.topic, source.partition
                if error is not None or envelope.get("event_type") != "SimClockTick":
                    if key in segment:
                        retained_ticks.add(segment.pop(key))
                else:
                    segment[key] = source
            retained_ticks.update(segment.values())
            if coalesce_ticks:
                facts = [entry for entry in entries if entry[0].topic != "sim.clock" and not entry[0].topic.endswith(".commands")]
                commands = [entry for entry in entries if entry[0].topic != "sim.clock" and entry[0].topic.endswith(".commands")]
                entries = facts + commands + clocks
            bootstrapped = False
            for source, envelope, decode_error in entries:
                if not should_run():
                    return
                key = source.topic, source.partition
                barrier = policy.barriers.get(key)
                if barrier:
                    # An ACK lost after quarantine is safe to repeat, but later positions are held.
                    if source.offset == barrier["offset"]:
                        safe[key] = source.offset + 1
                    hold(source, max(source.offset, barrier["offset"] + 1))
                    continue
                if (bootstrap_tick and clocks and not bootstrapped and not policy.barriers
                        and (source.topic == "sim.clock" or (envelope or {}).get("command_type"))):
                    # All available domain facts precede the initial clock/command boundary.
                    for tick_entry in clocks:
                        if tick_entry[2] is not None:
                            break
                        if tick_entry[0] in retained_ticks:
                            bootstrap_tick(tick_entry[1])
                            break
                    bootstrapped = True
                if (key in paused and source.topic.endswith(".commands") and commands_ready
                        and not commands_ready()):
                    # A malformed later command cannot overtake an earlier command waiting for its clock.
                    deferred.append((source, envelope, decode_error))
                    continue
                if source.topic == "sim.clock" and policy.barriers:
                    hold(source, source.offset)
                    continue
                if decode_error is not None:
                    async def malformed() -> None:
                        raise decode_error
                    if await apply(source, malformed):
                        safe[key] = source.offset + 1
                    continue
                if envelope.get("command_type") and commands_ready and not commands_ready():
                    deferred.append((source, envelope, decode_error))
                    hold(source, source.offset)
                    continue
                if key in paused and not (envelope.get("command_type") and commands_ready and commands_ready()):
                    continue
                if (coalesce_ticks and envelope.get("event_type") == "SimClockTick"
                        and source not in retained_ticks):
                    # Do not ACK skipped ticks until the final retained tick has succeeded.
                    continue
                if await apply(source, lambda: dispatch(envelope)):
                    safe[key] = source.offset + 1
                    last_source = source
            if after_batch is not None and last_source is not None and not policy.barriers:
                if not await apply(last_source, after_batch, "after_batch"):
                    return
            for key, offset in safe.items():
                if (key in paused or key in deferred_keys) and key not in policy.barriers and key[0].endswith(".commands"):
                    consumer.seek(TopicPartition(*key, offset))
                    if key in paused:
                        consumer.resume([TopicPartition(*key)])
                        del paused[key]
            if should_run() and safe:
                offsets = [TopicPartition(topic, partition, offset) for (topic, partition), offset in safe.items()]
                await loop.run_in_executor(None, lambda: consumer.commit(offsets=offsets, asynchronous=False))
                if health is not None:
                    health.mark_message()
    finally:
        stop.set()
        if publisher is not None:
            try:
                await asyncio.wait_for(publisher, timeout=2)
            except asyncio.TimeoutError:
                publisher.cancel()
        policy.status = {**policy.status, "running": False}
        consumer.close()
