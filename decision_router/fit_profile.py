"""Fit a calibration profile from locally labelled first judgments. Sends nothing.

The input rows are chronological ``[score, correct]`` pairs, where ``score`` is
the raw strength the router would compare with its threshold before a profile
is applied. The last part of the sequence is held out in time order. Beta,
Platt, temperature and isotonic candidates are fitted on the earlier rows,
converted to the binned profile format the settings already accept, and scored
on the held-out rows. A candidate is applied only when it improves both
log-loss and Brier score over leaving the raw score unchanged; the selected
method is then refitted on every row.

The parametric forms and the selection discipline follow the calibration
patterns in scikit-learn (BSD-3-Clause) and betacal (MIT), and the net-benefit
reporting follows decision-curve analysis as implemented by dcurves
(Apache-2.0). No code or dependency is taken from those projects; every fit
below is a small standard-library reimplementation.
"""

import argparse
import hashlib
import json
import math
from pathlib import Path
import time

from . import calibration
from .providers import DECISION_MODELS, GEMINI, JEV, PPLX, WIZ


SCHEMA = "avdr.calibration-profile/1"
VENN_ABERS_SCHEMA = "avdr.venn-abers/1"
MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_PAIRS = 20000
MIN_PAIRS = 40
MIN_TRAIN = 20
MIN_VALIDATION = 10
MIN_CLASS_TOTAL = 5
MIN_CLASS_TRAIN = 3
MIN_CLASS_VALIDATION = 2
PROFILE_BINS = 64
_EPS = 1e-6
_METHODS = ("beta", "platt", "temperature", "isotonic")
_NET_BENEFIT_THRESHOLDS = (0.5, 0.6, 0.7, 0.8, 0.9, 0.95)


def _clip_probability(value: float) -> float:
    return max(_EPS, min(1.0 - _EPS, float(value)))


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-min(value, 700.0)))
    exp_value = math.exp(max(value, -700.0))
    return exp_value / (1.0 + exp_value)


def _logit(value: float) -> float:
    value = _clip_probability(value)
    return math.log(value / (1.0 - value))


def validate_pairs(pairs) -> list[tuple[float, int]]:
    """Return validated chronological ``(score, correct)`` rows or raise ValueError."""
    if not isinstance(pairs, (list, tuple)):
        raise ValueError("input must be a JSON list")
    rows = []
    for row in pairs:
        if isinstance(row, dict) and set(row) == {"score", "correct"}:
            row = (row["score"], row["correct"])
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise ValueError("rows must be [score, correct] pairs")
        score, correct = row
        if type(score) not in (int, float) or not math.isfinite(score) or not 0.0 <= score <= 1.0:
            raise ValueError("scores must be numbers from 0 to 1")
        if type(correct) is bool:
            label = int(correct)
        elif type(correct) is int and correct in (0, 1):
            label = correct
        else:
            raise ValueError("labels must be true/false or 1/0")
        rows.append((float(score), label))
        if len(rows) > MAX_PAIRS:
            raise ValueError("too many rows")
    return rows


