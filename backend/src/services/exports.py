"""Published artifacts and the reservation hand-off for a plan revision chain.

A correction (revision 2+) never overwrites the approved original.  Both
plans stay readable: the bare lookup of any run number in the chain serves the
plan chosen by the shop's promise-versus-risk rule, and `version=original`
/ `version=revision` read each side explicitly.
"""

import csv
import io

from src.database import pool
from src.domain import handoff
from src.domain.contract import RESOURCE
from src.enums import Verdict
from src.errors import Problem
from src.models import reviews, runs


def _require_report(row):
    if row["report"] is None:
        raise Problem(409, "run_not_complete", "That plan revision has no published calculation yet.")


def _approved_chain(conn, run_id):
    """Every approved plan in the chain, oldest revision first.

    A rejected or still-undecided revision is simply absent, so the approved
    original stays readable while its correction is being reviewed.
    """
    approved = []
    for row in runs.chain_records(conn, run_id):
        decision = reviews.retrieve(conn, row["id"])
        if decision is not None and decision["verdict"] == Verdict.APPROVE:
            _require_report(row)
            approved.append(row)
    return approved


def _served(chain):
    """The plan a bare lookup leads with (promise-versus-risk)."""
    original, latest = chain[0], chain[-1]
    if handoff.default_version(
        latest["report"]["artifact"]["records"], original["report"]["artifact"]["records"],
    ) == "revision":
        return latest
    return original


def _select(chain, version):
    if version == "original":
        return chain[0]
    if version == "revision":
        return chain[-1]
    return _served(chain)


def _label(chosen):
    return "original" if chosen["supersedes_run_id"] is None else "revision"


def _ordered(chain):
    served = _served(chain)
    return [served, *(row for row in reversed(chain) if row["id"] != served["id"])]


def _require_approved(conn, run_id):
    """The number being asked for must itself be an approved release."""
    decision = reviews.retrieve(conn, run_id)
    if decision is None or decision["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
    return decision


def publication(run_id, version="served"):
    """One published plan.

    Asking for an original plan number after a correction returns the plan the
    shop should dispatch today (the corrected one when it adds bench risk, the
    original otherwise).  ``version=original`` / ``version=revision`` read each
    approved side explicitly, so the old approval stays addressable.
    """
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        _require_approved(conn, run_id)
        chain = _approved_chain(conn, run_id)
        chosen = _select(chain, version)
        review = reviews.retrieve(conn, chosen["id"])
    return {
        "release_id": chosen["id"],
        "requested_run_id": run_id,
        "version": _label(chosen),
        "resource": RESOURCE,
        "dataset_id": chosen["dataset_id"],
        "dataset_sha256": chosen["report"]["dataset_sha256"],
        "handoff": chosen["report"]["handoff"],
        "artifact": chosen["report"]["artifact"],
        "review": review,
        "revision": chosen["revision"],
        "supersedes_run_id": chosen["supersedes_run_id"],
        "revision_count": len(chain),
    }


def render_csv(release):
    artifact = release["artifact"]
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=artifact["columns"])
    writer.writeheader()
    for row in artifact["records"]:
        # Untrusted sample IDs and categories must not become spreadsheet formulas.
        safe = {
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        }
        writer.writerow(safe)
    return buffer.getvalue()


def _version(row, capacity, approval, with_artifact=False):
    version = {
        "run_id": row["id"],
        "release_id": row["id"],
        "resource": RESOURCE,
        "revision": row["revision"],
        "supersedes_run_id": row["supersedes_run_id"],
        "dataset_id": row["dataset_id"],
        "dataset_sha256": row["report"]["dataset_sha256"],
        "handoff": row["report"]["handoff"],
        "approval": approval,
        "allocation": handoff.plan(row["report"]["artifact"]["records"], capacity),
    }
    if with_artifact:
        version["artifact"] = row["report"]["artifact"]
    return version


def allocation(run_id, capacity, version="served"):
    with pool.connection() as conn:
        if runs.retrieve(conn, run_id) is None:
            raise Problem(404, "run_missing", "Run was not found.")
        _require_approved(conn, run_id)
        chain = _approved_chain(conn, run_id)
        versions = [_version(row, capacity, reviews.retrieve(conn, row["id"])) for row in chain]
        chosen = _select(chain, version)
        served = next(item for item in versions if item["run_id"] == chosen["id"])
        latest, original = chain[-1], chain[0]
        return {
            **served["allocation"],
            "capacity": capacity,
            "release_id": chosen["id"],
            "requested_run_id": run_id,
            "version": _label(chosen),
            "served_run_id": chosen["id"],
            "revision_count": len(chain),
            "default_order": [row["id"] for row in _ordered(chain)],
            "versions": versions,
            "impact": handoff.impact(
                latest["report"]["artifact"]["records"], original["report"]["artifact"]["records"],
            ),
        }


def history(run_id, capacity):
    """Both approved plans, in reading order, each returning in full."""
    with pool.connection() as conn:
        if runs.retrieve(conn, run_id) is None:
            raise Problem(404, "run_missing", "Run was not found.")
        _require_approved(conn, run_id)
        chain = _approved_chain(conn, run_id)
        versions = [
            _version(row, capacity, reviews.retrieve(conn, row["id"]), with_artifact=True)
            for row in chain
        ]
        ordered = _ordered(chain)
        by_id = {item["run_id"]: item for item in versions}
        return {
            "requested_run_id": run_id,
            "served_run_id": ordered[0]["id"],
            "version": _label(ordered[0]),
            "versions": [by_id[row["id"]] for row in ordered],
            "impact": handoff.impact(
                chain[-1]["report"]["artifact"]["records"], chain[0]["report"]["artifact"]["records"],
            ),
        }
