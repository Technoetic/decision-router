"""Post-hoc isotonic calibration (UCCI), unified cascade reliability (CAUC), agreement arbitration,
and finite-sample certification of an acceptance threshold."""

from dataclasses import dataclass, field
import math


DEFAULT_THRESHOLD = 0.8
MAX_BINS = 64
MAX_ESCALATIONS = 4
# Certification inputs are local labelled samples. Both limits bound hook-free CLI work.
MAX_CERTIFY_PAIRS = 20000
MAX_CERTIFY_GRID = 200
# The sequence must be fixed before any label is seen: 0.99, 0.98, ..., 0.50.
DEFAULT_CERTIFY_GRID = tuple(round(0.99 - 0.01 * step, 2) for step in range(50))

# Hybrid LLM quality dial (arXiv:2404.14618): a named cost/quality posture that moves
# the escalation threshold and the cascade budget together. "balanced" preserves
# the v0.2.1 default (threshold 0.8, one escalation). Explicit threshold /
# max_escalations settings always win over the dial.
QUALITY_DIALS = {
    "cost": {"threshold": 0.6, "max_escalations": 0},
    "balanced": {"threshold": 0.8, "max_escalations": 1},
    "quality": {"threshold": 0.9, "max_escalations": 2},
}


class SettingError(ValueError):
    """A rejected local setting, named by its key and the range it accepts.

    The message and both attributes are fixed text from the validator. They
    never carry the rejected value, a label name or a tool name: labels and
    catalog entries are rejected exactly when private text is found in them.
    Every settings validator (router, catalog, bandit and this module) raises
    it; it lives here because this module imports nothing from the package.
    """

    def __init__(self, key: str, allowed: str):
        self.key = key
        self.allowed = allowed
        super().__init__(f"invalid {key}")


_CALIBRATION_KEYS = ("threshold", "min_margin", "models", "escalation_thresholds",
                     "max_escalations", "cost_budget", "quality_dial", "venn_abers", "arbitrage_gate",
                     "profile_meta", "profile_max_age_days", "group_thresholds", "failure_dependence")
_GROUP_THRESHOLDS_RANGE = "an object of at most 16 group names (1-64 chars), each a number above 0 and at most 1"
_FAILURE_DEPENDENCE_RANGE = ("an object of at most 8 model names, each mapping at most 8 candidate model names "
                             "to a finite number from 0 to 1")
_PROFILE_META_RANGE = ('an object of at most 8 model names, each an object with only fitted_at '
                       "(epoch seconds above 0) and samples (an integer from 1 to 10000000)")
_PROFILE_RANGE = ('an object of at most 8 model names, each a list of 1 to 64 bins with only "max_x" and "p" '
                  "from 0 to 1, max_x increasing and p never decreasing")
_THRESHOLDS_RANGE = "an object of at most 8 model names, each a number above 0 and at most 1"
_VENN_ABERS_RANGE = ('an object of at most 8 model names, each a list of 1 to 64 intervals with only "max_x", "p0" '
                     "and \"p1\" from 0 to 1, max_x increasing and p0 not above p1")
_ARBITRAGE_RANGE = ("an object with only enabled (true or false), max_width (0 to 1) and min_p0 (0 to 1)")
DEFAULT_ARBITRAGE_GATE = {"enabled": False, "max_width": 0.25, "min_p0": 0.8}
UNLABELED_BUDGET_SCHEMA = "avdr.unlabeled-budget/1"
UNLABELED_BUDGET_NOTE = ("The threshold was chosen on an unlabeled local log by a discrete grid search under an escalation-rate "
                         "budget. It carries no finite-sample guarantee on the error rate of accepted answers; keep the "
                         "labelled fixed-sequence certification (certify with rows and --alpha/--delta) for that.")


@dataclass(frozen=True)
class CalibrationConfig:
    threshold: float = DEFAULT_THRESHOLD
    min_margin: float | None = None
    profiles: dict = field(default_factory=dict)
    # FrugalGPT cascade (arXiv:2305.05176): per-model thresholds override `threshold`
    # for that model; `max_escalations` caps strong-model calls per submission;
    # `cost_budget` caps cumulative estimated spend (same units as the estimate
    # passed to should_escalate) before escalation is refused.
    escalation_thresholds: dict = field(default_factory=dict)
    max_escalations: int = 1
    cost_budget: float | None = None
    quality_dial: str = "balanced"
    # Venn-Abers multiprobability intervals per model (fit_profile apply block) and
    # the opt-in Conformal Arbitrage gate that escalates wide or low-p0 judgments.
    venn_abers: dict = field(default_factory=dict)
    arbitrage_gate: dict = field(default_factory=lambda: dict(DEFAULT_ARBITRAGE_GATE))
    # Opt-in v0.18.1 profile freshness: when each model profile was fitted
    # and on how many rows, plus the age after which doctor/evaluate warn.
    # Metadata only; reliability() never reads it.
    profile_meta: dict = field(default_factory=dict)
    profile_max_age_days: float | None = None
    # Opt-in v0.31.0: Mondrian group-conditional thresholds (keyed by subgroup
    # name, not model name) and CopRoute pairwise failure-dependence risks.
    group_thresholds: dict = field(default_factory=lambda: {})
    failure_dependence: dict = field(default_factory=dict)


