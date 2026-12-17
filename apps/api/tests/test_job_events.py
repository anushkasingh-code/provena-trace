import json
from uuid import uuid4

from fastapi.testclient import TestClient

from app import main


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

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def execute(self, query, params):
        if "from jobs" in query:
            if "select status" in query:
                rows = (
                    [{"status": self.fake_pool.status}]
                    if params[0] == self.fake_pool.job_id
                    else []
                )
            else:
                rows = [{"?column?": 1}] if params[0] == self.fake_pool.job_id else []
            return FakeCursor(rows)
        requested_job, after_seq = params
        rows = [
            event
            for event in self.fake_pool.events
            if requested_job == self.fake_pool.job_id and event["seq"] > after_seq
        ]
        self.fake_pool.event_queries += 1
        if self.fake_pool.on_event_query:
            self.fake_pool.on_event_query(self.fake_pool)
            self.fake_pool.on_event_query = None
        return FakeCursor(rows)


class FakePool:
    def __init__(self, job_id, events, status="running"):
        self.job_id = job_id
        self.events = events
        self.status = status
        self.event_queries = 0
        self.on_event_query = None

    def connection(self):
        return FakeConnection(self)


def parse_sse(body):
    parsed = []
    for block in body.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines())
        parsed.append(
            {
                "seq": int(fields["id"]),
                "type": fields["event"],
                "payload": json.loads(fields["data"]),
            }
        )
    return parsed


def test_event_stream_replays_and_reconnects_without_gaps_or_duplicates(monkeypatch):
    job_id = uuid4()
    events = [
        {"seq": 1, "type": "triage_done", "payload": {"checkable": True}},
        {"seq": 2, "type": "search_done", "payload": {"results": 2}},
        {"seq": 3, "type": "complete", "payload": {"verdict": "SUPPORTED"}},
    ]
    monkeypatch.setattr(main, "pool", FakePool(job_id, events))

    client = TestClient(main.app)
    first = client.get(f"/jobs/{job_id}/events")
    assert first.status_code == 200
    received = parse_sse(first.text)
    assert [event["seq"] for event in received] == [1, 2, 3]
    assert first.headers["content-type"].startswith("text/event-stream")
    assert first.headers["cache-control"] == "no-cache"
    assert first.headers["x-accel-buffering"] == "no"

    resumed = client.get(f"/jobs/{job_id}/events", headers={"Last-Event-ID": "2"})
    assert resumed.status_code == 200
    resumed_events = parse_sse(resumed.text)
    assert [event["seq"] for event in resumed_events] == [3]
    combined = received[:2] + resumed_events
    assert [event["seq"] for event in combined] == [1, 2, 3]
    assert combined[-1]["type"] == "complete"


def test_event_stream_returns_404_for_unknown_job(monkeypatch):
    job_id = uuid4()
    monkeypatch.setattr(main, "pool", FakePool(uuid4(), []))

    client = TestClient(main.app)
    response = client.get(f"/jobs/{job_id}/events")

    assert response.status_code == 404


def test_event_stream_rejects_bad_last_event_id(monkeypatch):
    job_id = uuid4()
    fake_pool = FakePool(job_id, [])
    monkeypatch.setattr(main, "pool", fake_pool)

    response = TestClient(main.app).get(
        f"/jobs/{job_id}/events", headers={"Last-Event-ID": "not-a-number"}
    )

    assert response.status_code == 400


def test_events_added_after_first_poll_are_delivered(monkeypatch):
    job_id = uuid4()
    event = {
        "seq": 1,
        "type": "page_fetched",
        "payload": {"url": "https://example.com"},
    }
    fake_pool = FakePool(job_id, [])
    monkeypatch.setattr(main, "pool", fake_pool)

    async def add_event(_delay):
        fake_pool.events.append(event)
        fake_pool.status = "completed"

    monkeypatch.setattr(main, "_sleep", add_event)
    response = TestClient(main.app).get(f"/jobs/{job_id}/events")

    assert [item["seq"] for item in parse_sse(response.text)] == [1]


def test_terminal_job_without_terminal_event_closes_stream(monkeypatch):
    job_id = uuid4()
    events = [{"seq": 1, "type": "verdict", "payload": {"verdict": "SUPPORTED"}}]
    monkeypatch.setattr(main, "pool", FakePool(job_id, events, status="completed"))

    response = TestClient(main.app).get(f"/jobs/{job_id}/events")

    assert [item["seq"] for item in parse_sse(response.text)] == [1]


def test_event_stream_closes_at_time_limit(monkeypatch):
    job_id = uuid4()
    monkeypatch.setattr(main, "pool", FakePool(job_id, []))
    monkeypatch.setattr(main, "EVENT_STREAM_MAX_DURATION", 0.02)
    monkeypatch.setattr(main, "EVENT_POLL_INTERVAL", 0.001)
    monkeypatch.setattr(main, "EVENT_KEEPALIVE_INTERVAL", 0.003)

    response = TestClient(main.app).get(f"/jobs/{job_id}/events")

    assert response.status_code == 200
    assert ": keepalive\n\n" in response.text


def test_terminal_status_race_delivers_events_added_during_poll(monkeypatch):
    job_id = uuid4()
    fake_pool = FakePool(job_id, [])
    appended_events = [
        {"seq": 1, "type": "page_fetched", "payload": {"page": 1}},
        {"seq": 2, "type": "verdict", "payload": {"verdict": "SUPPORTED"}},
    ]

    def complete_job_after_query(pool):
        pool.events.extend(appended_events)
        pool.status = "completed"

    fake_pool.on_event_query = complete_job_after_query
    monkeypatch.setattr(main, "pool", fake_pool)

    response = TestClient(main.app).get(f"/jobs/{job_id}/events")

    assert [item["seq"] for item in parse_sse(response.text)] == [1, 2]


def test_idle_stream_bounds_keepalives_and_event_queries(monkeypatch):
    job_id = uuid4()
    fake_pool = FakePool(job_id, [])
    monkeypatch.setattr(main, "pool", fake_pool)
    monkeypatch.setattr(main, "EVENT_STREAM_MAX_DURATION", 0.03)
    monkeypatch.setattr(main, "EVENT_POLL_INTERVAL", 0.001)
    monkeypatch.setattr(main, "EVENT_KEEPALIVE_INTERVAL", 0.005)

    response = TestClient(main.app).get(f"/jobs/{job_id}/events")

    keepalives = response.text.count(": keepalive\n\n")
    assert 1 <= keepalives <= 10
    assert fake_pool.event_queries <= 100
