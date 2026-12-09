from uuid import uuid4

from psycopg.types.json import Jsonb


SUMMARY = "id, dataset_id, parameters, state, attempts, created_at, finished_at, failure, supersedes_run_id, root_run_id, revision"


def enqueue(conn, data, actor, key):
    """Queue a run, or return the row an identical request already produced.

    Returns ``(row, created)``.  ``row is None`` means the request conflicts
    with an existing chain entry (a different correction already queued).
    """
    if key is not None:
        branch = conn.execute(
            "SELECT id FROM runs WHERE created_by=%s AND request_key=%s", (actor, key),
        ).fetchone()
        if branch is not None:
            return _summary_row(conn, branch["id"]), False

    supersedes = None
    parent = None
    if data.supersedes_run_id is not None:
        parent = conn.execute("SELECT * FROM runs WHERE id=%s", (data.supersedes_run_id,)).fetchone()
        if parent is None or parent["created_by"] != actor:
            return None, False
        child = conn.execute(
            "SELECT id FROM runs WHERE supersedes_run_id=%s", (parent["id"],),
        ).fetchone()
        if child is not None:
            branch = _summary_row(conn, child["id"])
            if (
                branch["dataset_id"] == data.dataset_id
                and branch["parameters"] == data.parameters.model_dump()
            ):
                return branch, False
            return None, False
        supersedes = parent["id"]

    params = Jsonb(data.parameters.model_dump())
    run_id = uuid4()
    root_run_id = parent["root_run_id"] if parent else run_id
    created = conn.execute(
        f"""INSERT INTO runs(id,dataset_id,parameters,created_by,request_key,supersedes_run_id,root_run_id,revision)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(created_by,request_key) DO NOTHING RETURNING {SUMMARY}""",
        (
            run_id, data.dataset_id, params, actor, key,
            supersedes,
            root_run_id,
            (parent["revision"] + 1) if parent else 1,
        ),
    ).fetchone()
    if created:
        return created, True
    remaining = conn.execute(
        "SELECT id FROM runs WHERE created_by=%s AND request_key=%s", (actor, key),
    ).fetchone()
    return _summary_row(conn, remaining["id"]), False


def _summary_row(conn, run_id):
    return conn.execute(f"SELECT {SUMMARY} FROM runs WHERE id=%s", (run_id,)).fetchone()


def retrieve(conn, run_id, lock=False):
    statement = "SELECT * FROM runs WHERE id=%s FOR UPDATE" if lock else "SELECT * FROM runs WHERE id=%s"
    return conn.execute(statement, (run_id,)).fetchone()


def claim(conn):
    job = conn.execute(
        """WITH candidate AS (
            SELECT id FROM runs
            WHERE state='queued' OR (state='running' AND lease_until<now() AND attempts<3)
            ORDER BY created_at,id FOR UPDATE SKIP LOCKED LIMIT 1
        ) UPDATE runs r SET state='running', attempts=r.attempts+1, claim_token=%s,
            lease_until=now()+interval '3 minutes'
        FROM candidate c WHERE r.id=c.id RETURNING r.*""", (uuid4(),),
    ).fetchone()
    if job is None:
        conn.execute(
            """UPDATE runs SET state='failed', failure='Worker lease expired three times.',
            finished_at=now(), claim_token=NULL, lease_until=NULL
            WHERE state='running' AND lease_until<now() AND attempts>=3"""
        )
    return job


def finish(conn, run_id, claim_token, report, failure):
    state = "failed" if failure else "succeeded"
    payload = Jsonb(report) if report is not None else None
    return conn.execute(
        """UPDATE runs SET state=%s, report=%s, failure=%s, finished_at=now(),
        lease_until=NULL, claim_token=NULL WHERE id=%s AND claim_token=%s AND state='running' RETURNING id""",
        (state, payload, failure, run_id, claim_token),
    ).fetchone()


def latest(conn, state, limit, offset):
    if state is None:
        query = f"SELECT {SUMMARY} FROM runs"
        args = ()
    else:
        query = f"SELECT {SUMMARY} FROM runs WHERE state=%s"
        args = (state,)
    return conn.execute(query + " ORDER BY created_at DESC,id DESC LIMIT %s OFFSET %s", (*args, limit, offset)).fetchall()


def chain_records(conn, run_id):
    """Every run in the chain, oldest first, with its saved report."""
    root = conn.execute("SELECT root_run_id FROM runs WHERE id=%s", (run_id,)).fetchone()
    if root is None:
        return []
    return conn.execute(
        "SELECT * FROM runs WHERE root_run_id=%s ORDER BY revision, created_at, id", (root["root_run_id"],),
    ).fetchall()
