import pytest

from app import main


@pytest.fixture(autouse=True)
def disable_api_worker(monkeypatch):
    monkeypatch.setattr(main.settings, "run_worker_in_api", False)
