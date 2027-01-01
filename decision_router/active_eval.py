"""Offline sample-efficient active evaluation and unbiased LURE risk estimation.

Pure Python 3.10+ standard library only; works solely on anonymous numeric receipt
metadata (never prompt text, answers, or API keys) and sends nothing.

Methodological inspirations (patterns reimplemented without copying upstream code):
- Active Testing: Sample-Efficient Model Evaluation (Kossen et al., ICML 2021,
  arXiv:2103.05331; jlko/active-testing, MIT): uncertainty-weighted acquisition
  proposals mixed with a strict uniform floor + exact Levelled Unbiased Risk
  Estimator (LURE) for sampling without replacement.
- Broker Real-Time Active Learning (ALeRCE arXiv:2008.03303; Fink arXiv:2111.11438,
  arXiv:2502.19555; astrolabsoftware/fink-science, Apache-2.0; arXiv:2612.11320):
  prioritizing scarce human/oracle adjudication budget onto high-uncertainty or
  boundary-straddling items while keeping risk evaluation statistically unbiased.
"""

import argparse
import json
import math
from pathlib import Path
import random

from ._offline import read_object

SCHEMA = "avdr.active-eval/1"
MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_POOL = 50_000
STRATEGIES = ("uncertainty", "margin", "boundary", "expected_error", "uniform")
DEFAULT_EXPLORE_FLOOR = 0.1
DEFAULT_BOUNDARY_WIDTH = 0.1
DEFAULT_Z_ALPHA = 1.959963984540054  # 95% normal quantile for descriptive SE interval


def _finite(value) -> bool:
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _validate_pool(pool) -> list[dict]:
    if not isinstance(pool, list) or not pool or len(pool) > MAX_POOL:
        raise ValueError(f"pool must contain 1 to {MAX_POOL} anonymous receipt metadata objects")
    seen_ids = set()
    cleaned = []
    for i, item in enumerate(pool):
        if not isinstance(item, dict):
            raise ValueError(f"pool[{i}] must be an object")
        item_id = item.get("id")
        score = item.get("score")
        if not isinstance(item_id, str) or not 0 < len(item_id) <= 80 or item_id in seen_ids:
            raise ValueError(f"pool[{i}].id must be a unique non-empty string up to 80 chars")
        if not _finite(score) or not 0.0 <= float(score) <= 1.0:
            raise ValueError(f"pool[{i}].score must be a finite number in [0, 1]")
        margin = item.get("margin")
        if margin is not None and (not _finite(margin) or not 0.0 <= float(margin) <= 1.0):
            raise ValueError(f"pool[{i}].margin must be null or in [0, 1]")
        group = item.get("group")
        if group is not None and (not isinstance(group, str) or not 0 < len(group) <= 64):
            raise ValueError(f"pool[{i}].group must be null or a non-empty string up to 64 chars")
        seen_ids.add(item_id)
        cleaned.append({
            "id": item_id,
            "score": float(score),
            "margin": None if margin is None else float(margin),
            "group": group,
        })
    return cleaned


