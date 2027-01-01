"""Replay-bound, offline LURE evaluation and preplanned uniform audit looks.

Plan before collecting labels and retain the digest independently of the plan
and observations. Replay verifies the supplied inputs and exact draw records;
it cannot establish when they were chosen, seed randomness, or label truth.

Method references: Kossen et al., Active Testing (ICML 2021);
Waudby-Smith and Ramdas, Confidence sequences for sampling without replacement
(arXiv:2006.04347). The latter motivates distinct repeated-look inference;
we use a finite, predeclared Bonferroni allocation, not their confidence sequence.
"""
import argparse
import hashlib
import hmac
import json
import math
from pathlib import Path
import re

from . import active_eval as active
from ._offline import read_object
from .inputs import private_tool_name

SPEC_SCHEMA = "avdr.review-spec/1"
PLAN_SCHEMA = "avdr.replay-plan/1"
LABEL_SCHEMA = "avdr.review-labels/1"
REPORT_SCHEMA = "avdr.review-evidence/1"
MAX_DRAW_WORK = 25_000_000  # the existing sequential selector visits remaining items
MAX_LOOKS = 32
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}")
_HASH = re.compile(r"[0-9a-f]{64}")


def _keys(value, required, optional=()):
    if (not isinstance(value, dict) or not set(required) <= value.keys()
            or value.keys() - set(required) - set(optional)):
        raise ValueError("unexpected or missing fields")


