import asyncio
import json
import logging
from contextlib import asynccontextmanager, suppress

from _common.build_identity import install_build_identity
from _common.failure_routes import install_failure_routes
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from prometheus_fastapi_instrumentator import Instrumentator

from _common import outbox
from db.neo4j import (
    check_neo4j,
    close_neo4j,
    create_constraints_and_indexes,
    get_driver,
    wait_for_neo4j,
)
from kafka.consumer import (
    run_consumer,
    stop_consumer,
    is_consumer_running,
    set_ws_broadcast,
    get_sim_time,
    _state as consumer_state,
)
from kafka.producer import (
    check_kafka,
    close_kafka_producer,
    init_kafka_producer,
    publish_confirmed,
    publish_batch_confirmed,
    wait_for_kafka,
)
from _common._logging import setup_logging

setup_logging("baggage-service")

from routers.baggage import router as baggage_router  # noqa: E402

logger = logging.getLogger("baggage-service")


class _OutboxLog:
    """Adapt stdlib logging to the structlog-style ``logger.exception(msg, **kw)``
    the shared outbox drainer calls (stdlib rejects arbitrary kwargs)."""

    def __init__(self, base: logging.Logger) -> None:
        self._base = base

    def exception(self, msg: str, **kw) -> None:
        self._base.exception("%s %s", msg, kw or "")

# --- WebSocket connection manager ---
_ws_clients: set[WebSocket] = set()


async def ws_broadcast(message: dict) -> None:
    """Broadcast a message to all connected WebSocket clients."""
    global _ws_clients
    if not _ws_clients:
        return
    data = json.dumps(message)
    disconnected = set()
    for ws in _ws_clients:
        try:
            await ws.send_text(data)
        except Exception:
            disconnected.add(ws)
    _ws_clients -= disconnected


async def _baggage_checkpoint():
    """Our own committed tick time (BaggageOutboxSeq), or None before the first tick."""
    from datetime import datetime
    async with get_driver().session() as session:
        row = await (await session.run(
            "MATCH (s:BaggageOutboxSeq {id: 'latest'}) RETURN s.last_tick_sim_time AS at")).single()
    return datetime.fromisoformat(row["at"]) if row and row["at"] else None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan manager for baggage-service.

    Startup: Neo4j → Kafka → producer → constraints → WS callback →
    conveyor state rebuild from Neo4j → consumer task.
    """
    # 1. Wait for Neo4j
    await wait_for_neo4j(max_attempts=12, delay_s=5)

    # 2. Wait for Kafka
    await wait_for_kafka(max_attempts=12, delay_s=5)

    # 3. Initialize Kafka producer
    init_kafka_producer()

    # 4. Create constraints and indexes
    await create_constraints_and_indexes()

    # 4b. RC4: bootstrap the event-fed FlightView once, stamped with our own
    #     tick checkpoint; flights.events advances it from here on.
    from _common import flight_view
    checkpoint = await _baggage_checkpoint()
    loaded = await flight_view.bootstrap(flight_view.VIEW, get_driver, checkpoint)
    logger.info("FlightView bootstrapped: %d flights (stamp=%s)", loaded, checkpoint)

    from services.legacy_identity import migrate_legacy_identity
    await migrate_legacy_identity(checkpoint)

    # 5. Register WebSocket broadcast callback
    set_ws_broadcast(ws_broadcast)

    # 6. Rebuild in-memory state from Neo4j (startup catch-up)
    await consumer_state.rebuild_from_neo4j()

    # 7. Start Kafka consumer as background task
    consumer_task = asyncio.create_task(run_consumer())

    def _consumer_done(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            logger.error("kafka consumer crashed", exc_info=exc)

    consumer_task.add_done_callback(_consumer_done)

    # 8. Start the G1 transactional-outbox drainer: delivers staged
    #    BaggageStatusChanged facts to Kafka with a stable event_id, deleting
    #    each row only after the broker acks (at-least-once).
    outbox_stop = asyncio.Event()
    outbox_task = asyncio.create_task(
        outbox.run(
            "BaggageOutbox", get_driver, publish_confirmed, outbox_stop,
            logger=_OutboxLog(logger),
            publish_batch_confirmed=publish_batch_confirmed,
        )
    )

    # 9. RC1 retention: archive finished bags / purge old archives / prune
    #    inbox markers, off the tick path, in bounded transactions.
    from _common import retention
    from services import retention as baggage_retention
    retention_stop = asyncio.Event()
    retention_task = asyncio.create_task(retention.run(
        retention_stop, baggage_retention.tasks(get_sim_time),
        logger=logger, setup=baggage_retention.setup,
    ))

    logger.info("baggage-service startup complete")
    yield

    # Shutdown
    stop_consumer()
    outbox_stop.set()
    retention_stop.set()
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(
            asyncio.gather(consumer_task, outbox_task, retention_task, return_exceptions=True),
            timeout=5,
        )
    close_kafka_producer()
    await close_neo4j()
    from _common._tracing import shutdown_tracing
    shutdown_tracing()
    logger.info("baggage-service shutdown complete")


app = FastAPI(title="baggage-service", lifespan=lifespan)

from _common._tracing import init_tracing  # noqa: E402
init_tracing(app, "baggage-service")

install_build_identity(app, "baggage-service")
install_failure_routes(app, "baggage-service")

Instrumentator().instrument(app).expose(app)

app.include_router(baggage_router)


@app.websocket("/ws/baggage")
async def websocket_baggage(ws: WebSocket):
    await ws.accept()
    _ws_clients.add(ws)
    logger.info("WebSocket client connected (%d total)", len(_ws_clients))

    sim_time = get_sim_time()
    try:
        await ws.send_text(json.dumps({
            "type": "connected",
            "sim_time": sim_time.isoformat() if sim_time else None,
        }))
    except Exception:
        pass

    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        _ws_clients.discard(ws)
        logger.info("WebSocket client disconnected (%d remaining)", len(_ws_clients))


@app.get("/health")
async def health():
    from kafka.consumer import get_consumer_health
    return {"status": "ok", "consumer": get_consumer_health()}


@app.get("/perf")
async def perf():
    """P6-3: Tick processing performance stats."""
    from _common._profiler import get_perf_stats
    return get_perf_stats()


@app.get("/ready")
async def ready():
    from _common.ready import readiness_response

    return await readiness_response({
        "neo4j": check_neo4j,
        "kafka": check_kafka,
        "consumer": is_consumer_running,
    })