def strength(answer: dict) -> float:
    """Scalar confidence strength: max(p, 1-p) for noul, confidence for choice/score."""
    if answer["type"] == "noul":
        return max(answer["noul"], 1.0 - answer["noul"])
    return float(answer.get("confidence", 1.0))


def margin(answer: dict) -> float | None:
    """Top-1 minus top-2 probability margin; None when no distribution is present."""
    if answer["type"] == "noul":
        return abs(2.0 * float(answer["noul"]) - 1.0)
    probs = answer.get("probabilities")
    if not isinstance(probs, dict) or len(probs) < 2:
        return None
    ranked = sorted((float(v) for v in probs.values()), reverse=True)
    return max(0.0, min(1.0, ranked[0] - ranked[1]))


def normalized_entropy(answer: dict) -> float | None:
    """Normalized Shannon entropy in [0, 1]; 0 = certain, 1 = uniform."""
    if answer["type"] == "noul":
        p = float(answer["noul"])
        values = [p, 1.0 - p]
    else:
        probs = answer.get("probabilities")
        if not isinstance(probs, dict) or len(probs) < 2:
            return None
        values = [float(v) for v in probs.values()]
    k = len(values)
    entropy = -math.fsum(p * math.log(p) for p in values if p > 0.0)
    denom = math.log(k)
    return max(0.0, min(1.0, entropy / denom)) if denom > 0 else 0.0


def fit_isotonic(pairs, weights=None) -> list[dict]:
    """Pool-Adjacent-Violators (PAVA) isotonic calibration with tied-x pre-pooling and full-range bin compression.

    Optional per-row `weights` (v0.18.1) let a refit discount older rows
    instead of deleting them: a weight scales both the label sum and the
    count of its block, so the fitted value is the weighted mean.
    """
    if not pairs:
        return []
    if weights is not None and len(weights) != len(pairs):
        raise ValueError("weights must match pairs")
    grouped: dict[float, list[float]] = {}
    for index, (raw_x, raw_y) in enumerate(pairs):
        if type(raw_x) not in (int, float) or type(raw_y) not in (int, float):
            raise ValueError("calibration pairs must be numeric")
        x = float(raw_x)
        y = float(raw_y)
        weight = 1.0 if weights is None else weights[index]
        if type(weight) not in (int, float) or not math.isfinite(weight) or weight <= 0.0:
            raise ValueError("weights must be finite numbers above 0")
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("calibration pairs must be finite")
        x = round(max(0.0, min(1.0, x)), 6)
        y = max(0.0, min(1.0, y))
        entry = grouped.get(x)
        if entry is None:
            grouped[x] = [y * weight, float(weight), x]
        else:
            entry[0] += y * weight
            entry[1] += float(weight)

    # Pool adjacent violators over strictly increasing x values.
    blocks: list[list[float]] = []
    for x in sorted(grouped):
        blocks.append(grouped[x])
        while len(blocks) >= 2 and (blocks[-2][0] / blocks[-2][1]) >= (blocks[-1][0] / blocks[-1][1]):
            right = blocks.pop()
            left = blocks[-1]
            left[0] += right[0]
            left[1] += right[1]
            left[2] = right[2]

    # Compress to MAX_BINS by merging the adjacent pair with smallest probability jump (preserving full range).
    while len(blocks) > MAX_BINS:
        best_idx = 0
        best_gap = float("inf")
        for i in range(len(blocks) - 1):
            p_left = blocks[i][0] / blocks[i][1]
            p_right = blocks[i + 1][0] / blocks[i + 1][1]
            gap = abs(p_right - p_left)
            if gap < best_gap:
                best_gap = gap
                best_idx = i
        right = blocks.pop(best_idx + 1)
        left = blocks[best_idx]
        left[0] += right[0]
        left[1] += right[1]
        left[2] = right[2]
        # Re-enforce monotonicity after compression merge.
        while best_idx > 0 and (blocks[best_idx - 1][0] / blocks[best_idx - 1][1]) >= (blocks[best_idx][0] / blocks[best_idx][1]):
            merged = blocks.pop(best_idx)
            blocks[best_idx - 1][0] += merged[0]
            blocks[best_idx - 1][1] += merged[1]
            blocks[best_idx - 1][2] = merged[2]
            best_idx -= 1

    result = []
    for sum_y, count, max_x in blocks:
        p = max(0.0, min(1.0, sum_y / count))
        result.append({"max_x": round(max_x, 6), "p": round(p, 6)})
    return result


