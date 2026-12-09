"""Estimate truing time from intake measurements with a robust linear model.

The calculation must not depend on ticket identifiers or input row order.  A
migration that only renumbers tickets has to reproduce exactly the same
model, residual margin, reservations and bench counts as the original batch.
Rows are therefore ordered by their measured content (never by ``id``) and the
hold-out split is derived from a hash of that content.
"""

import hashlib
import struct

import numpy as np
from sklearn.linear_model import TheilSenRegressor
from sklearn.preprocessing import StandardScaler

from src.domain.numeric import matrix, number


INPUTS = ("lateral_mm", "radial_mm", "tension_cv_pct", "deep_rim")
SPLIT_SEED = 641
HOLDOUT_FRACTION = 0.25

# Everything except the ticket identifier.  ``due_hours`` is deliberately not
# part of the model key: it only orders the hand-off, it never feeds the fit.
CONTENT_FIELDS = INPUTS + ("bench_minutes", "observed")


def _content_key(row):
    return tuple(float(row[field]) for field in CONTENT_FIELDS)


def _content_digest(row):
    packed = struct.pack(
        "<" + "d" * len(CONTENT_FIELDS),
        *(float(row[field]) for field in CONTENT_FIELDS),
    )
    return hashlib.sha256(packed).digest()


def _ordered(rows):
    """Content-stable order with an interchange-only identifier tie-break."""
    return sorted(rows, key=lambda row: (_content_key(row), str(row["id"])))


def _split(known):
    """Deterministic 75/25 split driven by content, not ticket numbering."""
    ranked = sorted(known, key=lambda row: (_content_digest(row), _content_key(row), str(row["id"])))
    # Ceiling matches scikit-learn's default sizing for a 0.25 test fraction
    # (38 of 150 completed tickets in the demo batch).
    holdout_count = min(max(1, int(np.ceil(HOLDOUT_FRACTION * len(ranked)))), len(ranked) - 1)
    return ranked[: len(ranked) - holdout_count], ranked[len(ranked) - holdout_count :]


def predict(train_features, train_minutes, target_features):
    scale = StandardScaler().fit(train_features)
    model = TheilSenRegressor(random_state=SPLIT_SEED, max_subpopulation=1500, max_iter=600)
    model.fit(scale.transform(train_features), train_minutes)
    values = np.maximum(1.0, model.predict(scale.transform(target_features)))
    return values, model.coef_ / scale.scale_


def evaluate(rows, params):
    ordered = _ordered(rows)
    known = [row for row in ordered if row["observed"]]
    pending = [row for row in ordered if not row["observed"]]
    if len(known) < 30 or any(row["bench_minutes"] <= 0 for row in known):
        raise ValueError("Provide at least 30 completed truing tickets with positive bench minutes.")
    if any(row["bench_minutes"] != 0 for row in pending):
        raise ValueError("Pending tickets must use zero for bench_minutes.")
    train, holdout = _split(known)
    train_features = matrix(train, INPUTS)
    if np.count_nonzero(np.ptp(train_features, axis=0)) < 2:
        raise ValueError("Completed wheel geometry must vary across at least two measurements.")
    holdout_values, coefficients = predict(train_features, matrix(train, ("bench_minutes",)).ravel(), matrix(holdout, INPUTS))
    actual = matrix(holdout, ("bench_minutes",)).ravel()
    residual = actual - holdout_values
    margin = max(0.0, float(np.quantile(residual, params.prediction_quantile)))
    if pending:
        history = matrix(known, INPUTS)
        prediction, coefficients = predict(history, matrix(known, ("bench_minutes",)).ravel(), matrix(pending, INPUTS))
        candidates = pending
    else:
        history = train_features
        prediction = holdout_values
        candidates = holdout

    low, high = history.min(axis=0), history.max(axis=0)
    records = []
    for row, minutes, measured in zip(candidates, prediction, matrix(candidates, INPUTS)):
        outside = bool(np.any((measured < low) | (measured > high)))
        records.append({
            "id": row["id"],
            "predicted_bench_minutes": number(minutes),
            "reservation_minutes": int(np.ceil((minutes + margin) / 5) * 5),
            "due_hours": row["due_hours"],
            "bench_kind": "deep-rim-stand" if row["deep_rim"] else "standard-stand",
            "review": outside,
        })
    # Stable presentation: ticket ids are allowed to order the artifact, they
    # never take part in the arithmetic above.
    records.sort(key=lambda record: str(record["id"]))
    return {
        "metrics": {
            "holdout_bench_mae_min": number(np.mean(np.abs(residual))),
            "holdout_median_baseline_mae_min": number(np.mean(np.abs(actual - np.median([row["bench_minutes"] for row in train])))),
            "holdout_margin_coverage": number(np.mean(residual <= margin)),
        },
        "diagnostics": {
            "release_source": "pending" if pending else "held-out-replay",
            "holdout_rows": len(holdout),
            "positive_residual_margin_minutes": number(margin),
            "residual_quantile": params.prediction_quantile,
            "coefficients_minutes_per_input_unit": dict(zip(INPUTS, map(number, coefficients))),
        },
        "records": records,
    }
