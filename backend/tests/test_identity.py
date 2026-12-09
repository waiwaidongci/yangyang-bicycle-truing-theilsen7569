"""Invariance of the truing estimate and the band hand-off.

The acceptance case is a migration that changes every ticket number but no
reading, completion minute or hand-off time.  Before and after migration the
batch must reserve the same minutes and the same number of stands.
"""

import pytest

from src.domain import algorithm, handoff
from src.domain.contract import Parameters
from src.domain.fixture import sample_rows


def evaluate(rows):
    return algorithm.evaluate(rows, Parameters())


def plan(rows, capacity):
    result = evaluate(rows)
    return result, handoff.plan(result["records"], capacity)


def invert(rows, renumber):
    """Apply a ticket renumbering and return a mapping back to old ids."""
    renumbered = [dict(row, id=renumber(row["id"])) for row in rows]
    return renumbered, renumber


def per_ticket(result):
    return {record["id"]: record["reservation_minutes"] for record in result["records"]}


CASES = [
    ("prefix", lambda old: f"migrated-{old}", lambda new: new[len("migrated-"):]),
    (
        "reversed-suffix",
        lambda old: "wheel-" + str(1000 - int(old.split("-")[1])).zfill(3),
        lambda new: "wheel-" + str(1000 - int(new.split("-")[1])).zfill(3),
    ),
    ("next-series", lambda old: "W6/" + str(int(old.split("-")[1]) + 500), lambda new: "wheel-" + str(int(new.split("/")[1]) - 500).zfill(3)),
]


@pytest.mark.parametrize("name,renumber,back", CASES, ids=[case[0] for case in CASES])
def test_renumbering_keeps_every_reservation(name, renumber, back):
    rows = sample_rows()
    original = evaluate(rows)
    migrated, _ = invert(rows, renumber)
    after = evaluate(migrated)

    assert after["metrics"] == original["metrics"]
    assert after["diagnostics"]["positive_residual_margin_minutes"] == original["diagnostics"]["positive_residual_margin_minutes"]

    before = per_ticket(original)
    now = per_ticket(after)
    assert {back(ticket): minutes for ticket, minutes in now.items()} == before


@pytest.mark.parametrize("capacity", [0, 5, 10, 30, 500])
@pytest.mark.parametrize("name,renumber,back", CASES, ids=[case[0] for case in CASES])
def test_renumbering_keeps_reserved_minutes_and_bench_counts(name, renumber, back, capacity):
    rows = sample_rows()
    before_result = evaluate(rows)
    before = handoff.plan(before_result["records"], capacity)

    migrated, _ = invert(rows, renumber)
    after_result = evaluate(migrated)
    after = handoff.plan(after_result["records"], capacity)

    assert after["reserved_minutes"] == before["reserved_minutes"]
    assert after["bench_type_counts"] == before["bench_type_counts"]
    assert after["deferred_due_to_capacity"] == before["deferred_due_to_capacity"]
    assert len(after["items"]) == len(before["items"])
    assert sorted(back(ticket) for ticket in after["measurement_recheck_ids"]) == before["measurement_recheck_ids"]


@pytest.mark.parametrize("capacity", [5, 30])
def test_due_time_changes_do_not_move_estimates(capacity):
    rows = sample_rows()
    reworked = [dict(row) for row in rows]
    for row in reworked:
        row["due_hours"] = round((row["due_hours"] + 13.5) % 96, 2)

    before = evaluate(rows)
    after = evaluate(reworked)
    assert per_ticket(after) == per_ticket(before)
    assert after["diagnostics"]["positive_residual_margin_minutes"] == before["diagnostics"]["positive_residual_margin_minutes"]


def test_remeasured_ticket_flows_into_the_new_plan():
    rows = sample_rows()
    original = evaluate(rows)
    corrected = [dict(row) for row in rows]
    for row in corrected:
        if row["id"] == "wheel-153":
            row["lateral_mm"] = 5.9
            row["radial_mm"] = 2.0
            row["tension_cv_pct"] = 20.0

    result = evaluate(corrected)
    changed = handoff.impact(result["records"], original["records"])
    ticket = next(item for item in changed["changed_tickets"] if item["id"] == "wheel-153")

    assert ticket["previous_reservation_minutes"] == 65
    assert ticket["reservation_minutes"] == 55
    assert ticket["reservation_delta_minutes"] < 0
    assert set(changed["added_ticket_ids"]) == set()
    assert set(changed["removed_ticket_ids"]) == set()
    assert handoff.default_version(result["records"], original["records"]) == "original"


def test_in_range_lengthening_serves_the_corrected_plan_by_default():
    rows = sample_rows()
    original = evaluate(rows)
    corrected = [dict(row) for row in rows]
    for row in corrected:
        if row["id"] == "wheel-151":
            row["lateral_mm"] = 4.0
            row["radial_mm"] = 4.0
            row["tension_cv_pct"] = 35.0

    result = evaluate(corrected)
    impact = handoff.impact(result["records"], original["records"])
    assert impact["reservation_minutes_delta"] > 0
    assert handoff.default_version(result["records"], original["records"]) == "revision"
    # It stays in the reserved shortlist because the readings remain inside
    # the historical training range.
    rechecked = {record["id"] for record in result["records"] if record["review"]}
    assert "wheel-151" not in rechecked


def test_new_out_of_range_remeasure_adds_a_recheck_and_outranks_promise():
    rows = sample_rows()
    original = evaluate(rows)
    corrected = [dict(row) for row in rows]
    for row in corrected:
        if row["id"] == "wheel-151":
            row["lateral_mm"] = 7.2

    result = evaluate(corrected)
    impact = handoff.impact(result["records"], original["records"])
    assert impact["added_recheck_ids"] == ["wheel-151"]
    assert handoff.default_version(result["records"], original["records"]) == "revision"


def test_resolving_a_recheck_does_not_override_the_original_promise():
    rows = sample_rows()
    original = evaluate(rows)
    corrected = [dict(row) for row in rows]
    for row in corrected:
        if row["id"] == "wheel-153":
            row["lateral_mm"] = 4.0
            row["radial_mm"] = 3.0
            row["tension_cv_pct"] = 20.0

    result = evaluate(corrected)
    impact = handoff.impact(result["records"], original["records"])
    assert impact["resolved_recheck_ids"] == ["wheel-153"]
    assert impact["reservation_minutes_delta"] < 0
    assert handoff.default_version(result["records"], original["records"]) == "original"


def test_demo_still_identifies_two_rechecks():
    result = evaluate(sample_rows())
    assert sorted(record["id"] for record in result["records"] if record["review"]) == ["wheel-153", "wheel-161"]
    assert result["metrics"]["holdout_bench_mae_min"] <= 8
