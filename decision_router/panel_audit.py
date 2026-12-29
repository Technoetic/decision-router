"""Offline multi-model panel audit, failure-dependence routing, and decision basis provenance.

Pure Python 3.10+ standard library only; reads local JSON files and sends nothing.

Methodological inspirations (patterns reimplemented without copying upstream code):
- CopRoute (Kasa et al., arXiv:2610.13276): dependence-aware complementary escalation
  selection and joint-failure risk vs independence-baseline comparison.
- Judging Without Gold (Mohammadi, arXiv:2612.28080; mohammadi-hadi/judgepanel, MIT)
  and Bayesian Calibration of Win Rate Estimation (Gao et al., arXiv:2411.04424):
  Bayesian-regularized Dawid-Skene EM to recover per-model confusion matrices and class
  prevalence from multi-model disagreement logs without gold labels, paired with explicit
  correlation failure-mode warnings.
- Nine Judges, Two Effective Votes (Kohli, arXiv:2605.29800): effective independent vote
  count n_eff quantifying how correlated errors shrink panel reliability.
- BioQ /overlay and /ot_stage_basis provenance conventions: structured decision-basis
  classification separating primary/corroborated judgments from uncalibrated or fallback proxies.
"""

import argparse
import json
import math
from pathlib import Path

from .calibration import binomial_upper_bound

SCHEMA = "avdr.panel-audit/1"
MAX_INPUT_BYTES = 4 * 1024 * 1024
MAX_ITEMS = 50_000
MAX_MODELS = 16
MAX_CLASSES = 32
DEFAULT_DELTA = 0.05
DEFAULT_PRIOR_ALPHA = 1.0
DEFAULT_MAX_ITER = 100
DEFAULT_TOL = 1e-7

DECISION_BASIS_LEVELS = (
    "tiebreaker_consensus",
    "corroborated_cascade",
    "calibrated_single",
    "uncalibrated_single",
    "conflict_unresolved",
    "fallback_proxy",
    "abstained",
)


