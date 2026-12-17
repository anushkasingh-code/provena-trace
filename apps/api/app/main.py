import asyncio
import json
import time
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse

from app.db import pool
from app.schemas import JobCreate, JobOut

JOB_COLUMNS = "id, claim_text, status, verdict, verdict_rule, created_at"


@asynccontextmanager
async def lifespan(app: FastAPI):
    await pool.open()
    yield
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


@app.post("/jobs", response_model=JobOut, status_code=201)
async def create_job(body: JobCreate):
    async with pool.connection() as conn:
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
