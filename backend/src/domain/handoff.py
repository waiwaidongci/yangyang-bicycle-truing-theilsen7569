"""Make a reservation shortlist for the shop's two kinds of truing stand.

The plan must be reproducible when only ticket numbers change.  Selection is
therefore driven by identity-free keys.  A ticket id is never used, so a
migrated batch selects exactly the same tickets, reserves the same minutes and
counts the same stands as the pre-migration batch.

Promise-versus-risk for corrections: a re-measured wheel whose corrected
reservation needs more stand time (or a wheel that newly needs a physical
recheck) is dispatched from the corrected plan even when the original plan
number is looked up.  A correction that does not add bench risk leaves the
original hand-off promise in front.
"""

from collections import Counter


def _selection_key(row):
    """Identity-free ordering key for the hand-off shortlist.

    Every field here is derived from the ticket's measurements or its
    published estimate.  Two records that tie on all of them are
    interchangeable: either one lands in the same stand type with the same
    reserved minutes, so the totals cannot change.
    """
    return (
        row["due_hours"],
        row["reservation_minutes"],
        row["predicted_bench_minutes"],
        row["bench_kind"],
        bool(row["review"]),
    )


def plan(records, capacity: int) -> dict:
    routine = sorted(
        (row for row in records if not row["review"]),
        key=_selection_key,
    )
    items = routine[:capacity]
    counts = Counter(row["bench_kind"] for row in items)
    return {
        "capacity_unit": "wheel_reservations",
        "items": items,
        "bench_type_counts": dict(sorted(counts.items())),
        "reserved_minutes": sum(row["reservation_minutes"] for row in items),
        "deferred_due_to_capacity": len(routine) - len(items),
        "measurement_recheck_ids": sorted(row["id"] for row in records if row["review"]),
    }


def _bench_types(records):
    return dict(sorted(Counter(row["bench_kind"] for row in records).items()))


def _minutes(records):
    return sum(row["reservation_minutes"] for row in records)


def impact(records, previous_records):
    """Summarise how a re-measured batch changes the published reservation set.

    ``reservation_minutes_delta`` compares the complete reserved set, while
    ``changed_tickets`` names each ticket whose reservation or due time moved.
    """
    current = {row["id"]: row for row in records}
    before = {row["id"]: row for row in previous_records}
    changed = []
    for ticket_id in sorted(set(current) & set(before)):
        old, new = before[ticket_id], current[ticket_id]
        if old["reservation_minutes"] != new["reservation_minutes"] or old["due_hours"] != new["due_hours"]:
            changed.append({
                "id": ticket_id,
                "previous_reservation_minutes": old["reservation_minutes"],
                "reservation_minutes": new["reservation_minutes"],
                "reservation_delta_minutes": new["reservation_minutes"] - old["reservation_minutes"],
                "due_hours": new["due_hours"],
                "review": bool(new["review"]),
            })
    previous_rechecks = {row["id"] for row in previous_records if row["review"]}
    current_rechecks = {row["id"] for row in records if row["review"]}
    return {
        "changed_tickets": changed,
        "added_ticket_ids": sorted(set(current) - set(before)),
        "removed_ticket_ids": sorted(set(before) - set(current)),
        "added_recheck_ids": sorted(current_rechecks - previous_rechecks),
        "resolved_recheck_ids": sorted(previous_rechecks - current_rechecks),
        "reservation_minutes_delta": _minutes(records) - _minutes(previous_records),
        "bench_type_counts": _bench_types(records),
        "previous_bench_type_counts": _bench_types(previous_records),
    }


def adds_bench_risk(records, previous_records) -> bool:
    """True when the corrected plan needs more stand time or a new recheck.

    A genuine re-measure that lengthens a wheel must not be under-reserved, so
    it outranks the original promise.  A correction that resolves a recheck
    while shortening the reserved total adds nothing to bench risk.
    """
    difference = impact(records, previous_records)
    if difference["reservation_minutes_delta"] > 0:
        return True
    if difference["removed_ticket_ids"]:
        return True
    return bool(difference["added_recheck_ids"])


def default_version(records, previous_records) -> str:
    """Pick the plan a bare lookup of the original plan number serves.

    ``revision`` when the correction adds bench risk, ``original`` otherwise.
    Both versions remain individually readable in either case.
    """
    return "revision" if adds_bench_risk(records, previous_records) else "original"
