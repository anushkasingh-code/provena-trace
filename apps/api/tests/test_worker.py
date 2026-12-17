import asyncio
from uuid import uuid4

from app import worker


class FakeConnection:
    def __init__(self):
        self.executions = []
        self.committed = False
        self.rolled_back = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        self.committed = exc_type is None
        self.rolled_back = exc_type is not None

    async def execute(self, query, params):
        self.executions.append((query, params))


class FakePool:
    def __init__(self):
        self.connections = []

    def connection(self):
        connection = FakeConnection()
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
    inserts = [
        item for item in connection.executions if "insert into events" in item[0]
    ]
    assert [params[1] for _, params in inserts] == ["search_done", "complete"]
    assert "update jobs set status = 'completed'" in connection.executions[-1][0]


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
    assert len(connection.executions) == 2
    insert_query, insert_params = connection.executions[0]
    assert "insert into events" in insert_query
    assert insert_params[1] == "error"
    assert insert_params[2].obj == {"message": "search failed"}
    assert "update jobs set status = 'failed'" in connection.executions[1][0]
    error_record = next(record for record in caplog.records if "Job" in record.message)
    assert error_record.exc_info is not None
    assert error_record.exc_info[0] is RuntimeError