def data_sha256(rows: list[tuple[float, int]]) -> str:
    """Digest of the exact chronological rows used for selection and refitting."""
    payload = json.dumps([[score, label] for score, label in rows],
                         ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def _params_from_vector(method: str, vector: list[float]) -> dict:
    if method == "beta":
        return {"a": math.exp(vector[0]), "b": math.exp(vector[1]), "c": vector[2]}
    if method == "platt":
        return {"a": math.exp(vector[0]), "b": vector[1]}
    if method == "temperature":
        return {"temperature": math.exp(vector[0])}
    raise ValueError("unknown parametric calibration method")


def _predict_params(method: str, params: dict, score: float) -> float:
    clipped = _clip_probability(score)
    if method == "beta":
        value = (params["a"] * math.log(clipped)
                 - params["b"] * math.log1p(-clipped) + params["c"])
    elif method == "platt":
        value = params["a"] * _logit(clipped) + params["b"]
    elif method == "temperature":
        value = _logit(clipped) / params["temperature"]
    else:
        raise ValueError("unknown parametric calibration method")
    return _clip_probability(_sigmoid(value))


def _objective(method: str, rows: list[tuple[float, int]], vector: list[float]) -> float:
    # Keep the search in a range where the binned profile remains meaningful.
    # The quadratic penalty is part of the objective, so Nelder-Mead sees a
    # smooth wall rather than a clipped plateau.
    penalty = 0.0
    bounded = []
    for index, value in enumerate(vector):
        low, high = (-6.0, 6.0) if index < len(vector) - (1 if method in ("beta", "platt") else 0) else (-12.0, 12.0)
        if value < low:
            penalty += 100.0 * (low - value) ** 2
        elif value > high:
            penalty += 100.0 * (value - high) ** 2
        bounded.append(max(low, min(high, value)))
    params = _params_from_vector(method, bounded)
    total = 0.0
    for score, label in rows:
        predicted = _predict_params(method, params, score)
        total -= label * math.log(predicted) + (1 - label) * math.log1p(-predicted)
    # A negligible ridge only breaks exact ties toward the identity map.
    total += 1e-8 * math.fsum(value * value for value in bounded)
    return total / len(rows) + penalty


def _nelder_mead(function, start: list[float], *, step: float = 0.35,
                 max_iterations: int = 600) -> list[float]:
    """Small deterministic Nelder-Mead search; no randomness and no dependency."""
    dimension = len(start)
    simplex = [list(start)]
    for index in range(dimension):
        point = list(start)
        point[index] += step
        simplex.append(point)
    values = [function(point) for point in simplex]
    for _ in range(max_iterations):
        order = sorted(range(dimension + 1), key=lambda index: values[index])
        simplex = [simplex[index] for index in order]
        values = [values[index] for index in order]
        spread = max(abs(values[index] - values[0]) for index in range(1, dimension + 1))
        size = max(abs(simplex[index][axis] - simplex[0][axis])
                   for index in range(1, dimension + 1) for axis in range(dimension))
        if spread < 1e-12 and size < 1e-8:
            break
        centroid = [math.fsum(simplex[index][axis] for index in range(dimension)) / dimension
                    for axis in range(dimension)]
        worst = simplex[-1]
        reflected = [centroid[axis] + (centroid[axis] - worst[axis]) for axis in range(dimension)]
        reflected_value = function(reflected)
        if reflected_value < values[0]:
            expanded = [centroid[axis] + 2.0 * (reflected[axis] - centroid[axis])
                        for axis in range(dimension)]
            expanded_value = function(expanded)
            if expanded_value < reflected_value:
                simplex[-1], values[-1] = expanded, expanded_value
            else:
                simplex[-1], values[-1] = reflected, reflected_value
            continue
        if reflected_value < values[-2]:
            simplex[-1], values[-1] = reflected, reflected_value
            continue
        if reflected_value < values[-1]:
            contracted = [centroid[axis] + 0.5 * (reflected[axis] - centroid[axis])
                          for axis in range(dimension)]
        else:
            contracted = [centroid[axis] - 0.5 * (centroid[axis] - worst[axis])
                          for axis in range(dimension)]
        contracted_value = function(contracted)
        if contracted_value < min(reflected_value, values[-1]):
            simplex[-1], values[-1] = contracted, contracted_value
            continue
        best = simplex[0]
        for index in range(1, dimension + 1):
            simplex[index] = [best[axis] + 0.5 * (simplex[index][axis] - best[axis])
                              for axis in range(dimension)]
            values[index] = function(simplex[index])
    best_index = min(range(dimension + 1), key=lambda index: values[index])
    return simplex[best_index]


def _fit_parametric(method: str, rows: list[tuple[float, int]]) -> dict:
    starts = {
        "beta": [0.0, 0.0, 0.0],
        "platt": [0.0, 0.0],
        "temperature": [0.0],
    }
    vector = _nelder_mead(lambda point: _objective(method, rows, point), starts[method])
    # Re-apply the same bounds used by the objective before reporting params.
    bounded = []
    for index, value in enumerate(vector):
        low, high = (-6.0, 6.0) if index < len(vector) - (1 if method in ("beta", "platt") else 0) else (-12.0, 12.0)
        bounded.append(max(low, min(high, value)))
    return _params_from_vector(method, bounded)


def _bins_from_predictor(predict) -> list[dict]:
    bins = []
    previous_p = 0.0
    for index in range(1, PROFILE_BINS + 1):
        max_x = index / PROFILE_BINS
        midpoint = (index - 0.5) / PROFILE_BINS
        p = max(previous_p, _clip_probability(predict(midpoint)))
        previous_p = p
        bins.append({"max_x": round(max_x, 6), "p": round(p, 6)})
    return bins


def recency_weights(count: int, half_life_rows: float) -> list[float]:
    """Exponential age discount over chronological rows (v0.18.1).

    The newest row weighs 1 and a row `half_life_rows` older weighs 0.5.
    Older evidence is discounted, never deleted, so a taste or model drift
    is absorbed by reweighting rather than by dropping history.
    """
    if type(half_life_rows) not in (int, float) or not math.isfinite(half_life_rows) \
            or half_life_rows <= 0:
        raise ValueError("recency half-life must be a finite number above 0")
    return [0.5 ** ((count - 1 - index) / float(half_life_rows)) for index in range(count)]


def _fit_candidate(method: str, rows: list[tuple[float, int]],
                   recency_half_life_rows: float | None = None) -> tuple[dict, list[dict]]:
    if method in ("isotonic", "isotonic_recency"):
        weights = (recency_weights(len(rows), recency_half_life_rows)
                   if method == "isotonic_recency" else None)
        bins = calibration.fit_isotonic(
            [(score, float(label)) for score, label in rows], weights=weights)
        # fit_isotonic can return p exactly 0 or 1. Clip only for scoring and
        # for the emitted profile so log-loss stays finite and monotone.
        clipped = []
        previous_p = 0.0
        for entry in bins:
            p = max(previous_p, _clip_probability(entry["p"]))
            previous_p = p
            clipped.append({"max_x": entry["max_x"], "p": round(p, 6)})
        params = {"bins": len(clipped)}
        if method == "isotonic_recency":
            params["recency_half_life_rows"] = float(recency_half_life_rows)
        return params, clipped
    params = _fit_parametric(method, rows)
    bins = _bins_from_predictor(lambda score: _predict_params(method, params, score))
    return {key: round(value, 8) for key, value in params.items()}, bins


def _metrics(predictions: list[float], labels: list[int]) -> dict:
    count = len(labels)
    log_loss = -math.fsum(
        label * math.log(_clip_probability(predicted))
        + (1 - label) * math.log1p(-_clip_probability(predicted))
        for predicted, label in zip(predictions, labels)
    ) / count
    brier = math.fsum((predicted - label) ** 2
                      for predicted, label in zip(predictions, labels)) / count
    return {
        "log_loss": round(log_loss, 8),
        "brier": round(brier, 8),
        "ece": round(calibration.expected_calibration_error(
            list(zip(predictions, labels)), bins=10), 8),
    }


def brier_decomposition(predictions: list[float], labels: list[int]) -> dict:
    """Murphy decomposition grouped by each distinct forecast value.

    With groups formed by the forecast itself, the identity
    ``brier = reliability - resolution + uncertainty`` holds exactly up to
    floating-point rounding. Lower reliability is better; higher resolution
    is better; uncertainty depends only on the label base rate.
    """
    if not predictions or len(predictions) != len(labels):
        raise ValueError("predictions and labels must have the same non-zero length")
    groups: dict[float, list[int]] = {}
    for predicted, label in zip(predictions, labels):
        if type(predicted) not in (int, float) or not math.isfinite(predicted) \
                or not 0.0 <= predicted <= 1.0:
            raise ValueError("predictions must be numbers from 0 to 1")
        if type(label) is bool:
            label = int(label)
        if type(label) is not int or label not in (0, 1):
            raise ValueError("labels must be true/false or 1/0")
        groups.setdefault(float(predicted), []).append(label)
    count = len(labels)
    base_rate = math.fsum(labels) / count
    reliability = 0.0
    resolution = 0.0
    for forecast, outcomes in groups.items():
        observed = math.fsum(outcomes) / len(outcomes)
        weight = len(outcomes) / count
        reliability += weight * (forecast - observed) ** 2
        resolution += weight * (observed - base_rate) ** 2
    uncertainty = base_rate * (1.0 - base_rate)
    brier = math.fsum((predicted - label) ** 2
                      for predicted, label in zip(predictions, labels)) / count
    return {
        "brier": round(brier, 8),
        "reliability": round(reliability, 8),
        "resolution": round(resolution, 8),
        "uncertainty": round(uncertainty, 8),
        "base_rate": round(base_rate, 8),
        "groups": len(groups),
    }


def net_benefit(predictions: list[float], labels: list[int], threshold: float) -> dict:
    """Decision-curve net benefit of accepting without review at ``threshold``.

    A true positive is an accepted correct judgment and a false positive is an
    accepted wrong judgment. The exchange rate is ``threshold/(1-threshold)``:
    at 0.8 one accepted error offsets four accepted correct judgments.
    """
    if type(threshold) not in (int, float) or not math.isfinite(threshold) \
            or not 0.0 < threshold < 1.0:
        raise ValueError("threshold must be above 0 and below 1")
    if not predictions or len(predictions) != len(labels):
        raise ValueError("predictions and labels must have the same non-zero length")
    accepted = correct = wrong = 0
    for predicted, label in zip(predictions, labels):
        if type(predicted) not in (int, float) or not math.isfinite(predicted) \
                or not 0.0 <= predicted <= 1.0:
            raise ValueError("predictions must be numbers from 0 to 1")
        if type(label) is bool:
            label = int(label)
        if type(label) is not int or label not in (0, 1):
            raise ValueError("labels must be true/false or 1/0")
        if predicted >= threshold:
            accepted += 1
            correct += label
            wrong += 1 - label
    count = len(labels)
    exchange = threshold / (1.0 - threshold)
    all_correct = math.fsum(labels)
    all_wrong = count - all_correct
    return {
        "threshold": round(float(threshold), 6),
        "net_benefit": round(correct / count - wrong / count * exchange, 8),
        "accept_all_net_benefit": round(all_correct / count - all_wrong / count * exchange, 8),
        "accept_none_net_benefit": 0.0,
        "coverage": round(accepted / count, 8),
        "accepted": accepted,
        "accepted_correct": correct,
        "accepted_wrong": wrong,
        "accepted_error_rate": round(wrong / accepted, 8) if accepted else None,
        "review_rate": round(1.0 - accepted / count, 8),
    }


def stratified_metrics(predictions: list[float], labels: list[int], tiers: list[str], *,
                       threshold: float = calibration.DEFAULT_THRESHOLD) -> dict:
    """Per-familiarity-tier error rate, Brier, ECE and net benefit (BioQ potency_model convention).

    Counts and sums across tiers add up to the totals: the sum of tier `n` is
    `totals.n`, the sum of tier `errors` is `totals.errors`, and the sum of tier
    `brier_sum` equals `totals.brier_sum` (so the weighted mean Brier matches).
    """
    if not predictions or len(predictions) != len(labels) or len(predictions) != len(tiers):
        raise ValueError("predictions, labels and tiers must have the same non-zero length")
    if type(threshold) not in (int, float) or not math.isfinite(threshold) \
            or not 0.0 < threshold < 1.0:
        raise ValueError("threshold must be above 0 and below 1")
    grouped: dict[str, list[tuple[float, int]]] = {}
    for predicted, label, tier in zip(predictions, labels, tiers):
        if type(predicted) not in (int, float) or not math.isfinite(predicted) \
                or not 0.0 <= predicted <= 1.0:
            raise ValueError("predictions must be numbers from 0 to 1")
        if type(label) is bool:
            label = int(label)
        if type(label) is not int or label not in (0, 1):
            raise ValueError("labels must be true/false or 1/0")
        if not isinstance(tier, str) or not tier:
            raise ValueError("tiers must be non-empty strings")
        grouped.setdefault(tier, []).append((float(predicted), label))

    def summary(rows: list[tuple[float, int]]) -> dict:
        n = len(rows)
        preds = [p for p, _ in rows]
        labs = [y for _, y in rows]
        errors = sum(1 - y for y in labs)
        brier_sum = math.fsum((p - y) ** 2 for p, y in rows)
        return {
            "n": n,
            "errors": errors,
            "error_rate": round(errors / n, 8) if n else None,
            "brier_sum": round(brier_sum, 8),
            "brier": round(brier_sum / n, 8) if n else None,
            "ece": round(calibration.expected_calibration_error(list(zip(preds, labs)), bins=10), 8) if n else None,
            "net_benefit": net_benefit(preds, labs, float(threshold)) if n else None,
        }

    all_rows = [pair for rows in grouped.values() for pair in rows]
    return {
        "threshold": float(threshold),
        "tiers": {tier: summary(grouped[tier]) for tier in sorted(grouped)},
        "totals": summary(all_rows),
        "note": ("Per-tier counts and sums add up to the totals; ECE is computed within each tier's own rows "
                 "and is not additive."),
    }


def _venn_abers_profile(rows: list[tuple[float, int]]) -> list[dict]:
    """Venn-Abers intervals on a fixed 64-point score grid, in the settings profile shape."""
    grid = [round(index / PROFILE_BINS, 6) for index in range(1, PROFILE_BINS + 1)]
    intervals = venn_abers_intervals(rows, grid)
    return [{"max_x": entry["score"], "p0": round(entry["p0"], 6), "p1": round(entry["p1"], 6)}
            for entry in intervals]


def _pava_exact_with_virtual(sorted_grouped: list[tuple[float, float, float]],
                             query_x: float, virtual_y: float) -> float:
    """Exact Pool-Adjacent-Violators isotonic value at ``query_x`` with virtual label ``virtual_y``."""
    qx = round(max(0.0, min(1.0, float(query_x))), 6)
    blocks: list[list[float]] = []
    inserted = False

    def push(x_val: float, sum_y: float, count: float, has_query: bool) -> None:
        blocks.append([sum_y, count, 1.0 if has_query else 0.0])
        while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) >= (blocks[-1][0] / blocks[-1][1]):
            right = blocks.pop()
            left = blocks[-1]
            left[0] += right[0]
            left[1] += right[1]
            left[2] = 1.0 if (left[2] > 0.0 or right[2] > 0.0) else 0.0

    for x_val, sum_y, count in sorted_grouped:
        if not inserted and qx < x_val:
            push(qx, virtual_y, 1.0, True)
            inserted = True
        if not inserted and qx == x_val:
            push(x_val, sum_y + virtual_y, count + 1.0, True)
            inserted = True
        else:
            push(x_val, sum_y, count, False)
    if not inserted:
        push(qx, virtual_y, 1.0, True)
    for sum_y, count, has_query in blocks:
        if has_query > 0.0:
            return max(0.0, min(1.0, sum_y / count))
    return max(0.0, min(1.0, virtual_y))


