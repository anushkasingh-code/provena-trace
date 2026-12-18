from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import main

client = TestClient(main.app)


class FakeCursor:
    def __init__(self, row):
        self.row = row

    async def fetchone(self):
        return self.row


class FakeConnection:
    def __init__(self, queued_count):
        self.queued_count = queued_count
        self.inserted = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def execute(self, query, params=None):
        if "pg_advisory_xact_lock" in query:
            return FakeCursor(None)
        if "count(*)" in query:
            return FakeCursor({"queued_count": self.queued_count})
        self.inserted = params[0]
        return FakeCursor(
            {
                "id": uuid4(),
                "claim_text": params[0],
                "status": "queued",
                "verdict": None,
                "verdict_rule": None,
                "created_at": datetime.now(UTC),
            }
        )


class FakePool:
    def __init__(self, queued_count):
        self.connection_instance = FakeConnection(queued_count)

    def connection(self):
        return self.connection_instance


def test_rejects_too_short_claim():
    response = client.post("/jobs", json={"claim_text": "hi"})
    assert response.status_code == 422


@pytest.mark.parametrize(
    "queued_count", [main.MAX_QUEUED_JOBS, main.MAX_QUEUED_JOBS + 1]
)
def test_rejects_job_when_queue_is_at_limit(monkeypatch, queued_count):
    fake_pool = FakePool(queued_count)
    monkeypatch.setattr(main, "pool", fake_pool)

    response = client.post("/jobs", json={"claim_text": "A valid factual claim"})

    assert response.status_code == 429
    assert fake_pool.connection_instance.inserted is None


def test_accepts_job_when_queue_is_below_limit(monkeypatch):
    fake_pool = FakePool(main.MAX_QUEUED_JOBS - 1)
    monkeypatch.setattr(main, "pool", fake_pool)

    response = client.post("/jobs", json={"claim_text": "A valid factual claim"})

    assert response.status_code == 201
    assert fake_pool.connection_instance.inserted == "A valid factual claim"
