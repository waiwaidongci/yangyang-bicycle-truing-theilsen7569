"""A tiny in-memory stand-in for the psycopg connection used by the services.

It understands only the handful of statements this project issues for runs,
datasets, reviews and audit events.  Tests use it to exercise the revision
chain end to end without a live PostgreSQL server.
"""

from datetime import datetime, timezone
from itertools import count
from uuid import UUID


class MemoryConnection:
    def __init__(self, store):
        self.store = store

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, statement, params=()):
        return MemoryCursor(self.store, " ".join(statement.split()), params)


class MemoryCursor:
    def __init__(self, store, statement, params):
        self.store = store
        self.statement = statement
        self.params = tuple(params)
        self._result = self._run()

    def _run(self):
        store = self.store
        text = self.statement
        if text.startswith("INSERT INTO runs"):
            return self._insert_run()
        if text.startswith("INSERT INTO datasets"):
            return self._insert_dataset()
        if text.startswith("SELECT * FROM runs WHERE id"):
            run_id = self.params[0]
            row = store["runs"].get(_as_uuid(run_id))
            return _fetch_locking(row)
        if text.startswith("SELECT id FROM runs WHERE created_by"):
            actor, key = self.params
            if key is None:
                return []
            for row in store["runs"].values():
                if row["created_by"] == actor and row["request_key"] == key:
                    return [{"id": row["id"]}]
            return []
        if text.startswith("SELECT id FROM runs WHERE supersedes_run_id"):
            parent = _as_uuid(self.params[0])
            for row in store["runs"].values():
                if row["supersedes_run_id"] is not None and _as_uuid(row["supersedes_run_id"]) == parent:
                    return [{"id": row["id"]}]
            return []
        if text.startswith("SELECT id, dataset_id, parameters, state"):
            return self._select_run_summary()
        if text.startswith("SELECT * FROM runs WHERE root_run_id"):
            root = self.params[0]
            rows = [row for row in store["runs"].values() if _as_uuid(row["root_run_id"]) == _as_uuid(root)]
            return sorted(rows, key=lambda row: (row["revision"], row["created_at"], str(row["id"])))
        if text.startswith("SELECT root_run_id FROM runs"):
            row = store["runs"].get(_as_uuid(self.params[0]))
            return [{"root_run_id": row["root_run_id"]}] if row else []
        if text.startswith("SELECT id, name, checksum"):
            if "WHERE name" in text:
                for row in store["datasets"].values():
                    if row["name"] == self.params[0]:
                        return [row]
                return []
            return list(store["datasets"].values())[-self.params[0]:]
        if text.startswith("SELECT * FROM datasets"):
            row = store["datasets"].get(_as_uuid(self.params[0]))
            return [row] if row else []
        if text.startswith("SELECT ticket_signature FROM datasets"):
            row = store["datasets"].get(_as_uuid(self.params[0]))
            return [{"ticket_signature": row["ticket_signature"]}] if row else []
        if text.startswith("INSERT INTO reviews"):
            run_id, reviewer, verdict, note = self.params
            row = {
                "run_id": _as_uuid(run_id), "reviewer_id": _as_uuid(reviewer),
                "verdict": verdict, "note": note, "created_at": _now(), "reviewer": "reviewer",
            }
            store["reviews"][_as_uuid(run_id)] = row
            return []
        if text.startswith("SELECT r.run_id"):
            row = store["reviews"].get(_as_uuid(self.params[0]))
            return [row] if row else []
        if text.startswith("INSERT INTO audit_events"):
            actor, action, resource, details = self.params
            store["audit"].append({"actor_id": actor, "action": action, "resource": resource})
            return []
        if text.startswith("UPDATE runs SET state"):
            return self._finish_run()
        raise AssertionError(f"Unhandled statement: {text}")

    def _insert_run(self):
        store = self.store
        (
            run_id, dataset_id, parameters, actor, key,
            supersedes, root_run_id, revision,
        ) = self.params
        if key is not None and any(
            row["created_by"] == actor and row["request_key"] == key
            for row in store["runs"].values()
        ):
            return []
        row = {
            "id": _as_uuid(run_id), "dataset_id": _as_uuid(dataset_id),
            "created_by": _as_uuid(actor), "parameters": dict(getattr(parameters, "obj", parameters)),
            "state": "queued", "attempts": 0, "created_at": _now(), "finished_at": None,
            "failure": None, "report": None, "supersedes_run_id": _as_uuid(supersedes),
            "root_run_id": _as_uuid(root_run_id), "revision": revision,
            "request_key": key, "claim_token": None, "lease_until": None,
        }
        store["runs"][row["id"]] = row
        return [_summary(row)]

    def _insert_dataset(self):
        store = self.store
        (
            dataset_id, name, checksum, rows, row_count, actor,
        ) = self.params
        for row in store["datasets"].values():
            if row["name"] == name:
                return []
        row = {
            "id": _as_uuid(dataset_id), "name": name, "checksum": checksum,
            "rows": list(getattr(rows, "obj", rows)), "row_count": row_count, "created_by": _as_uuid(actor),
            "created_at": _now(),
        }
        store["datasets"][row["id"]] = row
        return [{key: row[key] for key in ("id", "name", "checksum", "row_count", "created_at")}]

    def _select_run_summary(self):
        store = self.store
        if "WHERE id" in self.statement:
            row = store["runs"].get(_as_uuid(self.params[0]))
            return [_summary(row)] if row else []
        rows = list(store["runs"].values())[::-1]
        return [_summary(row) for row in rows][self.params[-1]:]

    def _finish_run(self):
        state, report, failure, run_id, token = self.params
        row = self.store["runs"].get(_as_uuid(run_id))
        if row is None or row["claim_token"] != _as_uuid(token):
            return []
        row["state"] = state
        row["report"] = dict(getattr(report, "obj", report)) if report is not None else None
        row["failure"] = failure
        row["finished_at"] = _now()
        return [{"id": row["id"]}]

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


def _summary(row):
    return {
        key: row[key]
        for key in (
            "id", "dataset_id", "parameters", "state", "attempts", "created_at",
            "finished_at", "failure", "supersedes_run_id", "root_run_id", "revision",
        )
    }


def _fetch_locking(row):
    return [row] if row else []


def _as_uuid(value):
    if value is None or isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except ValueError:
        return value


def _now():
    return datetime.now(timezone.utc)


def new_store():
    return {"runs": {}, "datasets": {}, "reviews": {}, "audit": [], "ids": count(1)}
