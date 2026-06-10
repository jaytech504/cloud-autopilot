import asyncio
import uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Depends
from fastapi.middleware.cors import CORSMiddleware
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from loguru import logger

from backend.core.config import get_settings
from backend.core.websocket_manager import ws_manager
from backend.db.session import init_db, get_db, AsyncSessionLocal
from backend.agents.orchestrator import AgentOrchestrator
from backend.api import incidents, actions, services

settings = get_settings()
scheduler = AsyncIOScheduler()


@asynccontextmanager
async def lifespan(app: FastAPI):
    # ── Startup ──────────────────────────────────────────────────────────────
    logger.info("Starting Cloud Autopilot...")
    await init_db()
    await _seed_demo_services()

    # Schedule the monitor cycle
    scheduler.add_job(
        _run_monitor_cycle,
        "interval",
        seconds=settings.monitor_poll_interval,
        id="monitor_cycle",
        max_instances=1,
    )
    scheduler.start()
    logger.info(f"Monitor polling every {settings.monitor_poll_interval}s")

    yield

    # ── Shutdown ─────────────────────────────────────────────────────────────
    scheduler.shutdown(wait=False)
    logger.info("Cloud Autopilot stopped.")


app = FastAPI(
    title="Cloud Autopilot",
    description="Autonomous Cloud Operations powered by Qwen AI",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_url, "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(incidents.router, prefix="/api/incidents", tags=["incidents"])
app.include_router(actions.router, prefix="/api/actions", tags=["actions"])
app.include_router(services.router, prefix="/api/services", tags=["services"])


# ── WebSocket Endpoints ───────────────────────────────────────────────────────

@app.websocket("/ws")
async def websocket_global(ws: WebSocket):
    """Global feed — receives all events (new incidents, agent steps, etc.)"""
    await ws_manager.connect_global(ws)
    try:
        while True:
            await ws.receive_text()   # keep connection alive
    except WebSocketDisconnect:
        ws_manager.disconnect(ws)


@app.websocket("/ws/incidents/{incident_id}")
async def websocket_incident(ws: WebSocket, incident_id: str):
    """Incident-specific feed — agent reasoning trace + HiTL events for one incident."""
    await ws_manager.connect_incident(ws, incident_id)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(ws, incident_id)


# ── Health ────────────────────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "ok", "service": "cloud-autopilot"}


# ── Scheduled Task ─────────────────────────────────────────────────────────────

async def _run_monitor_cycle():
    """Runs in the background scheduler — creates its own DB session."""
    async with AsyncSessionLocal() as db:
        try:
            orchestrator = AgentOrchestrator(db)
            await orchestrator.run_monitor_cycle()
            await db.commit()
        except Exception as e:
            logger.error(f"Monitor cycle error: {e}")
            await db.rollback()


# ── Demo Data Seed ────────────────────────────────────────────────────────────

async def _seed_demo_services():
    """Add demo services on first startup if the table is empty."""
    from sqlalchemy import select
    from backend.db.models import MonitoredService
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(MonitoredService).limit(1))
        if result.scalar_one_or_none():
            return  # Already seeded

        demo_services = [
            MonitoredService(
                id=str(uuid.uuid4()),
                name="api-gateway",
                instance_id="i-demo-001",
                endpoint="http://localhost:8001/health",
                cpu_threshold=85.0,
                memory_threshold=90.0,
                latency_threshold_ms=2000.0,
                error_rate_threshold=5.0,
            ),
            MonitoredService(
                id=str(uuid.uuid4()),
                name="order-service",
                instance_id="i-demo-002",
                endpoint="http://localhost:8002/health",
                cpu_threshold=80.0,
                memory_threshold=85.0,
                latency_threshold_ms=1500.0,
                error_rate_threshold=3.0,
            ),
            MonitoredService(
                id=str(uuid.uuid4()),
                name="payment-service",
                instance_id="i-demo-003",
                endpoint="http://localhost:8003/health",
                cpu_threshold=75.0,
                memory_threshold=85.0,
                latency_threshold_ms=1000.0,
                error_rate_threshold=1.0,
            ),
        ]
        db.add_all(demo_services)
        await db.commit()
        logger.info("Demo services seeded.")