def acquisition_proposals(pool, *, strategy: str = "uncertainty",
                          explore_floor: float = DEFAULT_EXPLORE_FLOOR,
                          threshold: float = 0.8,
                          boundary_width: float = DEFAULT_BOUNDARY_WIDTH,
                          group_weights: dict[str, float] | None = None) -> list[dict]:
    """Compute strictly positive acquisition probabilities q_i over an unlabeled pool.

    Mixing with `explore_floor` in (0, 1] guarantees q_i >= explore_floor / N > 0
    for every item, keeping subsequent LURE importance weights finite and unbiased.
    """
    if strategy not in STRATEGIES:
        raise ValueError("strategy must be one of " + ", ".join(STRATEGIES))
    if not _finite(explore_floor) or not 0.0 < float(explore_floor) <= 1.0:
        raise ValueError("explore_floor must be in (0, 1]")
    if not _finite(threshold) or not 0.0 <= float(threshold) <= 1.0:
        raise ValueError("threshold must be in [0, 1]")
    if not _finite(boundary_width) or not 0.0 < float(boundary_width) <= 1.0:
        raise ValueError("boundary_width must be in (0, 1]")
    if group_weights is not None:
        if not isinstance(group_weights, dict) or any(
            not isinstance(k, str) or not _finite(v) or float(v) <= 0.0
            for k, v in group_weights.items()
        ):
            raise ValueError("group_weights must map group names to positive finite numbers")

    cleaned = _validate_pool(pool)
    n = len(cleaned)
    eps = float(explore_floor)
    tau = float(threshold)
    bw = float(boundary_width)

    raw_scores = []
    for item in cleaned:
        s = item["score"]
        if strategy == "uniform":
            val = 1.0
        elif strategy == "uncertainty":
            # Binary entropy proxy: peaks at s = 0.5, shrinks toward 0 at 0 or 1.
            p = min(1.0 - 1e-9, max(1e-9, s))
            val = -(p * math.log(p) + (1.0 - p) * math.log(1.0 - p)) / math.log(2.0)
        elif strategy == "margin":
            m = item["margin"] if item["margin"] is not None else abs(2.0 * s - 1.0)
            val = max(0.0, 1.0 - m)
        elif strategy == "boundary":
            # Focuses labeling budget around the escalation decision boundary tau.
            z = (s - tau) / bw
            val = math.exp(-0.5 * z * z)
        else:  # expected_error
            val = max(0.0, 1.0 - s)

        if group_weights and item["group"] in group_weights:
            val *= float(group_weights[item["group"]])
        raw_scores.append(max(0.0, val))

    raw_total = math.fsum(raw_scores)
    if raw_total <= 0.0:
        norm = [1.0 / n] * n
    else:
        norm = [v / raw_total for v in raw_scores]

    if eps / n == 0.0:
        raise ValueError("explore_floor is too small for this pool")
    proposals = []
    for item, raw_val, p_acq in zip(cleaned, raw_scores, norm):
        q = (1.0 - eps) * p_acq + eps / n
        proposals.append({
            "id": item["id"],
            "score": item["score"],
            "group": item["group"],
            "raw_acquisition": round(raw_val, 8),
            "proposal_prob": q,
        })
    return proposals


def _review_plan(pool, proposals, *, budget, minute_budget, strategy, explore_floor, seed):
    """Schedule by weighted random priority. A time cap changes the sampling design."""
    if type(minute_budget) is not int or minute_budget <= 0:
        raise ValueError("minute_budget must be a positive integer")
    rng = random.Random(seed)
    priorities = []
    for i, (row, proposal) in enumerate(zip(pool, proposals)):
        minutes = row.get("review_minutes")
        if type(minutes) is not int or minutes <= 0:
            raise ValueError(f"pool[{i}].review_minutes must be a positive integer")
        # An exponential race gives a weighted order without a price preference.
        # Work in log space to avoid overflow for very small positive weights.
        u = rng.random()
        key = (math.log(-math.log1p(-u)) - math.log(proposal["proposal_prob"])
               if u else -math.inf)
        priorities.append((key, i, minutes))
    left = minute_budget
    selected = []
    deferred = {"count_limit": 0, "insufficient_minutes": 0}
    for _, i, minutes in sorted(priorities):
        if len(selected) == budget:
            deferred["count_limit"] += 1
        elif minutes > left:
            deferred["insufficient_minutes"] += 1
        else:
            left -= minutes
            proposal = proposals[i]
            selected.append({
                "step": len(selected) + 1,
                "id": proposal["id"],
                "score": proposal["score"],
                "group": proposal["group"],
                "review_minutes": minutes,
            })
    return {
        "schema": "avdr.review-plan/1",
        "mode": "schedule",
        "eligible_for_lure": False,
        "pool_size": len(proposals),
        "budget": budget,
        "minute_budget": minute_budget,
        "planned_minutes": minute_budget - left,
        "remaining_minutes": left,
        "deferred": deferred,
        "strategy": strategy,
        "explore_floor": float(explore_floor),
        "seed": seed,
        "selected": selected,
        "note": "Time-capped review only. Do not use for LURE or a fixed uniform audit.",
    }


