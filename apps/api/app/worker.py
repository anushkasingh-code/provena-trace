import asyncio
import logging

from psycopg.types.json import Jsonb

from app.db import pool
from app.search import search_web

logger = logging.getLogger(__name__)

CLAIM_SQL = """
with candidate as (
    select id from jobs
    where status = 'queued'
       or (
            status = 'running'
            and coalesce(started_at, created_at)
                < now() - (%s * interval '1 second')
            and attempts < %s
       )
    order by created_at
    for update skip locked
    limit 1
)
update jobs
set status = 'running', started_at = now(), attempts = attempts + 1
where id = (select id from candidate)
returning id, claim_text
"""
EXHAUSTED_JOBS_SQL = """
select id from jobs
where status = 'running'
  and coalesce(started_at, created_at)
      < now() - (%s * interval '1 second')
  and attempts >= %s
for update skip locked
"""
JOB_LEASE_SECONDS = 120
MAX_JOB_ATTEMPTS = 3
BACKOFF_START_SECONDS = 1
BACKOFF_MAX_SECONDS = 30
JOB_ERROR_CODE = "job_processing_failed"
JOB_ERROR_MESSAGE = "The job could not be processed."
JOB_ATTEMPTS_EXCEEDED_CODE = "job_attempts_exceeded"
JOB_ATTEMPTS_EXCEEDED_MESSAGE = "The job exceeded the maximum number of attempts."


async def _sleep(delay: float):
    await asyncio.sleep(delay)


async def emit(conn, job_id, event_type, payload=None):
    await conn.execute(
        """
        insert into events (job_id, seq, type, payload)
        select %s, coalesce(max(seq), 0) + 1, %s, %s
        from events where job_id = %s
        """,
        (job_id, event_type, Jsonb(payload or {}), job_id),
    )


async def claim_job():
    async with pool.connection() as conn:
        cur = await conn.execute(
            EXHAUSTED_JOBS_SQL, (JOB_LEASE_SECONDS, MAX_JOB_ATTEMPTS)
        )
        exhausted_jobs = await cur.fetchall()
        for job in exhausted_jobs:
            job_id = job["id"]
            await emit(
                conn,
                job_id,
                "error",
                {
                    "code": JOB_ATTEMPTS_EXCEEDED_CODE,
                    "message": JOB_ATTEMPTS_EXCEEDED_MESSAGE,
                },
            )
            await conn.execute(
                "update jobs set status = 'failed' where id = %s", (job_id,)
            )

        cur = await conn.execute(CLAIM_SQL, (JOB_LEASE_SECONDS, MAX_JOB_ATTEMPTS))
        return await cur.fetchone()


async def process_job(job):
    job_id, claim = job["id"], job["claim_text"]
    try:
        results = await search_web(claim)
        async with pool.connection() as conn:
            await emit(conn, job_id, "search_done", {"results": results})
            await emit(
                conn,
                job_id,
                "complete",
                {"job_id": str(job_id), "status": "completed"},
            )
            await conn.execute(
                "update jobs set status = 'completed' where id = %s", (job_id,)
            )
    except Exception:
        # A bad job must not stop this worker from processing later jobs.
        logger.exception("Job %s failed", job_id)
        async with pool.connection() as conn:
            await emit(
                conn,
                job_id,
                "error",
                {"code": JOB_ERROR_CODE, "message": JOB_ERROR_MESSAGE},
            )
            await conn.execute(
                "update jobs set status = 'failed' where id = %s", (job_id,)
            )


async def run_forever(poll_seconds: float = 1.0):
    backoff_seconds = BACKOFF_START_SECONDS
    while True:
        try:
            job = await claim_job()
            if job is None:
                backoff_seconds = BACKOFF_START_SECONDS
                await _sleep(poll_seconds)
                continue
            await process_job(job)
            backoff_seconds = BACKOFF_START_SECONDS
        except Exception:
            logger.exception(
                "Worker iteration failed; retrying in %s seconds", backoff_seconds
            )
            await _sleep(backoff_seconds)
            backoff_seconds = min(backoff_seconds * 2, BACKOFF_MAX_SECONDS)


async def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    await pool.open()
    try:
        await run_forever()
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
