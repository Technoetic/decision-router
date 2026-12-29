"""Offline Conformal Risk Control (CRC), Non-Exchangeable / Weighted CRC, Mondrian
group-conditional thresholds, Monte Carlo noisy-label conformal checks, and pre-call
operational reliability gating.

Pure Python 3.10+ standard library only; sends nothing and leaves locked `spec.py`
and `gate.py` untouched.

Methodological inspirations (patterns reimplemented without copying upstream code):
- Conformal Risk Control (Angelopoulos et al., ICLR 2024, arXiv:2208.02814;
  aangelopoulos/conformal-risk, MIT): finite-sample expected risk control for
  bounded monotone losses.
- Non-Exchangeable Conformal Risk Control (Farinhas et al., ICLR 2024, arXiv:2310.01262),
  Conformal Prediction Beyond Exchangeability (Barber et al., arXiv:2202.13415),
  Conformal Prediction Under Covariate Shift (Tibshirani et al., arXiv:1904.06019),
  Weighted CRC Under Covariate Shift (Zecchin et al., arXiv:2501.11413), and
  Stratified Learning under Covariate Shift (arXiv:2106.11211): time-decay or
  stratum importance weighting with Kish ESS and explicit TVD drift penalties.
- Monte Carlo Conformal Prediction under Ambiguous Ground Truth (arXiv:2603.20000):
  deterministic resampling over soft/ambiguous calibration labels.
- Mondrian Conformal Prediction (arXiv:2602.19363, arXiv:2607.08044): per-subgroup
  thresholds with sparse-group fallback to the global threshold.
- Operational Range Bounding (arXiv:2408.02581) and BioQ /abag_reliability:
  pre-call operational-envelope reliability gating (reliable | partial | unreliable).
"""

import argparse
import json
import math
from pathlib import Path
import random

SCHEMA = "avdr.weighted-crc/1"
MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_ROWS = 50_000
MAX_GRID = 200
MAX_MC_TRIALS = 2000
DEFAULT_MIN_GROUP_SAMPLES = 20
DEFAULT_WEIGHT_CAP = 10.0


def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _validate_alpha_bound(alpha: float, loss_bound: float) -> tuple[float, float]:
    if not _finite(loss_bound) or float(loss_bound) <= 0.0 or float(loss_bound) > 1e6:
        raise ValueError("loss_bound must be a finite number in (0, 1e6]")
    b = float(loss_bound)
    if not _finite(alpha) or not 0.0 < float(alpha) < b:
        raise ValueError("alpha must be a finite number strictly between 0 and loss_bound")
    return float(alpha), b


def _validate_grid(grid) -> list[float]:
    if not isinstance(grid, (list, tuple)) or not 1 <= len(grid) <= MAX_GRID:
        raise ValueError(f"grid must contain 1 to {MAX_GRID} finite numbers")
    parsed = []
    for v in grid:
        if not _finite(v):
            raise ValueError("grid values must be finite")
        parsed.append(float(v))
    if any(a >= b for a, b in zip(parsed, parsed[1:])):
        raise ValueError("grid must be strictly increasing")
    return parsed


def _validate_loss_matrix(loss_matrix, n_grid: int, loss_bound: float) -> list[list[float]]:
    if not isinstance(loss_matrix, list) or not loss_matrix or len(loss_matrix) > MAX_ROWS:
        raise ValueError(f"loss_matrix must have 1 to {MAX_ROWS} rows")
    parsed = []
    for i, row in enumerate(loss_matrix):
        if not isinstance(row, (list, tuple)) or len(row) != n_grid:
            raise ValueError(f"loss_matrix[{i}] must match grid length {n_grid}")
        vals = []
        for v in row:
            if not _finite(v) or not 0.0 <= float(v) <= loss_bound + 1e-12:
                raise ValueError(f"loss_matrix[{i}] values must lie in [0, loss_bound]")
            vals.append(min(loss_bound, max(0.0, float(v))))
        parsed.append(vals)
    return parsed


def _count_monotonicity_violations(loss_matrix: list[list[float]]) -> int:
    """Count (row, step) pairs where loss increases with threshold lambda."""
    violations = 0
    for row in loss_matrix:
        for left, right in zip(row, row[1:]):
            if right > left + 1e-12:
                violations += 1
    return violations