def select_labeling_batch(pool, *, budget: int, strategy: str = "uncertainty",
                          explore_floor: float = DEFAULT_EXPLORE_FLOOR,
                          threshold: float = 0.8,
                          boundary_width: float = DEFAULT_BOUNDARY_WIDTH,
                          group_weights: dict[str, float] | None = None,
                          seed: int = 0, minute_budget: int | None = None) -> dict:
    """Draw a fixed count, or schedule up to that count within a minute budget.

    Time-capped schedules omit draw probabilities and are excluded from estimation.
    The following probability calculation applies only to fixed-count selection.

    At step m (1-indexed), item i_m is sampled from the remaining (N - m + 1) items
    proportional to its proposal weight, and its exact conditional draw probability
    q_m = w_{i_m} / sum_{j in remaining} w_j is recorded for exact LURE estimation.
    """
    proposals = acquisition_proposals(
        pool, strategy=strategy, explore_floor=explore_floor, threshold=threshold,
        boundary_width=boundary_width, group_weights=group_weights,
    )
    n = len(proposals)
    if type(budget) is not int or not 1 <= budget <= n:
        raise ValueError(f"budget must be an integer in [1, {n}]")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")

    if minute_budget is not None:
        return _review_plan(pool, proposals, budget=budget, minute_budget=minute_budget,
                            strategy=strategy, explore_floor=explore_floor, seed=seed)

    rng = random.Random(seed)
    remaining = list(proposals)
    selected = []
    for step in range(1, budget + 1):
        rem_total = math.fsum(item["proposal_prob"] for item in remaining)
        u = rng.random() * rem_total
        acc = 0.0
        picked_idx = len(remaining) - 1
        for idx, item in enumerate(remaining):
            acc += item["proposal_prob"]
            if acc >= u:
                picked_idx = idx
                break
        chosen = remaining.pop(picked_idx)
        draw_prob = chosen["proposal_prob"] / rem_total
        selected.append({
            "step": step,
            "id": chosen["id"],
            "score": chosen["score"],
            "group": chosen["group"],
            "raw_acquisition": chosen["raw_acquisition"],
            "draw_prob": draw_prob,
            "remaining_pool_size": n - step + 1,
        })

    return {
        "schema": SCHEMA,
        "mode": "select",
        "pool_size": n,
        "budget": budget,
        "strategy": strategy,
        "explore_floor": float(explore_floor),
        "seed": seed,
        "selected": selected,
    }


