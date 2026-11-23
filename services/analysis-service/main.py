"""analysis-service — Prescriptive digital twin engine.

Consumes events from all domain services to detect bottlenecks, generate
recommendations, run what-if analyses, and optionally auto-apply interventions.

Port: 8007
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager, suppress

from _common.build_identity import install_build_identity
from _common.failure_routes import install_failure_routes
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from prometheus_fastapi_instrumentator import Instrumentator

from db.neo4j import check_neo4j, close_neo4j, wait_for_neo4j
from kafka.consumer import (
    get_sim_time,
    is_consumer_running,
    run_consumer,
    set_ws_broadcast,
    stop_consumer,
)
from kafka.producer import (
    check_kafka,
    close_kafka_producer,
    init_kafka_producer,
    wait_for_kafka,
)
from _common._logging import setup_logging

setup_logging("analysis-service")

from routers.analysis import router as analysis_router  # noqa: E402

logger = logging.getLogger("analysis-service")

# ── WebSocket ────────────────────────────────────────────────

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


# ── Lifespan ─────────────────────────────────────────────────


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: Neo4j → Kafka → producer → WS callback → consumer task."""
    # 1. Wait for Neo4j
    await wait_for_neo4j(max_attempts=12, delay_s=5)

    # 2. Wait for Kafka
    await wait_for_kafka(max_attempts=12, delay_s=5)

    # 3. Initialize Kafka producer
    init_kafka_producer()

    # Rebuild proposals and confirmed execution audit from Neo4j.
    from db.neo4j import load_operational_projection
    from services import proposal_store, action_outbox
    from kafka.consumer import get_state, _on_tick
    from services import approval_queue
    from services.autonomous import record_proposal_execution
    from datetime import datetime
    await proposal_store.initialize()
    from services import training_store
    from services.training_manager import manager as training_manager
    await training_store.initialize()
    get_state().restore_graph(await load_operational_projection())
    from services import calibration
    restored_documents = await proposal_store.list_documents()
    approval_queue.restore(restored_documents)
    calibration.refresh(restored_documents)
    clock = await proposal_store.load_clock()
    if clock:
        get_state().on_clock_tick(clock)
        # Recover a tick accepted before a crash interrupted discovery.
        await _on_tick(clock)
    for proposal in approval_queue.list_all():
        if proposal.status == approval_queue.EXECUTED and proposal.executed_at:
            record_proposal_execution(
                proposal.to_dict(), datetime.fromisoformat(proposal.executed_at),
                decided_by=proposal.decided_by or proposal.proposed_by,
            )

    # 4. Register WebSocket broadcast callback
    set_ws_broadcast(ws_broadcast)

    # 5. Start Kafka consumer as background task
    consumer_task = asyncio.create_task(run_consumer())
    outbox_stop = asyncio.Event()
    outbox_task = asyncio.create_task(action_outbox.run(outbox_stop))
    app.state.action_outbox_task = outbox_task
    # G7: resume queued or abandoned durable training runs (startup and replicas).
    training_stop = asyncio.Event()
    training_task = asyncio.create_task(training_manager.run(training_stop))
    app.state.training_task = training_task

    logger.info("analysis-service startup complete")
    yield

    # Shutdown
    training_stop.set()
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(training_task, timeout=5)
    # Graceful shutdown releases the run to the queue with its checkpoints.
    await training_manager.shutdown()
    stop_consumer()
    outbox_stop.set()
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(asyncio.gather(consumer_task, outbox_task, return_exceptions=True), timeout=5)
    close_kafka_producer()
    await close_neo4j()
    from _common._tracing import shutdown_tracing
    shutdown_tracing()
    logger.info("analysis-service shutdown complete")


app = FastAPI(title="analysis-service", lifespan=lifespan)

from _common._tracing import init_tracing  # noqa: E402
init_tracing(app, "analysis-service")

install_build_identity(app, "analysis-service")
install_failure_routes(app, "analysis-service")

Instrumentator().instrument(app).expose(app)

app.include_router(analysis_router)


# ── WebSocket endpoint ───────────────────────────────────────


@app.websocket("/ws/analysis")
async def websocket_analysis(ws: WebSocket):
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


# ── Health / readiness ───────────────────────────────────────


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
        "action_outbox": lambda: not app.state.action_outbox_task.done(),
        "training_recovery": lambda: not app.state.training_task.done(),
    })