def conformal_risk_control(loss_matrix, grid, *, alpha: float, loss_bound: float = 1.0) -> dict:
    """Finite-sample Conformal Risk Control (Angelopoulos et al., arXiv:2208.02814).

    Assumes losses L_i(lambda) in [0, B] are non-increasing as threshold lambda
    increases along `grid` (higher lambda = stricter acceptance = lower or equal loss).
    Selects the smallest lambda in `grid` whose suffix all satisfy:
      (n / (n + 1)) * R_hat_n(lambda) + B / (n + 1) <= alpha.
    """
    alpha_f, b = _validate_alpha_bound(alpha, loss_bound)
    g = _validate_grid(grid)
    losses = _validate_loss_matrix(loss_matrix, len(g), b)
    n = len(losses)
    violations = _count_monotonicity_violations(losses)

    emp_risks = []
    crc_bounds = []
    for j in range(len(g)):
        emp = math.fsum(row[j] for row in losses) / n
        bound = (n * emp + b) / (n + 1)
        emp_risks.append(emp)
        crc_bounds.append(bound)

    # Strict monotone selection: pick smallest threshold where bound <= alpha
    # and remains <= alpha for every stricter threshold to its right.
    selected_idx = None
    if violations == 0:
        for j in range(len(g)):
            if crc_bounds[j] <= alpha_f + 1e-15:
                selected_idx = j
                break
    else:
        # Conservative fallback when caller's empirical losses are not strictly monotone.
        suffix_ok = True
        for j in range(len(g) - 1, -1, -1):
            if crc_bounds[j] <= alpha_f + 1e-15 and suffix_ok:
                selected_idx = j
            else:
                suffix_ok = False

    return {
        "method": "conformal_risk_control",
        "exchangeability_assumed": True,
        "n": n,
        "alpha": alpha_f,
        "loss_bound": b,
        "monotonicity_violations": violations,
        "guarantee_valid": violations == 0 and selected_idx is not None,
        "selected_threshold": g[selected_idx] if selected_idx is not None else None,
        "empirical_risk": round(emp_risks[selected_idx], 8) if selected_idx is not None else None,
        "crc_upper_risk": round(crc_bounds[selected_idx], 8) if selected_idx is not None else None,
        "grid_bounds": [
            {"lambda": g[j], "empirical_risk": round(emp_risks[j], 8), "crc_upper_risk": round(crc_bounds[j], 8)}
            for j in range(len(g))
        ],
    }


