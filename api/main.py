from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys
import uuid
from contextlib import asynccontextmanager, contextmanager
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import jsonschema
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, ConfigDict

from core.logger import get_logger
from core.telegram_notifier import notify as telegram_notify

APP_ROOT = Path(__file__).resolve().parents[1]
RUNNER = APP_ROOT / "run_analysis.py"
SCHEMA_FILE = APP_ROOT / "schema.json"
RUNTIME_DIR = Path(os.getenv("SIGNAL_RUNTIME_DIR", APP_ROOT / ".runtime"))
JOBS_DIR = RUNTIME_DIR / "jobs"
DB_FILE = RUNTIME_DIR / "jobs.sqlite3"
HEARTBEAT_SECONDS = max(5, int(os.getenv("SIGNAL_HEARTBEAT_SECONDS", "15")))
logger = get_logger("signal_analysis.api", "api.log")


async def notify_telegram(title: str, message: str, level: str = "INFO") -> None:
    """Send lifecycle notifications without blocking the API event loop."""
    try:
        await asyncio.to_thread(telegram_notify, title, message, level)
    except Exception:
        logger.exception("Telegram notification failed: %s", title)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SignalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nifty_symbol: str
    nifty_signal: Literal["BULLISH", "BEARISH"] | None
    nifty_price: float | None
    nifty_time: str | None
    atm_ce_symbol: str | None
    atm_ce_signal: Literal["BULLISH", "BEARISH"] | None
    atm_ce_price: float | None
    atm_ce_time: str | None
    atm_pe_symbol: str | None
    atm_pe_signal: Literal["BULLISH", "BEARISH"] | None
    atm_pe_price: float | None
    atm_pe_time: str | None


