"""Service-level revision chain: keep the old approval, publish the correction."""

import hashlib
import json

import pytest

from src.domain import algorithm
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows
from src.enums import Verdict
from src.models import datasets, runs
from src.schemas.runs import RunInput
from src.services import exports, reviews, runs as run_service


def report_for(rows):
    result = algorithm.evaluate(rows, Parameters())
    records = result["records"]
    return {
        "dataset_sha256": "0" * 64,
        "observations": len(rows),
        "metrics": result["metrics"],
        "diagnostics": result["diagnostics"],
        "handoff": {"eligible": True, "action": "reserve_wheel_truing_benches",
                    "review_ids": [record["id"] for record in records if record["review"]]},
        "artifact": {"columns": list(records[0]), "records": records},
    }


def store_dataset(services, name, rows):
    checksum = hashlib.sha256(
        json.dumps(rows, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
    ).hexdigest()
    with services.connection() as conn:
        item, _ = datasets.insert(conn, name, checksum, rows, None)
    return services.store["datasets"][item["id"]]


def queue(services, dataset, supersedes=None, key=None, actor="analyst"):
    with services.connection() as conn:
        item, created = runs.enqueue(
            conn, RunInput(dataset_id=dataset["id"], supersedes_run_id=supersedes), actor, key,
        )
    return item, created


def succeed(services, run, rows):
    with services.connection() as conn:
        stored = runs.retrieve(conn, run["id"])
        stored["claim_token"] = object()
        stored["state"] = "running"
        runs.finish(conn, run["id"], stored["claim_token"], report_for(rows), None)


def approve(services, run_id):
    review = reviews.decide(run_id, "reviewer", _Review(Verdict.APPROVE, "approved for dispatch"))
    return review


class _Review:
    def __init__(self, verdict, note):
        self.verdict = verdict
        self.note = note


def test_original_publication_survives_a_correction(services):
    rows = sample_rows()
    original_rows = [dict(row) for row in rows]
    dataset = store_dataset(services, "suowan-wheel-bench-W6.csv", original_rows)
    run, created = queue(services, dataset, key="first")
    assert created
    succeed(services, run, original_rows)
    approve(services, run["id"])

    before = exports.publication(run["id"])
    assert before["release_id"] == run["id"]
    assert before["revision"] == 1

    corrected_rows = [dict(row) for row in rows]
    for row in corrected_rows:
        if row["id"] == "wheel-151":
            row["lateral_mm"] = 4.0
            row["radial_mm"] = 4.0
            row["tension_cv_pct"] = 35.0
    corrected = store_dataset(services, "suowan-wheel-bench-W6-recheck.csv", corrected_rows)
    amendment, created = queue(services, corrected, supersedes=run["id"], key="recheck")
    assert created
    succeed(services, amendment, corrected_rows)
    approve(services, amendment["id"])

    old = exports.publication(run["id"], version="original")
    assert old["release_id"] == run["id"]
    assert old["review"]["verdict"] == Verdict.APPROVE
    assert old["revision"] == 1

    new = exports.publication(run["id"], version="revision")
    assert new["release_id"] == amendment["id"]
    assert new["revision"] == 2
    assert new["supersedes_run_id"] == run["id"]

    served = exports.publication(run["id"])
    assert served["version"] == "revision"
    assert served["release_id"] == amendment["id"]

    history = exports.history(run["id"], 500)
    assert [version["run_id"] for version in history["versions"]] == [amendment["id"], run["id"]]
    assert [version["approval"]["verdict"] for version in history["versions"]] == [Verdict.APPROVE] * 2


def test_extension_serves_corrected_allocations_and_keeps_original_promise(services):
    rows = sample_rows()
    original_rows = [dict(row) for row in rows]
    dataset = store_dataset(services, "batch-a.csv", original_rows)
    run, _ = queue(services, dataset, key="a")
    succeed(services, run, original_rows)
    approve(services, run["id"])

    corrected_rows = [dict(row) for row in rows]
    for row in corrected_rows:
        if row["id"] == "wheel-151":
            row["lateral_mm"] = 4.0
            row["radial_mm"] = 4.0
            row["tension_cv_pct"] = 35.0
    corrected = store_dataset(services, "batch-a-recheck.csv", corrected_rows)
    amendment, _ = queue(services, corrected, supersedes=run["id"], key="a2")
    succeed(services, amendment, corrected_rows)
    approve(services, amendment["id"])

    served = exports.allocation(run["id"], 500)
    assert served["version"] == "revision"
    assert served["served_run_id"] == amendment["id"]
    assert served["impact"]["reservation_minutes_delta"] > 0
    changed = next(item for item in served["impact"]["changed_tickets"] if item["id"] == "wheel-151")
    assert changed["previous_reservation_minutes"] == 30
    assert changed["reservation_minutes"] == 55
    # The re-measure stayed inside the historical range, so it is reserved in
    # the corrected plan rather than sent to a physical recheck.
    revision_plan = next(
        version["allocation"] for version in served["versions"] if version["run_id"] == amendment["id"]
    )
    assert any(item["id"] == "wheel-151" for item in revision_plan["items"])
    assert "wheel-151" not in revision_plan["measurement_recheck_ids"]

    original_plan = exports.allocation(run["id"], 500, version="original")
    assert original_plan["version"] == "original"
    assert original_plan["served_run_id"] == run["id"]
    assert original_plan["reserved_minutes"] == 1230
    # The corrected plan reserves more, so it is what dispatch must see.
    assert served["reserved_minutes"] > original_plan["reserved_minutes"]


def test_out_of_range_remeasure_moves_to_recheck_in_corrected_plan(services):
    rows = sample_rows()
    original_rows = [dict(row) for row in rows]
    dataset = store_dataset(services, "batch-e.csv", original_rows)
    run, _ = queue(services, dataset, key="e")
    succeed(services, run, original_rows)
    approve(services, run["id"])

    corrected_rows = [dict(row) for row in rows]
    for row in corrected_rows:
        if row["id"] == "wheel-151":
            row["lateral_mm"] = 7.2
    corrected = store_dataset(services, "batch-e-recheck.csv", corrected_rows)
    amendment, _ = queue(services, corrected, supersedes=run["id"], key="e2")
    succeed(services, amendment, corrected_rows)
    approve(services, amendment["id"])

    served = exports.allocation(run["id"], 500)
    assert served["version"] == "revision"
    assert served["impact"]["added_recheck_ids"] == ["wheel-151"]
    plan = next(version["allocation"] for version in served["versions"] if version["run_id"] == amendment["id"])
    assert "wheel-151" in plan["measurement_recheck_ids"]
    assert all(item["id"] != "wheel-151" for item in plan["items"])


def test_shorter_remeasure_keeps_original_first_but_both_readable(services):
    rows = sample_rows()
    original_rows = [dict(row) for row in rows]
    dataset = store_dataset(services, "batch-b.csv", original_rows)
    run, _ = queue(services, dataset, key="b")
    succeed(services, run, original_rows)
    approve(services, run["id"])

    corrected_rows = [dict(row) for row in rows]
    for row in corrected_rows:
        if row["id"] == "wheel-153":
            row["lateral_mm"] = 5.9
            row["radial_mm"] = 2.0
            row["tension_cv_pct"] = 20.0
    corrected = store_dataset(services, "batch-b-recheck.csv", corrected_rows)
    amendment, _ = queue(services, corrected, supersedes=run["id"], key="b2")
    succeed(services, amendment, corrected_rows)
    approve(services, amendment["id"])

    served = exports.allocation(run["id"], 500)
    assert served["version"] == "original"
    assert served["served_run_id"] == run["id"]
    assert served["impact"]["reservation_minutes_delta"] < 0

    summary = exports.history(run["id"], 500)
    assert [version["run_id"] for version in summary["versions"]] == [run["id"], amendment["id"]]

    # Both sides are still returned by the original number.
    assert exports.allocation(run["id"], 500, version="revision")["served_run_id"] == amendment["id"]


def test_amendment_requires_same_ticket_set_and_decided_original(services):
    rows = sample_rows()
    dataset = store_dataset(services, "batch-c.csv", rows)
    run, _ = queue(services, dataset, key="c")
    succeed(services, run, rows)

    # Original not yet reviewed: the correction cannot be approved in its place.
    corrected_rows = [dict(row) for row in rows]
    corrected = store_dataset(services, "batch-c-recheck.csv", corrected_rows)
    amendment, _ = queue(services, corrected, supersedes=run["id"], key="c2")
    succeed(services, amendment, corrected_rows)
    with pytest.raises(Exception) as error:
        reviews.decide(amendment["id"], "reviewer", _Review(Verdict.APPROVE, "approved for dispatch"))
    assert "predecessor" in str(error.value).lower() or "review" in str(error.value).lower()


def test_amendment_with_different_tickets_is_rejected(services):
    rows = sample_rows()
    dataset = store_dataset(services, "batch-d.csv", rows)
    run, _ = queue(services, dataset, key="d")
    succeed(services, run, rows)

    changed = [dict(row) for row in rows]
    changed[0]["id"] = "unrelated-wheel"
    other = store_dataset(services, "batch-d-unrelated.csv", changed)
    with pytest.raises(Exception) as error:
        run_service.submit(
            RunInput(dataset_id=other["id"], supersedes_run_id=run["id"]), "analyst", "d2",
        )
    assert "same ticket" in str(error.value).lower() or "mismatch" in str(error.value).lower()
