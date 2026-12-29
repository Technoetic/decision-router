"""Opt-in shadow policy logging, boundary exploration and off-policy evaluation.

A candidate escalation threshold is evaluated beside the live threshold. With
``epsilon = 0`` this is pure shadow logging: the candidate decision is recorded
and routing is unchanged. With ``epsilon > 0``, when the candidate disagrees
with the live policy inside a band around the live threshold, the candidate
action is taken with probability ``epsilon`` and the live action otherwise.
The propensity of the action actually taken is recorded either way, which is
what later off-policy evaluation needs. Outside the band, or when the two
policies agree, the action is deterministic and its propensity is 1.

The log holds no prompt text, answer text, label names or catalog entries: a
random event id, the model name, numeric strength/margin, thresholds, actions
and the propensity only. Rewards are never invented here; a user who labels an
event adds a numeric ``reward`` to a copy of the row before running the OPE
estimators (IPS, SNIPS and doubly robust, following the Open Bandit Pipeline
pattern, Apache-2.0; no code or dependency is taken from it).
"""

from dataclasses import dataclass
import json
import math
import re
import secrets
import time

from .calibration import SettingError
from .host import state_db_path
from .providers import ERRORS, JEV, PPLX

_SHADOW_MODELS = frozenset({JEV, PPLX})

# Fixed two-way failure taxonomy (v0.17.0, Hydra sections 4.2 and 7.1).
#   none            a real outcome
#   infra           infrastructure failure: excluded from bandit learning
#   policy          policy/timeout-after-send/malformed reply: reward 0 (error-as-zero)
#   not_an_outcome  local cap, budget skip, configuration error: neither outcome nor failure
FAILURE_KINDS = ("none", "infra", "policy", "not_an_outcome")
_INFRA_CODES = frozenset({"transport", "rate_limit", "http_error", "authentication"})
_POLICY_CODES = frozenset({"malformed_response"})
_NOT_OUTCOME_CODES = frozenset({"local_cap", "missing_api_key", "invalid_input", "sensitive_input",
                                "unsupported_model"})


def classify_failure(code, stage: str = "before_send") -> str:
    """Classify a provider error code and send stage into one fixed failure kind.

    Unknown codes are excluded from training and evaluation (fail closed) rather
    than being scored as a policy failure.
    """
    if code is None:
        return "none"
    if code in _INFRA_CODES:
        return "infra"
    if code == "timeout":
        return "infra" if stage == "before_send" else "policy"
    if code in _POLICY_CODES:
        return "policy"
    if code in _NOT_OUTCOME_CODES:
        return "not_an_outcome"
    return "not_an_outcome"


def is_failure_kind(value) -> bool:
    return isinstance(value, str) and value in FAILURE_KINDS


SCHEMA = "avdr.shadow/1"
MAX_SHADOW_BYTES = 256 * 1024
MAX_OPE_ROWS = 20000
DEFAULT_SWITCH_TAU = 10.0
DEFAULT_OPE_ALPHA = 0.05
ACTIONS = ("accept", "escalate")
_OVERRIDES = frozenset({"cost_budget", "daily_cap"})
_EVENT_ID = re.compile(r"^[0-9a-f]{32}$")
_SHADOW_KEYS = ("enabled", "threshold", "epsilon", "band")
_RANGE = ('an object with only enabled, threshold, epsilon and band; threshold above 0 '
          'and at most 1, epsilon from 0 to 0.5, band from 0 to 0.5')


@dataclass(frozen=True)
class ShadowConfig:
    threshold: float = 0.7
    epsilon: float = 0.0
    band: float = 0.1


def _valid_number(value, low, high, *, inclusive_low=True):
    if type(value) not in (int, float):
        return False
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        return False
    return (low <= value if inclusive_low else low < value) and value <= high


def load_config(settings: dict) -> ShadowConfig | None:
    """Validate optional shadow-policy settings; None when disabled (the default)."""
    raw = settings.get("shadow_policy")
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - set(_SHADOW_KEYS):
        raise SettingError("shadow_policy", _RANGE)
    if type(raw.get("enabled", False)) is not bool:
        raise SettingError("shadow_policy.enabled", "true or false")
    if not raw.get("enabled", False):
        return None
    threshold = raw.get("threshold", 0.7)
    if not _valid_number(threshold, 0.0, 1.0, inclusive_low=False):
        raise SettingError("shadow_policy.threshold", "a number above 0 and at most 1")
    epsilon = raw.get("epsilon", 0.0)
    if not _valid_number(epsilon, 0.0, 0.5):
        raise SettingError("shadow_policy.epsilon", "a number from 0 to 0.5")
    band = raw.get("band", 0.1)
    if not _valid_number(band, 0.0, 0.5):
        raise SettingError("shadow_policy.band", "a number from 0 to 0.5")
    return ShadowConfig(threshold=float(threshold), epsilon=float(epsilon), band=float(band))


def decide(*, strength: float, current_threshold: float, candidate_threshold: float,
           margin_trigger: bool = False, epsilon: float = 0.0, band: float = 0.1,
           draw: float | None = None) -> dict:
    """Choose the live action, exploring the candidate action with prob. epsilon.

    Exploration is eligible only where the policies disagree and the strength
    is within ``band`` of the live threshold. To give every disagreement
    support, set ``band`` at least as large as the gap between the thresholds.
    ``draw`` is injectable for tests; by default a fresh uniform draw is used.
    """
    for name, value, low, high in (
            ("strength", strength, 0.0, 1.0),
            ("current_threshold", current_threshold, 0.0, 1.0),
            ("candidate_threshold", candidate_threshold, 0.0, 1.0),
            ("epsilon", epsilon, 0.0, 0.5),
            ("band", band, 0.0, 0.5)):
        if not _valid_number(value, low, high, inclusive_low=name not in
                             ("current_threshold", "candidate_threshold")):
            raise ValueError(f"invalid {name}")
    if type(margin_trigger) is not bool:
        raise ValueError("invalid margin_trigger")
    current = strength < current_threshold or margin_trigger
    candidate = strength < candidate_threshold or margin_trigger
    eligible = current != candidate and abs(strength - current_threshold) <= band and epsilon > 0
    explored = False
    if eligible:
        if draw is None:
            draw = secrets.randbelow(1_000_000) / 1_000_000
        if not _valid_number(draw, 0.0, 1.0) or draw >= 1.0:
            raise ValueError("invalid draw")
        explored = draw < epsilon
    action = candidate if explored else current
    if explored:
        propensity = float(epsilon)
    elif eligible:
        propensity = 1.0 - float(epsilon)
    else:
        propensity = 1.0
    return {
        "current_action": "escalate" if current else "accept",
        "candidate_action": "escalate" if candidate else "accept",
        "logging_action": "escalate" if action else "accept",
        "escalate": action,
        "eligible": eligible,
        "explored": explored,
        "propensity": propensity,
    }