@contextmanager
def connect_db() -> Iterator[sqlite3.Connection]:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_FILE, timeout=30)
    connection.row_factory = sqlite3.Row
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_db() -> None:
    with connect_db() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                input_json TEXT NOT NULL,
                result_json TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT,
                elapsed_seconds REAL NOT NULL DEFAULT 0
            )
            """
        )
        db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC)")


def row_to_job(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    item["input"] = json.loads(item.pop("input_json"))
    item["result"] = json.loads(item.pop("result_json")) if item.get("result_json") else None
    item.pop("result_json", None)
    return item


def get_job(job_id: str) -> dict[str, Any] | None:
    with connect_db() as db:
        row = db.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
    return row_to_job(row)


def update_job(job_id: str, **fields: Any) -> None:
    if not fields:
        return
    assignments = ", ".join(f"{key} = ?" for key in fields)
    values = list(fields.values()) + [utc_now(), job_id]
    with connect_db() as db:
        db.execute(
            f"UPDATE jobs SET {assignments}, updated_at = ? WHERE job_id = ?",
            values,
        )


class JobEventHub:
    def __init__(self) -> None:
        self.listeners: dict[str, set[asyncio.Queue[dict[str, Any]]]] = {}

    def subscribe(self, job_id: str) -> asyncio.Queue[dict[str, Any]]:
        channel: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=50)
        self.listeners.setdefault(job_id, set()).add(channel)
        return channel

    def unsubscribe(self, job_id: str, channel: asyncio.Queue[dict[str, Any]]) -> None:
        listeners = self.listeners.get(job_id)
        if listeners:
            listeners.discard(channel)
            if not listeners:
                self.listeners.pop(job_id, None)

    async def publish(self, job_id: str, event: dict[str, Any]) -> None:
        for channel in tuple(self.listeners.get(job_id, set())):
            if channel.full():
                try:
                    channel.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                channel.put_nowait(event)
            except asyncio.QueueFull:
                pass


event_hub = JobEventHub()
job_queue: asyncio.Queue[str] = asyncio.Queue()
worker_task: asyncio.Task[None] | None = None
active_job_id: str | None = None


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    return {
        "job_id": job["job_id"],
        "status": job["status"],
        "created_at": job["created_at"],
        "updated_at": job["updated_at"],
        "started_at": job["started_at"],
        "completed_at": job["completed_at"],
        "elapsed_seconds": job["elapsed_seconds"],
        "error": job["error"],
        "result": job["result"],
    }


async def run_one_job(job_id: str) -> None:
    global active_job_id
    job = get_job(job_id)
    if not job:
        return

    active_job_id = job_id
    started = datetime.now(timezone.utc)
    logger.info("Analysis job started: %s", job_id)
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    input_path = job_dir / "input.json"
    output_path = job_dir / "last_response.json"
    text_path = job_dir / "last_response.txt"
    input_path.write_text(json.dumps(job["input"], indent=2) + "\n", encoding="utf-8")

    update_job(job_id, status="PROCESSING", started_at=utc_now(), error=None)
    await event_hub.publish(job_id, {
        "job_id": job_id,
        "status": "PROCESSING",
        "elapsed_seconds": 0,
        "message": "Antigravity analysis is running.",
    })

    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(RUNNER),
        "--input-file", str(input_path),
        "--output-json", str(output_path),
        "--output-txt", str(text_path),
        cwd=str(APP_ROOT),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def send_heartbeats() -> None:
        while process.returncode is None:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            elapsed = (datetime.now(timezone.utc) - started).total_seconds()
            update_job(job_id, elapsed_seconds=elapsed)
            await event_hub.publish(job_id, {
                "job_id": job_id,
                "status": "PROCESSING",
                "elapsed_seconds": round(elapsed, 1),
                "message": "Antigravity is still processing. The job continues independently of this connection.",
                "heartbeat": True,
            })

    heartbeat_task = asyncio.create_task(send_heartbeats())
    try:
        stdout_bytes, stderr_bytes = await process.communicate()
    except asyncio.CancelledError:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=10)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        raise
    finally:
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)

    elapsed = round((datetime.now(timezone.utc) - started).total_seconds(), 2)
    stdout = stdout_bytes.decode("utf-8", errors="replace")
    stderr = stderr_bytes.decode("utf-8", errors="replace")

    if process.returncode != 0:
        message = (stderr.strip() or stdout.strip() or f"Analysis process exited with code {process.returncode}")[-5000:]
        update_job(
            job_id,
            status="FAILED",
            error=message,
            completed_at=utc_now(),
            elapsed_seconds=elapsed,
        )
        await event_hub.publish(job_id, {
            "job_id": job_id,
            "status": "FAILED",
            "elapsed_seconds": elapsed,
            "error": message,
        })
        logger.error("Analysis job failed: %s | %s", job_id, message)
        await notify_telegram("Analysis job failed", f"Job: {job_id}\nError: {message[:1200]}", "ERROR")
        return

    try:
        if not output_path.exists():
            raise ValueError("Analysis process exited successfully but did not create its JSON output.")
        envelope = json.loads(output_path.read_text(encoding="utf-8"))
        result = envelope.get("structured_output") if isinstance(envelope, dict) else None
        if not isinstance(result, dict) and isinstance(envelope, dict):
            response_text = envelope.get("response")
            if isinstance(response_text, str):
                try:
                    candidate = json.loads(response_text)
                    result = candidate if isinstance(candidate, dict) else None
                except json.JSONDecodeError:
                    result = None
        if not isinstance(result, dict):
            result = envelope if isinstance(envelope, dict) else None
        if not isinstance(result, dict):
            raise ValueError("Antigravity response did not contain a JSON object.")
        schema = json.loads(SCHEMA_FILE.read_text(encoding="utf-8"))
        jsonschema.validate(instance=result, schema=schema)
    except Exception as exc:
        message = f"Could not validate Antigravity result: {exc}"
        update_job(
            job_id,
            status="FAILED",
            error=message,
            completed_at=utc_now(),
            elapsed_seconds=elapsed,
        )
        await event_hub.publish(job_id, {
            "job_id": job_id,
            "status": "FAILED",
            "elapsed_seconds": elapsed,
            "error": message,
        })
        logger.exception("Analysis output validation failed: %s", job_id)
        await notify_telegram("Analysis output validation failed", f"Job: {job_id}\nError: {message[:1200]}", "ERROR")
        return

    result_json = json.dumps(result, separators=(",", ":"))
    update_job(
        job_id,
        status="COMPLETED",
        result_json=result_json,
        error=None,
        completed_at=utc_now(),
        elapsed_seconds=elapsed,
    )
    await event_hub.publish(job_id, {
        "job_id": job_id,
        "status": "COMPLETED",
        "elapsed_seconds": elapsed,
        "result": result,
    })
    logger.info("Analysis job %s completed in %.2fs", job_id, elapsed)
    await notify_telegram("Analysis job completed", f"Job: {job_id}\nDuration: {elapsed:.2f}s", "SUCCESS")


async def queue_worker() -> None:
    global active_job_id
    while True:
        job_id = await job_queue.get()
        try:
            await run_one_job(job_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Unhandled failure for job %s", job_id)
            await notify_telegram("Analysis worker exception", f"Job: {job_id}\nError: {type(exc).__name__}: {exc}", "ERROR")
            update_job(
                job_id,
                status="FAILED",
                error=str(exc),
                completed_at=utc_now(),
            )
            await event_hub.publish(job_id, {
                "job_id": job_id,
                "status": "FAILED",
                "error": str(exc),
            })
        finally:
            active_job_id = None
            job_queue.task_done()


@asynccontextmanager
async def lifespan(_: FastAPI):
    global worker_task
    initialize_db()
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    with connect_db() as db:
        db.execute("UPDATE jobs SET status='QUEUED', updated_at=? WHERE status='PROCESSING'", (utc_now(),))
        pending = db.execute(
            "SELECT job_id FROM jobs WHERE status='QUEUED' ORDER BY created_at ASC"
        ).fetchall()
    for row in pending:
        job_queue.put_nowait(row["job_id"])
    worker_task = asyncio.create_task(queue_worker())
    logger.info("FastAPI service started | port configured externally | queue=sequential")
    await notify_telegram("Signal Analysis API online", "FastAPI service started. Sequential analysis queue is ready.", "STARTUP")
    yield
    logger.info("FastAPI service shutting down")
    await notify_telegram("Signal Analysis API stopping", "FastAPI service is shutting down.", "WARNING")
    if worker_task:
        worker_task.cancel()
        await asyncio.gather(worker_task, return_exceptions=True)


app = FastAPI(
    title="NIFTY Signal Analysis API",
    version="1.0.0",
    description="Queued Antigravity signal analysis with REST status and WebSocket updates.",
    lifespan=lifespan,
)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {
        "status": "HEALTHY",
        "service": "signal-analysis",
        "queue_mode": "SEQUENTIAL",
        "queue_depth": job_queue.qsize(),
        "active_job_id": active_job_id,
        "antigravity_cli_available": __import__("shutil").which("agy") is not None,
        "timestamp": utc_now(),
    }


@app.post("/api/v1/analysis", status_code=202)
async def submit_analysis(payload: SignalInput) -> dict[str, Any]:
    if not RUNNER.is_file():
        raise HTTPException(status_code=500, detail="run_analysis.py is missing.")
    if not SCHEMA_FILE.is_file():
        raise HTTPException(status_code=500, detail="schema.json is missing.")
    job_id = f"analysis_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
    now = utc_now()
    with connect_db() as db:
        db.execute(
            """
            INSERT INTO jobs (job_id, status, input_json, created_at, updated_at)
            VALUES (?, 'QUEUED', ?, ?, ?)
            """,
            (job_id, json.dumps(payload.model_dump()), now, now),
        )
    job_queue.put_nowait(job_id)
    logger.info("Analysis job accepted: %s | queue_position=%s", job_id, job_queue.qsize())
    return {
        "status": "ACCEPTED",
        "job_id": job_id,
        "queue_position": job_queue.qsize(),
        "status_url": f"/api/v1/analysis/{job_id}",
        "websocket_url": f"/ws/analysis/{job_id}",
        "message": "Analysis accepted and queued.",
    }


@app.get("/api/v1/analysis/{job_id}")
async def analysis_status(job_id: str) -> dict[str, Any]:
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Analysis job not found.")
    return public_job(job)


@app.get("/api/v1/analysis/latest")
async def latest_analysis() -> dict[str, Any]:
    with connect_db() as db:
        row = db.execute(
            "SELECT * FROM jobs WHERE status='COMPLETED' ORDER BY completed_at DESC LIMIT 1"
        ).fetchone()
    job = row_to_job(row)
    if not job:
        raise HTTPException(status_code=404, detail="No completed analysis is available.")
    return public_job(job)


@app.websocket("/ws/analysis/{job_id}")
async def analysis_updates(websocket: WebSocket, job_id: str) -> None:
    if not get_job(job_id):
        await websocket.close(code=4404, reason="Analysis job not found")
        return
    channel = event_hub.subscribe(job_id)
    await websocket.accept()
    try:
        current = get_job(job_id)
        await websocket.send_json({
            "job_id": job_id,
            "status": current["status"],
            "elapsed_seconds": current["elapsed_seconds"],
            "result": current["result"],
            "error": current["error"],
            "message": "Connected to analysis job updates.",
        })
        if current["status"] in {"COMPLETED", "FAILED"}:
            return
        while True:
            try:
                event = await asyncio.wait_for(channel.get(), timeout=20)
                await websocket.send_json(event)
                if event.get("status") in {"COMPLETED", "FAILED"}:
                    break
            except asyncio.TimeoutError:
                current = get_job(job_id)
                if not current:
                    break
                await websocket.send_json({
                    "job_id": job_id,
                    "status": current["status"],
                    "elapsed_seconds": current["elapsed_seconds"],
                    "heartbeat": True,
                    "message": "Connection is alive; waiting for analysis.",
                })
                if current["status"] in {"COMPLETED", "FAILED"}:
                    break
    except WebSocketDisconnect:
        pass
    finally:
        event_hub.unsubscribe(job_id, channel)