def calibrate_score(raw: float, profile: list[dict] | None) -> float:
    """Map raw score onto calibrated reliability using a monotone isotonic bin profile."""
    clamped = max(0.0, min(1.0, float(raw)))
    if not profile:
        return clamped
    for entry in profile:
        if clamped <= entry["max_x"]:
            return entry["p"]
    return profile[-1]["p"]


def expected_calibration_error(pairs: list[tuple[float, float]], bins: int = 10) -> float:
    """Compute Expected Calibration Error (ECE) over (predicted_prob, is_correct) pairs."""
    if not pairs or bins <= 0:
        return 0.0
    buckets: list[list[tuple[float, float]]] = [[] for _ in range(bins)]
    for pred, label in pairs:
        p = max(0.0, min(1.0, float(pred)))
        idx = min(bins - 1, int(p * bins))
        buckets[idx].append((p, float(label)))
    n = len(pairs)
    ece = 0.0
    for bucket in buckets:
        if not bucket:
            continue
        avg_conf = math.fsum(p for p, _ in bucket) / len(bucket)
        avg_acc = math.fsum(y for _, y in bucket) / len(bucket)
        ece += (len(bucket) / n) * abs(avg_acc - avg_conf)
    return ece


def _valid_prob(value) -> bool:
    # The range test comes first: it rejects NaN and infinities, and a huge
    # integer then fails it instead of overflowing math.isfinite.
    return type(value) in (int, float) and 0.0 <= value <= 1.0 and math.isfinite(value)


