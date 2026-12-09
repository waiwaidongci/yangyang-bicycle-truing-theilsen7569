"""Shared test helpers: an in-memory connection for the service layer."""

import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory_db import MemoryConnection, new_store  # noqa: E402

import src.services.datasets as dataset_service  # noqa: E402
import src.services.exports as export_service  # noqa: E402
import src.services.reviews as review_service  # noqa: E402
import src.services.runs as run_service  # noqa: E402


class FakePool:
    def __init__(self, store):
        self.store = store

    def connection(self):
        return MemoryConnection(self.store)


@pytest.fixture
def store():
    return new_store()


@pytest.fixture
def services(store, monkeypatch):
    fake = FakePool(store)
    for module in (run_service, dataset_service, export_service, review_service):
        monkeypatch.setattr(module, "pool", fake)
    monkeypatch.setattr(run_service, "wake_worker", lambda: None)
    return fake
