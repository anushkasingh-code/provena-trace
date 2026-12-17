import asyncio
import logging

from psycopg.types.json import Jsonb

from app.db import pool
from app.search import search_web

logger = logging.getLogger(__name__)

CLAIM_SQL = """
update jobs set status = 'running'
where id = (
    select id from jobs
    where status = 'queued'
    order by created_at
    for update skip locked
    limit 1
)
returning id, claim_text
"""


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
        cur = await conn.execute(CLAIM_SQL)
        return await cur.fetchone()


async def process_job(job):
    job_id, claim = job["id"], job["claim_text"]
    try:
        results = await search_web(claim)
        async with pool.connection() as conn:
            await emit(conn, job_id, "search_done", {"results": results})
            await emit(conn, job_id, "complete")
            await conn.execute(
                "update jobs set status = 'completed' where id = %s", (job_id,)
            )
    except Exception as exc:
        # A bad job must not stop this worker from processing later jobs.
        logger.exception("Job %s failed", job_id)
        async with pool.connection() as conn:
            await emit(conn, job_id, "error", {"message": str(exc)})
            await conn.execute(
                "update jobs set status = 'failed' where id = %s", (job_id,)
            )


async def run_forever(poll_seconds: float = 1.0):
    while True:
        job = await claim_job()
        if job is None:
            await asyncio.sleep(poll_seconds)
            continue
        await process_job(job)


async def main():
    await pool.open()
    try:
        await run_forever()
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main(), loop_factory=asyncio.SelectorEventLoop)