def load_config(settings: dict) -> CalibrationConfig:
    """Validate optional calibration settings; defaults preserve v0.2.1 threshold=0.8."""
    raw = settings.get("calibration")
    if raw is None:
        return CalibrationConfig()
    if not isinstance(raw, dict):
        raise SettingError("calibration", "an object")
    if set(raw) - set(_CALIBRATION_KEYS):
        raise SettingError("calibration", "an object with only " + ", ".join(_CALIBRATION_KEYS))
    dial_name = raw.get("quality_dial", "balanced")
    if not isinstance(dial_name, str) or dial_name not in QUALITY_DIALS:
        raise SettingError("calibration.quality_dial", '"cost", "balanced" or "quality"')
    dial = QUALITY_DIALS[dial_name]
    threshold = raw.get("threshold", dial["threshold"])
    if not _valid_prob(threshold) or float(threshold) <= 0.0:
        raise SettingError("calibration.threshold", "a number above 0 and at most 1")
    min_margin = raw.get("min_margin")
    if min_margin is not None and not _valid_prob(min_margin):
        raise SettingError("calibration.min_margin", "null or a number from 0 to 1")
    max_escalations = raw.get("max_escalations", dial["max_escalations"])
    if type(max_escalations) is not int or not 0 <= max_escalations <= MAX_ESCALATIONS:
        raise SettingError("calibration.max_escalations", f"an integer from 0 to {MAX_ESCALATIONS}")
    cost_budget = raw.get("cost_budget")
    if cost_budget is not None:
        try:
            finite = type(cost_budget) in (int, float) and math.isfinite(cost_budget)
        except OverflowError:
            finite = False
        if not finite or float(cost_budget) < 0.0:
            raise SettingError("calibration.cost_budget", "null or a finite number of at least 0")
    thresholds_raw = raw.get("escalation_thresholds", {})
    if not isinstance(thresholds_raw, dict) or len(thresholds_raw) > 8:
        raise SettingError("calibration.escalation_thresholds", _THRESHOLDS_RANGE)
    escalation_thresholds = {}
    for model_name, value in thresholds_raw.items():
        if not isinstance(model_name, str) or not _valid_prob(value) or float(value) <= 0.0:
            raise SettingError("calibration.escalation_thresholds", _THRESHOLDS_RANGE)
        escalation_thresholds[model_name] = float(value)
    models_raw = raw.get("models", {})
    if not isinstance(models_raw, dict) or len(models_raw) > 8:
        raise SettingError("calibration.models", _PROFILE_RANGE)
    profiles = {}
    for model_name, bins_raw in models_raw.items():
        if not isinstance(model_name, str) or not isinstance(bins_raw, list) or not 1 <= len(bins_raw) <= MAX_BINS:
            raise SettingError("calibration.models", _PROFILE_RANGE)
        parsed = []
        prev_x = -1.0
        prev_p = -1.0
        for row in bins_raw:
            if not isinstance(row, dict) or set(row) != {"max_x", "p"}:
                raise SettingError("calibration.models", _PROFILE_RANGE)
            if not _valid_prob(row["max_x"]) or not _valid_prob(row["p"]):
                raise SettingError("calibration.models", _PROFILE_RANGE)
            x_val, p_val = float(row["max_x"]), float(row["p"])
            if x_val <= prev_x or p_val < prev_p:
                raise SettingError("calibration.models", _PROFILE_RANGE)
            prev_x, prev_p = x_val, p_val
            parsed.append({"max_x": x_val, "p": p_val})
        profiles[model_name] = parsed
    venn_raw = raw.get("venn_abers", {})
    if not isinstance(venn_raw, dict) or len(venn_raw) > 8:
        raise SettingError("calibration.venn_abers", _VENN_ABERS_RANGE)
    venn_abers = {}
    for model_name, intervals_raw in venn_raw.items():
        if (not isinstance(model_name, str) or not isinstance(intervals_raw, list)
                or not 1 <= len(intervals_raw) <= MAX_BINS):
            raise SettingError("calibration.venn_abers", _VENN_ABERS_RANGE)
        parsed_intervals = []
        prev_x = -1.0
        for row in intervals_raw:
            if not isinstance(row, dict) or set(row) != {"max_x", "p0", "p1"}:
                raise SettingError("calibration.venn_abers", _VENN_ABERS_RANGE)
            if not all(_valid_prob(row[key]) for key in ("max_x", "p0", "p1")):
                raise SettingError("calibration.venn_abers", _VENN_ABERS_RANGE)
            x_val, p0_val, p1_val = float(row["max_x"]), float(row["p0"]), float(row["p1"])
            if x_val <= prev_x or p0_val > p1_val:
                raise SettingError("calibration.venn_abers", _VENN_ABERS_RANGE)
            prev_x = x_val
            parsed_intervals.append({"max_x": x_val, "p0": p0_val, "p1": p1_val})
        venn_abers[model_name] = parsed_intervals
    arbitrage_raw = raw.get("arbitrage_gate")
    arbitrage_gate = dict(DEFAULT_ARBITRAGE_GATE)
    if arbitrage_raw is not None:
        if not isinstance(arbitrage_raw, dict) or set(arbitrage_raw) - {"enabled", "max_width", "min_p0"}:
            raise SettingError("calibration.arbitrage_gate", _ARBITRAGE_RANGE)
        if "enabled" in arbitrage_raw and type(arbitrage_raw["enabled"]) is not bool:
            raise SettingError("calibration.arbitrage_gate", _ARBITRAGE_RANGE)
        for key in ("max_width", "min_p0"):
            if key in arbitrage_raw and not _valid_prob(arbitrage_raw[key]):
                raise SettingError("calibration.arbitrage_gate", _ARBITRAGE_RANGE)
        arbitrage_gate = {
            "enabled": arbitrage_raw.get("enabled", False),
            "max_width": float(arbitrage_raw.get("max_width", DEFAULT_ARBITRAGE_GATE["max_width"])),
            "min_p0": float(arbitrage_raw.get("min_p0", DEFAULT_ARBITRAGE_GATE["min_p0"])),
        }
    meta_raw = raw.get("profile_meta", {})
    if not isinstance(meta_raw, dict) or len(meta_raw) > 8:
        raise SettingError("calibration.profile_meta", _PROFILE_META_RANGE)
    profile_meta = {}
    for model_name, entry in meta_raw.items():
        if (not isinstance(model_name, str) or not isinstance(entry, dict)
                or set(entry) != {"fitted_at", "samples"}
                or type(entry["fitted_at"]) not in (int, float)
                or not math.isfinite(entry["fitted_at"]) or not 0.0 < entry["fitted_at"] <= 4102444800.0
                or type(entry["samples"]) is not int or not 1 <= entry["samples"] <= 10_000_000):
            raise SettingError("calibration.profile_meta", _PROFILE_META_RANGE)
        profile_meta[model_name] = {"fitted_at": float(entry["fitted_at"]),
                                    "samples": entry["samples"]}
    max_age = raw.get("profile_max_age_days")
    if max_age is not None:
        try:
            finite = type(max_age) in (int, float) and math.isfinite(max_age)
        except OverflowError:
            finite = False
        if not finite or not 0.0 < float(max_age) <= 3650.0:
            raise SettingError("calibration.profile_max_age_days",
                               "null or a number above 0 and at most 3650")
        max_age = float(max_age)
    group_raw = raw.get("group_thresholds", {})
    if not isinstance(group_raw, dict) or len(group_raw) > 16:
        raise SettingError("calibration.group_thresholds", _GROUP_THRESHOLDS_RANGE)
    group_thresholds = {}
    for gname, gval in group_raw.items():
        if (not isinstance(gname, str) or not 0 < len(gname) <= 64
                or not _valid_prob(gval) or float(gval) <= 0.0):
            raise SettingError("calibration.group_thresholds", _GROUP_THRESHOLDS_RANGE)
        group_thresholds[gname] = float(gval)
    dep_raw = raw.get("failure_dependence", {})
    if not isinstance(dep_raw, dict) or len(dep_raw) > 8:
        raise SettingError("calibration.failure_dependence", _FAILURE_DEPENDENCE_RANGE)
    failure_dependence = {}
    for first_name, row_raw in dep_raw.items():
        if (not isinstance(first_name, str) or not 0 < len(first_name) <= 80
                or not isinstance(row_raw, dict) or len(row_raw) > 8):
            raise SettingError("calibration.failure_dependence", _FAILURE_DEPENDENCE_RANGE)
        parsed_row = {}
        for cand_name, risk_val in row_raw.items():
            if (not isinstance(cand_name, str) or not 0 < len(cand_name) <= 80
                    or not _valid_prob(risk_val)):
                raise SettingError("calibration.failure_dependence", _FAILURE_DEPENDENCE_RANGE)
            parsed_row[cand_name] = float(risk_val)
        failure_dependence[first_name] = parsed_row
    return CalibrationConfig(
        threshold=float(threshold),
        min_margin=float(min_margin) if min_margin is not None else None,
        profiles=profiles,
        escalation_thresholds=escalation_thresholds,
        max_escalations=max_escalations,
        cost_budget=float(cost_budget) if cost_budget is not None else None,
        quality_dial=dial_name,
        venn_abers=venn_abers,
        arbitrage_gate=arbitrage_gate,
        profile_meta=profile_meta,
        profile_max_age_days=max_age,
        group_thresholds=group_thresholds,
        failure_dependence=failure_dependence,
    )


