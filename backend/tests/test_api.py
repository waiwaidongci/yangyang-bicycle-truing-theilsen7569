"""HTTP-level checks for the hand-off endpoint and its documentation surface."""

from uuid import UUID

import pytest
from fastapi.testclient import TestClient

import src.app as app_module
from src.domain import algorithm
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows
from src.enums import Role, Verdict
from src.models import datasets, runs
from src.schemas.datasets import DatasetInput
from src.schemas.runs import RunInput
from src.services import reviews
from src.services.datasets import prepare
from src.security import current_user


@pytest.fixture
def client(monkeypatch, services):
    monkeypatch.setattr(app_module, "client", type("Cache", (), {"ping": lambda self: True})())

    def reader():
        return {"id": UUID(int=1), "username": "reader", "role": Role.READER}

    from src.routes import reviews as review_routes, runs as run_routes

    app_module.app.dependency_overrides[current_user] = reader
    app_module.app.dependency_overrides[run_routes.current_user] = reader
    app_module.app.dependency_overrides[review_routes.current_user] = reader
    monkeypatch.setattr(app_module, "pool", services)
    yield TestClient(app_module.app, raise_server_exceptions=True)
    app_module.app.dependency_overrides.clear()


def _store(services, name, rows, checksum_seed):
    checked, checksum = prepare(DatasetInput(name=name, rows=rows))
    with services.connection() as conn:
        item, _ = datasets.insert(conn, name, checksum, checked, None)
    return services.store["datasets"][item["id"]]


def _queue(services, dataset, supersedes=None, key=None):
    with services.connection() as conn:
        item, created = runs.enqueue(
            conn, RunInput(dataset_id=dataset["id"], supersedes_run_id=supersedes), "analyst", key,
        )
    return item, created


def _finish(services, run, rows):
    with services.connection() as conn:
        stored = runs.retrieve(conn, run["id"])
        stored["claim_token"] = "token"
        stored["state"] = "running"
        result = algorithm.evaluate(rows, Parameters())
        records = result["records"]
        runs.finish(conn, run["id"], "token", {
            "dataset_sha256": "1" * 64,
            "observations": len(rows),
            "metrics": result["metrics"],
            "diagnostics": result["diagnostics"],
            "handoff": {"eligible": True, "action": "reserve_wheel_truing_benches",
                        "review_ids": [record["id"] for record in records if record["review"]]},
            "artifact": {"columns": list(records[0]), "records": records},
        }, None)


def _approve(run_id):
    return reviews.decide(run_id, "reviewer", type("R", (), {"verdict": Verdict.APPROVE, "note": "approved for dispatch"}))


def test_reservation_endpoint_is_documented_and_serves_revision(client, services):
    rows = sample_rows()
    dataset = _store(services, "api-batch.csv", rows, "a")
    run, _ = _queue(services, dataset, key="api-1")
    _finish(services, run, rows)
    _approve(run["id"])

    response = client.get(f"/api/runs/{run['id']}/release/wheel-bench-reservations", params={"capacity": 30})
    assert response.status_code == 200
    body = response.json()
    assert body["capacity_unit"] == "wheel_reservations"
    assert body["version"] == "original"
    assert body["revision_count"] == 1
    assert set(body["measurement_recheck_ids"]) == {"wheel-153", "wheel-161"}

    schema = client.get("/openapi.json").json()
    assert "/api/runs/{run_id}/release/wheel-bench-reservations/history" in schema["paths"]


def test_original_number_returns_both_plans_after_a_lengthening_remeasure(client, services):
    rows = sample_rows()
    dataset = _store(services, "api-batch2.csv", rows, "b")
    run, _ = _queue(services, dataset, key="api-2")
    _finish(services, run, rows)
    _approve(run["id"])

    corrected = [dict(row) for row in rows]
    for row in corrected:
        if row["id"] == "wheel-151":
            row["lateral_mm"] = 4.0
            row["radial_mm"] = 4.0
            row["tension_cv_pct"] = 35.0
    recheck = _store(services, "api-batch2-recheck.csv", corrected, "c")
    amendment, _ = _queue(services, recheck, supersedes=run["id"], key="api-2b")
    _finish(services, amendment, corrected)
    _approve(amendment["id"])

    response = client.get(f"/api/runs/{run['id']}/release/wheel-bench-reservations", params={"capacity": 500})
    assert response.status_code == 200, response.text
    served = response.json()
    assert served["served_run_id"] == str(amendment["id"])
    assert served["version"] == "revision"
    assert served["impact"]["reservation_minutes_delta"] > 0
    changed = next(item for item in served["impact"]["changed_tickets"] if item["id"] == "wheel-151")
    assert changed["reservation_minutes"] == 55

    original = client.get(
        f"/api/runs/{run['id']}/release/wheel-bench-reservations", params={"capacity": 500, "version": "original"},
    ).json()
    assert original["served_run_id"] == str(run["id"])
    assert original["version"] == "original"

    history = client.get(f"/api/runs/{run['id']}/release/wheel-bench-reservations/history").json()
    assert [version["run_id"] for version in history["versions"]] == [str(amendment["id"]), str(run["id"])]

    release_original = client.get(f"/api/runs/{run['id']}/release", params={"version": "original"}).json()
    assert release_original["release_id"] == str(run["id"])
    assert release_original["review"]["verdict"] == "approve"
    release_revision = client.get(f"/api/runs/{run['id']}/release", params={"version": "revision"}).json()
    assert release_revision["release_id"] == str(amendment["id"])