def lure_risk_estimate(sampled_losses: list[float], draw_probs: list[float],
                       pool_size: int) -> dict:
    """Exact Levelled Unbiased Risk Estimator (LURE; Kossen et al., ICML 2021, arXiv:2103.05331).

    Given M items sampled sequentially without replacement from a finite pool of size N,
    with step-m conditional acquisition probability q_m = draw_probs[m - 1] in (0, 1]
    and observed bounded loss l_m = sampled_losses[m - 1] >= 0:

      v_m = 1 + ((N - M) / (N - m)) * (1 / ((N - m + 1) * q_m) - 1)   (for m = 1..M, M < N)
      v_m = 1                                                          (when M == N)
      R_LURE = (1 / M) * sum_{m=1..M} v_m * l_m.

    Unbiased over the finite pool: E[R_LURE] = (1 / N) * sum_{i=1..N} l_i.
    """
    if type(pool_size) is not int or not 1 <= pool_size <= MAX_POOL:
        raise ValueError(f"pool_size must be an integer in [1, {MAX_POOL}]")
    if not isinstance(sampled_losses, (list, tuple)) or not isinstance(draw_probs, (list, tuple)):
        raise ValueError("sampled_losses and draw_probs must be lists")
    m_total = len(sampled_losses)
    if not 1 <= m_total <= pool_size or len(draw_probs) != m_total:
        raise ValueError("sampled_losses and draw_probs must have equal length in [1, pool_size]")

    losses = []
    probs = []
    for i, (lv, qv) in enumerate(zip(sampled_losses, draw_probs)):
        if not _finite(lv) or float(lv) < 0.0:
            raise ValueError(f"sampled_losses[{i}] must be finite and >= 0")
        if not _finite(qv) or not 0.0 < float(qv) <= 1.0 + 1e-12:
            raise ValueError(f"draw_probs[{i}] must be finite in (0, 1]")
        losses.append(float(lv))
        probs.append(min(1.0, float(qv)))

    n = pool_size
    weights = []
    weighted_terms = []
    for step_idx in range(m_total):
        m = step_idx + 1
        if m_total == n:
            v_m = 1.0
        else:
            rem = n - m + 1
            v_m = 1.0 + ((n - m_total) / (n - m)) * (1.0 / (rem * probs[step_idx]) - 1.0)
        term = v_m * losses[step_idx]
        if not math.isfinite(v_m) or not math.isfinite(term):
            raise ValueError("weights or loss exceed numerical range")
        weights.append(v_m)
        weighted_terms.append(term)

    def mean(values):
        try:
            return math.fsum(values) / m_total
        except OverflowError:
            return math.fsum(x / m_total for x in values)

    lure_mean = mean(weighted_terms)
    naive_mean = mean(losses)

    # Descriptive asymptotic standard error of the weighted terms:
    # census (M == N) has exact SE = 0.0; M == 1 < N has undefined sample variance (None).
    if m_total == n:
        std_err: float | None = 0.0
    elif m_total < 2:
        std_err = None
    else:
        scale = max(weighted_terms) or 1.0
        ss = math.fsum(((t - lure_mean) / scale) ** 2 for t in weighted_terms)
        std_err = scale * math.sqrt(ss / (m_total - 1) / m_total)
        if not math.isfinite(lure_mean + DEFAULT_Z_ALPHA * std_err):
            raise ValueError("descriptive interval exceeds numerical range")

    # Scale invariance avoids inf/inf for very small, finite draw probabilities.
    largest = max(weights)
    scaled = [w / largest for w in weights]
    ess = math.fsum(scaled) ** 2 / math.fsum(w * w for w in scaled)

    return {
        "schema": SCHEMA,
        "mode": "estimate",
        "pool_size": n,
        "sampled_count": m_total,
        "sampling_fraction": round(m_total / n, 6),
        "lure_risk": round(lure_mean, 8),
        "naive_unweighted_mean": round(naive_mean, 8),
        "selection_bias_correction": round(lure_mean - naive_mean, 8),
        "std_error": round(std_err, 8) if std_err is not None else None,
        "normal_ci_95": (
            [
                round(lure_mean - DEFAULT_Z_ALPHA * std_err, 8),
                round(lure_mean + DEFAULT_Z_ALPHA * std_err, 8),
            ]
            if std_err is not None
            else None
        ),
        "effective_sample_size": round(ess, 4),
        "min_weight": round(min(weights), 8),
        "max_weight": round(max(weights), 8),
        "note": (
            "LURE is unbiased for the finite pool mean when draw_probs are the exact "
            "sequential without-replacement sampling probabilities. The normal_ci_95 "
            "interval is descriptive only. Do not apply it to time-capped reviews."
        ),
    }


UNIFORM_DESIGN = "fixed-uniform-without-replacement"


