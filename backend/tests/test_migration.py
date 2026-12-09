"""Ticket-set identity used to validate a corrected batch.

A corrected plan may change measurements but not which tickets are in the
batch.  The signature therefore hashes only the sorted ticket identifiers.
It is derived from the stored rows at runtime, so it is independent of when
the batch was written and of PostgreSQL's collation.
"""

import hashlib

from src.domain.fixture import sample_rows
from src.models.datasets import ticket_signature


def reference(rows):
    joined = "\n".join(sorted(ticket["id"] for ticket in rows))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def test_signature_is_content_only_and_stable():
    rows = sample_rows()
    assert ticket_signature(rows) == reference(rows)
    assert ticket_signature(rows) == ticket_signature([dict(row, due_hours=0) for row in rows])


def test_signature_ignores_measurements_and_row_order():
    rows = [dict(row) for row in sample_rows()]
    reordered = list(reversed(rows))
    for row in reordered:
        row["lateral_mm"] = 9.9
        row["bench_minutes"] = 42.0
    assert ticket_signature(rows) == ticket_signature(reordered)


def test_different_ticket_set_changes_signature():
    rows = [dict(row) for row in sample_rows()]
    changed = [dict(row) for row in rows]
    changed[0]["id"] = "wheel-renumbered"
    assert ticket_signature(rows) != ticket_signature(changed)