def venn_abers_intervals(cal_rows: list[tuple[float, int]],
                         eval_scores: list[float]) -> list[dict]:
    """Inductive Venn-Abers prediction intervals [p0, p1] and regularized point p.

    Follows Vovk & Petej (UAI 2014, arXiv:1211.0025) and Vovk et al. (NeurIPS
    2015, arXiv:1511.00213), in the spirit of ip200/venn-abers (MIT) and
    ptocca/VennABERS (MIT). For each score ``x``, exact isotonic regression is
    fitted with virtual point ``(x, 0)`` to get ``p0`` and ``(x, 1)`` to get
    ``p1``, guaranteeing ``0 <= p0 <= p <= p1 <= 1`` where
    ``p = p1 / (1 - p0 + p1)``.
    """
    validated = validate_pairs(cal_rows)
    if not validated:
        raise ValueError("calibration rows must be non-empty")
    grouped: dict[float, list[float]] = {}
    for score, label in validated:
        x = round(max(0.0, min(1.0, float(score))), 6)
        entry = grouped.get(x)
        if entry is None:
            grouped[x] = [float(label), 1.0]
        else:
            entry[0] += float(label)
            entry[1] += 1.0
    sorted_grouped = [(x, vals[0], vals[1]) for x, vals in sorted(grouped.items())]
    cache: dict[float, tuple[float, float, float]] = {}
    out = []
    for raw_score in eval_scores:
        if type(raw_score) not in (int, float) or not math.isfinite(raw_score) or not 0.0 <= raw_score <= 1.0:
            raise ValueError("eval scores must be numbers from 0 to 1")
        qx = round(float(raw_score), 6)
        cached = cache.get(qx)
        if cached is None:
            p0 = _pava_exact_with_virtual(sorted_grouped, qx, 0.0)
            p1 = _pava_exact_with_virtual(sorted_grouped, qx, 1.0)
            if p1 < p0:
                p1 = p0
            p_reg = p1 / (1.0 - p0 + p1)
            cached = (p0, p1, p_reg)
            cache[qx] = cached
        p0, p1, p_reg = cached
        out.append({
            "score": qx,
            "p0": round(p0, 8),
            "p1": round(p1, 8),
            "p": round(p_reg, 8),
            "width": round(p1 - p0, 8),
        })
    return out


