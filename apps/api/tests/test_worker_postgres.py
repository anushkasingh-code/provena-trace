import asyncio
import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app import main, worker
from app.schemas import JobCreate

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL")
if os.environ.get("CI") and not TEST_DATABASE_URL:
    pytest.fail("CI requires TEST_DATABASE_URL for the worker Postgres tests")

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL, reason="TEST_DATABASE_URL is not set"
)
MIGRATIONS_DIR = Path(__file__).parents[1] / "migrations"


@pytest.fixture
def postgres_pool():
    schema = f"provena_test_{uuid4().hex}"
    with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
        conn.execute(sql.SQL("create schema {}").format(sql.Identifier(schema)))
    try:
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
            conn.execute(
                sql.SQL("set search_path to {}").format(sql.Identifier(schema))
            )
            for migration in sorted(MIGRATIONS_DIR.glob("*.sql")):
                conn.execute(migration.read_text())

        pool = AsyncConnectionPool(
            TEST_DATABASE_URL,
            min_size=1,
            max_size=2,
            open=False,
            kwargs={
                "options": f"-c search_path={schema}",
                "row_factory": dict_row,
                "prepare_threshold": None,
            },
        )
        yield pool
    finally:
        with psycopg.connect(TEST_DATABASE_URL, autocommit=True) as conn:
            conn.execute(
                sql.SQL("drop schema {} cascade").format(sql.Identifier(schema))
            )


async def insert_job(pool, *, status="queued", started_ago_seconds=0, attempts=0):
    async with pool.connection() as conn:
        cur = await conn.execute(
            "insert into jobs (claim_text, status, started_at, attempts) "
            "values (%s, %s, now() - (%s * interval '1 second'), %s) returning id",
            ("A factual claim", status, started_ago_seconds, attempts),
        )
        return await cur.fetchone()


async def read_job(pool, job_id):
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select status, attempts, started_at from jobs where id = %s", (job_id,)
        )
        return await cur.fetchone()


async def read_event(pool, job_id):
    async with pool.connection() as conn:
        cur = await conn.execute(
            "select type, payload from events where job_id = %s order by seq",
            (job_id,),
        )
        return await cur.fetchone()


def install_pool(monkeypatch, postgres_pool):
    monkeypatch.setattr(worker, "pool", postgres_pool)


def install_api_pool(monkeypatch, postgres_pool):
    monkeypatch.setattr(main, "pool", postgres_pool)


def run_with_pool(pool, awaitable):
    async def run():
        await pool.open()
        try:
            return await awaitable
        finally:
            await pool.close()

    return asyncio.run(run(), loop_factory=asyncio.SelectorEventLoop)


def test_claims_queued_job(postgres_pool, monkeypatch):
    install_pool(monkeypatch, postgres_pool)

    async def scenario():
        job_id = (await insert_job(postgres_pool))["id"]
        claimed = await worker.claim_job()
        return job_id, claimed, await read_job(postgres_pool, job_id)

    job_id, claimed, stored = run_with_pool(postgres_pool, scenario())

    assert claimed["id"] == job_id
    assert stored["status"] == "running"
    assert stored["attempts"] == 1
    assert stored["started_at"] is not None


@pytest.mark.parametrize("status", ["completed", "failed"])
def test_completed_and_failed_jobs_are_never_claimed(
    postgres_pool, monkeypatch, status
):
    install_pool(monkeypatch, postgres_pool)

    async def scenario():
        job_id = (await insert_job(postgres_pool, status=status, attempts=0))["id"]
        claimed = await worker.claim_job()
        return claimed, await read_job(postgres_pool, job_id)

    claimed, stored = run_with_pool(postgres_pool, scenario())

    assert claimed is None
    assert stored["status"] == status
    assert stored["attempts"] == 0


def test_recent_running_job_at_limit_is_not_failed(postgres_pool, monkeypatch):
    install_pool(monkeypatch, postgres_pool)

    async def scenario():
        job_id = (
            await insert_job(
                postgres_pool,
                status="running",
                started_ago_seconds=worker.JOB_LEASE_SECONDS // 2,
                attempts=worker.MAX_JOB_ATTEMPTS,
            )
        )["id"]
        claimed = await worker.claim_job()
        return (
            claimed,
            await read_job(postgres_pool, job_id),
            await read_event(postgres_pool, job_id),
        )

    claimed, stored, event = run_with_pool(postgres_pool, scenario())

    assert claimed is None
    assert stored["status"] == "running"
    assert stored["attempts"] == worker.MAX_JOB_ATTEMPTS
    assert event is None


