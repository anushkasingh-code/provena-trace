import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse

from app import worker
from app.config import settings
from app.db import pool
from app.schemas import JobCreate, JobOut

JOB_COLUMNS = "id, claim_text, status, verdict, verdict_rule, created_at"
MAX_QUEUED_JOBS = 20
QUEUE_ADMISSION_LOCK_KEY = 732541
logger = logging.getLogger(__name__)
INDEX_HTML = Path(__file__).parent / "static" / "index.html"


def _log_worker_task_exit(task: asyncio.Task, shutting_down: bool):
    if task.cancelled():
        if not shutting_down:
            logger.error("API worker task was cancelled unexpectedly")
        return

    error = task.exception()
    if error is not None:
        logger.error(
            "API worker task failed unexpectedly",
            exc_info=(type(error), error, error.__traceback__),
        )
    else:
        logger.error("API worker task exited unexpectedly")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    await pool.open()
    worker_task = None
    shutting_down = False
    if settings.run_worker_in_api:
        worker_task = asyncio.create_task(worker.run_forever(), name="provena-worker")
        worker_task.add_done_callback(
            lambda task: _log_worker_task_exit(task, shutting_down)
        )
    try:
        yield
    finally:
        try:
            if worker_task is not None:
                shutting_down = True
                worker_task.cancel()
                try:
                    await worker_task
                except asyncio.CancelledError:
                    pass
        finally:
            await pool.close()


app = FastAPI(title="Provena API", lifespan=lifespan)
EVENT_POLL_INTERVAL = 0.25
EVENT_STREAM_MAX_DURATION = 300
EVENT_KEEPALIVE_INTERVAL = 15


async def _sleep(delay: float):
    await asyncio.sleep(delay)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
async def home():
    return HTMLResponse(INDEX_HTML.read_text(encoding="utf-8"))


@app.post("/jobs", response_model=JobOut, status_code=201)
async def create_job(body: JobCreate):
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select pg_advisory_xact_lock(%s)", (QUEUE_ADMISSION_LOCK_KEY,)
        )
        await cur.fetchone()
        cur = await conn.execute(
            "select count(*) as queued_count from jobs where status = 'queued'"
        )
        queued = await cur.fetchone()
        if queued["queued_count"] >= MAX_QUEUED_JOBS:
            raise HTTPException(status_code=429, detail="job queue is full")
        cur = await conn.execute(
            f"insert into jobs (claim_text) values (%s) returning {JOB_COLUMNS}",
            (body.claim_text.strip(),),
        )
        return await cur.fetchone()


@app.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: UUID):
    async with pool.connection() as conn:
        cur = await conn.execute(
            f"select {JOB_COLUMNS} from jobs where id = %s", (job_id,)
        )
        row = await cur.fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="job not found")
    return row


@app.get("/jobs/{job_id}/events")
async def stream_job_events(job_id: UUID, last_event_id: str | None = Header(None)):
    try:
        cursor = int(last_event_id) if last_event_id is not None else 0
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid Last-Event-ID") from exc
    if cursor < 0:
        raise HTTPException(status_code=400, detail="invalid Last-Event-ID")

    async with pool.connection() as conn:
        cur = await conn.execute("select 1 from jobs where id = %s", (job_id,))
        exists = await cur.fetchone()
    if not exists:
        raise HTTPException(status_code=404, detail="job not found")

    async def events():
        current_cursor = cursor
        started_at = time.monotonic()
        last_sent_at = started_at
        while True:
            now = time.monotonic()
            if now - started_at >= EVENT_STREAM_MAX_DURATION:
                return
            async with pool.connection() as conn:
                cur = await conn.execute(
                    "select status from jobs where id = %s", (job_id,)
                )
                job = await cur.fetchone()
                if job is None:
                    return
                cur = await conn.execute(
                    "select seq, type, payload from events "
                    "where job_id = %s and seq > %s order by seq",
                    (job_id, current_cursor),
                )
                rows = await cur.fetchall()
            for row in rows:
                current_cursor = row["seq"]
                last_sent_at = now
                payload = json.dumps(row["payload"], separators=(",", ":"))
                yield f"id: {current_cursor}\nevent: {row['type']}\ndata: {payload}\n\n"
                if row["type"] in {"complete", "error"}:
                    return
            if not rows and job["status"] in {"completed", "failed"}:
                return

            elapsed = now - started_at
            remaining = EVENT_STREAM_MAX_DURATION - elapsed
            if remaining <= 0:
                return
            until_keepalive = max(0, EVENT_KEEPALIVE_INTERVAL - (now - last_sent_at))
            if until_keepalive == 0:
                last_sent_at = now
                yield ": keepalive\n\n"
            sleep_for = min(
                EVENT_POLL_INTERVAL,
                remaining,
                max(0, EVENT_KEEPALIVE_INTERVAL - (now - last_sent_at)),
            )
            await _sleep(sleep_for)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
