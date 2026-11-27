"""Shared Kafka producer lifecycle + standard event-envelope emission.

Every producing service copy-pasted the same three things: producer creation
(``acks=all``, retries), a ``_produce_event`` that wraps a domain payload in the
common envelope (``event_id``/``event_type``/``schema_version``/``produced_at``/
``sim_time``/``producer``/``payload`` + injected trace context), and a flush on
shutdown. Only the topic names and the typed ``emit_*`` helpers differ per
service. This module owns the generic parts; a service keeps its ``emit_*``
functions and delegates transport here.

Usage (in a service's ``kafka/producer.py``):

    from _common import kafka_runtime

    _producer = None
    def init_kafka_producer():
        global _producer
        _producer = kafka_runtime.init_producer("flight-service")
    def _produce_event(event_type, sim_time, payload, key=None, topic=None):
        kafka_runtime.produce_event(
            _producer, event_type, sim_time, payload,
            producer_name="flight-service", topic=topic or "flights.events", key=key,
        )
"""

from __future__ import annotations
from _common.sim_time import parse_sim_time

import json
import logging
import os
import threading
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Awaitable, Callable
from uuid import uuid4

if TYPE_CHECKING:
    from confluent_kafka import Consumer, Producer

logger = logging.getLogger(__name__)


def init_producer(name: str, brokers: str | None = None) -> Producer:
    """Create a confluent-kafka Producer with the standard delivery guarantees."""
    from confluent_kafka import Producer  # runtime import — not available in tests
    producer = Producer(
        {
            "bootstrap.servers": brokers or os.getenv("KAFKA_BROKERS", "kafka:9092"),
            "client.id": name,
            "acks": "all",
            "enable.idempotence": True,
            "retries": 3,
            # Let librdkafka coalesce an outbox batch into few produce requests.
            "linger.ms": int(os.getenv("KAFKA_LINGER_MS", "10")),
        }
    )
    logger.info("Kafka producer initialized", extra={"producer": name})
    return producer


def close_producer(producer: Producer | None) -> None:
    """Flush pending messages and shut down the producer."""
    if producer is not None:
        stop_owner_heartbeats(producer)
        producer.flush(timeout=10)
        logger.info("Kafka producer flushed and closed")


def _default_delivery_report(err, msg) -> None:
    if err:
        logger.error("Kafka delivery failed: %s", err)


def build_envelope(
    event_type: str,
    sim_time: datetime,
    payload: dict,
    producer_name: str,
) -> dict:
    """Build the standard event envelope, injecting OTel trace context if present.

    ``produced_at`` is a real wall-clock timestamp (transport metadata); business
    time is carried in ``sim_time`` per the architecture rules.
    """
    envelope = {
        "event_id": str(uuid4()),
        "event_type": event_type,
        "schema_version": "1.0",
        "produced_at": datetime.now(timezone.utc).isoformat(),
        "sim_time": sim_time.isoformat(),
        "producer": producer_name,
        "payload": payload,
    }
    try:
        from _common._tracing import get_trace_context

        ctx = get_trace_context()
        if ctx.get("trace_id"):
            envelope["trace_id"] = ctx["trace_id"]
            envelope["span_id"] = ctx["span_id"]
    except Exception:
        pass
    return envelope


def produce_event(
    producer: Producer | None,
    event_type: str,
    sim_time: datetime,
    payload: dict,
    *,
    producer_name: str,
    topic: str,
    key: str | None = None,
    on_delivery=None,
) -> None:
    """Wrap ``payload`` in the standard envelope and produce it to ``topic``."""
    if producer is None:
        raise RuntimeError("Kafka producer not initialized")

    envelope = build_envelope(event_type, sim_time, payload, producer_name)
    producer.produce(
        topic=topic,
        key=key.encode("utf-8") if key else None,
        value=json.dumps(envelope).encode("utf-8"),
        callback=on_delivery or _default_delivery_report,
    )
    producer.poll(0)


def check_kafka(brokers: str | None = None) -> bool:
    """Return True if the Kafka broker is reachable via AdminClient."""
    try:
        from confluent_kafka.admin import AdminClient
        admin = AdminClient({"bootstrap.servers": brokers or os.getenv("KAFKA_BROKERS", "kafka:9092")})
        return admin.list_topics(timeout=3) is not None
    except Exception:
        return False