def profile_staleness(cal: CalibrationConfig, *, now: float) -> dict:
    """Age of each fitted profile against the configured freshness bound (v0.18.1).

    Report-only: a stale profile keeps calibrating until the operator
    refits; nothing is deleted or silently invalidated. Models with a
    profile but no metadata are reported as unknown age, never as fresh.
    """
    rows = {}
    for model in sorted(set(cal.profiles) | set(cal.profile_meta)):
        entry = cal.profile_meta.get(model)
        if entry is None:
            rows[model] = {"age_days": None, "samples": None, "stale": None}
            continue
        age_days = max(0.0, (now - entry["fitted_at"]) / 86400.0)
        stale = (None if cal.profile_max_age_days is None
                 else age_days > cal.profile_max_age_days)
        rows[model] = {"age_days": round(age_days, 3), "samples": entry["samples"],
                       "stale": stale}
    return {"max_age_days": cal.profile_max_age_days, "models": rows,
            "any_stale": any(row["stale"] for row in rows.values())}


def reliability(answer: dict, model: str, cal: CalibrationConfig) -> float:
    """Compute unified reliability score (CAUC): calibrated via model profile if configured."""
    raw = strength(answer)
    return calibrate_score(raw, cal.profiles.get(model))


def threshold_for(model: str, cal: CalibrationConfig, *, group: str | None = None) -> float:
    """Per-group (Mondrian) or per-model escalation threshold; falls back to global."""
    if group is not None and group in cal.group_thresholds:
        return cal.group_thresholds[group]
    return cal.escalation_thresholds.get(model, cal.threshold)


def threshold_source(model: str, cal: CalibrationConfig, *, group: str | None = None) -> str:
    """Name where the applied threshold came from, so a result can carry it with the value."""
    if group is not None and group in cal.group_thresholds:
        return "group:" + group
    if model in cal.escalation_thresholds:
        return "per_model"
    if cal.threshold != QUALITY_DIALS[cal.quality_dial]["threshold"]:
        return "explicit"
    return "dial:" + cal.quality_dial


def should_escalate(answer: dict, *, model: str, cal: CalibrationConfig,
                    spent: float = 0.0, next_cost: float = 0.0,
                    group: str | None = None) -> bool:
    """Return True when reliability falls below threshold or margin falls below min_margin.

    A FrugalGPT cost budget refuses escalation once the projected spend
    (already spent + estimated next call) would exceed it; the weak answer is
    then accepted as-is instead of failing the submission.
    """
    if cal.cost_budget is not None and spent + next_cost > cal.cost_budget:
        return False
    if reliability(answer, model, cal) < threshold_for(model, cal, group=group):
        return True
    if cal.min_margin is not None:
        m = margin(answer)
        if m is not None and m < cal.min_margin:
            return True
    return False


def venn_abers_lookup(score: float, intervals: list[dict] | None) -> dict | None:
    """Return the stored Venn-Abers interval whose max_x covers `score`, else the last one."""
    if not intervals:
        return None
    value = max(0.0, min(1.0, float(score)))
    for entry in intervals:
        if value <= entry["max_x"]:
            return entry
    return intervals[-1]