def weighted_conformal_risk_control(loss_matrix, grid, *, alpha: float,
                                    weights: list[float] | None = None,
                                    decay: float | None = None,
                                    tvd_shifts: list[float] | None = None,
                                    uniform_tvd: float = 0.0,
                                    loss_bound: float = 1.0,
                                    weight_cap: float | None = None) -> dict:
    """Non-Exchangeable / Weighted Conformal Risk Control (Farinhas et al. arXiv:2310.01262;
    Barber et al. arXiv:2202.13415; Zecchin et al. arXiv:2501.11413).

    Computes scale-invariant normalized weights w_tilde_i = w_i / (sum(w) + max(w)),
    Kish ESS, and the drift-adjusted upper risk bound:
      R_wcrc(lambda) = sum_i w_tilde_i * L_i(lambda) + w_tilde_{n+1} * B
                       + B * sum_i w_tilde_i * d_TV(P_i, P_{n+1}).
    """
    alpha_f, b = _validate_alpha_bound(alpha, loss_bound)
    g = _validate_grid(grid)
    losses = _validate_loss_matrix(loss_matrix, len(g), b)
    n = len(losses)
    violations = _count_monotonicity_violations(losses)

    if weights is not None and decay is not None:
        raise ValueError("specify either weights or decay, not both")
    if weight_cap is not None and (not _finite(weight_cap) or float(weight_cap) <= 0.0):
        raise ValueError("weight_cap must be a positive finite number")

    if weights is not None:
        if not isinstance(weights, (list, tuple)) or len(weights) != n:
            raise ValueError("weights must match loss_matrix length")
        raw_w = []
        for w in weights:
            if not _finite(w) or float(w) < 0.0:
                raise ValueError("weights must be finite non-negative numbers")
            val = float(w)
            if weight_cap is not None:
                val = min(val, float(weight_cap))
            raw_w.append(val)
        weight_source = "supplied_importance_weights"
    elif decay is not None:
        if not _finite(decay) or not 0.0 < float(decay) <= 1.0:
            raise ValueError("decay must be a finite number in (0, 1]")
        d = float(decay)
        raw_w = [d ** (n - 1 - i) for i in range(n)]
        weight_source = f"geometric_decay:{d}"
    else:
        raw_w = [1.0] * n
        weight_source = "uniform"

    w_sum = math.fsum(raw_w)
    if w_sum <= 0.0:
        raise ValueError("sum of weights must be positive")
    w_sq_sum = math.fsum(w * w for w in raw_w)
    ess = (w_sum * w_sum) / w_sq_sum if w_sq_sum > 0.0 else 0.0

    # Scale-invariant worst-case test-point weight w_{n+1} = max(raw_w):
    # equals 1.0 for uniform and geometric-decay weights in (0, 1] (Barber/Farinhas),
    # and stays invariant to positive rescaling of importance weights (Tibshirani/Zecchin).
    w_test = max(raw_w)
    denom = w_sum + w_test
    norm_w = [w / denom for w in raw_w]
    test_weight = w_test / denom

    if tvd_shifts is not None:
        if not isinstance(tvd_shifts, (list, tuple)) or len(tvd_shifts) != n:
            raise ValueError("tvd_shifts must match loss_matrix length")
        tvds = []
        for tv in tvd_shifts:
            if not _finite(tv) or not 0.0 <= float(tv) <= 1.0:
                raise ValueError("tvd_shifts entries must lie in [0, 1]")
            tvds.append(float(tv))
        tvd_source = "per_row_tvd"
    else:
        if not _finite(uniform_tvd) or not 0.0 <= float(uniform_tvd) <= 1.0:
            raise ValueError("uniform_tvd must lie in [0, 1]")
        tvds = [float(uniform_tvd)] * n
        tvd_source = "uniform_tvd"

    drift_penalty = b * math.fsum(wi * ti for wi, ti in zip(norm_w, tvds))

    weighted_emp = []
    wcrc_bounds = []
    for j in range(len(g)):
        raw_weighted_loss = math.fsum(raw_w[i] * losses[i][j] for i in range(n))
        w_loss = math.fsum(norm_w[i] * losses[i][j] for i in range(n))
        bound = min(b, w_loss + test_weight * b + drift_penalty)
        weighted_emp.append(raw_weighted_loss / w_sum)
        wcrc_bounds.append(bound)

    selected_idx = None
    suffix_ok = True
    for j in range(len(g) - 1, -1, -1):
        if wcrc_bounds[j] <= alpha_f + 1e-15 and suffix_ok:
            selected_idx = j
        else:
            suffix_ok = False

    return {
        "method": "weighted_conformal_risk_control",
        "exchangeability_assumed": False,
        "n": n,
        "alpha": alpha_f,
        "loss_bound": b,
        "weight_source": weight_source,
        "weight_cap": float(weight_cap) if weight_cap is not None else None,
        "effective_sample_size": round(ess, 4),
        "test_point_weight": round(test_weight, 8),
        "max_weight_share": round(max(norm_w), 8),
        "tvd_source": tvd_source,
        "drift_penalty": round(drift_penalty, 8),
        "monotonicity_violations": violations,
        "selected_threshold": g[selected_idx] if selected_idx is not None else None,
        "weighted_empirical_risk": round(weighted_emp[selected_idx], 8) if selected_idx is not None else None,
        "wcrc_upper_risk": round(wcrc_bounds[selected_idx], 8) if selected_idx is not None else None,
        "grid_bounds": [
            {
                "lambda": g[j],
                "weighted_empirical_risk": round(weighted_emp[j], 8),
                "wcrc_upper_risk": round(wcrc_bounds[j], 8),
            }
            for j in range(len(g))
        ],
    }


def _acceptance_losses(scores: list[float], labels: list[int], grid: list[float]) -> list[list[float]]:
    """Build monotone loss matrix L_i(lambda) = 1{score_i >= lambda and label_i == 0}.

    Higher threshold lambda accepts fewer items, so L_i(lambda) is guaranteed
    monotone non-increasing in lambda (exact CRC precondition).
    """
    return [
        [1.0 if (s >= lam and y == 0) else 0.0 for lam in grid]
        for s, y in zip(scores, labels)
    ]