def _canonical(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                          separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise ValueError("expected finite JSON") from None


def _digest(value):
    return hashlib.sha256(_canonical(value)).hexdigest()


def _valid_id(value, maximum=80):
    return (isinstance(value, str) and len(value) <= maximum
            and _ID.fullmatch(value) is not None and not private_tool_name(value))


def _number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _validate_spec(spec):
    _keys(spec, ("schema", "kind", "pool", "selection"), ("looks",))
    if spec["schema"] != SPEC_SCHEMA or spec["kind"] not in ("lure", "uniform"):
        raise ValueError("unsupported review specification")
    _keys(spec["selection"], ("budget", "strategy", "seed"),
          ("explore_floor", "threshold", "group_weights"))
    selection = spec["selection"]
    n = len(spec["pool"]) if isinstance(spec["pool"], list) else 0
    budget, seed, strategy = selection["budget"], selection["seed"], selection["strategy"]
    if (not 1 <= n <= active.MAX_POOL or type(budget) is not int
            or not 1 <= budget <= n or n * budget > MAX_DRAW_WORK
            or type(seed) is not int or not -(2**63) <= seed < 2**63
            or strategy not in active.STRATEGIES):
        raise ValueError("invalid or excessive draw specification")
    for row in spec["pool"]:
        _keys(row, ("id", "score"), ("margin", "group"))
        if (not _valid_id(row["id"]) or
                row.get("group") is not None and not _valid_id(row["group"], 64)):
            raise ValueError("expected opaque identifiers")
    if "group_weights" in selection:
        weights = selection["group_weights"]
        groups = {row.get("group") for row in spec["pool"]}
        if (not isinstance(weights, dict) or not 1 <= len(weights) <= 512
                or any(not _valid_id(k, 64) or k not in groups or
                       not _number(v) or v <= 0 for k, v in weights.items())):
            raise ValueError("invalid group weights")
    if spec["kind"] == "uniform":
        if set(selection) != {"budget", "strategy", "seed"} or strategy != "uniform":
            raise ValueError("uniform audit requires only unweighted uniform selection settings")
        looks = spec.get("looks")
        if (not isinstance(looks, list) or not 1 <= len(looks) <= MAX_LOOKS
                or any(type(k) is not int or not 1 <= k <= budget for k in looks)
                or any(a >= b for a, b in zip(looks, looks[1:]))
                or looks[-1] != budget):
            raise ValueError("looks must be increasing and end at the planned budget")
    elif "looks" in spec:
        raise ValueError("LURE requires a fixed complete sample, not repeated looks")


def _uniform_selection(spec):
    """Stable integer rejection selection, without floating weighted comparisons.

    A domain-separated SHA-256 counter stream supplies 64-bit values. Rejection
    discards the incomplete residue interval before modulo reduction; swap/pop
    draws without replacement. Under ideal uniform independent bits this is
    exactly uniform, but a deterministic user-chosen seed proves no randomness.
    """
    # Reuse the active selector's validation of scores, margins, and unique IDs.
    remaining = [row["id"] for row in active.acquisition_proposals(
        spec["pool"], strategy="uniform")]
    seed = spec["selection"]["seed"].to_bytes(8, "big", signed=True)
    counter = 0
    selected = []
    for _ in range(spec["selection"]["budget"]):
        n = len(remaining)
        ceiling = (2**64 // n) * n
        while True:
            raw = hashlib.sha256(b"avdr.uniform-draw/1\0" + seed
                                 + counter.to_bytes(8, "big")).digest()
            counter += 1
            value = int.from_bytes(raw[:8], "big")
            if value < ceiling:
                break
        index = value % n
        selected.append({"id": remaining[index], "draw_prob": 1 / n})
        remaining[index] = remaining[-1]
        remaining.pop()
    return selected


def make_plan(spec):
    """Return a *private* draw record and the digest to retain separately."""
    _validate_spec(spec)
    if spec["kind"] == "uniform":
        selected = _uniform_selection(spec)
        algorithm = "sha256-counter-rejection-swap/1"
    else:
        drawn = active.select_labeling_batch(spec["pool"], **spec["selection"])
        selected = [{"id": row["id"], "draw_prob": row["draw_prob"]}
                    for row in drawn["selected"]]
        algorithm = "active-eval-select/1"
    if (len(selected) != spec["selection"]["budget"]
            or len({row["id"] for row in selected}) != len(selected)
            or any(not _number(row["draw_prob"]) or not 0 < row["draw_prob"] <= 1
                   for row in selected)):
        raise ValueError("invalid recomputed selection")
    receipt = {
        "schema": PLAN_SCHEMA,
        "kind": spec["kind"],
        "algorithm": algorithm,
        "spec_sha256": _digest(spec),
        "pool_size": len(spec["pool"]),
        "budget": spec["selection"]["budget"],
        "selected": selected,
    }
    if spec["kind"] == "uniform":
        receipt["looks"] = list(spec["looks"])
    receipt["plan_sha256"] = _digest(receipt)
    return receipt


def verify(spec, plan, labels, *, expected_plan_sha256):
    """Recompute the plan and evaluate only labels for its exact prescribed prefix."""
    if not isinstance(expected_plan_sha256, str) or not _HASH.fullmatch(expected_plan_sha256):
        raise ValueError("expected an independently retained plan digest")
    replay = make_plan(spec)
    if not hmac.compare_digest(replay["plan_sha256"], expected_plan_sha256):
        raise ValueError("plan digest mismatch")
    # Compare canonical bytes, not Python's type-coercing equality, so even an
    # altered probability/boolean or unexpected field fails the replay.
    if _canonical(plan) != _canonical(replay):
        raise ValueError("supplied draw receipt does not match replay")
    _keys(labels, ("schema", "plan_sha256", "rows"))
    if (labels["schema"] != LABEL_SCHEMA or labels["plan_sha256"] != expected_plan_sha256
            or not isinstance(labels["rows"], list)):
        raise ValueError("invalid or unbound labels")
    count = len(labels["rows"])
    if replay["kind"] == "lure":
        if count != replay["budget"]:
            raise ValueError("LURE needs the complete fixed sample")
    elif count not in replay["looks"]:
        raise ValueError("uniform audit requires a predeclared look count")
    prefix = replay["selected"][:count]
    expected = {row["id"] for row in prefix}
    by_id = {}
    for row in labels["rows"]:
        _keys(row, ("id", "loss"))
        identity, loss = row["id"], row["loss"]
        if not _valid_id(identity) or identity in by_id or identity not in expected:
            raise ValueError("duplicate or unexpected label identity")
        if (not _number(loss) or not 0 <= loss <= 1 or
                replay["kind"] == "uniform" and (type(loss) is not int or loss not in (0, 1))):
            raise ValueError("expected bounded loss or binary uniform-audit error")
        by_id[identity] = loss
    if by_id.keys() != expected:
        raise ValueError("incomplete planned sample")
    losses = [by_id[row["id"]] for row in prefix]
    report = {
        "schema": REPORT_SCHEMA,
        "kind": replay["kind"],
        "algorithm": replay["algorithm"],
        "plan_sha256": expected_plan_sha256,
        "pool_size": replay["pool_size"],
        "planned_count": replay["budget"],
        "sampled_count": count,
        "replay_verified": True,
        "precommitment_verified": False,
        "randomness_verified": False,
        "label_truth_verified": False,
        "note": ("Replay verifies the supplied pool, selection settings and draw, not when they "
                 "were chosen, seed selection, completeness of the population, label truth, or "
                 "unchanged labels between invocations. Retain the plan digest before labeling."),
    }
    if replay["kind"] == "lure":
        # Probabilities are replayed from the original settings, never taken
        # from a caller's labels or an unverified receipt.
        report["estimate"] = active.lure_risk_estimate(
            losses, [row["draw_prob"] for row in prefix], replay["pool_size"])
        return report
    denominator = 20 * len(replay["looks"])
    completed = []
    errors = 0
    previous = 0
    for look in replay["looks"]:
        if look > count:
            break
        errors += sum(losses[previous:look])
        previous = look
        upper = active.uniform_error_upper_count(
            replay["pool_size"], look, errors, alpha_denominator=denominator)
        completed.append({
            "sampled_count": look,
            "observed_errors": errors,
            "upper_error_count": upper,
            "upper_error_rate": upper / replay["pool_size"],
        })
    best = min(row["upper_error_count"] for row in completed)
    report["uniform_audit"] = {
        "planned_looks": replay["looks"],
        "family_alpha": {"numerator": 1, "denominator": 20},
        "per_look_alpha": {"numerator": 1, "denominator": denominator},
        "completed_looks": completed,
        "simultaneous_upper_error_count_95": best,
        "simultaneous_upper_error_rate_95": best / replay["pool_size"],
        "note": ("Exact hypergeometric inversion at each fixed look with equal Bonferroni "
                 "allocation over ALL planned looks. The running minimum has at least 95% "
                 "simultaneous coverage under simple random sampling without replacement, "
                 "a fixed population of true binary labels, and a predetermined look schedule. "
                 "Integer rejection sampling avoids modulo reduction bias under ideal random bits; "
                 "replay of a deterministic seed cannot prove uniform randomness. Repeated unplanned "
                 "looks or changing the plan/seed are not covered."),
    }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    plan_cmd = sub.add_parser("plan", help="emit private local draw receipt; retain digest before collecting labels")
    plan_cmd.add_argument("spec", type=Path)
    check = sub.add_parser("verify", help="replay the plan against a separately retained digest")
    check.add_argument("spec", type=Path)
    check.add_argument("--plan", type=Path, required=True)
    check.add_argument("--labels", type=Path, required=True)
    check.add_argument("--expected-plan-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        spec = read_object(args.spec)
        if args.mode == "plan":
            output = make_plan(spec)
        else:
            output = verify(spec, read_object(args.plan), read_object(args.labels),
                            expected_plan_sha256=args.expected_plan_sha256)
        encoded = json.dumps(output, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2)
    except (ValueError, TypeError, KeyError, ArithmeticError, RecursionError):
        # Invalid documents and paths may contain sensitive material.
        parser.exit(2, "review-evidence: invalid specification, plan, labels, digest or numerical range\n")
    print(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