def arbitrage_decision(answer: dict, model: str, cal: CalibrationConfig) -> dict | None:
    """Evaluate the opt-in Conformal Arbitrage gate for one first judgment.

    Returns None when the gate is disabled or the model has no Venn-Abers
    interval profile (so a user who only turns the setting on is untouched).
    Otherwise returns only numbers and a fixed reason word: ``ok``, ``width``,
    ``min_p0`` or ``width_and_min_p0``.
    """
    gate = cal.arbitrage_gate or DEFAULT_ARBITRAGE_GATE
    if not gate.get("enabled", False):
        return None
    entry = venn_abers_lookup(strength(answer), cal.venn_abers.get(model))
    if entry is None:
        return None
    p0 = float(entry["p0"])
    p1 = float(entry["p1"])
    width = p1 - p0
    too_wide = width > float(gate.get("max_width", DEFAULT_ARBITRAGE_GATE["max_width"]))
    low_p0 = p0 < float(gate.get("min_p0", DEFAULT_ARBITRAGE_GATE["min_p0"]))
    if too_wide and low_p0:
        reason = "width_and_min_p0"
    elif too_wide:
        reason = "width"
    elif low_p0:
        reason = "min_p0"
    else:
        reason = "ok"
    return {"p0": round(p0, 6), "p1": round(p1, 6), "width": round(width, 6), "reason": reason}


def unlabeled_budget_search(rows, *, rate: float, grid=None) -> dict:
    """Pick a threshold on an unlabeled (s_jev, s_gemini, agreed) log within an escalation budget.

    C3PO-style probabilistic cost constraint (arXiv:2511.07396): escalate when
    s_jev < threshold; among thresholds whose escalation rate stays at or below
    ``rate``, choose the one with the lowest disagreement rate among accepted
    rows (ties: lower escalation rate, then higher threshold). This is a
    discrete search on unlabeled data and reports ``guarantee: none``.
    """
    if type(rate) not in (int, float) or not math.isfinite(rate) or not 0.0 <= float(rate) <= 1.0:
        raise ValueError("--unlabeled-budget must be a number from 0 to 1")
    sequence = DEFAULT_CERTIFY_GRID if grid is None else tuple(grid)
    if not 1 <= len(sequence) <= MAX_CERTIFY_GRID:
        raise ValueError("invalid grid")
    previous = math.inf
    for value in sequence:
        if type(value) not in (int, float) or not 0.0 < value <= 1.0 or value >= previous:
            raise ValueError("certification grid must be strictly descending in (0, 1]")
        previous = value
    if not isinstance(rows, (list, tuple)):
        raise ValueError("rows must be a JSON list")
    parsed = []
    for row in rows:
        if isinstance(row, dict) and set(row) == {"s_jev", "s_gemini", "agreed"}:
            s_jev, s_gemini, agreed = row["s_jev"], row["s_gemini"], row["agreed"]
        elif isinstance(row, (list, tuple)) and len(row) == 3:
            s_jev, s_gemini, agreed = row
        else:
            raise ValueError("rows must be {s_jev, s_gemini, agreed} objects or 3-item lists")
        if not _valid_prob(s_jev) or not _valid_prob(s_gemini):
            raise ValueError("scores must be numbers from 0 to 1")
        if type(agreed) is bool:
            agree = agreed
        elif type(agreed) is int and agreed in (0, 1):
            agree = bool(agreed)
        else:
            raise ValueError("agreed must be true/false or 1/0")
        parsed.append((float(s_jev), float(s_gemini), agree))
        if len(parsed) > MAX_CERTIFY_PAIRS:
            raise ValueError("too many rows")
    n = len(parsed)
    result = {
        "schema": UNLABELED_BUDGET_SCHEMA,
        "guarantee": "none",
        "rate": float(rate),
        "threshold": None,
        "samples": n,
        "escalated": 0,
        "accepted": 0,
        "escalation_rate": None,
        "disagreements": 0,
        "disagreement_rate": None,
        "tested": 0,
        "reason": None,
        "note": UNLABELED_BUDGET_NOTE,
    }
    if n == 0:
        result["reason"] = "no_rows"
        return result
    best = None
    for step in sequence:
        escalated = sum(1 for s_jev, _, _ in parsed if s_jev < step)
        esc_rate = escalated / n
        if esc_rate > float(rate) + 1e-12:
            continue
        accepted_rows = [agreed for s_jev, _, agreed in parsed if s_jev >= step]
        accepted = len(accepted_rows)
        disagreements = sum(1 for agreed in accepted_rows if not agreed)
        disagreement_rate = disagreements / accepted if accepted else 0.0
        result["tested"] += 1
        key = (round(disagreement_rate, 12), round(esc_rate, 12), -float(step))
        if best is None or key < best[0]:
            best = (key, {"threshold": float(step), "escalated": escalated, "accepted": accepted,
                          "escalation_rate": round(esc_rate, 6), "disagreements": disagreements,
                          "disagreement_rate": round(disagreement_rate, 6)})
    if best is None:
        result["reason"] = "no_threshold_within_budget"
        return result
    result.update(best[1])
    result["reason"] = "searched"
    return result