def test_maximum_minus_one_attempts_is_reclaimed(postgres_pool, monkeypatch):
    install_pool(monkeypatch, postgres_pool)

    async def scenario():
        job_id = (
            await insert_job(
                postgres_pool,
                status="running",
                started_ago_seconds=worker.JOB_LEASE_SECONDS * 3,
                attempts=worker.MAX_JOB_ATTEMPTS - 1,
            )
        )["id"]
        claimed = await worker.claim_job()
        return job_id, claimed, await read_job(postgres_pool, job_id)

    job_id, claimed, stored = run_with_pool(postgres_pool, scenario())

    assert claimed["id"] == job_id
    assert stored["status"] == "running"
    assert stored["attempts"] == worker.MAX_JOB_ATTEMPTS


def test_old_running_job_with_null_start_uses_creation_time(postgres_pool, monkeypatch):
    install_pool(monkeypatch, postgres_pool)

    async def scenario():
        async with postgres_pool.connection() as conn:
            cur = await conn.execute(
                "insert into jobs (claim_text, status, created_at, attempts) "
                "values (%s, 'running', now() - (%s * interval '1 second'), 1) "
                "returning id",
                ("A legacy running claim", worker.JOB_LEASE_SECONDS * 3),
            )
            job_id = (await cur.fetchone())["id"]
        claimed = await worker.claim_job()
        return job_id, claimed, await read_job(postgres_pool, job_id)

    job_id, claimed, stored = run_with_pool(postgres_pool, scenario())

    assert claimed["id"] == job_id
    assert stored["attempts"] == 2
    assert stored["started_at"] is not None


def test_job_at_attempt_limit_fails_with_error_event(postgres_pool, monkeypatch):
    install_pool(monkeypatch, postgres_pool)

    async def scenario():
        job_id = (
            await insert_job(
                postgres_pool,
                status="running",
                started_ago_seconds=worker.JOB_LEASE_SECONDS * 3,
                attempts=worker.MAX_JOB_ATTEMPTS,
            )
        )["id"]
        claimed = await worker.claim_job()
        return (
            claimed,
            await read_job(postgres_pool, job_id),
            await read_event(postgres_pool, job_id),
        )

    claimed, stored, event = run_with_pool(postgres_pool, scenario())

    assert claimed is None
    assert stored["status"] == "failed"
    assert event["type"] == "error"
    assert event["payload"]["code"] == worker.JOB_ATTEMPTS_EXCEEDED_CODE


def test_locked_job_is_skipped_until_lock_is_released(postgres_pool, monkeypatch):
    install_pool(monkeypatch, postgres_pool)

    async def scenario():
        job_id = (await insert_job(postgres_pool))["id"]
        lock_acquired = asyncio.Event()
        release_lock = asyncio.Event()

        async def hold_job_lock():
            async with postgres_pool.connection() as conn:
                await conn.execute(
                    "select id from jobs where id = %s for update", (job_id,)
                )
                lock_acquired.set()
                await release_lock.wait()

        lock_task = asyncio.create_task(hold_job_lock())
        await lock_acquired.wait()
        try:
            skipped = await asyncio.wait_for(worker.claim_job(), timeout=1)
        finally:
            release_lock.set()
            await lock_task

        claimed_after_release = await worker.claim_job()
        return skipped, claimed_after_release, await read_job(postgres_pool, job_id)

    skipped, claimed_after_release, stored = run_with_pool(postgres_pool, scenario())

    assert skipped is None
    assert claimed_after_release is not None
    assert stored["status"] == "running"
    assert stored["attempts"] == 1


def test_concurrent_job_admission_cannot_exceed_queue_limit(postgres_pool, monkeypatch):
    install_api_pool(monkeypatch, postgres_pool)

    async def scenario():
        for _ in range(main.MAX_QUEUED_JOBS - 1):
            await insert_job(postgres_pool)

        results = await asyncio.gather(
            main.create_job(JobCreate(claim_text="First valid factual claim")),
            main.create_job(JobCreate(claim_text="Second valid factual claim")),
            return_exceptions=True,
        )
        async with postgres_pool.connection() as conn:
            cur = await conn.execute(
                "select count(*) as queued_count from jobs where status = 'queued'"
            )
            queued_count = (await cur.fetchone())["queued_count"]
        return results, queued_count

    results, queued_count = run_with_pool(postgres_pool, scenario())
    accepted = [result for result in results if not isinstance(result, Exception)]
    rejected = [result for result in results if isinstance(result, HTTPException)]

    assert len(accepted) == 1
    assert len(rejected) == 1
    assert rejected[0].status_code == 429
    assert queued_count == main.MAX_QUEUED_JOBS
