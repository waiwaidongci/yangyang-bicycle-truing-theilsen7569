"""The dispatch endpoint itself must answer a 4,500 + 500 batch in under 2 s."""

from time import perf_counter
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

import src.app as app_module
from src.domain import algorithm
from src.domain.contract import Parameters
from src.enums import Role
from src.models import datasets, runs
from src.schemas.datasets import DatasetInput
from src.schemas.runs import RunInput
from src.security import current_user
from src.services import reviews
from src.services.datasets import prepare

from test_capacity import large_batch


@pytest.fixture
def client(monkeypatch, services):
    def reader():
        return {"id": UUID(int=1), "username": "reader", "role": Role.READER}

    from src.routes import reviews as review_routes, runs as run_routes

    app_module.app.dependency_overrides[current_user] = reader
    app_module.app.dependency_overrides[run_routes.current_user] = reader
    app_module.app.dependency_overrides[review_routes.current_user] = reader
    monkeypatch.setattr(app_module, "pool", services)
    try:
        yield TestClient(app_module.app, raise_server_exceptions=True)
    finally:
        app_module.app.dependency_overrides.clear()


def test_large_batch_plan_endpoint_under_two_seconds(client, services):
    rows = large_batch(seed=11)
    checked, checksum = prepare(DatasetInput(name="throughput.csv", rows=rows))
    with services.connection() as conn:
        item, _ = datasets.insert(conn, "throughput.csv", checksum, checked, None)
        queued, _ = runs.enqueue(conn, RunInput(dataset_id=item["id"]), "analyst", "throughput")
        stored = runs.retrieve(conn, queued["id"])
        stored["claim_token"] = "token"
        stored["state"] = "running"
        result = algorithm.evaluate(checked, Parameters())
        records = result["records"]
        runs.finish(conn, queued["id"], "token", {
            "dataset_sha256": checksum,
            "observations": len(checked),
            "metrics": result["metrics"],
            "diagnostics": result["diagnostics"],
            "handoff": {"eligible": True, "action": "reserve_wheel_truing_benches",
                        "review_ids": [record["id"] for record in records if record["review"]]},
            "artifact": {"columns": list(records[0]), "records": records},
        }, None)
    from src.enums import Verdict
    reviews.decide(queued["id"], "reviewer", type("R", (), {"verdict": Verdict.APPROVE, "note": "approved for dispatch"}))

    started = perf_counter()
    response = client.get(
        f"/api/runs/{queued['id']}/release/wheel-bench-reservations", params={"capacity": 500},
    )
    elapsed = perf_counter() - started

    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["items"]) <= 500
    assert elapsed < 2.0, f"dispatch endpoint took {elapsed:.3f}s"

    started = perf_counter()
    history = client.get(
        f"/api/runs/{queued['id']}/release/wheel-bench-reservations/history", params={"capacity": 500},
    )
    assert history.status_code == 200
    assert perf_counter() - started < 2.0