def monte_carlo_conformal_risk(rows, grid, *, alpha: float, trials: int = 200,
                               seed: int = 0) -> dict:
    """Monte Carlo conformal threshold check under ambiguous/noisy ground truth (arXiv:2603.20000).

    Each row is `[score, p_correct]` where `p_correct` in [0, 1] is the probability
    that the prediction is truly correct (1.0/0.0 for crisp labels, intermediate for
    ambiguous ratings). Resamples binary ground-truth realizations deterministically
    and reports the empirical distribution of CRC-selected thresholds.
    """
    alpha_f, _ = _validate_alpha_bound(alpha, 1.0)
    g = _validate_grid(grid)
    if type(trials) is not int or not 1 <= trials <= MAX_MC_TRIALS:
        raise ValueError(f"trials must be an integer in [1, {MAX_MC_TRIALS}]")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise ValueError(f"rows must contain 1 to {MAX_ROWS} [score, p_correct] pairs")

    scores = []
    probs = []
    for i, pair in enumerate(rows):
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError(f"rows[{i}] must be [score, p_correct]")
        s, p = pair
        if not _finite(s) or not 0.0 <= float(s) <= 1.0:
            raise ValueError(f"rows[{i}] score must be in [0, 1]")
        if not _finite(p) or not 0.0 <= float(p) <= 1.0:
            raise ValueError(f"rows[{i}] p_correct must be in [0, 1]")
        scores.append(float(s))
        probs.append(float(p))

    rng = random.Random(seed)
    thresholds = []
    infeasible = 0
    for _ in range(trials):
        drawn = [1 if rng.random() < p else 0 for p in probs]
        losses = _acceptance_losses(scores, drawn, g)
        res = conformal_risk_control(losses, g, alpha=alpha_f, loss_bound=1.0)
        if res["selected_threshold"] is None:
            infeasible += 1
        else:
            thresholds.append(res["selected_threshold"])

    thresholds.sort()
    feasible = len(thresholds)

    def _quantile(sorted_vals: list[float], q: float) -> float | None:
        if not sorted_vals:
            return None
        idx = min(len(sorted_vals) - 1, max(0, math.ceil(q * len(sorted_vals)) - 1))
        return sorted_vals[idx]

    return {
        "method": "monte_carlo_conformal_risk",
        "n": len(rows),
        "alpha": alpha_f,
        "trials": trials,
        "seed": seed,
        "feasible_trials": feasible,
        "infeasible_trials": infeasible,
        "feasible_rate": round(feasible / trials, 6),
        "median_threshold": _quantile(thresholds, 0.50),
        "p95_threshold": _quantile(thresholds, 0.95),
        "worst_case_threshold": thresholds[-1] if thresholds else None,
        "min_threshold": thresholds[0] if thresholds else None,
        "threshold_spread": round(thresholds[-1] - thresholds[0], 6) if thresholds else None,
    }


