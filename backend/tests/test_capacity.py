"""Capacity requirement: 4,500 readings plus 500 pending tickets in under 2 s."""

from time import perf_counter

import numpy as np
import pytest

from src.domain import algorithm, handoff
from src.domain.contract import Parameters


def large_batch(seed=7):
    rng = np.random.default_rng(seed)
    rows = []
    for index in range(4500):
        lateral = float(rng.uniform(0.5, 5.4))
        radial = float(rng.uniform(0.4, 4.8))
        tension = float(rng.uniform(5, 38))
        deep = int(rng.integers(0, 2))
        rows.append({
            "id": f"obs-{index:04d}",
            "lateral_mm": round(lateral, 2),
            "radial_mm": round(radial, 2),
            "tension_cv_pct": round(tension, 1),
            "deep_rim": deep,
            "due_hours": round(float(rng.uniform(0.5, 36)), 1),
            "bench_minutes": round(5 + 4.8 * lateral + 2.5 * radial + 0.46 * tension + 5.5 * deep
                                   + float(rng.normal(0, 2.1)), 2),
            "observed": 1,
        })
    for index in range(500):
        lateral = float(rng.uniform(0.5, 5.4))
        radial = float(rng.uniform(0.4, 4.8))
        tension = float(rng.uniform(5, 38))
        deep = int(rng.integers(0, 2))
        rows.append({
            "id": f"pend-{index:04d}",
            "lateral_mm": round(lateral, 2),
            "radial_mm": round(radial, 2),
            "tension_cv_pct": round(tension, 1),
            "deep_rim": deep,
            "due_hours": round(float(rng.uniform(0.5, 36)), 1),
            "bench_minutes": 0.0,
            "observed": 0,
        })
    return rows


def test_large_batch_plan_returns_within_two_seconds():
    rows = large_batch()
    started = perf_counter()
    result = algorithm.evaluate(rows, Parameters())
    plan = handoff.plan(result["records"], 500)
    elapsed = perf_counter() - started

    assert len(result["records"]) == 500
    assert len(plan["items"]) <= 500
    assert elapsed < 2.0, f"reservation plan took {elapsed:.3f}s"


def test_large_batch_renumbering_is_still_identical():
    rows = large_batch()
    original = algorithm.evaluate(rows, Parameters())
    migrated = [dict(row, id=f"W6-{row['id']}") for row in rows]
    after = algorithm.evaluate(migrated, Parameters())

    before = {record["id"]: record["reservation_minutes"] for record in original["records"]}
    now = {record["id"].replace("W6-", ""): record["reservation_minutes"] for record in after["records"]}
    assert now == before
    assert handoff.plan(after["records"], 500)["reserved_minutes"] == handoff.plan(original["records"], 500)["reserved_minutes"]


@pytest.mark.parametrize("capacity", [0, 50, 500])
def test_capacity_zero_keeps_recheck_ids_and_demand(capacity):
    rows = large_batch()
    result = algorithm.evaluate(rows, Parameters())
    plan = handoff.plan(result["records"], capacity)
    if capacity == 0:
        assert plan["items"] == []
        assert plan["reserved_minutes"] == 0
        assert plan["bench_type_counts"] == {}
        assert plan["deferred_due_to_capacity"] == sum(1 for record in result["records"] if not record["review"])
