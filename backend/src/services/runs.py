from psycopg.errors import UniqueViolation

from src.cache import wake_worker
from src.database import pool
from src.errors import Problem
from src.models import audit, datasets, runs


def submit(data, actor_id, key):
    with pool.connection() as conn:
        dataset = datasets.retrieve(conn, data.dataset_id)
        if dataset is None:
            raise Problem(404, "dataset_missing", "Observation batch was not found.")
        if data.supersedes_run_id is not None:
            parent = runs.retrieve(conn, data.supersedes_run_id)
            if parent is None:
                raise Problem(404, "run_missing", "The plan to amend was not found.")
            if parent["created_by"] != actor_id:
                raise Problem(403, "forbidden", "Only the analyst who queued the original plan can amend it.")
            parent_dataset = datasets.retrieve(conn, parent["dataset_id"])
            _require_same_ticket_set(dataset, parent_dataset)
        try:
            run, created = runs.enqueue(conn, data, actor_id, key)
        except UniqueViolation:
            raise Problem(409, "amendment_conflict", "This plan already has a different correction queued.") from None
        if run is None:
            raise Problem(409, "amendment_conflict", "This plan already has a different correction queued.")
        if (
            run["dataset_id"] != data.dataset_id
            or run["parameters"] != data.parameters.model_dump()
            or run["supersedes_run_id"] != data.supersedes_run_id
        ):
            raise Problem(409, "request_key_conflict", "Use a different idempotency key for this run.")
        if created:
            audit.record(
                conn, actor_id, "run.queued", run["id"],
                {"dataset_id": str(data.dataset_id), "revision": run["revision"],
                 "supersedes": str(data.supersedes_run_id) if data.supersedes_run_id else None},
            )
    if created:
        wake_worker()
    return run


def _require_same_ticket_set(dataset, parent_dataset):
    """A correction may change measurements, not which tickets are in the batch."""
    if parent_dataset is None:
        raise Problem(409, "amendment_conflict", "The amended plan lost its source batch.")
    if datasets.ticket_signature(parent_dataset["rows"]) != datasets.ticket_signature(dataset["rows"]):
        raise Problem(
            409, "amendment_ticket_mismatch",
            "A corrected plan must contain exactly the same ticket identifiers as the original batch.",
        )


def detail(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
    if run is None:
        raise Problem(404, "run_missing", "Run was not found.")
    return run


def history(run_id):
    with pool.connection() as conn:
        if runs.retrieve(conn, run_id) is None:
            raise Problem(404, "run_missing", "Run was not found.")
        return [
            {
                "run_id": row["id"],
                "revision": row["revision"],
                "state": row["state"],
                "supersedes_run_id": row["supersedes_run_id"],
                "created_at": row["created_at"],
                "finished_at": row["finished_at"],
            }
            for row in runs.chain_records(conn, run_id)
        ]


def list_runs(state, limit, offset):
    with pool.connection() as conn:
        return runs.latest(conn, state.value if state else None, limit, offset)
