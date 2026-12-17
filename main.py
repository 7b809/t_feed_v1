"""Consumer Agent FastAPI entry point."""
from contextlib import asynccontextmanager
from fastapi import FastAPI
from api.routes.health import router as health_router
from core.config import APP_ENV, APP_NAME
from core.logger import get_logger
from core.mongo_client import close_mongo_client
from scheduler import start_scheduler, stop_scheduler
from services.websocket_feed_service import resume_feeds_from_daily_isolation, stop_websocket_feeds

logger = get_logger(__name__)

@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting %s (%s)", APP_NAME, APP_ENV)
    start_scheduler()
    resume_feeds_from_daily_isolation()
    yield
    stop_scheduler()
    stop_websocket_feeds()
    close_mongo_client()
    logger.info("%s stopped", APP_NAME)

app = FastAPI(title=APP_NAME, version="0.3.0", lifespan=lifespan)
app.include_router(health_router)

@app.get("/", tags=["system"])
async def root() -> dict[str, str]:
    return {"application": APP_NAME, "status": "running", "environment": APP_ENV}