def uniform_error_upper_count(pool_size: int, sampled_count: int, observed_errors: int,
                              *, alpha_denominator: int = 20) -> int:
    """Invert the exact hypergeometric lower tail at alpha=1/alpha_denominator.

    All comparisons use integers. Retain K at equality for a conservative bound.
    This is a fixed-look calculation, not a verification of the sampling design.
    """
    if type(alpha_denominator) is not int or alpha_denominator < 2:
        raise ValueError("invalid reciprocal alpha")
    size, n, errors = pool_size, sampled_count, observed_errors
    if (any(type(k) is not int for k in (size, n, errors))
            or not 0 <= errors <= n <= size <= MAX_POOL or n == 0):
        raise ValueError("invalid audit counts")
    total = math.comb(size, n)

    def plausible(k):
        # P(X <= errors | K=k) >= 1/alpha_denominator. Within our search range the observed
        # error count is in the support. Sum adjacent weights from right to left.
        j = errors
        weight = math.comb(k, j) * math.comb(size - k, n - j)
        cumulative = weight
        bottom = max(0, n - (size - k))
        while j > bottom and alpha_denominator * cumulative < total:
            weight = weight * j * (size - k - n + j) // ((k - j + 1) * (n - j + 1))
            cumulative += weight
            j -= 1
        return alpha_denominator * cumulative >= total

    lo, hi = errors, size - n + errors
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if plausible(mid):
            lo = mid
        else:
            hi = mid - 1
    return lo


def fixed_uniform_audit(*, design: str, pool_size: int, sampled_count: int,
                        observed_errors: int) -> dict:
    """One-sided 95% upper bound for a caller-declared fixed simple random sample."""
    if design != UNIFORM_DESIGN:
        raise ValueError("requires a fixed simple random sample without replacement")
    size, n, errors = pool_size, sampled_count, observed_errors
    lo = uniform_error_upper_count(size, n, errors)
    return {
        "schema": "avdr.uniform-audit/1",
        "mode": "audit",
        "design": design,
        "pool_size": size,
        "sampled_count": n,
        "observed_errors": errors,
        "upper_error_count_95": lo,
        "upper_error_rate_95": lo / size,
        "note": "One-sided 95% bound for a declared fixed uniform sample. "
                "Excludes weighted draws, time caps and repeated looks.",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="Local JSON input file")
    parser.add_argument("--mode", choices=("select", "estimate", "audit"), default="select")
    parser.add_argument("--budget", type=int, help="Batch size (default 10) for --mode select")
    parser.add_argument("--minute-budget", type=int, help="Plan reviews using review_minutes, no risk estimate")
    parser.add_argument("--strategy", choices=STRATEGIES)
    parser.add_argument("--explore-floor", type=float)
    parser.add_argument("--threshold", type=float)
    parser.add_argument("--seed", type=int)
    args = parser.parse_args(argv)
    try:
        doc = read_object(args.input, MAX_INPUT_BYTES)
        if args.mode == "select":
            limit = args.budget
            if limit is None:
                limit = min(10, len(doc["pool"])) if args.minute_budget is not None else 10
            result = select_labeling_batch(
                doc["pool"], budget=limit, strategy=args.strategy or "uncertainty",
                explore_floor=DEFAULT_EXPLORE_FLOOR if args.explore_floor is None else args.explore_floor,
                threshold=0.8 if args.threshold is None else args.threshold,
                group_weights=doc.get("group_weights"), seed=args.seed or 0,
                minute_budget=args.minute_budget,
            )
        elif any(v is not None for v in (args.budget, args.minute_budget, args.strategy,
                                        args.explore_floor, args.threshold, args.seed)):
            raise ValueError("selection options only apply to --mode select")
        elif args.mode == "audit":
            if set(doc) != {"design", "pool_size", "sampled_count", "observed_errors"}:
                raise ValueError("audit requires only design, pool_size, sampled_count and observed_errors")
            result = fixed_uniform_audit(**doc)
        else:
            if (doc.get("eligible_for_lure") is False or doc.get("mode") == "schedule"
                    or doc.get("schema") == "avdr.review-plan/1" or "minute_budget" in doc):
                raise ValueError("a time-capped plan cannot be used for LURE")
            result = lure_risk_estimate(
                doc["sampled_losses"], doc["draw_probs"], doc["pool_size"]
            )
        output = json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    except ValueError as exc:
        parser.exit(2, f"active-eval: {exc}\n")
    except (KeyError, TypeError, ArithmeticError):
        parser.exit(2, "active-eval: invalid input fields or numerical range\n")
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