def _clean_record(event: dict) -> dict | None:
    """Rebuild a shadow row from fixed fields and numbers only, or return None."""
    if not isinstance(event, dict):
        return None
    event_id = event.get("event_id")
    if not isinstance(event_id, str) or not _EVENT_ID.fullmatch(event_id):
        return None
    model = event.get("model")
    if model not in _SHADOW_MODELS:
        return None
    numbers = {}
    for key, low, high in (("strength", 0.0, 1.0), ("current_threshold", 0.0, 1.0),
                           ("candidate_threshold", 0.0, 1.0), ("epsilon", 0.0, 0.5),
                           ("band", 0.0, 0.5)):
        value = event.get(key)
        if not _valid_number(value, low, high, inclusive_low=key == "strength"
                             or key in ("epsilon", "band")):
            return None
        numbers[key] = round(float(value), 6)
    margin = event.get("margin")
    if margin is not None:
        if not _valid_number(margin, 0.0, 1.0):
            return None
        margin = round(float(margin), 6)
    propensity = event.get("propensity")
    if propensity is not None:
        if not _valid_number(propensity, 0.0, 1.0, inclusive_low=False):
            return None
        propensity = round(float(propensity), 6)
    if event.get("logging_action") not in ACTIONS or event.get("candidate_action") not in ACTIONS:
        return None
    if type(event.get("explored")) is not bool:
        return None
    agreed = event.get("agreed")
    meta_verified = event.get("meta_verified")
    if agreed is not None and type(agreed) is not bool:
        return None
    if meta_verified is not None and type(meta_verified) is not bool:
        return None
    override = event.get("override")
    if override is not None and override not in _OVERRIDES:
        return None
    failure_kind = event.get("failure_kind")
    if failure_kind is not None and failure_kind not in FAILURE_KINDS:
        return None
    failure_code = event.get("failure_code")
    if failure_code is not None and failure_code not in ERRORS:
        return None
    if failure_kind is None and failure_code is not None:
        failure_kind = classify_failure(failure_code)
    ts = event.get("ts")
    if ts is not None and not _valid_number(ts, 0.0, 1e12):
        return None
    row = {
        "schema": SCHEMA,
        "ts": round(float(ts), 3) if ts is not None else round(time.time(), 3),
        "event_id": event_id,
        "model": model,
        **numbers,
        "margin": margin,
        "logging_action": event["logging_action"],
        "candidate_action": event["candidate_action"],
        "propensity": propensity,
        "explored": event["explored"],
        "agreed": agreed,
        "meta_verified": meta_verified,
        "override": override,
    }
    # Optional v0.17.0 fields are added only when supplied, so rows written by
    # earlier releases and rows without a failure keep their exact shape.
    if failure_kind is not None and failure_kind != "none":
        row["failure_kind"] = failure_kind
    if failure_code is not None:
        row["failure_code"] = failure_code
    return row