async def wait_for_kafka(max_attempts: int = 12, delay_s: float = 5, brokers: str | None = None) -> None:
    """Retry until the Kafka broker is reachable or attempts are exhausted."""
    import asyncio
    for attempt in range(1, max_attempts + 1):
        if check_kafka(brokers):
            logger.info("Kafka broker reachable")
            return
        wait = delay_s * min(attempt, 6)
        logger.warning(
            "Kafka not ready (attempt %d/%d) — retrying in %.0fs",
            attempt, max_attempts, wait,
        )
        await asyncio.sleep(wait)
    raise RuntimeError(f"Kafka not reachable after {max_attempts} attempts")


async def run_consumer_loop(
    consumer: Consumer,
    dispatch: Callable[[dict], Awaitable[None]],
    should_run: Callable[[], bool],
    health: object | None = None,
    *,
    batch_size: int = 200,
    manual_commit: bool = False,
    bootstrap_tick: Callable[[dict], None] | None = None,
    commands_ready: Callable[[], bool] | None = None,
    timeout: float = 1.0,
    failure_policy=None,
    coalesce_ticks: bool = True,
    after_batch=None,
) -> None:
    """Poll Kafka, dedup clock ticks, and dispatch each batch.

    Implements the canonical Arthur Airport consumer pattern used by services
    that consume both sim.clock ticks and domain events:

    - Batch-poll ``consumer`` on a thread executor.
    - Keep only the *latest* SimClockTick in each batch (drop stale ticks).
    - Dispatch domain events first, then the single clock tick.
    - Mark ``health`` after each non-empty batch.
    - Close ``consumer`` in the finally block regardless of exit path.

    The caller owns the running flag: set it to False (via ``stop_consumer()``)
    to exit the loop after the current poll cycle.

    With manual_commit=True, retry failed dispatch without acknowledging input;
    commit the consumed batch only after every retained fact/latest tick succeeds.
    A deferred command prevents that batch's acknowledgement until its clock is
    available. Consumers must disable auto-commit. Separate command consumers and
    the financial/analysis adapters retain their specialized loops.
    """
    if failure_policy is not None:
        from _common.durable_consumer import run_durable_loop
        await run_durable_loop(consumer, dispatch, should_run, health, failure_policy,
            batch_size=batch_size, timeout=timeout, bootstrap_tick=bootstrap_tick,
            commands_ready=commands_ready, coalesce_ticks=coalesce_ticks, after_batch=after_batch)
        return
    import asyncio
    loop = asyncio.get_event_loop()
    deferred: list[dict] = []
    try:
        while should_run():
            msgs = await loop.run_in_executor(
                None, lambda: consumer.consume(batch_size, timeout=timeout)
            )
            if not msgs:
                continue
            latest_tick: dict | None = None
            others: list[dict] = deferred
            deferred = []
            skipped = 0
            for msg in msgs:
                if msg is None or msg.error():
                    continue
                try:
                    envelope = json.loads(msg.value().decode("utf-8"))
                except Exception:
                    continue
                if envelope.get("event_type") == "SimClockTick":
                    if latest_tick is not None:
                        skipped += 1
                    latest_tick = envelope
                else:
                    others.append(envelope)
            if skipped:
                logger.debug("Skipped %d stale SimClockTick(s)", skipped)
            if latest_tick is not None and bootstrap_tick is not None:
                bootstrap_tick(latest_tick)
            for envelope in [*others, *([latest_tick] if latest_tick is not None else [])]:
                if envelope.get("command_type") and commands_ready and not commands_ready():
                    deferred.append(envelope)
                    continue
                attempts = 0
                while True:
                    attempts += 1
                    try:
                        await dispatch(envelope)
                        break
                    except Exception:
                        logger.error("Consumer dispatch error; input remains unacknowledged", exc_info=True)
                        if not manual_commit:
                            break
                        if not should_run():
                            return
                        if attempts >= 3:
                            raise RuntimeError("Durable failure policy required; input remains unacknowledged")
                        await asyncio.sleep(0.1)
            if manual_commit and not deferred:
                await loop.run_in_executor(None, lambda: consumer.commit(asynchronous=False))
            if health is not None:
                health.mark_message()
    finally:
        consumer.close()
        logger.info("Kafka consumer closed")