def fit_mondrian_thresholds(rows, grid, *, alpha: float,
                            min_group_samples: int = DEFAULT_MIN_GROUP_SAMPLES) -> dict:
    """Fit group-conditional (Mondrian) CRC thresholds with sparse-group fallback.

    Rows are `{"score": float, "correct": bool|0|1, "group": str}` (for example
    `script_class`: `"hangul"` / `"latin"`, or `"familiar"` / `"novel"`).
    Groups with fewer than `min_group_samples` rows explicitly fall back to the
    global CRC threshold so small subgroups do not collapse to arbitrary cutoffs.
    """
    alpha_f, _ = _validate_alpha_bound(alpha, 1.0)
    g = _validate_grid(grid)
    if type(min_group_samples) is not int or not 1 <= min_group_samples <= MAX_ROWS:
        raise ValueError(f"min_group_samples must be an integer in [1, {MAX_ROWS}]")
    if not isinstance(rows, list) or not rows or len(rows) > MAX_ROWS:
        raise ValueError(f"rows must contain 1 to {MAX_ROWS} group-labeled objects")

    all_scores: list[float] = []
    all_labels: list[int] = []
    by_group: dict[str, tuple[list[float], list[int]]] = {}
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or not {"score", "correct", "group"} <= set(row):
            raise ValueError(f"rows[{i}] must contain score, correct and group")
        s = row["score"]
        c = row["correct"]
        grp = row["group"]
        if not _finite(s) or not 0.0 <= float(s) <= 1.0:
            raise ValueError(f"rows[{i}].score must be in [0, 1]")
        if type(c) is bool:
            lbl = 1 if c else 0
        elif type(c) is int and c in (0, 1):
            lbl = c
        else:
            raise ValueError(f"rows[{i}].correct must be boolean or 0/1")
        if not isinstance(grp, str) or not 0 < len(grp) <= 64:
            raise ValueError(f"rows[{i}].group must be a non-empty string up to 64 chars")
        all_scores.append(float(s))
        all_labels.append(lbl)
        g_scores, g_labels = by_group.setdefault(grp, ([], []))
        g_scores.append(float(s))
        g_labels.append(lbl)

    global_res = conformal_risk_control(_acceptance_losses(all_scores, all_labels, g), g, alpha=alpha_f)
    global_t = global_res["selected_threshold"]

    groups_out = {}
    apply_map = {}
    infeasible_groups = []
    for grp in sorted(by_group):
        g_scores, g_labels = by_group[grp]
        gn = len(g_scores)
        if gn < min_group_samples:
            groups_out[grp] = {
                "n": gn,
                "threshold": global_t,
                "source": "global_fallback_sparse_group",
                "crc_upper_risk": None,
            }
            if global_t is not None:
                apply_map[grp] = global_t
        else:
            gres = conformal_risk_control(_acceptance_losses(g_scores, g_labels, g), g, alpha=alpha_f)
            chosen = gres["selected_threshold"]
            if chosen is None:
                # Never weaken an infeasible high-error subgroup to a looser global threshold.
                infeasible_groups.append(grp)
                groups_out[grp] = {
                    "n": gn,
                    "threshold": None,
                    "source": "infeasible_group",
                    "empirical_risk": gres["empirical_risk"],
                    "crc_upper_risk": gres["crc_upper_risk"],
                }
            else:
                groups_out[grp] = {
                    "n": gn,
                    "threshold": chosen,
                    "source": "mondrian_group",
                    "empirical_risk": gres["empirical_risk"],
                    "crc_upper_risk": gres["crc_upper_risk"],
                }
                apply_map[grp] = chosen

    return {
        "method": "mondrian_conformal_risk_control",
        "n": len(all_scores),
        "alpha": alpha_f,
        "min_group_samples": min_group_samples,
        "global_threshold": global_t,
        "global_crc_upper_risk": global_res["crc_upper_risk"],
        "infeasible_groups": infeasible_groups,
        "groups": groups_out,
        "apply": {"group_thresholds": apply_map},
    }


def assess_operational_reliability(*, drift_tvd: float | None = None,
                                   knn_distance: float | None = None,
                                   profile_stale: bool = False,
                                   missing_signals: bool = False,
                                   max_drift_tvd: float = 0.25,
                                   max_knn_distance: float = 0.5) -> dict:
    """Pre-call operational-envelope reliability gate (arXiv:2408.02581; BioQ /abag_reliability).

    Classifies current operating conditions into `reliable`, `partial`, or `unreliable`
    before invoking an expensive review model or trusting a single-stage judgment.
    """
    if not _finite(max_drift_tvd) or not 0.0 < float(max_drift_tvd) <= 1.0:
        raise ValueError("max_drift_tvd must be in (0, 1]")
    if not _finite(max_knn_distance) or not 0.0 < float(max_knn_distance) <= 2.0:
        raise ValueError("max_knn_distance must be in (0, 2]")

    hard_reasons = []
    soft_reasons = []
    if drift_tvd is not None:
        if not _finite(drift_tvd) or not 0.0 <= float(drift_tvd) <= 1.0:
            raise ValueError("drift_tvd must be in [0, 1]")
        if float(drift_tvd) > float(max_drift_tvd):
            hard_reasons.append(f"drift_tvd_exceeds_bound:{round(float(drift_tvd), 4)}>{max_drift_tvd}")
        elif float(drift_tvd) > 0.7 * float(max_drift_tvd):
            soft_reasons.append(f"drift_tvd_elevated:{round(float(drift_tvd), 4)}")
    if knn_distance is not None:
        if not _finite(knn_distance) or not 0.0 <= float(knn_distance) <= 2.0:
            raise ValueError("knn_distance must be in [0, 2]")
        if float(knn_distance) > float(max_knn_distance):
            hard_reasons.append(f"knn_distance_outside_envelope:{round(float(knn_distance), 4)}>{max_knn_distance}")
        elif float(knn_distance) > 0.7 * float(max_knn_distance):
            soft_reasons.append(f"knn_distance_borderline:{round(float(knn_distance), 4)}")
    if profile_stale:
        soft_reasons.append("calibration_profile_stale")
    if missing_signals:
        soft_reasons.append("no_intent_signals")

    if hard_reasons:
        verdict = "unreliable"
        action = "escalate_or_abstain"
    elif soft_reasons:
        verdict = "partial"
        action = "prefer_corroboration"
    else:
        verdict = "reliable"
        action = "proceed"

    return {
        "verdict": verdict,
        "recommended_action": action,
        "hard_reasons": hard_reasons,
        "soft_reasons": soft_reasons,
    }