def meta_score(answer: dict, model: str, cal: CalibrationConfig) -> float:
    """AutoMix meta-verifier score: reliability plus margin, minus entropy.

    The score model itself is cheap (confidence/margin), so it stands in for the
    learned scorer FrugalGPT would train; entropy is the "verification of the
    verification" signal that discounts over-confident but diffuse answers.
    """
    m = margin(answer)
    e = normalized_entropy(answer)
    return (reliability(answer, model, cal)
            + 0.25 * (m if m is not None else 0.0)
            - 0.25 * (e if e is not None else 0.5))


def answers_agree(first: dict, second: dict) -> bool:
    """True when two cascade answers concur on label, binary polarity, or rubric band."""
    if first.get("type") != second.get("type"):
        return False
    kind = first["type"]
    if kind == "choice":
        return first.get("choice") == second.get("choice")
    if kind == "noul":
        return (float(first["noul"]) >= 0.5) == (float(second["noul"]) >= 0.5)
    return abs(float(first["score"]) - float(second["score"])) <= 0.5


def arbitrate_cascade(first: dict, second: dict, *, first_model: str, second_model: str,
                      cal: CalibrationConfig) -> dict:
    """Compare escalated cascade outputs on a shared reliability scale (CAUC + agreement).

    AutoMix meta-verification (NeurIPS 2024): when the two answers disagree, the
    plain reliability comparison is re-checked with the meta score (reliability +
    margin - entropy). The meta-verifier is confident (`meta_verified`) when the
    answers agree or the meta-score gap is at least 0.1; otherwise the router
    reports the conflict and the caller keeps the preferred answer advisory.
    """
    agreed = answers_agree(first, second)
    r1 = reliability(first, first_model, cal)
    r2 = reliability(second, second_model, cal)
    s1 = meta_score(first, first_model, cal)
    s2 = meta_score(second, second_model, cal)
    if agreed:
        preferred = second_model
        verified = True
    else:
        preferred = second_model if s2 >= s1 else first_model
        verified = abs(s2 - s1) >= 0.1
    return {
        "agreed": agreed,
        "first_reliability": round(r1, 4),
        "second_reliability": round(r2, 4),
        "first_meta_score": round(s1, 4),
        "second_meta_score": round(s2, 4),
        "meta_verified": verified,
        "preferred": preferred,
    }


def arbitrate_tiebreaker(first: dict, second: dict, third: dict, *,
                         first_model: str, second_model: str, third_model: str,
                         cal: CalibrationConfig) -> dict:
    """Resolve a 2-model disagreement using a third independent decision model.

    If the third model agrees with exactly one of the first two models, returns
    2-of-3 consensus preferring that winning side with `meta_verified = True`.
    If it bridges both (only possible on rubric scores where agreement uses a
    0.5 band), prefers the third model as consensus. On a true 3-way split,
    prefers the highest `meta_score` (tie-breaking toward `second_model`, then
    `first_model`, then `third_model`) and marks `meta_verified = False`.
    """
    r1 = reliability(first, first_model, cal)
    r2 = reliability(second, second_model, cal)
    r3 = reliability(third, third_model, cal)
    s1 = meta_score(first, first_model, cal)
    s2 = meta_score(second, second_model, cal)
    s3 = meta_score(third, third_model, cal)
    agrees_first = answers_agree(third, first)
    agrees_second = answers_agree(third, second)
    if agrees_first and not agrees_second:
        consensus = True
        preferred = first_model
        agreed_models = (first_model, third_model)
        verified = True
    elif agrees_second and not agrees_first:
        consensus = True
        preferred = second_model
        agreed_models = (second_model, third_model)
        verified = True
    elif agrees_first and agrees_second:
        consensus = True
        preferred = third_model
        agreed_models = (first_model, second_model, third_model)
        verified = True
    else:
        consensus = False
        agreed_models = ()
        verified = False
        ranked = ((s2, 2, second_model), (s1, 1, first_model), (s3, 0, third_model))
        preferred = max(ranked)[2]
    return {
        "agreed": consensus,
        "consensus": consensus,
        "three_way_conflict": not consensus,
        "agreed_models": agreed_models,
        "first_reliability": round(r1, 4),
        "second_reliability": round(r2, 4),
        "third_reliability": round(r3, 4),
        "first_meta_score": round(s1, 4),
        "second_meta_score": round(s2, 4),
        "third_meta_score": round(s3, 4),
        "meta_verified": verified,
        "preferred": preferred,
    }


