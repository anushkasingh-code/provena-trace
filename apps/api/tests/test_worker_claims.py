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
        self.events = []
        self.failed_job_ids = []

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
        if "insert into events" in query:
            self.events.append(
                {"job_id": params[0], "type": params[1], "payload": params[2].obj}
            )
        if "set status = 'failed'" in query:
            self.failed_job_ids.append(params[0])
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
    assert fake_pool.connections[0].committed


def test_queued_job_is_claimed(monkeypatch):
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
    assert connection.events == [
        {
            "job_id": job_id,
            "type": "error",
            "payload": {
                "code": worker.JOB_ATTEMPTS_EXCEEDED_CODE,
                "message": worker.JOB_ATTEMPTS_EXCEEDED_MESSAGE,
            },
        }
    ]
    assert connection.failed_job_ids == [job_id]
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
