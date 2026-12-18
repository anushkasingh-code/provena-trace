import asyncio

from app import main, worker


class FakePool:
    def __init__(self):
        self.events = []

    async def open(self):
        self.events.append("pool_open")

    async def close(self):
        self.events.append("pool_close")


def test_lifespan_starts_and_cancels_worker_before_closing_pool(monkeypatch):
    fake_pool = FakePool()
    started = asyncio.Event()
    monkeypatch.setattr(main, "pool", fake_pool)
    monkeypatch.setattr(main.settings, "run_worker_in_api", True)

    async def fake_run_forever():
        assert fake_pool.events == ["pool_open"]
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            fake_pool.events.append("worker_cancelled")

    monkeypatch.setattr(worker, "run_forever", fake_run_forever)

    async def scenario():
        async with main.lifespan(main.app):
            await asyncio.wait_for(started.wait(), timeout=1)
            assert fake_pool.events == ["pool_open"]

    asyncio.run(scenario())

    assert fake_pool.events == ["pool_open", "worker_cancelled", "pool_close"]


def test_lifespan_does_not_start_worker_when_disabled(monkeypatch):
    fake_pool = FakePool()
    monkeypatch.setattr(main, "pool", fake_pool)
    monkeypatch.setattr(main.settings, "run_worker_in_api", False)

    async def unexpected_worker():
        raise AssertionError("worker should be disabled")

    monkeypatch.setattr(worker, "run_forever", unexpected_worker)

    async def scenario():
        async with main.lifespan(main.app):
            assert fake_pool.events == ["pool_open"]

    asyncio.run(scenario())

    assert fake_pool.events == ["pool_open", "pool_close"]


def test_lifespan_logs_worker_that_returns_early(monkeypatch, caplog):
    fake_pool = FakePool()
    monkeypatch.setattr(main, "pool", fake_pool)
    monkeypatch.setattr(main.settings, "run_worker_in_api", True)

    async def returned_worker():
        return None

    monkeypatch.setattr(worker, "run_forever", returned_worker)

    async def scenario():
        async with main.lifespan(main.app):
            await asyncio.sleep(0)

    with caplog.at_level("ERROR", logger=main.__name__):
        asyncio.run(scenario())

    assert any("exited unexpectedly" in record.message for record in caplog.records)