def binomial_cdf(k: int, n: int, p: float) -> float:
    """P(Bin(n, p) <= k), summed in log space so a large n cannot overflow."""
    if k < 0:
        return 0.0
    if k >= n or p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    log_p = math.log(p)
    log_q = math.log1p(-p)
    log_n = math.lgamma(n + 1)
    terms = [log_n - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * log_p + (n - i) * log_q
             for i in range(k + 1)]
    peak = max(terms)
    return min(1.0, math.exp(peak) * math.fsum(math.exp(term - peak) for term in terms))


def binomial_upper_bound(errors: int, n: int, delta: float) -> float:
    """Exact one-sided (1 - delta) upper confidence bound on a binomial error rate."""
    if n <= 0 or errors >= n:
        return 1.0
    low, high = errors / n, 1.0
    for _ in range(60):
        mid = (low + high) / 2.0
        if binomial_cdf(errors, n, mid) >= delta:
            low = mid
        else:
            high = mid
    return high


def _certify_inputs(pairs, alpha, delta, grid):
    if type(alpha) not in (int, float) or not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be in (0, 1)")
    # delta < 0.5 keeps the early stop below exact: at or above n*alpha errors
    # the binomial tail is at least one half, so the test cannot pass.
    if type(delta) not in (int, float) or not 0.0 < delta < 0.5:
        raise ValueError("delta must be in (0, 0.5)")
    sequence = DEFAULT_CERTIFY_GRID if grid is None else tuple(grid)
    if not 1 <= len(sequence) <= MAX_CERTIFY_GRID:
        raise ValueError("invalid certification grid")
    previous = math.inf
    for value in sequence:
        if type(value) not in (int, float) or not 0.0 < value <= 1.0 or value >= previous:
            raise ValueError("certification grid must be strictly descending in (0, 1]")
        previous = value
    rows = []
    for row in pairs:
        if not isinstance(row, (list, tuple)) or len(row) != 2:
            raise ValueError("certification pairs must be (score, correct)")
        score, correct = row
        if type(score) not in (int, float) or not math.isfinite(score) or not 0.0 <= score <= 1.0:
            raise ValueError("certification scores must be in [0, 1]")
        if type(correct) is not bool and (type(correct) is not int or correct not in (0, 1)):
            raise ValueError("certification labels must be true/false or 1/0")
        rows.append((float(score), bool(correct)))
        if len(rows) > MAX_CERTIFY_PAIRS:
            raise ValueError("too many certification pairs")
    return float(alpha), float(delta), sequence, rows


def certify_threshold(pairs, *, alpha: float, delta: float, grid=None) -> dict:
    """Choose an acceptance threshold whose error rate among accepted answers is bounded.

    Follows the selective-evaluation procedure of Trust or Escalate
    (arXiv:2407.18370): fixed-sequence testing from the highest threshold down,
    each step passing only when the exact binomial upper bound on the error rate
    of the answers scored at or above it stays within `alpha`. The first failing
    step stops the walk, and the last passing threshold is returned.

    `pairs` are (score, correct) for the first model, where `score` is the same
    number the router compares with its threshold (calibrated when a profile is
    configured). The statement "P(wrong | score >= threshold) <= alpha" then
    holds with probability at least 1 - delta over the draw of the sample, and
    only for inputs drawn like that sample. The grid must be chosen before the
    labels are looked at. A heuristic threshold does not control the error among
    accepted answers by itself, and an empirical selection rule can miss its
    population target (arXiv:2611.21384), which is why nothing is certified when
    the sample is too small for the bound.
    """
    alpha, delta, sequence, rows = _certify_inputs(pairs, alpha, delta, grid)
    rows.sort(key=lambda row: row[0], reverse=True)
    result = {
        "certified": False, "threshold": None, "alpha": alpha, "delta": delta,
        "samples": len(rows), "accepted": 0, "errors": 0, "coverage": 0.0,
        "upper_bound": None, "tested": 0, "stopped_at": None, "stopped_with": None, "reason": None,
    }
    taken = errors = 0
    for step in sequence:
        while taken < len(rows) and rows[taken][0] >= step:
            errors += not rows[taken][1]
            taken += 1
        result["tested"] += 1
        passed = taken > 0 and errors < taken * alpha and binomial_cdf(errors, taken, alpha) <= delta
        if not passed:
            result["stopped_at"] = step
            result["stopped_with"] = {"accepted": taken, "errors": errors}
            if not result["certified"]:
                result["reason"] = "no_samples_at_grid_top" if taken == 0 else "bound_above_alpha_at_grid_top"
            break
        result.update(certified=True, threshold=step, accepted=taken, errors=errors)
    if result["certified"]:
        result["coverage"] = round(result["accepted"] / len(rows), 4)
        result["upper_bound"] = round(binomial_upper_bound(result["errors"], result["accepted"], delta), 6)
    return result
