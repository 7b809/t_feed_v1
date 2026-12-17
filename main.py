"""Consumer Agent FastAPI entry point."""
from contextlib import asynccontextmanager
from fastapi import FastAPI
from api.routes.health import router as health_router
from core.config import APP_ENV, APP_NAME
from core.logger import get_logger
from core.mongo_client import close_mongo_client

logger = get_logger(__name__)

@asynccontextmanager
async def lifespan(_: FastAPI):
    logger.info("Starting %s (%s)", APP_NAME, APP_ENV)
    yield
    close_mongo_client()
    logger.info("%s stopped", APP_NAME)

app = FastAPI(title=APP_NAME, version="0.1.0", lifespan=lifespan)
app.include_router(health_router)

@app.get("/", tags=["system"])
async def root() -> dict[str, str]:
    return {"application": APP_NAME, "status": "running", "environment": APP_ENV}
