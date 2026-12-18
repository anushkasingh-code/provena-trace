import asyncio
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

from app import worker


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    async def fetchone(self):
        return self.rows[0] if self.rows else None

    async def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, fake_pool):
        self.fake_pool = fake_pool
        self.executions = []
        self.committed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        self.committed = exc_type is None

    async def execute(self, query, params=None):
        self.executions.append((query, params))
        if query == worker.EXHAUSTED_JOBS_SQL:
            return FakeCursor(self.fake_pool.exhausted_jobs)
        if query == worker.CLAIM_SQL:
            job = self.fake_pool.claimed_job
            if job is not None:
                job["status"] = "running"
                job["started_at"] = "now"
                job["attempts"] += 1
            return FakeCursor([job] if job else [])
        return FakeCursor([])


class FakePool:
    def __init__(self, claimed_job=None, exhausted_jobs=None):
        self.claimed_job = claimed_job
        self.exhausted_jobs = exhausted_jobs or []
        self.connections = []

    def connection(self):
        connection = FakeConnection(self)
        self.connections.append(connection)
        return connection


def test_claim_reclaims_running_job_under_attempt_limit(monkeypatch):
    job = {
        "id": uuid4(),
        "claim_text": "A factual claim",
        "status": "running",
        "started_at": "old",
        "attempts": 1,
    }
    fake_pool = FakePool(claimed_job=job)
    monkeypatch.setattr(worker, "pool", fake_pool)
    monkeypatch.setattr(worker, "JOB_LEASE_SECONDS", 45)
    monkeypatch.setattr(worker, "MAX_JOB_ATTEMPTS", 4)

    claimed = asyncio.run(worker.claim_job())

    assert claimed is job
    assert job["status"] == "running"
    assert job["started_at"] == "now"
    assert job["attempts"] == 2
    connection = fake_pool.connections[0]
    exhausted_query, exhausted_params = connection.executions[0]
    claim_query, claim_params = connection.executions[1]
    assert exhausted_query == worker.EXHAUSTED_JOBS_SQL
    assert exhausted_params == (45, 4)
    assert claim_params == (45, 4)
    assert "for update skip locked" in claim_query.lower()
    assert "attempts < %s" in claim_query
    assert "started_at < now()" in claim_query
    assert "started_at = now(), attempts = attempts + 1" in claim_query
    assert connection.committed


def test_claim_sql_also_selects_queued_jobs_in_creation_order(monkeypatch):
    job = {
        "id": uuid4(),
        "claim_text": "A queued claim",
        "status": "queued",
        "started_at": None,
        "attempts": 0,
    }
    fake_pool = FakePool(claimed_job=job)
    monkeypatch.setattr(worker, "pool", fake_pool)

    claimed = asyncio.run(worker.claim_job())

    assert claimed is job
    query, _params = fake_pool.connections[0].executions[1]
    assert "where status = 'queued'" in query
    assert "order by created_at" in query
    assert "for update skip locked" in query.lower()
    assert job["attempts"] == 1


def test_exhausted_stale_job_is_failed_with_error_event(monkeypatch):
    job_id = uuid4()
    fake_pool = FakePool(exhausted_jobs=[{"id": job_id}])
    monkeypatch.setattr(worker, "pool", fake_pool)
    monkeypatch.setattr(worker, "JOB_LEASE_SECONDS", 80)
    monkeypatch.setattr(worker, "MAX_JOB_ATTEMPTS", 3)

    claimed = asyncio.run(worker.claim_job())

    assert claimed is None
    connection = fake_pool.connections[0]
    event_query, event_params = next(
        item for item in connection.executions if "insert into events" in item[0]
    )
    assert "insert into events" in event_query
    assert event_params[0] == job_id
    assert event_params[1] == "error"
    assert event_params[2].obj == {
        "code": "job_attempts_exceeded",
        "message": worker.JOB_ATTEMPTS_EXCEEDED_MESSAGE,
    }
    assert any(
        "update jobs set status = 'failed'" in query
        for query, _ in connection.executions
    )
    assert connection.committed


def test_attempt_migration_adds_started_at_and_attempts():
    migration = Path(__file__).parents[1] / "migrations" / "0002_add_job_attempts.sql"
    sql = migration.read_text().lower()

    assert "add column started_at timestamptz" in sql
    assert "add column attempts integer not null default 0" in sql


def test_main_configures_readable_logging(monkeypatch):
    basic_config = Mock()

    class FakeLifecyclePool:
        async def open(self):
            return None

        async def close(self):
            return None

    class StopWorker(Exception):
        pass

    async def stop_running():
        raise StopWorker

    monkeypatch.setattr(worker, "pool", FakeLifecyclePool())
    monkeypatch.setattr(worker, "run_forever", stop_running)
    monkeypatch.setattr(worker.logging, "basicConfig", basic_config)

    try:
        asyncio.run(worker.main())
    except StopWorker:
        pass

    basic_config.assert_called_once()
    assert "%(asctime)s" in basic_config.call_args.kwargs["format"]
    assert "%(levelname)s" in basic_config.call_args.kwargs["format"]
