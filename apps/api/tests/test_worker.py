import asyncio
from uuid import uuid4

import pytest

from app import worker


class FakeConnection:
    def __init__(self, fake_pool):
        self.fake_pool = fake_pool
        self.events = []
        self.status_updates = []
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        self.committed = exc_type is None
        self.rolled_back = exc_type is not None
        if self.committed:
            self.fake_pool.committed_events.extend(self.events)
            self.fake_pool.committed_status_updates.extend(self.status_updates)

    async def execute(self, query, params):
        if (
            self.fake_pool.fail_complete_insert
            and "insert into events" in query
            and params[1] == "complete"
        ):
            raise RuntimeError("completion insert failed")
        if "insert into events" in query:
            self.events.append(
                {"job_id": params[0], "type": params[1], "payload": params[2].obj}
            )
        elif "update jobs" in query:
            self.status_updates.append(
                "completed" if "'completed'" in query else "failed"
            )


class FakePool:
    def __init__(self):
        self.connections = []
        self.committed_events = []
        self.committed_status_updates = []
        self.fail_complete_insert = False

    def connection(self):
        connection = FakeConnection(self)
        self.connections.append(connection)
        return connection


def test_success_event_and_status_share_one_transaction(monkeypatch):
    fake_pool = FakePool()
    job_id = uuid4()
    monkeypatch.setattr(worker, "pool", fake_pool)

    async def fake_search(_claim):
        return [{"title": "Example"}]

    monkeypatch.setattr(worker, "search_web", fake_search)
    asyncio.run(worker.process_job({"id": job_id, "claim_text": "A factual claim"}))

    assert len(fake_pool.connections) == 1
    connection = fake_pool.connections[0]
    assert connection.committed
    assert not connection.rolled_back
    assert [event["type"] for event in connection.events] == [
        "search_done",
        "complete",
    ]
    assert connection.events[1]["payload"] == {
        "job_id": str(job_id),
        "status": "completed",
    }
    assert connection.status_updates == ["completed"]


def test_error_event_and_status_share_one_transaction_and_traceback_is_logged(
    monkeypatch, caplog
):
    fake_pool = FakePool()
    job_id = uuid4()
    monkeypatch.setattr(worker, "pool", fake_pool)

    async def failing_search(_claim):
        raise RuntimeError("search failed")

    monkeypatch.setattr(worker, "search_web", failing_search)

    with caplog.at_level("ERROR", logger=worker.__name__):
        asyncio.run(worker.process_job({"id": job_id, "claim_text": "A factual claim"}))

    assert len(fake_pool.connections) == 1
    connection = fake_pool.connections[0]
    assert connection.committed
    assert not connection.rolled_back
    assert connection.events == [
        {
            "job_id": job_id,
            "type": "error",
            "payload": {
                "code": worker.JOB_ERROR_CODE,
                "message": worker.JOB_ERROR_MESSAGE,
            },
        }
    ]
    assert "search failed" not in str(connection.events[0]["payload"])
    assert connection.status_updates == ["failed"]
    error_record = next(record for record in caplog.records if "Job" in record.message)
    assert error_record.exc_info is not None
    assert error_record.exc_info[0] is RuntimeError


def test_failure_during_success_transaction_rolls_back_complete_then_records_error(
    monkeypatch, caplog
):
    fake_pool = FakePool()
    fake_pool.fail_complete_insert = True
    job_id = uuid4()
    monkeypatch.setattr(worker, "pool", fake_pool)

    async def fake_search(_claim):
        return [{"title": "Example"}]

    monkeypatch.setattr(worker, "search_web", fake_search)
    with caplog.at_level("ERROR", logger=worker.__name__):
        asyncio.run(worker.process_job({"id": job_id, "claim_text": "A factual claim"}))

    assert len(fake_pool.connections) == 2
    assert fake_pool.connections[0].rolled_back
    assert [event["type"] for event in fake_pool.committed_events] == ["error"]
    assert fake_pool.committed_events[0]["payload"] == {
        "code": worker.JOB_ERROR_CODE,
        "message": worker.JOB_ERROR_MESSAGE,
    }
    assert fake_pool.committed_status_updates == ["failed"]
    assert any(record.exc_info for record in caplog.records)


def test_claim_job_failures_back_off_and_reset_after_success(monkeypatch, caplog):
    calls = 0
    sleeps = []

    async def failing_then_successful_claim():
        nonlocal calls
        calls += 1
        if calls in {1, 2, 3, 4, 6}:
            raise RuntimeError("database unavailable")

    async def stop_after_reset(delay):
        sleeps.append(delay)
        if len(sleeps) == 6:
            raise asyncio.CancelledError

    monkeypatch.setattr(worker, "claim_job", failing_then_successful_claim)
    monkeypatch.setattr(worker, "_sleep", stop_after_reset)

    with (
        caplog.at_level("ERROR", logger=worker.__name__),
        pytest.raises(asyncio.CancelledError),
    ):
        asyncio.run(worker.run_forever(poll_seconds=0.5))

    assert sleeps == [1, 2, 4, 8, 0.5, 1]
    assert calls == 6
    assert sum(record.exc_info is not None for record in caplog.records) == 5