def stratum_wcrc_from_score_shift(shift_report: dict, *, alpha: float = 0.1,
                                  weight_cap: float = DEFAULT_WEIGHT_CAP) -> dict:
    """Compute stratum-weighted CRC diagnostics from a `score_shift.report()` output.

    Uses target/source stratum histogram ratios as capped covariate-shift importance
    weights (arXiv:2106.11211, arXiv:2501.11413) and adds the finite-sample test-point
    term plus an explicit score-histogram TVD penalty. Never claims certification:
    score-histogram TVD is strictly a lower bound on joint (score, label) shift and
    cannot detect conditional-error drift within bins.
    """
    alpha_f, _ = _validate_alpha_bound(alpha, 1.0)
    if not _finite(weight_cap) or float(weight_cap) <= 0.0:
        raise ValueError("weight_cap must be a positive finite number")
    if not isinstance(shift_report, dict) or shift_report.get("schema") != "avdr.score-shift/1":
        raise ValueError("shift_report must be an avdr.score-shift/1 report")

    strata = shift_report.get("strata") or []
    support = shift_report.get("target_support") or {}
    complete = support.get("status") == "complete"
    tvd = shift_report.get("histogram_total_variation")
    tvd_val = float(tvd) if _finite(tvd) else 1.0

    # Expand stratum sufficient statistics directly (exact O(B), zero row expansion).
    # For each supported stratum j: n_j source observations each carry weight
    # w_j = min(weight_cap, target_mass_j / source_mass_j), with e_j errors (loss=1).
    w_sum = 0.0
    w_sq_sum = 0.0
    weighted_errors = 0.0
    clipped_mass = 0.0
    w_max = 0.0
    capped_strata = 0
    stratum_weights = []
    for idx, s in enumerate(strata):
        s_mass = s.get("source_histogram_mass")
        t_mass = s.get("target_histogram_mass")
        s_info = s.get("source") or {}
        n_j = int(s_info.get("labeled") or 0)
        e_j = int(s_info.get("errors") or 0)
        if s.get("source_support") != "supported" or not s_mass or not n_j:
            stratum_weights.append({"bin": idx, "supported": False, "weight": None, "capped": False})
            continue
        t_m = float(t_mass or 0.0)
        s_m = float(s_mass)
        raw_ratio = t_m / s_m
        capped = raw_ratio > float(weight_cap)
        w_j = min(float(weight_cap), raw_ratio)
        if capped:
            capped_strata += 1
            clipped_mass += max(0.0, t_m - w_j * s_m)
        if w_j > w_max:
            w_max = w_j
        w_sum += n_j * w_j
        w_sq_sum += n_j * (w_j * w_j)
        weighted_errors += e_j * w_j
        stratum_weights.append({
            "bin": idx,
            "supported": True,
            "raw_ratio": round(raw_ratio, 6),
            "weight": round(w_j, 6),
            "capped": capped,
            "source_labeled": n_j,
        })

    if not complete or w_sum <= 0.0 or w_max <= 0.0:
        return {
            "schema": SCHEMA,
            "certified": False,
            "status": "incomplete_support",
            "alpha": alpha_f,
            "weight_cap": float(weight_cap),
            "effective_sample_size": round((w_sum * w_sum / w_sq_sum), 4) if w_sq_sum > 0.0 else 0.0,
            "capped_strata": capped_strata,
            "clipped_target_mass": round(min(1.0, clipped_mass), 8),
            "max_stratum_weight": round(w_max, 6) if w_max > 0.0 else None,
            "wcrc_covariate_risk_bound": None,
            "wcrc_tvd_penalized_risk_bound": None,
            "passes_alpha_under_covariate_shift": False,
            "stratum_weights": stratum_weights,
            "tvd_caveat": "score_histogram_tvd_is_a_lower_bound_on_joint_shift",
        }

    ess = (w_sum * w_sum) / w_sq_sum if w_sq_sum > 0.0 else 0.0
    # Worst-case target test-point weight w_max = max_j w_j (scale-invariant).
    # Clipped target mass (when weight_cap binds) is conservatively bounded at loss 1.0,
    # guaranteeing wcrc_covariate_risk_bound >= reweighted_target_point_risk.
    denom = w_sum + w_max
    retained_mass = max(0.0, 1.0 - min(1.0, clipped_mass))
    retained_bound = min(1.0, (weighted_errors + w_max) / denom)
    cov_bound = min(1.0, retained_mass * retained_bound + min(1.0, clipped_mass))
    drift_penalty = (w_sum / denom) * tvd_val
    tvd_bound = min(1.0, cov_bound + drift_penalty)

    return {
        "schema": SCHEMA,
        "certified": False,
        "status": "diagnostic_computed",
        "alpha": alpha_f,
        "weight_cap": float(weight_cap),
        "effective_sample_size": round(ess, 4),
        "test_point_weight": round(w_max / denom, 8),
        "max_stratum_weight": round(w_max, 6),
        "capped_strata": capped_strata,
        "clipped_target_mass": round(min(1.0, clipped_mass), 8),
        "histogram_tvd": round(tvd_val, 8),
        "wcrc_covariate_risk_bound": round(cov_bound, 8),
        "wcrc_tvd_penalized_risk_bound": round(tvd_bound, 8),
        "passes_alpha_under_covariate_shift": cov_bound <= alpha_f + 1e-15,
        "passes_alpha_with_tvd_penalty": tvd_bound <= alpha_f + 1e-15,
        "stratum_weights": stratum_weights,
        "tvd_caveat": (
            "score_histogram_tvd_is_a_lower_bound_on_joint_shift: zero histogram TVD "
            "does not rule out conditional-error shift inside bins."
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
    parser.add_argument("input", type=Path, help="JSON input file for CRC/WCRC/Mondrian/MC evaluation")
    parser.add_argument("--mode", choices=("crc", "wcrc", "mondrian", "mc"), default="wcrc",
                        help="Evaluation mode (default: wcrc)")
    parser.add_argument("--alpha", type=float, default=0.1, help="Target risk level alpha (default: 0.1)")
    parser.add_argument("--decay", type=float, default=None, help="Optional geometric decay in (0, 1] for wcrc")
    parser.add_argument("--uniform-tvd", type=float, default=None, help="Uniform TVD drift penalty for wcrc")
    parser.add_argument("--min-group-samples", type=int, default=DEFAULT_MIN_GROUP_SAMPLES,
                        help="Minimum samples per group before global fallback in mondrian mode")
    parser.add_argument("--trials", type=int, default=200, help="Resampling trials for mc mode")
    parser.add_argument("--seed", type=int, default=0, help="PRNG seed for mc mode")
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("input exceeds byte limit")
        doc = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant)
        if not isinstance(doc, dict):
            raise ValueError("input must be a JSON object")
        if args.mode == "crc":
            body = conformal_risk_control(
                doc["loss_matrix"], doc["grid"], alpha=args.alpha, loss_bound=doc.get("loss_bound", 1.0)
            )
        elif args.mode == "wcrc":
            body = weighted_conformal_risk_control(
                doc["loss_matrix"], doc["grid"], alpha=args.alpha,
                weights=doc.get("weights"), decay=args.decay if args.decay is not None else doc.get("decay"),
                tvd_shifts=doc.get("tvd_shifts"),
                uniform_tvd=args.uniform_tvd if args.uniform_tvd is not None else doc.get("uniform_tvd", 0.0),
                loss_bound=doc.get("loss_bound", 1.0), weight_cap=doc.get("weight_cap"),
            )
        elif args.mode == "mondrian":
            body = fit_mondrian_thresholds(
                doc["rows"], doc["grid"], alpha=args.alpha, min_group_samples=args.min_group_samples
            )
        else:
            body = monte_carlo_conformal_risk(
                doc["rows"], doc["grid"], alpha=args.alpha, trials=args.trials, seed=args.seed
            )
        out = {"schema": SCHEMA, "scope": "offline_conformal_diagnostic", "certified": False, "result": body}
    except (ValueError, KeyError, OSError, UnicodeError, RecursionError) as exc:
        parser.exit(2, f"weighted-crc: {exc}\n")
    print(json.dumps(out, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