def record_shadow(event: dict) -> bool:
    """Append one allowlisted shadow row to size-bounded local shadow.jsonl."""
    clean = _clean_record(event)
    if clean is None:
        return False
    try:
        path = state_db_path("shadow.jsonl")
        line = json.dumps(clean, ensure_ascii=True, allow_nan=False, separators=(",", ":")) + "\n"
        if path.is_file() and path.stat().st_size >= MAX_SHADOW_BYTES:
            existing = path.read_bytes()
            tail = existing[-(MAX_SHADOW_BYTES // 2):]
            newline = tail.find(b"\n")
            kept = tail[newline + 1:] if newline >= 0 else b""
            path.write_bytes(kept + line.encode("utf-8"))
        else:
            with path.open("a", encoding="utf-8") as fp:
                fp.write(line)
    except (OSError, ValueError, TypeError):
        return False
    return True


def _action_value(value) -> bool | None:
    if type(value) is bool:
        return value
    if value in ACTIONS:
        return value == "escalate"
    return None


def _validate_ope_rows(rows) -> list[dict]:
    if not isinstance(rows, (list, tuple)):
        raise ValueError("rows must be a JSON list")
    if len(rows) > MAX_OPE_ROWS:
        raise ValueError("too many rows")
    parsed = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("each row must be an object")
        logging_action = _action_value(row.get("logging_action", row.get("action")))
        candidate_action = _action_value(row.get("candidate_action"))
        if logging_action is None or candidate_action is None:
            raise ValueError("actions must be accept/escalate or true/false")
        reward = row.get("reward")
        if not _valid_number(reward, -10.0, 10.0):
            raise ValueError("reward must be a finite number from -10 to 10")
        propensity = row.get("propensity")
        if propensity is not None and not _valid_number(propensity, 0.0, 1.0, inclusive_low=False):
            raise ValueError("propensity must be above 0 and at most 1, or null")
        strength = row.get("strength")
        if strength is not None and not _valid_number(strength, 0.0, 1.0):
            raise ValueError("strength must be a number from 0 to 1")
        mu_candidate = row.get("mu_candidate")
        mu_logging = row.get("mu_logging")
        if (mu_candidate is None) != (mu_logging is None):
            raise ValueError("mu_candidate and mu_logging must be given together")
        if mu_candidate is not None and not (_valid_number(mu_candidate, -10.0, 10.0)
                                             and _valid_number(mu_logging, -10.0, 10.0)):
            raise ValueError("mu values must be finite numbers from -10 to 10")
        override = row.get("override")
        if override is not None and override not in _OVERRIDES:
            raise ValueError("unknown override")
        failure_kind = row.get("failure_kind")
        if failure_kind is not None and failure_kind not in FAILURE_KINDS:
            raise ValueError("failure_kind must be none, infra, policy or not_an_outcome")
        parsed.append({
            "logging_action": logging_action,
            "candidate_action": candidate_action,
            "reward": float(reward),
            "propensity": float(propensity) if propensity is not None else None,
            "strength": float(strength) if strength is not None else None,
            "mu_candidate": float(mu_candidate) if mu_candidate is not None else None,
            "mu_logging": float(mu_logging) if mu_logging is not None else None,
            "override": override,
            "failure_kind": failure_kind or "none",
        })
    return parsed


_STRENGTH_BINS = (0.5, 0.6, 0.7, 0.8, 0.9)


def _strength_bin(strength: float | None) -> int:
    if strength is None:
        return len(_STRENGTH_BINS)
    for index, edge in enumerate(_STRENGTH_BINS):
        if strength < edge:
            return index
    return len(_STRENGTH_BINS)


def _cross_fitted_mu(rows: list[dict]) -> tuple[list[float], list[float]]:
    """Out-of-fold binned reward model by strength bin and action.

    Five deterministic folds by row order. Each bin/action mean is shrunk
    toward that action's out-of-fold global mean with five pseudo-rows, so a
    sparse bin cannot produce an extreme doubly-robust correction.
    """
    mu_candidate = [0.0] * len(rows)
    mu_logging = [0.0] * len(rows)
    folds = 5 if len(rows) >= 10 else 2
    for fold in range(folds):
        train = [row for index, row in enumerate(rows) if index % folds != fold]
        action_totals = {False: [0.0, 0], True: [0.0, 0]}
        bin_totals = {}
        for row in train:
            action = row["logging_action"]
            action_totals[action][0] += row["reward"]
            action_totals[action][1] += 1
            key = (_strength_bin(row["strength"]), action)
            total, count = bin_totals.get(key, (0.0, 0))
            bin_totals[key] = (total + row["reward"], count + 1)
        overall = math.fsum(row["reward"] for row in train) / len(train) if train else 0.0

        def predict(strength, action):
            total, count = action_totals[action]
            action_mean = total / count if count else overall
            bin_total, bin_count = bin_totals.get((_strength_bin(strength), action), (0.0, 0))
            return (bin_total + 5.0 * action_mean) / (bin_count + 5.0)

        for index, row in enumerate(rows):
            if index % folds != fold:
                continue
            mu_candidate[index] = predict(row["strength"], row["candidate_action"])
            mu_logging[index] = predict(row["strength"], row["logging_action"])
    return mu_candidate, mu_logging


def _online_predictable_mu(rows: list[dict], prior_mean: float) -> tuple[list[float], list[float]]:
    """Causal online binned reward model using strictly past rows 0..t-1.

    Used by the off-policy confidence sequence so each step's doubly-robust
    reward model is predictable with respect to past observations (Waudby-Smith
    et al., arXiv:2210.10768), preserving martingale validity.
    """
    mu_candidate = []
    mu_logging = []
    action_totals = {False: [0.0, 0], True: [0.0, 0]}
    bin_totals: dict[tuple[int, bool], list] = {}
    overall_sum = 0.0
    overall_n = 0

    def predict(strength, action):
        overall = overall_sum / overall_n if overall_n else prior_mean
        total, count = action_totals[action]
        action_mean = (total + 2.0 * overall) / (count + 2.0)
        bin_total, bin_count = bin_totals.get((_strength_bin(strength), action), [0.0, 0])
        return (bin_total + 5.0 * action_mean) / (bin_count + 5.0)

    for row in rows:
        mu_candidate.append(predict(row["strength"], row["candidate_action"]))
        mu_logging.append(predict(row["strength"], row["logging_action"]))
        action = row["logging_action"]
        reward = row["reward"]
        action_totals[action][0] += reward
        action_totals[action][1] += 1
        key = (_strength_bin(row["strength"]), action)
        entry = bin_totals.get(key)
        if entry is None:
            bin_totals[key] = [reward, 1]
        else:
            entry[0] += reward
            entry[1] += 1
        overall_sum += reward
        overall_n += 1
    return mu_candidate, mu_logging


def psis_diagnostics(weights: list[float]) -> dict:
    """Pareto Smoothed Importance Sampling (PSIS) tail shape diagnostic k-hat.

    Implements the Zhang & Stephens (2009) empirical Bayes Generalized Pareto
    fit on the upper tail of positive importance weights and Pareto tail
    smoothing following Vehtari et al. (JMLR 2024, arXiv:1507.02646), in pure
    standard-library Python. Returns ``k_hat``, ``reliability`` ("good" for
    k_hat < 0.5, "ok" for < 0.7, "unreliable" for >= 0.7, or
    "insufficient_tail"), and optional ``smoothed_weights``.
    """
    indexed_pos = []
    for idx, w in enumerate(weights):
        if type(w) not in (int, float) or not math.isfinite(w) or w < 0.0:
            raise ValueError("weights must be non-negative finite numbers")
        if w > 0.0:
            indexed_pos.append((idx, float(w)))
    s = len(indexed_pos)
    if s == 0:
        return {"k_hat": None, "tail_size": 0, "reliability": "insufficient_tail",
                "reason": "no_positive_weights", "smoothed_weights": None}
    indexed_pos.sort(key=lambda pair: pair[1])
    pos_vals = [w for _, w in indexed_pos]
    if pos_vals[-1] - pos_vals[0] <= 1e-12:
        return {"k_hat": 0.0, "tail_size": 0, "reliability": "good",
                "reason": "constant_weights", "smoothed_weights": [float(w) for w in weights]}
    m_tail = min(s // 5, math.ceil(3.0 * math.sqrt(s)))
    if s < 10 or m_tail < 5:
        return {"k_hat": None, "tail_size": m_tail, "reliability": "insufficient_tail",
                "reason": "too_few_positive_weights", "smoothed_weights": None}
    cutoff = pos_vals[s - m_tail - 1] if s > m_tail else pos_vals[0]
    tail_pairs = indexed_pos[s - m_tail:]
    excesses = [w - cutoff for _, w in tail_pairs]
    z_max = excesses[-1]
    if z_max <= 1e-12:
        return {"k_hat": 0.0, "tail_size": m_tail, "reliability": "good",
                "reason": "flat_upper_tail", "smoothed_weights": [float(w) for w in weights]}
    # Zhang & Stephens (2009) grid for theta = -k / sigma.
    q_idx = max(0, min(m_tail - 1, int(m_tail / 4.0 + 0.5) - 1))
    q25 = excesses[q_idx]
    if q25 <= 1e-12:
        positives = [z for z in excesses if z > 1e-12]
        q25 = positives[0] if positives else z_max
    grid_m = 20 + int(math.sqrt(m_tail))
    thetas = []
    log_liks = []
    for j in range(1, grid_m + 1):
        theta = (1.0 / z_max) + (1.0 - math.sqrt(grid_m / (j - 0.5))) / (3.0 * q25)
        if 1.0 - theta * z_max <= 1e-12:
            continue
        k_val = math.fsum(math.log1p(-theta * z) for z in excesses) / m_tail
        if abs(theta) <= 1e-12 or abs(k_val) <= 1e-12:
            sigma = math.fsum(excesses) / m_tail
            k_eff = 0.0
        else:
            sigma = -k_val / theta
            k_eff = k_val
        if sigma <= 1e-15 or not math.isfinite(sigma):
            continue
        ll = -m_tail * (math.log(sigma) + k_eff + 1.0)
        if math.isfinite(ll):
            thetas.append(theta)
            log_liks.append(ll)
    if not thetas:
        return {"k_hat": None, "tail_size": m_tail, "reliability": "insufficient_tail",
                "reason": "gpd_fit_failed", "smoothed_weights": None}
    max_ll = max(log_liks)
    post_raw = [math.exp(max(-700.0, ll - max_ll)) for ll in log_liks]
    post_sum = math.fsum(post_raw)
    theta_hat = math.fsum(w * t for w, t in zip(post_raw, thetas)) / post_sum
    if 1.0 - theta_hat * z_max <= 1e-12:
        theta_hat = (1.0 - 1e-9) / z_max
    k_raw = math.fsum(math.log1p(-theta_hat * z) for z in excesses) / m_tail
    sigma_hat = (-k_raw / theta_hat) if abs(theta_hat) > 1e-12 else (math.fsum(excesses) / m_tail)
    # Weakly informative shrinkage toward 0.5 for small tail sizes (Vehtari et al. 2024).
    k_hat = (m_tail * k_raw + 10.0 * 0.5) / (m_tail + 10.0)
    smoothed = [float(w) for w in weights]
    max_raw = pos_vals[-1]
    for rank, (orig_idx, _) in enumerate(tail_pairs, start=1):
        p = (rank - 0.5) / m_tail
        if abs(k_hat) < 1e-8:
            q_val = cutoff - sigma_hat * math.log1p(-p)
        else:
            q_val = cutoff + (sigma_hat / k_hat) * (math.pow(1.0 - p, -k_hat) - 1.0)
        if not math.isfinite(q_val) or q_val < cutoff:
            q_val = max_raw
        smoothed[orig_idx] = min(max_raw, q_val)
    if k_hat < 0.5:
        reliability = "good"
    elif k_hat < 0.7:
        reliability = "ok"
    else:
        reliability = "unreliable"
    return {
        "k_hat": round(k_hat, 6),
        "k_raw": round(k_raw, 6),
        "tail_size": m_tail,
        "reliability": reliability,
        "reason": "fitted",
        "smoothed_weights": smoothed,
    }


def switch_dr_estimate(rows: list[dict], weights: list[float],
                       mu_candidate: list[float], mu_logging: list[float],
                       *, tau: float = DEFAULT_SWITCH_TAU) -> dict:
    """SWITCH-DR estimator (Wang, Agarwal & Dudik, ICML 2017, arXiv:1612.01205).

    Uses doubly robust correction when ``w_i <= tau`` and falls back to the
    direct reward model ``mu_candidate`` when ``w_i > tau`` to control weight
    variance.
    """
    if not _valid_number(tau, 0.0, 1e6, inclusive_low=False):
        raise ValueError("switch_tau must be a positive finite number")
    tau = float(tau)
    per_row = []
    switched = 0
    for row, weight, mu_c, mu_l in zip(rows, weights, mu_candidate, mu_logging):
        if weight > tau:
            switched += 1
            per_row.append(mu_c)
        else:
            per_row.append(mu_c + weight * (row["reward"] - mu_l))
    estimate = math.fsum(per_row) / len(per_row) if per_row else None
    return {
        "estimate": round(estimate, 8) if estimate is not None else None,
        "tau": tau,
        "switched_rows": switched,
        "per_row": per_row,
    }


def off_policy_confidence_sequence(rows: list[dict], weights: list[float], *,
                                   clip_weight: float | None = None,
                                   switch_tau: float = DEFAULT_SWITCH_TAU,
                                   alpha: float = DEFAULT_OPE_ALPHA,
                                   reward_bounds: tuple[float, float] | None = None) -> dict:
    """Anytime-valid confidence sequence on policy value gain V(cand) - V(log).

    Uses a strictly predictable (causal online) binned reward model when no
    external ``mu_candidate``/``mu_logging`` are supplied, bounds each per-row
    SWITCH-DR difference into [0, 1] using fixed a-priori reward and weight
    bounds, and applies ``monitor.BettingConfidenceSequence``
    (arXiv:2102.09540, arXiv:2210.10768, VowpalWabbit/estimators pattern).
    """
    from . import monitor

    alpha = monitor._validate_alpha(alpha)
    if not _valid_number(switch_tau, 0.0, 1e6, inclusive_low=False):
        raise ValueError("switch_tau must be a positive finite number")
    if clip_weight is not None and not _valid_number(clip_weight, 0.0, 1e6, inclusive_low=False):
        raise ValueError("clip_weight must be a positive finite number")
    if reward_bounds is not None:
        if (not isinstance(reward_bounds, (list, tuple)) or len(reward_bounds) != 2
                or not _valid_number(reward_bounds[0], -10.0, 10.0)
                or not _valid_number(reward_bounds[1], -10.0, 10.0)
                or float(reward_bounds[0]) >= float(reward_bounds[1])):
            raise ValueError("reward_bounds must be [low, high] within [-10, 10] with low < high")
        r_lo, r_hi = float(reward_bounds[0]), float(reward_bounds[1])
        if any(not (r_lo <= row["reward"] <= r_hi) for row in rows):
            raise ValueError("row reward outside reward_bounds")
        bounds_source = "supplied"
    else:
        all_unit = all(
            0.0 <= row["reward"] <= 1.0
            and (row["mu_candidate"] is None or 0.0 <= row["mu_candidate"] <= 1.0)
            and (row["mu_logging"] is None or 0.0 <= row["mu_logging"] <= 1.0)
            for row in rows
        )
        if all_unit:
            r_lo, r_hi = 0.0, 1.0
            bounds_source = "default_unit"
        else:
            r_lo, r_hi = -10.0, 10.0
            bounds_source = "validator_envelope"
    span = r_hi - r_lo
    w_cap = float(switch_tau) if clip_weight is None else min(float(switch_tau), float(clip_weight))
    supplied_mu = all(row["mu_candidate"] is not None for row in rows)
    if supplied_mu:
        mu_c = [max(r_lo, min(r_hi, row["mu_candidate"])) for row in rows]
        mu_l = [max(r_lo, min(r_hi, row["mu_logging"])) for row in rows]
        bound = (1.0 + w_cap) * span
        mu_source = "supplied"
    else:
        prior_mean = 0.5 * (r_lo + r_hi)
        mu_c, mu_l = _online_predictable_mu(rows, prior_mean)
        mu_c = [max(r_lo, min(r_hi, v)) for v in mu_c]
        mu_l = [max(r_lo, min(r_hi, v)) for v in mu_l]
        bound = max(1.0, w_cap - 1.0) * span
        mu_source = "online_predictable_strength_bin_action"

    switched = 0
    cf_switch_risk = 0
    diffs = []
    cs = monitor.BettingConfidenceSequence(alpha)
    for row, weight, mc, ml in zip(rows, weights, mu_c, mu_l):
        if row["logging_action"] != row["candidate_action"]:
            prop = row["propensity"]
            if prop is not None and (1.0 - prop) * float(switch_tau) < 1.0 - 1e-12:
                cf_switch_risk += 1
        if weight > switch_tau:
            switched += 1
            val = mc
        else:
            val = mc + weight * (row["reward"] - ml)
        diff = val - row["reward"]
        diffs.append(diff)
        unit = max(0.0, min(1.0, (diff + bound) / (2.0 * bound)))
        cs.update(unit)
    u_lo, u_hi = cs.interval()
    lower = 2.0 * bound * u_lo - bound
    upper = 2.0 * bound * u_hi - bound
    mean = math.fsum(diffs) / len(diffs) if diffs else None
    return {
        "schema": "avdr.ope-cs/1",
        "alpha": alpha,
        "n": len(diffs),
        "mean_gain": round(mean, 8) if mean is not None else None,
        "lower": round(lower, 8),
        "upper": round(upper, 8),
        "width": round(upper - lower, 8),
        "bound_half_width": round(bound, 6),
        "reward_bounds": [r_lo, r_hi],
        "reward_bounds_source": bounds_source,
        "reward_model": mu_source,
        "switched_rows": switched,
        "counterfactual_switched_risk_rows": cf_switch_risk,
    }


def covariate_balance(rows: list[dict]) -> dict:
    """Compare covariate balance and support shortfall across strength bins.

    Follows AstroQ's ``POST /controls/sample`` balance and shortfall reporting:
    checks whether each strength bin where candidate and logging policies
    disagree also has matched observations to support counterfactual estimation.
    """
    bins: dict[int, dict[str, int]] = {}
    matched_strengths = []
    differing_strengths = []
    for row in rows:
        b = _strength_bin(row["strength"])
        entry = bins.setdefault(b, {"matched": 0, "differing": 0})
        if row["logging_action"] == row["candidate_action"]:
            entry["matched"] += 1
            if row["strength"] is not None:
                matched_strengths.append(row["strength"])
        else:
            entry["differing"] += 1
            if row["strength"] is not None:
                differing_strengths.append(row["strength"])
    shortfall_bins = [b for b, c in sorted(bins.items()) if c["differing"] > 0 and c["matched"] == 0]
    m_mean = math.fsum(matched_strengths) / len(matched_strengths) if matched_strengths else None
    d_mean = math.fsum(differing_strengths) / len(differing_strengths) if differing_strengths else None
    mean_gap = abs(m_mean - d_mean) if (m_mean is not None and d_mean is not None) else None
    return {
        "bins": {str(b): counts for b, counts in sorted(bins.items())},
        "matched_mean_strength": round(m_mean, 6) if m_mean is not None else None,
        "differing_mean_strength": round(d_mean, 6) if d_mean is not None else None,
        "mean_strength_gap": round(mean_gap, 6) if mean_gap is not None else None,
        "shortfall_bins": [str(b) for b in shortfall_bins],
        "shortfall": len(shortfall_bins),
    }


def _estimate_ope_rows(parsed: list[dict], *, clip_weight: float | None, eff_tau: float,
                       alpha: float, reward_bounds: tuple[float, float] | None) -> dict:
    """Core IPS/SNIPS/DR/SWITCH-DR estimates and diagnostics over validated rows."""
    balance = covariate_balance(parsed)
    core = {
        "rows": len(parsed),
        "matched": 0,
        "differing": 0,
        "unsupported": 0,
        "logging_policy_value": None,
        "candidate_escalation_rate": None,
        "ips": None,
        "snips": None,
        "doubly_robust": None,
        "switch_dr": None,
        "switch_dr_switched_rows": 0,
        "psis_ips": None,
        "psis": None,
        "gain_cs": None,
        "promotion_gate": "hold",
        "covariate_balance": balance,
        "reward_model": None,
        "effective_sample_size": None,
        "max_weight": None,
        "reason": None,
    }
    if not parsed:
        core["reason"] = "no_rows"
        return core
    core["logging_policy_value"] = round(
        math.fsum(row["reward"] for row in parsed) / len(parsed), 8)
    core["candidate_escalation_rate"] = round(
        sum(row["candidate_action"] for row in parsed) / len(parsed), 8)
    weights = []
    for row in parsed:
        matched = row["logging_action"] == row["candidate_action"]
        core["matched"] += matched
        core["differing"] += not matched
        unsupported = (row["override"] is not None or row["propensity"] is None
                       or (not matched and row["propensity"] >= 1.0))
        core["unsupported"] += unsupported
        weight = 1.0 / row["propensity"] if matched and row["propensity"] else 0.0
        if clip_weight is not None:
            weight = min(weight, float(clip_weight))
        weights.append(weight)
    if core["unsupported"]:
        core["reason"] = "unsupported_counterfactual_rows"
        return core
    count = len(parsed)
    weight_sum = math.fsum(weights)
    core["ips"] = round(math.fsum(
        weight * row["reward"] for weight, row in zip(weights, parsed)) / count, 8)
    core["snips"] = round(math.fsum(
        weight * row["reward"] for weight, row in zip(weights, parsed)) / weight_sum, 8) \
        if weight_sum > 0 else None
    psis_full = psis_diagnostics(weights)
    smoothed = psis_full.pop("smoothed_weights")
    core["psis"] = psis_full
    if smoothed is not None:
        core["psis_ips"] = round(math.fsum(
            w * row["reward"] for w, row in zip(smoothed, parsed)) / count, 8)
    if all(row["mu_candidate"] is not None for row in parsed):
        mu_candidate = [row["mu_candidate"] for row in parsed]
        mu_logging = [row["mu_logging"] for row in parsed]
        core["reward_model"] = "supplied"
    else:
        mu_candidate, mu_logging = _cross_fitted_mu(parsed)
        core["reward_model"] = "cross_fitted_strength_bin_action"
    core["doubly_robust"] = round(math.fsum(
        mu_c + weight * (row["reward"] - mu_l)
        for weight, row, mu_c, mu_l in zip(weights, parsed, mu_candidate, mu_logging)
    ) / count, 8)
    sw = switch_dr_estimate(parsed, weights, mu_candidate, mu_logging, tau=eff_tau)
    core["switch_dr"] = sw["estimate"]
    core["switch_dr_switched_rows"] = sw["switched_rows"]
    gain_cs = off_policy_confidence_sequence(
        parsed, weights, clip_weight=clip_weight, switch_tau=eff_tau,
        alpha=alpha, reward_bounds=reward_bounds)
    core["gain_cs"] = gain_cs
    psis_ok = psis_full["reliability"] in ("good", "ok")
    unbiased_cs = (gain_cs["switched_rows"] == 0
                   and gain_cs["counterfactual_switched_risk_rows"] == 0
                   and clip_weight is None)
    if gain_cs["lower"] > 0.0 and psis_ok and unbiased_cs:
        core["promotion_gate"] = "promote"
    elif gain_cs["upper"] < 0.0 and psis_ok and unbiased_cs:
        core["promotion_gate"] = "reject"
    else:
        core["promotion_gate"] = "hold"
    core["effective_sample_size"] = round(
        weight_sum * weight_sum / math.fsum(weight * weight for weight in weights), 4) \
        if weight_sum > 0 else 0.0
    core["max_weight"] = round(max(weights), 8) if weights else None
    core["reason"] = "estimated"
    return core


def off_policy_evaluation(rows, *, clip_weight: float | None = None,
                          switch_tau: float | None = None,
                          alpha: float = DEFAULT_OPE_ALPHA,
                          reward_bounds: tuple[float, float] | None = None) -> dict:
    """Estimate a candidate policy's mean reward from logged actions.

    Rows whose candidate action differs from the logged action need a
    propensity below 1: a deterministic log gives that counterfactual no
    support, so the estimators return null instead of a biased number.
    ``clip_weight`` optionally caps importance weights, trading bias for
    variance; ``switch_tau`` sets the SWITCH-DR weight cutoff (default 10.0).
    Also reports PSIS k-hat weight-tail diagnostics, an anytime-valid
    confidence sequence on policy value gain, a conservative promotion gate,
    and strength-bin covariate balance / shortfall.

    Optional v0.17.0 ``failure_kind`` on a row (none | infra | policy |
    not_an_outcome): ``infra`` and ``not_an_outcome`` rows are left out of the
    estimate, and ``policy`` rows are scored 0. When any row carries the field
    the report adds ``failure_breakdown``, ``excluded_infra`` and an
    ``error_as_zero`` block that keeps every failure in the denominator at
    reward 0 (Hydra section 7.1). Without the field the output is unchanged.
    """
    parsed = _validate_ope_rows(rows)
    if clip_weight is not None and not _valid_number(clip_weight, 0.0, 1e6, inclusive_low=False):
        raise ValueError("clip_weight must be a positive finite number")
    eff_tau = DEFAULT_SWITCH_TAU if switch_tau is None else float(switch_tau)
    if not _valid_number(eff_tau, 0.0, 1e6, inclusive_low=False):
        raise ValueError("switch_tau must be a positive finite number")
    has_failure = any(row["failure_kind"] != "none" for row in parsed)
    if has_failure:
        main_rows = []
        for row in parsed:
            kind = row["failure_kind"]
            if kind in ("infra", "not_an_outcome"):
                continue
            if kind == "policy":
                row = {**row, "reward": 0.0}
            main_rows.append(row)
    else:
        main_rows = parsed
    core = _estimate_ope_rows(main_rows, clip_weight=clip_weight, eff_tau=eff_tau,
                              alpha=alpha, reward_bounds=reward_bounds)
    result = {
        "schema": "avdr.ope/1",
        "rows": core["rows"],
        "matched": core["matched"],
        "differing": core["differing"],
        "unsupported": core["unsupported"],
        "logging_policy_value": core["logging_policy_value"],
        "candidate_escalation_rate": core["candidate_escalation_rate"],
        "ips": core["ips"],
        "snips": core["snips"],
        "doubly_robust": core["doubly_robust"],
        "switch_dr": core["switch_dr"],
        "switch_tau": eff_tau,
        "switch_dr_switched_rows": core["switch_dr_switched_rows"],
        "psis_ips": core["psis_ips"],
        "psis": core["psis"],
        "gain_cs": core["gain_cs"],
        "promotion_gate": core["promotion_gate"],
        "covariate_balance": core["covariate_balance"],
        "reward_model": core["reward_model"],
        "effective_sample_size": core["effective_sample_size"],
        "max_weight": core["max_weight"],
        "clip_weight": float(clip_weight) if clip_weight is not None else None,
        "reason": core["reason"],
        "note": ("Rewards are user-supplied. IPS/SNIPS need the recorded propensity to be "
                 "the true logging probability; doubly robust and SWITCH-DR also use a reward "
                 "model. PSIS k-hat flags heavy importance-weight tails (>= 0.7 unreliable). "
                 "None of these repairs unlogged confounding or missing support."),
    }
    if not has_failure:
        return result
    breakdown = {kind: 0 for kind in FAILURE_KINDS}
    for row in parsed:
        breakdown[row["failure_kind"]] += 1
    result["failure_breakdown"] = breakdown
    result["excluded_infra"] = breakdown["infra"] + breakdown["not_an_outcome"]
    if not main_rows:
        result["reason"] = "all_rows_excluded"
    # Error-as-zero (Hydra section 7.1): every infra and policy failure stays in
    # the denominator with reward 0, so checkpoints compare on the same set.
    eaz_rows = []
    forced = 0
    for row in parsed:
        kind = row["failure_kind"]
        if kind == "not_an_outcome":
            continue
        if kind in ("infra", "policy"):
            row = {**row, "reward": 0.0, "override": None}
            if row["propensity"] is None:
                row["propensity"] = 1.0 if row["logging_action"] == row["candidate_action"] else None
            forced += 1
        eaz_rows.append(row)
    eaz = _estimate_ope_rows(eaz_rows, clip_weight=clip_weight, eff_tau=eff_tau,
                             alpha=alpha, reward_bounds=reward_bounds)
    result["error_as_zero"] = {
        "rows": eaz["rows"],
        "forced_zero_rows": forced,
        "logging_policy_value": eaz["logging_policy_value"],
        "ips": eaz["ips"],
        "snips": eaz["snips"],
        "doubly_robust": eaz["doubly_robust"],
        "switch_dr": eaz["switch_dr"],
        "reason": eaz["reason"],
    }
    return result


def distributional_slate_summary(values: list[float], *, weights: list[float] | None = None,
                                 tail_alpha: float = 0.1) -> dict:
    """Weighted empirical quantile and exact Rockafellar-Uryasev lower-tail CVaR summary
    (motivated by Chaudhari et al., AAAI, arXiv:2308.14165).

    Supports optional non-negative weights (e.g. SNIPS-normalized importance weights
    for weighted reward CDFs) and uniform weights (when summarizing observed rewards
    or signed estimator summands).
    """
    if not isinstance(values, (list, tuple)) or not values:
        raise ValueError("values must be a non-empty sequence of finite numbers")
    if not _valid_number(tail_alpha, 0.0, 1.0, inclusive_low=False):
        raise ValueError("tail_alpha must be in (0, 1]")
    n = len(values)
    nums = []
    for v in values:
        if type(v) not in (int, float) or not math.isfinite(v):
            raise ValueError("values must contain finite numbers only")
        nums.append(float(v))
    if weights is not None:
        if not isinstance(weights, (list, tuple)) or len(weights) != n:
            raise ValueError("weights must match values length")
        raw_w = []
        for w in weights:
            if type(w) not in (int, float) or not math.isfinite(w) or float(w) < 0.0:
                raise ValueError("weights must be finite non-negative numbers")
            raw_w.append(float(w))
        w_sum = math.fsum(raw_w)
        if w_sum <= 0.0:
            raise ValueError("sum of weights must be positive")
        norm_w = [w / w_sum for w in raw_w]
    else:
        norm_w = [1.0 / n] * n

    pairs = sorted(zip(nums, norm_w), key=lambda item: item[0])

    def _q(p: float) -> float:
        acc = 0.0
        for val, prob in pairs:
            acc += prob
            if acc >= p - 1e-15:
                return val
        return pairs[-1][0]

    # Exact continuous lower-tail CVaR_alpha = (1 / alpha) * integral_0^alpha F^{-1}(u) du.
    alpha_f = float(tail_alpha)
    remaining = alpha_f
    tail_integral = 0.0
    for val, prob in pairs:
        take = min(remaining, prob)
        if take <= 0.0:
            break
        tail_integral += take * val
        remaining -= take
        if remaining <= 1e-15:
            break
    cvar = tail_integral / alpha_f
    mean = math.fsum(val * prob for val, prob in pairs)
    return {
        "n": n,
        "weighted": weights is not None,
        "mean": round(mean, 8),
        "p10": round(_q(0.10), 8),
        "p25": round(_q(0.25), 8),
        "median": round(_q(0.50), 8),
        "p90": round(_q(0.90), 8),
        "tail_alpha": alpha_f,
        "cvar_lower_tail": round(cvar, 8),
    }


def pseudoinverse_slate_ope(rows: list[dict], *, clip_weight: float | None = None) -> dict:
    """Pseudoinverse (PI) off-policy evaluator for ranked tool slates (Swaminathan et al.,
    NeurIPS 2017, arXiv:1605.04812; adith387/slates_semisynth_expts, BSD-3-Clause).

    Each row carries:
      - `logged_slate`: list[str] of K displayed tool names
      - `candidate_slate`: list[str] of K candidate tool names
      - `slot_propensities`: list[float] of K per-slot marginal logging probabilities in (0, 1]
      - `reward`: finite float whole-slate reward

    Under additive slot rewards, the unbiased PI importance weight is:
      w_PI = 1 + sum_{k=1..K} (1{cand_k == log_k} / p_k - 1).
    Rows where a slot differs while p_k >= 1 are flagged unsupported (refuses silent bias).
    """
    if not isinstance(rows, list):
        raise ValueError("rows must be a list")
    if clip_weight is not None and not _valid_number(clip_weight, 0.0, 1e6, inclusive_low=False):
        raise ValueError("clip_weight must be a positive finite number")
    if not rows:
        return {"schema": "avdr.slate-ope/1", "estimator": "pseudoinverse", "rows": 0,
                "estimate": None, "reason": "no_rows"}

    weights = []
    terms = []
    rewards = []
    unsupported = 0
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"rows[{i}] must be an object")
        log_s = row.get("logged_slate")
        cand_s = row.get("candidate_slate")
        props = row.get("slot_propensities")
        rew = row.get("reward")
        if (not isinstance(log_s, list) or not isinstance(cand_s, list)
                or not isinstance(props, list) or not log_s
                or len(log_s) != len(cand_s) or len(log_s) != len(props)):
            raise ValueError(f"rows[{i}] logged_slate, candidate_slate and slot_propensities must be equal non-empty lists")
        if type(rew) not in (int, float) or not math.isfinite(rew):
            raise ValueError(f"rows[{i}].reward must be finite")
        w = 1.0
        row_unsupported = False
        for a_log, a_cand, pk in zip(log_s, cand_s, props):
            if not _valid_number(pk, 0.0, 1.0, inclusive_low=False):
                raise ValueError(f"rows[{i}] slot_propensities must lie in (0, 1]")
            if a_cand == a_log:
                w += (1.0 / float(pk)) - 1.0
            else:
                if float(pk) >= 1.0:
                    row_unsupported = True
                w -= 1.0
        if row_unsupported:
            unsupported += 1
            continue
        if clip_weight is not None:
            w = max(-float(clip_weight), min(float(clip_weight), w))
        weights.append(w)
        rewards.append(float(rew))
        terms.append(w * float(rew))

    if unsupported:
        return {
            "schema": "avdr.slate-ope/1",
            "estimator": "pseudoinverse",
            "rows": len(rows),
            "unsupported": unsupported,
            "estimate": None,
            "reason": "unsupported_deterministic_slot",
        }
    n = len(terms)
    est = math.fsum(terms) / n
    log_val = math.fsum(rewards) / n
    se = math.sqrt(math.fsum((t - est) ** 2 for t in terms) / (n * (n - 1))) if n > 1 else 0.0
    abs_sum = math.fsum(abs(w) for w in weights)
    sq_sum = math.fsum(w * w for w in weights)
    ess = (abs_sum * abs_sum / sq_sum) if sq_sum > 0.0 else 0.0
    return {
        "schema": "avdr.slate-ope/1",
        "estimator": "pseudoinverse",
        "rows": n,
        "unsupported": 0,
        "logging_value": round(log_val, 8),
        "estimate": round(est, 8),
        "std_error": round(se, 8),
        "effective_sample_size": round(ess, 4),
        "max_abs_weight": round(max(abs(w) for w in weights), 8),
        "logging_reward_distribution": distributional_slate_summary(rewards),
        "estimator_term_distribution": distributional_slate_summary(terms),
        "reason": "estimated",
    }


def cascade_dr_ranking_ope(rows: list[dict], *, clip_weight: float | None = None) -> dict:
    """Cascade Doubly-Robust off-policy evaluation for ranked tool lists
    (Kiyohara et al., WSDM 2022, aiueola/wsdm2022-cascade-dr, Apache-2.0;
    KDD 2023 AIPS; Takahashi et al., arXiv:2506.00446).

    Models a host/user scanning a ranked tool list top-to-bottom where slot k's
    examination depends on slots 1..k:
      W_k = prod_{j=1..k} (1{cand_j == log_j} / p_j)
      V_Cascade-DR = (1/n) * sum_i sum_{k=1..K} [ q_cand_{i,k} + W_{i,k} * (r_{i,k} - q_log_{i,k}) ].
    Also returns pure Cascade-IPS and Direct Method (`dm`) for variance comparison.
    """
    if not isinstance(rows, list):
        raise ValueError("rows must be a list")
    if clip_weight is not None and not _valid_number(clip_weight, 0.0, 1e6, inclusive_low=False):
        raise ValueError("clip_weight must be a positive finite number")
    if not rows:
        return {"schema": "avdr.slate-ope/1", "estimator": "cascade_dr", "rows": 0,
                "cascade_dr": None, "cascade_ips": None, "direct_method": None, "reason": "no_rows"}

    dr_vals = []
    ips_vals = []
    dm_vals = []
    log_vals = []
    all_slot_weights = []
    unsupported = 0

    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"rows[{i}] must be an object")
        log_s = row.get("logged_slate")
        cand_s = row.get("candidate_slate")
        props = row.get("slot_propensities")
        slot_r = row.get("slot_rewards")
        if (not isinstance(log_s, list) or not isinstance(cand_s, list)
                or not isinstance(props, list) or not isinstance(slot_r, list) or not log_s
                or not (len(log_s) == len(cand_s) == len(props) == len(slot_r))):
            raise ValueError(f"rows[{i}] slates, slot_propensities and slot_rewards must be equal non-empty lists")
        k_len = len(log_s)
        q_log_raw = row.get("q_hat_logged")
        q_cand_raw = row.get("q_hat_candidate")
        q_log = [0.0] * k_len if q_log_raw is None else q_log_raw
        q_cand = [0.0] * k_len if q_cand_raw is None else q_cand_raw
        if (not isinstance(q_log, list) or not isinstance(q_cand, list)
                or len(q_log) != k_len or len(q_cand) != k_len):
            raise ValueError(f"rows[{i}] q_hat_logged and q_hat_candidate must match slate length")

        prefix_w = 1.0
        row_dr = 0.0
        row_ips = 0.0
        row_dm = 0.0
        row_log = 0.0
        row_unsupported = False
        for a_log, a_cand, pk, rk, ql, qc in zip(log_s, cand_s, props, slot_r, q_log, q_cand):
            if not _valid_number(pk, 0.0, 1.0, inclusive_low=False):
                raise ValueError(f"rows[{i}] slot_propensities must lie in (0, 1]")
            for num_v in (rk, ql, qc):
                if type(num_v) not in (int, float) or not math.isfinite(num_v):
                    raise ValueError(f"rows[{i}] rewards and q_hat predictions must be finite")
            if a_cand != a_log and float(pk) >= 1.0 and prefix_w > 0.0:
                row_unsupported = True
            prefix_w = (prefix_w / float(pk)) if a_cand == a_log else 0.0
            eff_w = min(float(clip_weight), prefix_w) if clip_weight is not None else prefix_w
            all_slot_weights.append(eff_w)
            row_log += float(rk)
            row_dm += float(qc)
            row_ips += eff_w * float(rk)
            row_dr += float(qc) + eff_w * (float(rk) - float(ql))

        if row_unsupported:
            unsupported += 1
            continue
        dr_vals.append(row_dr)
        ips_vals.append(row_ips)
        dm_vals.append(row_dm)
        log_vals.append(row_log)

    if unsupported:
        return {
            "schema": "avdr.slate-ope/1",
            "estimator": "cascade_dr",
            "rows": len(rows),
            "unsupported": unsupported,
            "cascade_dr": None,
            "cascade_ips": None,
            "direct_method": None,
            "reason": "unsupported_deterministic_slot",
        }
    n = len(dr_vals)
    dr_mean = math.fsum(dr_vals) / n
    ips_mean = math.fsum(ips_vals) / n
    dm_mean = math.fsum(dm_vals) / n
    log_mean = math.fsum(log_vals) / n
    dr_se = math.sqrt(math.fsum((v - dr_mean) ** 2 for v in dr_vals) / (n * (n - 1))) if n > 1 else 0.0
    w_sum = math.fsum(all_slot_weights)
    w_sq = math.fsum(w * w for w in all_slot_weights)
    ess = (w_sum * w_sum / w_sq) if w_sq > 0.0 else 0.0
    # Also compute non-negative prefix-weighted reward CDF over rows whose full slate matched.
    full_prefix_weights = []
    for row in rows:
        pw = 1.0
        for a_log, a_cand, pk in zip(row["logged_slate"], row["candidate_slate"], row["slot_propensities"]):
            pw = (pw / float(pk)) if a_cand == a_log else 0.0
        if clip_weight is not None:
            pw = min(float(clip_weight), pw)
        full_prefix_weights.append(pw)
    target_rew_dist = (
        distributional_slate_summary(log_vals, weights=full_prefix_weights)
        if math.fsum(full_prefix_weights) > 0.0 else None
    )
    return {
        "schema": "avdr.slate-ope/1",
        "estimator": "cascade_dr",
        "rows": n,
        "unsupported": 0,
        "logging_value": round(log_mean, 8),
        "cascade_dr": round(dr_mean, 8),
        "cascade_ips": round(ips_mean, 8),
        "direct_method": round(dm_mean, 8),
        "std_error": round(dr_se, 8),
        "slot_weight_ess": round(ess, 4),
        "max_slot_weight": round(max(all_slot_weights), 8) if all_slot_weights else 0.0,
        "logging_reward_distribution": distributional_slate_summary(log_vals),
        "target_reward_distribution": target_rew_dist,
        "estimator_term_distribution": distributional_slate_summary(dr_vals),
        "reason": "estimated",
    }
