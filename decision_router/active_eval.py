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

SCHEMA = "avdr.active-eval/1"
MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_POOL = 50_000
STRATEGIES = ("uncertainty", "margin", "boundary", "expected_error", "uniform")
DEFAULT_EXPLORE_FLOOR = 0.1
DEFAULT_BOUNDARY_WIDTH = 0.1
DEFAULT_Z_ALPHA = 1.959963984540054  # 95% normal quantile for descriptive SE interval


def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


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


def select_labeling_batch(pool, *, budget: int, strategy: str = "uncertainty",
                          explore_floor: float = DEFAULT_EXPLORE_FLOOR,
                          threshold: float = 0.8,
                          boundary_width: float = DEFAULT_BOUNDARY_WIDTH,
                          group_weights: dict[str, float] | None = None,
                          seed: int = 0) -> dict:
    """Sample `budget` items without replacement and record exact sequential draw probs.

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
            "draw_prob": round(draw_prob, 12),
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
        weights.append(v_m)
        weighted_terms.append(v_m * losses[step_idx])

    lure_mean = math.fsum(weighted_terms) / m_total
    naive_mean = math.fsum(losses) / m_total

    # Descriptive asymptotic standard error of the weighted terms:
    # census (M == N) has exact SE = 0.0; M == 1 < N has undefined sample variance (None).
    if m_total == n:
        std_err: float | None = 0.0
    elif m_total < 2:
        std_err = None
    else:
        var = math.fsum((t - lure_mean) ** 2 for t in weighted_terms) / (m_total - 1)
        std_err = math.sqrt(max(0.0, var) / m_total)

    # Effective sample size over positive weight magnitudes.
    abs_sum = math.fsum(abs(w) for w in weights)
    sq_sum = math.fsum(w * w for w in weights)
    ess = (abs_sum * abs_sum / sq_sum) if sq_sum > 0.0 else 0.0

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
            "interval is descriptive only; for small M use exact certification."
        ),
    }


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate input JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("nonfinite JSON constant")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="JSON input file for active selection or LURE estimation")
    parser.add_argument("--mode", choices=("select", "estimate"), default="select")
    parser.add_argument("--budget", type=int, default=10, help="Batch size for --mode select")
    parser.add_argument("--strategy", choices=STRATEGIES, default="uncertainty")
    parser.add_argument("--explore-floor", type=float, default=DEFAULT_EXPLORE_FLOOR)
    parser.add_argument("--threshold", type=float, default=0.8)
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("input exceeds byte limit")
        doc = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant)
        if not isinstance(doc, dict):
            raise ValueError("input must be a JSON object")
        if args.mode == "select":
            result = select_labeling_batch(
                doc["pool"], budget=args.budget, strategy=args.strategy,
                explore_floor=args.explore_floor, threshold=args.threshold,
                group_weights=doc.get("group_weights"), seed=args.seed,
            )
        else:
            result = lure_risk_estimate(
                doc["sampled_losses"], doc["draw_probs"], doc["pool_size"]
            )
    except (ValueError, KeyError, OSError, UnicodeError, RecursionError) as exc:
        parser.exit(2, f"active-eval: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
