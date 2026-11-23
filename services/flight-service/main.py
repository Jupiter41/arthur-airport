import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager

from _common.build_identity import install_build_identity
from _common.failure_routes import install_failure_routes
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from prometheus_fastapi_instrumentator import Instrumentator

from _common._logging import setup_logging

setup_logging("flight-service")

from _common import outbox as outbox_common  # noqa: E402
from db.neo4j import (  # noqa: E402
    check_neo4j,
    close_neo4j,
    create_constraints_and_indexes,
    get_driver,
    migrate_flight_properties,
    wait_for_neo4j,
)
from kafka.consumer import run_consumer, stop_consumer, is_consumer_running, set_ws_broadcast, _state as consumer_state  # noqa: E402
from kafka.producer import (  # noqa: E402
    check_kafka,
    close_kafka_producer,
    init_kafka_producer,
    publish_confirmed,
    publish_batch_confirmed,
    wait_for_kafka,
)
from routers.flights import router as flights_router  # noqa: E402

logger = logging.getLogger("flight-service")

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


@asynccontextmanager
async def lifespan(app: FastAPI):
    """FastAPI lifespan manager — initialises Neo4j, Kafka, and the consumer loop.

    Startup sequence:
        1. Connect to Neo4j (retry up to 12×)
        2. Connect to Kafka (retry up to 12×)
        3. Initialise Kafka producer
        4. Create graph constraints/indexes
        5. Register WS broadcast callback
        6. Rebuild in-memory state from Neo4j
        7. Start Kafka consumer background task

    Shutdown: stops consumer, flushes producer, closes Neo4j driver.
    """
    # 1. Wait for Neo4j
    await wait_for_neo4j(max_attempts=12, delay_s=5)

    # 2. Wait for Kafka
    await wait_for_kafka(max_attempts=12, delay_s=5)

    # 3. Initialize Kafka producer
    init_kafka_producer()

    # 4. Create constraints and indexes
    await create_constraints_and_indexes()

    # 4b. Backfill missing properties on legacy Flight nodes
    await migrate_flight_properties()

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

    # 7b. Start the FlightOutbox delivery loop (G1). It drains staged flight
    #     facts to flights.events with stable event_ids, deleting each row only
    #     after the broker acks — at-least-once delivery that survives a crash
    #     between the domain commit and publish.
    outbox_stop = asyncio.Event()
    outbox_task = asyncio.create_task(
        outbox_common.run(
            "FlightOutbox", get_driver, publish_confirmed, outbox_stop, logger=logger,
            publish_batch_confirmed=publish_batch_confirmed,
        )
    )

    def _outbox_done(task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc:
            logger.error("flight outbox loop crashed", exc_info=exc)

    outbox_task.add_done_callback(_outbox_done)

    # 8. Start ADS-B polling if enabled (Phase 1.1)
    if os.getenv("ADSB_ENABLED", "false").lower() == "true":
        from services.adsb import get_adsb_cache
        adsb_task = asyncio.create_task(get_adsb_cache().start_polling())

        def _adsb_done(task: asyncio.Task) -> None:
            if task.cancelled():
                return
            exc = task.exception()
            if exc:
                logger.error("adsb polling crashed", exc_info=exc)

        adsb_task.add_done_callback(_adsb_done)

    # 9. RC1 retention: prune FlightInbox markers older than Kafka retention.
    import logging as _logging
    from _common import retention

    async def flight_prune_inbox() -> int:
        return await retention.prune_inbox(get_driver, "FlightInbox")

    async def _retention_setup() -> None:
        await retention.backfill_inbox_seen_at(get_driver, "FlightInbox")

    retention_stop = asyncio.Event()
    retention_task = asyncio.create_task(retention.run(
        retention_stop, [flight_prune_inbox],
        logger=_logging.getLogger("flight-service.retention"), setup=_retention_setup,
    ))

    logger.info("flight-service startup complete")
    yield

    # Shutdown
    stop_consumer()
    outbox_stop.set()
    retention_stop.set()
    try:
        await asyncio.wait_for(
            asyncio.gather(consumer_task, outbox_task, retention_task, return_exceptions=True),
            timeout=15,
        )
    except asyncio.TimeoutError:
        logger.warning("flight background tasks exceeded shutdown budget")
    if os.getenv("ADSB_ENABLED", "false").lower() == "true":
        from services.adsb import get_adsb_cache
        get_adsb_cache().stop()
    close_kafka_producer()
    await close_neo4j()
    from _common._tracing import shutdown_tracing
    shutdown_tracing()
    logger.info("flight-service shutdown complete")


app = FastAPI(title="flight-service", lifespan=lifespan)

from _common._tracing import init_tracing  # noqa: E402
init_tracing(app, "flight-service")

install_build_identity(app, "flight-service")
install_failure_routes(app, "flight-service")

Instrumentator().instrument(app).expose(app)

app.include_router(flights_router)


@app.websocket("/ws/flights")
async def websocket_flights(ws: WebSocket):
    """WebSocket endpoint for real-time flight event streaming.

    Sends a ``connected`` message on accept with the current sim_time,
    then keeps the connection alive until the client disconnects.
    All flight state changes are pushed via ``ws_broadcast``.
    """
    await ws.accept()
    _ws_clients.add(ws)
    logger.info("WebSocket client connected (%d total)", len(_ws_clients))

    # Send connection message
    from kafka.consumer import get_sim_time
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
    """Liveness probe — returns 200 with consumer health metrics."""
    from kafka.consumer import get_consumer_health
    return {"status": "ok", "consumer": get_consumer_health()}


@app.get("/perf")
async def perf():
    """P6-3: Tick processing performance stats."""
    from _common._profiler import get_perf_stats
    return get_perf_stats()


@app.get("/ready")
async def ready():
    """Readiness probe — returns 200 only when Neo4j, Kafka, and the consumer are healthy."""
    from _common.ready import readiness_response
    from kafka.consumer import get_sim_time

    return await readiness_response({
        "neo4j": check_neo4j,
        "kafka": check_kafka,
        "consumer": is_consumer_running,
        "clock": lambda: get_sim_time() is not None,
    })