def venn_abers_summary(train: list[tuple[float, int]],
                       validation: list[tuple[float, int]]) -> dict:
    """Summarize inductive Venn-Abers intervals on held-out validation rows and fixed grid points."""
    if not validation:
        raise ValueError("validation rows must be non-empty")
    val_scores = [score for score, _ in validation]
    val_labels = [label for _, label in validation]
    intervals = venn_abers_intervals(train, val_scores)
    widths = sorted(entry["width"] for entry in intervals)
    p_regs = [entry["p"] for entry in intervals]
    n = len(widths)
    median_width = widths[n // 2] if n % 2 == 1 else 0.5 * (widths[n // 2 - 1] + widths[n // 2])
    grid = venn_abers_intervals(train, list(_NET_BENEFIT_THRESHOLDS))
    return {
        "schema": VENN_ABERS_SCHEMA,
        "calibration_rows": len(train),
        "validation_rows": len(validation),
        "mean_width": round(math.fsum(widths) / n, 8),
        "median_width": round(median_width, 8),
        "max_width": round(widths[-1], 8),
        "validation": _metrics(p_regs, val_labels),
        "grid": grid,
        "note": ("Inductive Venn-Abers multiprobability intervals [p0, p1] and regularized point "
                 "probability p = p1 / (1 - p0 + p1). Narrower intervals reflect denser local "
                 "calibration support."),
    }


def _class_counts(rows: list[tuple[float, int]]) -> tuple[int, int]:
    positives = sum(label for _, label in rows)
    return len(rows) - positives, positives


def fit_profile(pairs, *, model: str = JEV, validation_fraction: float = 0.3,
                threshold: float = calibration.DEFAULT_THRESHOLD, tiers=None,
                recency_half_life_rows: float | None = None,
                fitted_at: float | None = None) -> dict:
    """Select and refit a calibration profile from chronological labelled rows."""
    rows = validate_pairs(pairs)
    tier_rows = None
    if tiers is not None:
        if not isinstance(tiers, (list, tuple)) or len(tiers) != len(rows):
            raise ValueError("tiers must be a list with one tier name per row")
        if any(not isinstance(tier, str) or not tier for tier in tiers):
            raise ValueError("tiers must be non-empty strings")
        tier_rows = list(tiers)
    if type(validation_fraction) not in (int, float) or not math.isfinite(validation_fraction) \
            or not 0.2 <= validation_fraction <= 0.5:
        raise ValueError("validation fraction must be from 0.2 to 0.5")
    if type(threshold) not in (int, float) or not math.isfinite(threshold) \
            or not 0.0 < threshold < 1.0:
        raise ValueError("threshold must be above 0 and below 1")

    result = {
        "schema": SCHEMA,
        "accepted": False,
        "reason": None,
        "model": model,
        "samples": len(rows),
        "data_sha256": data_sha256(rows),
        "split": None,
        "identity_validation": None,
        "candidates": [],
        "selected": None,
        "profile": None,
        "apply": None,
        "note": ("Rows must be chronological and labelled independently of the router. "
                 "Validation metrics describe the selection-stage fit on earlier rows; "
                 "an accepted profile is refitted on all rows. Keep profile-fitting rows "
                 "apart from rows used to certify a threshold."),
    }
    if len(rows) < MIN_PAIRS:
        result["reason"] = "too_few_rows"
        return result
    negatives, positives = _class_counts(rows)
    if min(negatives, positives) < MIN_CLASS_TOTAL:
        result["reason"] = "too_few_rows_in_a_class"
        return result

    validation_count = max(MIN_VALIDATION, math.ceil(len(rows) * float(validation_fraction)))
    validation_count = min(validation_count, len(rows) - MIN_TRAIN)
    train = rows[:-validation_count]
    validation = rows[-validation_count:]
    train_negatives, train_positives = _class_counts(train)
    validation_negatives, validation_positives = _class_counts(validation)
    result["split"] = {
        "train": len(train),
        "validation": len(validation),
        "train_correct": train_positives,
        "train_wrong": train_negatives,
        "validation_correct": validation_positives,
        "validation_wrong": validation_negatives,
        "validation_fraction": round(len(validation) / len(rows), 8),
        "order": "chronological_last_rows_held_out",
    }
    if min(train_negatives, train_positives) < MIN_CLASS_TRAIN \
            or min(validation_negatives, validation_positives) < MIN_CLASS_VALIDATION:
        result["reason"] = "class_too_rare_in_split"
        return result

    validation_labels = [label for _, label in validation]
    identity_predictions = [score for score, _ in validation]
    identity_metrics = _metrics(identity_predictions, validation_labels)
    result["identity_validation"] = {
        **identity_metrics,
        "brier_decomposition": brier_decomposition(identity_predictions, validation_labels),
        "net_benefit": net_benefit(identity_predictions, validation_labels, float(threshold)),
    }
    result["venn_abers"] = venn_abers_summary(train, validation)

    methods = _METHODS + (("isotonic_recency",) if recency_half_life_rows is not None else ())
    fitted = {}
    for method in methods:
        params, bins = _fit_candidate(method, train, recency_half_life_rows)
        predictions = [calibration.calibrate_score(score, bins) for score, _ in validation]
        metrics = _metrics(predictions, validation_labels)
        eligible = (metrics["log_loss"] < identity_metrics["log_loss"]
                    and metrics["brier"] <= identity_metrics["brier"])
        candidate = {
            "method": method,
            "params": params,
            "validation": metrics,
            "eligible": eligible,
        }
        result["candidates"].append(candidate)
        fitted[method] = (candidate, predictions)

    eligible = [candidate for candidate in result["candidates"] if candidate["eligible"]]
    if not eligible:
        result["reason"] = "no_candidate_beats_identity_on_validation"
        return result
    # Log-loss is primary because it penalises confident errors; Brier breaks
    # ties. Method order is the final deterministic tie-break.
    selected = min(
        eligible,
        key=lambda candidate: (candidate["validation"]["log_loss"],
                               candidate["validation"]["brier"],
                               methods.index(candidate["method"])),
    )
    method = selected["method"]
    _, validation_predictions = fitted[method]
    final_params, final_bins = _fit_candidate(method, rows, recency_half_life_rows)
    final_venn_abers = _venn_abers_profile(rows)
    thresholds = sorted(set(_NET_BENEFIT_THRESHOLDS) | {round(float(threshold), 6)})
    result.update(
        accepted=True,
        reason="candidate_beats_identity_on_validation",
        selected={
            "method": method,
            "selection_params": selected["params"],
            "final_params": final_params,
            "validation": selected["validation"],
            "validation_brier_decomposition": brier_decomposition(
                validation_predictions, validation_labels),
            "validation_net_benefit": [
                net_benefit(validation_predictions, validation_labels, value)
                for value in thresholds
            ],
            "identity_validation_net_benefit": [
                net_benefit(identity_predictions, validation_labels, value)
                for value in thresholds
            ],
        },
        profile={
            "model": model,
            "method": method,
            "bins": final_bins,
            "data_sha256": result["data_sha256"],
            "samples": len(rows),
        },
        apply={"calibration": {"models": {model: final_bins},
                               "venn_abers": {model: final_venn_abers},
                               "profile_meta": {model: {
                                   "fitted_at": round(
                                       time.time() if fitted_at is None else float(fitted_at), 3),
                                   "samples": len(rows)}}}},
    )
    if tier_rows is not None:
        result["stratified_validation"] = stratified_metrics(
            validation_predictions, validation_labels, tier_rows[-validation_count:], threshold=float(threshold))
    return result


def _load_pairs(path: Path):
    with path.open("rb") as fp:
        data = fp.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError("input file is too large")
    try:
        return json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise ValueError("input must be a UTF-8 JSON list") from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pairs", help="JSON list of chronological [score, correct] or "
                                      "{\"score\", \"correct\"} rows for the first model.")
    parser.add_argument("--model", choices=DECISION_MODELS, default=JEV,
                        help="Model name written into the apply setting (default: %(default)s).")
    parser.add_argument("--validation-fraction", type=float, default=0.3,
                        help="Last fraction of rows held out in time order, 0.2 to 0.5 "
                             "(default: %(default)s).")
    parser.add_argument("--threshold", type=float, default=calibration.DEFAULT_THRESHOLD,
                        help="Threshold emphasised in net-benefit reporting "
                             "(default: %(default)s).")
    parser.add_argument("--recency-half-life-rows", type=float, default=None,
                        help="Also try an isotonic candidate that discounts older rows with "
                             "this half-life in rows (newest row weighs 1).")
    parser.add_argument("--tiers", metavar="TIERS.json",
                        help="Optional JSON list of familiarity tier names, one per input row; adds stratified "
                             "validation metrics (error rate, Brier, ECE, net benefit) beside the overall ones.")
    args = parser.parse_args(argv)
    try:
        tiers = None
        if args.tiers is not None:
            tiers = _load_pairs(Path(args.tiers))
        result = fit_profile(
            _load_pairs(Path(args.pairs)),
            model=args.model,
            validation_fraction=args.validation_fraction,
            threshold=args.threshold,
            tiers=tiers,
            recency_half_life_rows=args.recency_half_life_rows,
        )
    except (OSError, ValueError, RecursionError) as error:
        print(json.dumps({"error": str(error) or type(error).__name__}, ensure_ascii=True))
        return 2
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