def _is_finite_number(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _is_valid_label(value) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return True
    if isinstance(value, int):
        return True
    if isinstance(value, str):
        return 0 < len(value) <= 64
    return False


def _label_key(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _validate_observations(observations, *, min_classes: int = 2) -> tuple[list[dict[str, str | None]], list[str], list[str]]:
    """Validate list of {model: label|None} rows and extract sorted models and classes."""
    if not isinstance(observations, list) or not observations or len(observations) > MAX_ITEMS:
        raise ValueError(f"observations must be a non-empty list of at most {MAX_ITEMS} items")
    models_set: set[str] = set()
    classes_set: set[str] = set()
    cleaned: list[dict[str, str | None]] = []
    for idx, row in enumerate(observations):
        if not isinstance(row, dict) or not row:
            raise ValueError(f"observations[{idx}] must be a non-empty object")
        norm_row: dict[str, str | None] = {}
        for model, label in row.items():
            if not isinstance(model, str) or not 0 < len(model) <= 80:
                raise ValueError(f"observations[{idx}] has invalid model name")
            if not _is_valid_label(label):
                raise ValueError(f"observations[{idx}][{model!r}] has invalid label")
            models_set.add(model)
            if label is None:
                norm_row[model] = None
            else:
                lk = _label_key(label)
                norm_row[model] = lk
                classes_set.add(lk)
        cleaned.append(norm_row)
    models = sorted(models_set)
    classes = sorted(classes_set)
    if not 2 <= len(models) <= MAX_MODELS:
        raise ValueError(f"observations must include between 2 and {MAX_MODELS} distinct models")
    if not min_classes <= len(classes) <= MAX_CLASSES:
        raise ValueError(f"observations must include between {min_classes} and {MAX_CLASSES} distinct classes")
    return cleaned, models, classes


def dawid_skene_em(observations, *, classes=None, prior_alpha: float = DEFAULT_PRIOR_ALPHA,
                   max_iter: int = DEFAULT_MAX_ITER, tol: float = DEFAULT_TOL,
                   include_posteriors: bool = False) -> dict:
    """Fit Bayesian-regularized Dawid-Skene EM on multi-model disagreement logs.

    Dirichlet smoothing (prior_alpha > 0) avoids degenerate zero probabilities
    in confusion matrices while preserving symmetry. Does NOT assume gold labels;
    when models share correlated errors, conditional-independence violations can
    inflate estimated sensitivities (arXiv:2612.28080) — pair with effective_votes().
    """
    if not _is_finite_number(prior_alpha) or float(prior_alpha) <= 0.0 or float(prior_alpha) > 1000.0:
        raise ValueError("prior_alpha must be a finite number in (0, 1000]")
    if type(max_iter) is not int or not 1 <= max_iter <= 2000:
        raise ValueError("max_iter must be an integer in [1, 2000]")
    if not _is_finite_number(tol) or float(tol) <= 0.0 or float(tol) >= 1.0:
        raise ValueError("tol must be a finite number in (0, 1)")

    cleaned, models, obs_classes = _validate_observations(observations, min_classes=2)
    if classes is not None:
        if (not isinstance(classes, list) or len(classes) < 2 or len(classes) > MAX_CLASSES
                or any(c is None or not _is_valid_label(c) for c in classes)):
            raise ValueError(f"classes must be a list of 2 to {MAX_CLASSES} valid non-null labels")
        class_list = list(dict.fromkeys(_label_key(c) for c in classes))
        if len(class_list) < 2:
            raise ValueError("classes must contain at least 2 distinct labels")
        if set(obs_classes) - set(class_list):
            raise ValueError("observations contain labels absent from classes")
    else:
        class_list = obs_classes

    n = len(cleaned)
    c_count = len(class_list)
    c_index = {c: i for i, c in enumerate(class_list)}
    alpha = float(prior_alpha)

    # Encode observations once for fast inner EM loops.
    encoded: list[list[tuple[int, int]]] = []
    m_index = {m: idx for idx, m in enumerate(models)}
    obs_per_model = [0] * len(models)
    for row in cleaned:
        pairs = []
        for m, lk in row.items():
            if lk is not None:
                mi = m_index[m]
                pairs.append((mi, c_index[lk]))
                obs_per_model[mi] += 1
        encoded.append(pairs)

    # Initialize item posteriors with soft empirical majority vote (breaks label switching).
    posteriors: list[list[float]] = []
    for pairs in encoded:
        counts = [0.05] * c_count
        for _, ci in pairs:
            counts[ci] += 1.0
        total = math.fsum(counts)
        posteriors.append([v / total for v in counts])

    # Pre-allocate parameters.
    pi = [1.0 / c_count] * c_count
    # theta[m][true_c][obs_k]
    theta = [[[0.0] * c_count for _ in range(c_count)] for _ in range(len(models))]

    prev_ll: float | None = None
    converged = False
    iters = 0
    for it in range(1, max_iter + 1):
        iters = it
        # M-step: prevalence pi with Dirichlet(alpha) prior.
        class_mass = [0.0] * c_count
        for q in posteriors:
            for c in range(c_count):
                class_mass[c] += q[c]
        pi_denom = n + c_count * alpha
        pi = [(class_mass[c] + alpha) / pi_denom for c in range(c_count)]

        # M-step: confusion matrices with weak diagonal preference only via Dirichlet smoothing.
        # Symmetric Dirichlet(alpha) keeps all off-diagonals unbiased.
        for m in range(len(models)):
            for c in range(c_count):
                row_counts = [alpha] * c_count
                theta[m][c] = row_counts
        for i, pairs in enumerate(encoded):
            q = posteriors[i]
            for mi, ki in pairs:
                mat = theta[mi]
                for c in range(c_count):
                    mat[c][ki] += q[c]
        for m in range(len(models)):
            for c in range(c_count):
                row_sum = math.fsum(theta[m][c])
                theta[m][c] = [v / row_sum for v in theta[m][c]]

        # E-step: compute log-likelihood and normalized posteriors.
        log_pi = [math.log(max(p, 1e-300)) for p in pi]
        log_theta = [
            [[math.log(max(v, 1e-300)) for v in row] for row in mat]
            for mat in theta
        ]
        total_ll = 0.0
        for i, pairs in enumerate(encoded):
            log_q = list(log_pi)
            for mi, ki in pairs:
                lt = log_theta[mi]
                for c in range(c_count):
                    log_q[c] += lt[c][ki]
            peak = max(log_q)
            weights = [math.exp(max(-700.0, v - peak)) for v in log_q]
            z = math.fsum(weights)
            total_ll += peak + math.log(max(z, 1e-300))
            posteriors[i] = [w / z for w in weights]

        if prev_ll is not None and abs(total_ll - prev_ll) <= float(tol) * (1.0 + abs(prev_ll)):
            converged = True
            prev_ll = total_ll
            break
        prev_ll = total_ll

    # Summarize per-model confusion matrices and implied overall accuracy under estimated pi.
    model_summaries = {}
    for mi, m in enumerate(models):
        conf = {
            class_list[c]: {
                class_list[k]: round(theta[mi][c][k], 6)
                for k in range(c_count)
            }
            for c in range(c_count)
        }
        recalls = {class_list[c]: round(theta[mi][c][c], 6) for c in range(c_count)}
        est_acc = math.fsum(pi[c] * theta[mi][c][c] for c in range(c_count))
        model_summaries[m] = {
            "observed_items": obs_per_model[mi],
            "estimated_accuracy": round(est_acc, 6),
            "per_class_recall": recalls,
            "confusion_matrix": conf,
        }

    # Mean normalized posterior entropy measures panel consensus certainty.
    log_c = math.log(c_count)
    entropies = []
    for q in posteriors:
        ent = -math.fsum(p * math.log(p) for p in q if p > 0.0) / log_c
        entropies.append(max(0.0, min(1.0, ent)))
    mean_entropy = math.fsum(entropies) / n

    result = {
        "n_items": n,
        "classes": class_list,
        "prior_alpha": alpha,
        "iterations": iters,
        "converged": converged,
        "log_likelihood": round(prev_ll, 6),
        "prevalence": {class_list[c]: round(pi[c], 6) for c in range(c_count)},
        "mean_posterior_entropy": round(mean_entropy, 6),
        "models": model_summaries,
        "caveat": (
            "Dawid-Skene assumes conditionally independent model errors given the latent class. "
            "Correlated judges inflate estimated accuracy and bias prevalence; verify with "
            "effective_votes() and labeled spot checks."
        ),
    }
    if include_posteriors:
        result["item_posteriors"] = [
            {class_list[c]: round(q[c], 6) for c in range(c_count)}
            for q in posteriors
        ]
    return result


def _pearson_binary(xs: list[int], ys: list[int]) -> float | None:
    """Pearson/Phi correlation for two equal-length binary sequences; None if zero variance."""
    n = len(xs)
    if n < 2:
        return None
    mx = math.fsum(xs) / n
    my = math.fsum(ys) / n
    vx = math.fsum((x - mx) ** 2 for x in xs)
    vy = math.fsum((y - my) ** 2 for y in ys)
    if vx <= 0.0 or vy <= 0.0:
        return None
    cov = math.fsum((x - mx) * (y - my) for x, y in zip(xs, ys))
    return max(-1.0, min(1.0, cov / math.sqrt(vx * vy)))


def _cohen_kappa(xs: list[str], ys: list[str]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    agree = sum(1 for a, b in zip(xs, ys) if a == b) / n
    labels = set(xs) | set(ys)
    pe = math.fsum((xs.count(lbl) / n) * (ys.count(lbl) / n) for lbl in labels)
    if abs(1.0 - pe) <= 1e-12:
        return None
    return max(-1.0, min(1.0, (agree - pe) / (1.0 - pe)))


def effective_votes(observations, *, gold=None) -> dict:
    """Estimate effective independent votes n_eff across a panel of decision models.

    Implements the correlated-panel reliability audit motivated by
    "Nine Judges, Two Effective Votes" (Kohli, arXiv:2605.29800):
      n_eff = M / (1 + (M - 1) * rho_bar)  (clamped to [1, M] for rho_bar >= 0).

    When `gold` labels are supplied, rho_ij is the exact Pearson/Phi correlation of
    binary model error indicators. Without gold labels, computes unsupervised
    pairwise agreement and Cohen's kappa and explicitly notes that error correlation
    cannot be certified without ground-truth labels.
    """
    cleaned, models, _ = _validate_observations(observations, min_classes=1)
    m_count = len(models)
    n = len(cleaned)
    total_pairs = m_count * (m_count - 1) // 2

    if gold is not None:
        if not isinstance(gold, list) or len(gold) != n:
            raise ValueError("gold must be a list matching observations length")
        if any(g is None or not _is_valid_label(g) for g in gold):
            raise ValueError("gold labels must be non-null valid labels")
        gold_keys = [_label_key(g) for g in gold]
        # Per-model binary error arrays over observed items.
        errors = {m: [] for m in models}
        error_rates = {}
        degenerate = []
        for m in models:
            vals = [1 if row.get(m) != gold_keys[i] else 0 for i, row in enumerate(cleaned) if row.get(m) is not None]
            errors[m] = vals
            rate = math.fsum(vals) / len(vals) if vals else None
            error_rates[m] = round(rate, 6) if rate is not None else None
            if len(vals) < 2 or rate in (0.0, 1.0):
                degenerate.append(m)

        pairwise = {}
        rhos = []
        for i, ma in enumerate(models):
            for mb in models[i + 1:]:
                xs, ys = [], []
                for idx, row in enumerate(cleaned):
                    if row.get(ma) is not None and row.get(mb) is not None:
                        xs.append(1 if row[ma] != gold_keys[idx] else 0)
                        ys.append(1 if row[mb] != gold_keys[idx] else 0)
                rho = _pearson_binary(xs, ys)
                pair_key = f"{ma}__vs__{mb}"
                pairwise[pair_key] = {
                    "n_shared": len(xs),
                    "error_correlation": round(rho, 6) if rho is not None else None,
                }
                if rho is not None:
                    rhos.append(rho)
        mean_rho = math.fsum(rhos) / len(rhos) if rhos else None
        if mean_rho is None:
            n_eff = None
        else:
            # Variance-inflation effective sample size for M equal-weight correlated votes.
            denom = 1.0 + (m_count - 1) * max(0.0, mean_rho)
            n_eff = max(1.0, min(float(m_count), m_count / denom))
        return {
            "mode": "gold_error_correlation",
            "n_items": n,
            "n_models": m_count,
            "models": models,
            "error_rates": error_rates,
            "degenerate_models": degenerate,
            "evaluated_pairs": len(rhos),
            "total_pairs": total_pairs,
            "mean_pairwise_error_correlation": round(mean_rho, 6) if mean_rho is not None else None,
            "effective_votes": round(n_eff, 6) if n_eff is not None else None,
            "voting_efficiency": round(n_eff / m_count, 6) if n_eff is not None else None,
            "high_correlation_warning": bool(mean_rho is not None and mean_rho >= 0.3),
            "pairwise": pairwise,
        }

    # Unsupervised mode: pairwise agreement and Cohen's kappa only.
    pairwise = {}
    kappas = []
    agreements = []
    for i, ma in enumerate(models):
        for mb in models[i + 1:]:
            xs, ys = [], []
            for row in cleaned:
                if row.get(ma) is not None and row.get(mb) is not None:
                    xs.append(row[ma])
                    ys.append(row[mb])
            agr = (sum(1 for a, b in zip(xs, ys) if a == b) / len(xs)) if xs else None
            kap = _cohen_kappa(xs, ys)
            pairwise[f"{ma}__vs__{mb}"] = {
                "n_shared": len(xs),
                "raw_agreement": round(agr, 6) if agr is not None else None,
                "cohen_kappa": round(kap, 6) if kap is not None else None,
            }
            if agr is not None:
                agreements.append(agr)
            if kap is not None:
                kappas.append(kap)
    mean_kappa = math.fsum(kappas) / len(kappas) if kappas else None
    mean_agr = math.fsum(agreements) / len(agreements) if agreements else None
    return {
        "mode": "unsupervised_agreement",
        "n_items": n,
        "n_models": m_count,
        "models": models,
        "mean_raw_agreement": round(mean_agr, 6) if mean_agr is not None else None,
        "mean_cohen_kappa": round(mean_kappa, 6) if mean_kappa is not None else None,
        "effective_votes": None,
        "high_agreement_warning": bool(mean_kappa is not None and mean_kappa >= 0.85),
        "pairwise": pairwise,
        "caveat": (
            "Without gold labels, raw agreement and Cohen's kappa cannot separate shared "
            "correctness from shared errors; supply gold labels for error-correlation n_eff."
        ),
    }


def failure_dependence_matrix(observations, gold, *, delta: float = DEFAULT_DELTA) -> dict:
    """Compute empirical joint and conditional failure rates across model pairs (CopRoute).

    For each ordered pair (m1 -> m2) evaluated on items where both models answered:
    - joint_failure_rate: P(E_m1=1 and E_m2=1)
    - joint_failure_ucb: exact Clopper-Pearson upper bound at confidence 1 - delta
    - conditional_failure_rate: P(E_m2=1 | E_m1=1)
    - independence_baseline: P(E_m1=1) * P(E_m2=1)
    - independence_optimism_gap: joint_failure_rate - independence_baseline
      (> 0 means assuming independence underestimates simultaneous failure risk).
    """
    if not _is_finite_number(delta) or not 0.0 < float(delta) < 0.5:
        raise ValueError("delta must be a finite number in (0, 0.5)")
    cleaned, models, _ = _validate_observations(observations, min_classes=1)
    n = len(cleaned)
    if not isinstance(gold, list) or len(gold) != n or any(g is None or not _is_valid_label(g) for g in gold):
        raise ValueError("gold must be a non-null list matching observations length")
    gold_keys = [_label_key(g) for g in gold]

    single = {}
    for m in models:
        obs_n = 0
        errs = 0
        for i, row in enumerate(cleaned):
            if row.get(m) is not None:
                obs_n += 1
                if row[m] != gold_keys[i]:
                    errs += 1
        rate = errs / obs_n if obs_n else None
        single[m] = {
            "n": obs_n,
            "errors": errs,
            "error_rate": round(rate, 6) if rate is not None else None,
            "error_ucb": round(binomial_upper_bound(errs, obs_n, float(delta)), 6) if obs_n else None,
        }

    pairs: dict[str, dict[str, dict]] = {m: {} for m in models}
    for m1 in models:
        for m2 in models:
            if m1 == m2:
                continue
            shared = 0
            e1_cnt = 0
            e2_cnt = 0
            both = 0
            for i, row in enumerate(cleaned):
                if row.get(m1) is not None and row.get(m2) is not None:
                    shared += 1
                    e1 = int(row[m1] != gold_keys[i])
                    e2 = int(row[m2] != gold_keys[i])
                    e1_cnt += e1
                    e2_cnt += e2
                    if e1 and e2:
                        both += 1
            if shared == 0:
                pairs[m1][m2] = {
                    "n_shared": 0, "joint_errors": 0, "first_errors": 0,
                    "joint_failure_rate": None, "joint_failure_ucb": None,
                    "conditional_failure_rate": None, "independence_baseline": None,
                    "independence_optimism_gap": None,
                }
                continue
            p1 = e1_cnt / shared
            p2 = e2_cnt / shared
            p_joint = both / shared
            indep = p1 * p2
            cond = (both / e1_cnt) if e1_cnt else None
            ucb = binomial_upper_bound(both, shared, float(delta))
            pairs[m1][m2] = {
                "n_shared": shared,
                "joint_errors": both,
                "first_errors": e1_cnt,
                "joint_failure_rate": round(p_joint, 6),
                "joint_failure_ucb": round(ucb, 6),
                "conditional_failure_rate": round(cond, 6) if cond is not None else None,
                "independence_baseline": round(indep, 6),
                "independence_optimism_gap": round(p_joint - indep, 6),
            }
    return {
        "delta": float(delta),
        "n_items": n,
        "models": models,
        "single_model": single,
        "pairs": pairs,
    }


def select_complementary_model(first_model: str, candidates: list[str],
                               failure_dependence: dict[str, dict[str, float]], *,
                               costs: dict[str, float] | None = None,
                               cost_weight: float = 0.0) -> dict | None:
    """Choose the lowest-risk complementary escalation target given first_model (CopRoute).

    `failure_dependence` maps `first_model -> {candidate_model: conditional_or_joint_failure}`
    with values in [0, 1] (either pre-fitted from `failure_dependence_matrix` or supplied
    in settings). Returns None when no candidate has a finite score in `failure_dependence`
    so the caller falls back cleanly to its default escalation order.
    """
    if not isinstance(first_model, str) or not isinstance(candidates, (list, tuple)):
        return None
    if not _is_finite_number(cost_weight) or float(cost_weight) < 0.0 or float(cost_weight) > 10.0:
        raise ValueError("cost_weight must be a finite number in [0, 10]")
    row = failure_dependence.get(first_model) if isinstance(failure_dependence, dict) else None
    if not isinstance(row, dict):
        return None

    dedup_candidates = [c for c in dict.fromkeys(candidates) if c != first_model]
    cost_map = costs if isinstance(costs, dict) else {}
    valid_costs = [float(cost_map[c]) for c in dedup_candidates
                   if c in cost_map and _is_finite_number(cost_map[c]) and float(cost_map[c]) >= 0.0]
    max_cost = max(valid_costs) if valid_costs and max(valid_costs) > 0.0 else 1.0

    scored = []
    for idx, cand in enumerate(dedup_candidates):
        if cand not in row:
            continue
        raw_val = row[cand]
        if isinstance(raw_val, dict):
            # Support direct consumption of failure_dependence_matrix()['pairs'] entries.
            risk = raw_val.get("joint_failure_ucb")
            if risk is None:
                risk = raw_val.get("conditional_failure_rate")
        else:
            risk = raw_val
        if not _is_finite_number(risk) or not 0.0 <= float(risk) <= 1.0:
            continue
        norm_cost = (float(cost_map[cand]) / max_cost) if cand in cost_map and _is_finite_number(cost_map[cand]) else 0.0
        objective = float(risk) + float(cost_weight) * max(0.0, norm_cost)
        scored.append((objective, float(risk), idx, cand))

    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    best_obj, best_risk, _, best_model = scored[0]
    return {
        "first_model": first_model,
        "selected": best_model,
        "risk": round(best_risk, 6),
        "objective": round(best_obj, 6),
        "cost_weight": float(cost_weight),
        "ranking": [
            {"model": cand, "risk": round(r, 6), "objective": round(obj, 6)}
            for obj, r, _, cand in scored
        ],
    }


def coproute_set_risk(observations, gold, *, first_model: str, candidates: list[str] | None = None,
                      costs: dict[str, float] | None = None, delta: float = DEFAULT_DELTA,
                      cost_weight: float = 0.0) -> dict:
    """Evaluate CopRoute dependence-aware escalation pairs from labeled panel logs."""
    dep = failure_dependence_matrix(observations, gold, delta=delta)
    if first_model not in dep["models"]:
        raise ValueError(f"first_model {first_model!r} not in observations")
    cands = [m for m in (candidates or dep["models"]) if m != first_model and m in dep["models"]]
    if not cands:
        raise ValueError("at least one distinct candidate escalation model is required")
    selected = select_complementary_model(
        first_model, cands, dep["pairs"], costs=costs, cost_weight=cost_weight
    )
    pair_details = {c: dep["pairs"][first_model][c] for c in cands}
    return {
        "first_model": first_model,
        "first_model_error_rate": dep["single_model"][first_model]["error_rate"],
        "candidates": cands,
        "delta": float(delta),
        "cost_weight": float(cost_weight),
        "selection": selected,
        "pair_risks": pair_details,
    }


def decision_basis_record(*, primary_model: str, escalated: bool = False,
                          review_model: str | None = None, agreed: bool | None = None,
                          tiebreaker_model: str | None = None,
                          tiebreaker_consensus: bool | None = None,
                          fell_back: bool = False, calibrated: bool = False,
                          abstained: bool = False) -> dict:
    """Classify the evidence basis behind a routing judgment (BioQ /ot_stage_basis pattern).

    Separates corroborated multi-model consensus from calibrated single-model
    judgments, uncalibrated single-model advice, unresolved conflicts, and
    fallback proxies so downstream consumers never conflate them.
    """
    corroborating = [primary_model]
    if escalated and review_model:
        corroborating.append(review_model)
    if tiebreaker_model:
        corroborating.append(tiebreaker_model)

    if abstained:
        basis = "abstained"
        strength_tier = "none"
    elif fell_back:
        basis = "fallback_proxy"
        strength_tier = "proxy"
    elif tiebreaker_model is not None:
        if tiebreaker_consensus:
            basis = "tiebreaker_consensus"
            strength_tier = "corroborated"
        else:
            basis = "conflict_unresolved"
            strength_tier = "contested"
    elif escalated:
        if agreed:
            basis = "corroborated_cascade"
            strength_tier = "corroborated"
        else:
            basis = "conflict_unresolved"
            strength_tier = "contested"
    elif calibrated:
        basis = "calibrated_single"
        strength_tier = "single_calibrated"
    else:
        basis = "uncalibrated_single"
        strength_tier = "single_raw"

    return {
        "basis": basis,
        "strength_tier": strength_tier,
        "corroborating_models": corroborating,
        "independent_models_consulted": len(dict.fromkeys(corroborating)),
    }


def audit_panel(document: dict, *, prior_alpha: float = DEFAULT_PRIOR_ALPHA,
                delta: float = DEFAULT_DELTA, cost_weight: float = 0.0) -> dict:
    """Run full offline panel audit: Dawid-Skene EM, effective votes, and optional CopRoute."""
    if not isinstance(document, dict):
        raise ValueError("input must be a JSON object")
    allowed = {"observations", "gold", "classes", "first_model", "candidates", "costs"}
    extra = set(document) - allowed
    if extra:
        raise ValueError("unexpected input keys: " + ", ".join(sorted(extra)))
    observations = document.get("observations")
    gold = document.get("gold")
    ds = dawid_skene_em(observations, classes=document.get("classes"), prior_alpha=prior_alpha)
    ev = effective_votes(observations, gold=gold)
    coproute = None
    if gold is not None and document.get("first_model") is not None:
        coproute = coproute_set_risk(
            observations,
            gold,
            first_model=document["first_model"],
            candidates=document.get("candidates"),
            costs=document.get("costs"),
            delta=delta,
            cost_weight=cost_weight,
        )
    return {
        "schema": SCHEMA,
        "scope": "offline_panel_audit",
        "certified": False,
        "dawid_skene": ds,
        "effective_votes": ev,
        "coproute": coproute,
        "note": (
            "Offline panel audit over local model disagreement logs. Dawid-Skene estimates "
            "assume conditional independence given the true label and can overestimate accuracy "
            "on correlated panels; pair with gold-labeled n_eff and CopRoute joint-failure bounds."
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
    parser.add_argument("input", type=Path, help="JSON file with observations and optional gold/first_model/costs")
    parser.add_argument("--prior-alpha", type=float, default=DEFAULT_PRIOR_ALPHA,
                        help="Dirichlet smoothing prior for Dawid-Skene EM (default: 1.0)")
    parser.add_argument("--delta", type=float, default=DEFAULT_DELTA,
                        help="Failure probability for CopRoute Clopper-Pearson UCB (default: 0.05)")
    parser.add_argument("--cost-weight", type=float, default=0.0,
                        help="Normalized cost weight for CopRoute candidate ranking (default: 0.0)")
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("input exceeds byte limit")
        doc = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant)
        result = audit_panel(doc, prior_alpha=args.prior_alpha, delta=args.delta, cost_weight=args.cost_weight)
    except (ValueError, OSError, UnicodeError, RecursionError) as exc:
        parser.exit(2, f"panel-audit: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