def publish_confirmed_batch(
    producer: Producer | None,
    documents: list[dict],
    topic: Callable[[dict], str],
    key: Callable[[dict], str | None],
    *,
    envelope: Callable[[dict], dict] = lambda document: document,
) -> None:
    """Enqueue in outbox order and require broker acknowledgement for the batch.

    A partial failure retains the whole batch in storage. Retried documents keep
    their event IDs; an idempotent producer also preserves partition order while
    librdkafka retries in-flight requests. This is still at-least-once delivery
    across producer/process restarts.
    """
    import time
    if producer is None:
        raise RuntimeError("Event producer unavailable; outbox retained")
    delivered: list = []
    for document in documents:
        partition_key = key(document)
        producer.produce(
            topic=topic(document), key=partition_key.encode("utf-8") if partition_key is not None else None,
            value=json.dumps(envelope(document)).encode("utf-8"),
            callback=lambda error, message: delivered.append(error),
        )
    deadline = time.monotonic() + 10
    while len(delivered) < len(documents) and time.monotonic() < deadline:
        producer.poll(0.1)
    if len(delivered) != len(documents) or any(error is not None for error in delivered):
        raise RuntimeError("Broker batch acknowledgement unavailable; outbox retained")


WATERMARK_TOPIC = "sim.watermark"


def produce_tick_processed(producer: "Producer | None", owner: str, sim_time: datetime) -> None:
    """Publish the owner's tick watermark after a committed tick (RC4).

    Best effort and outside the tick transaction: a lost watermark is superseded
    by the next one, and a watermark must never fail the tick it reports.
    """
    if producer is None:
        return
    try:
        produce_event(
            producer, "TickProcessed", sim_time,
            {"owner": owner, "sim_time": parse_sim_time(sim_time).isoformat()},
            producer_name=owner, topic=WATERMARK_TOPIC, key=owner,
        )
    except Exception:
        logger.warning("Tick watermark not produced", exc_info=True)
    _register_heartbeat(producer, owner, sim_time)


# ── Owner liveness heartbeat ──────────────────────────────────────────────
#
# The clock stops waiting for an owner whose TickProcessed is older than
# WATERMARK_STALE_S (30 s): that bound must stay generous, since a slow but
# alive owner legitimately holds the clock. A crashed owner, though, should be
# released at once. Each owner therefore also publishes ``OwnerHeartbeat`` from
# a daemon thread every WATERMARK_HEARTBEAT_S seconds (it keeps beating while a
# long tick runs on the event loop), and ``OwnerStopped`` on a clean shutdown.
# A missing heartbeat means the process is gone; the orchestrator releases the
# clock after a few missed beats instead of 30 s.

HEARTBEAT_INTERVAL_S = float(os.getenv("WATERMARK_HEARTBEAT_S", "2"))
_heartbeats: dict[str, tuple["Producer", datetime]] = {}
_heartbeat_lock = threading.Lock()
_heartbeat_thread: threading.Thread | None = None


def _register_heartbeat(producer: "Producer", owner: str, sim_time: datetime) -> None:
    global _heartbeat_thread
    if HEARTBEAT_INTERVAL_S <= 0:
        return
    with _heartbeat_lock:
        _heartbeats[owner] = (producer, sim_time)
        if _heartbeat_thread is None or not _heartbeat_thread.is_alive():
            _heartbeat_thread = threading.Thread(
                target=_heartbeat_loop, name="owner-heartbeat", daemon=True)
            _heartbeat_thread.start()


def _beat_once() -> None:
    with _heartbeat_lock:
        owners = list(_heartbeats.items())
    for owner, (producer, sim_time) in owners:
        try:
            produce_event(
                producer, "OwnerHeartbeat", sim_time,
                {"owner": owner, "sim_time": parse_sim_time(sim_time).isoformat()},
                producer_name=owner, topic=WATERMARK_TOPIC, key=owner,
            )
        except Exception:
            logger.debug("Owner heartbeat not produced", exc_info=True)


def _heartbeat_loop() -> None:
    import time
    while True:
        time.sleep(HEARTBEAT_INTERVAL_S)
        with _heartbeat_lock:
            if not _heartbeats:
                return
        _beat_once()


def stop_owner_heartbeats(producer: "Producer") -> None:
    """Stop beating for the owners of ``producer`` and announce ``OwnerStopped``."""
    with _heartbeat_lock:
        owners = [(o, t) for o, (p, t) in _heartbeats.items() if p is producer]
        for owner, _ in owners:
            del _heartbeats[owner]
    for owner, sim_time in owners:
        try:
            produce_event(
                producer, "OwnerStopped", sim_time,
                {"owner": owner, "sim_time": parse_sim_time(sim_time).isoformat()},
                producer_name=owner, topic=WATERMARK_TOPIC, key=owner,
            )
        except Exception:
            logger.debug("OwnerStopped not produced", exc_info=True)
