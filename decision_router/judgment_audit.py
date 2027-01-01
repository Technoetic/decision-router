"""Offline paired retrieval evaluation when tool judgments are incomplete.

Each task declares an inventory and whether it is exhaustive (closed) or
partial (open). Missing judgments are unknown, never negative evidence.
The same unknown tool/task label is shared across both ranked lists.

Method background: A Second Look at System One (arXiv:2612.45640),
NIST trec_eval and ir-measures. Bounds below are deterministic worst/best
cases for the supplied tasks, not imputed labels or confidence intervals.
No retrieval, execution, network access, or automatic router changes.
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re

from ._offline import read_object
from .inputs import private_tool_name


SCHEMA = "avdr.judgment-audit/1"
MAX_TASKS = 5000
MAX_INVENTORY = 10000
MAX_TOTAL_TOOLS = 200_000
MAX_K = 128
MAX_INPUT_BYTES = 8 * 1024 * 1024
LABELS = ("necessary", "relevant", "irrelevant", "unjudged")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")


def _valid_id(value):
    return (isinstance(value, str) and _ID.fullmatch(value)
            and not private_tool_name(value))


def _ids(value):
    if (not isinstance(value, list) or len(value) > MAX_INVENTORY
            or not all(_valid_id(v) for v in value)
            or len(set(value)) != len(value)):
        raise ValueError("expected unique short anonymous identifiers")
    return value


def _parse_task(row):
    if (not isinstance(row, dict)
            or set(row) != {"id", "scope", "inventory", "judgments", "baseline", "candidate"}
            or not _valid_id(row["id"])
            or row["scope"] not in ("closed", "open")):
        raise ValueError("invalid task or inventory scope")
    inventory = set(_ids(row["inventory"]))
    labels = {}
    judgments = row["judgments"]
    if not isinstance(judgments, list) or len(judgments) > len(inventory):
        raise ValueError("invalid judgment list")
    for judgment in judgments:
        if (not isinstance(judgment, dict) or set(judgment) != {"tool", "label"}
                or not _valid_id(judgment["tool"]) or judgment["tool"] not in inventory
                or judgment["tool"] in labels or judgment["label"] not in LABELS):
            raise ValueError("invalid, duplicate, conflicting, or out-of-inventory judgment")
        labels[judgment["tool"]] = judgment["label"]
    missing = inventory.difference(labels)
    labels.update((tool, "unjudged") for tool in missing)
    baseline, candidate = _ids(row["baseline"]), _ids(row["candidate"])
    if not set(baseline).union(candidate).issubset(inventory):
        raise ValueError("ranking contains a tool absent from the declared inventory")
    return labels, baseline, candidate, len(missing)


def _fraction(numerator, denominator):
    return numerator / denominator if denominator else None


def _bounds(low, high, denominator=1):
    return {"lower": low / denominator, "upper": high / denominator}


def _verdict(low, high):
    # Compare integer totals; rounding a tiny nonzero difference must not
    # manufacture a tie. These are logical bounds, not significance tests.
    if low > 0:
        return "candidate_higher_for_all_completions"
    if high < 0:
        return "baseline_higher_for_all_completions"
    if low == high == 0:
        return "equal_for_all_completions"
    return "undetermined"


def _retrieval(labels, required, unknown, ranked, *, k, closed):
    counts = Counter(labels[t] for t in ranked)
    n = len(ranked)
    hits = len(required.intersection(ranked))
    # The upper endpoint permits no unknown tool to be required. The lower
    # requires all known and potentially required tools to be returned,
    # including tools outside the declared inventory when it is open.
    possible = required.issubset(ranked)
    definite = possible and closed and unknown.issubset(ranked)
    low, high = int(definite), int(possible)
    relevant = counts["necessary"] + counts["relevant"]
    return {
        "returned": n,
        "empty_slots": k - n,
        "judged": n - counts["unjudged"],
        "judged_fraction_of_returned": _fraction(n - counts["unjudged"], n),
        "labels": {label: counts[label] for label in LABELS},
        "known_required_hits": hits,
        "known_required_complete": possible,
        "completion_status": ("complete_under_declared_scope" if definite else
                              "uncertain" if possible else "incomplete"),
        "complete_task_possible": {"lower": low, "upper": high},
        "relevance_precision_at_k_bounds": _bounds(relevant, relevant + counts["unjudged"], k),
    }


def _paired_completion(required, unknown, baseline, candidate, closed):
    # Enumerate the four feasible paired outcomes analytically, not the
    # exponential number of ways to fill unknown labels. In particular an
    # unknown *shared* tool cannot be necessary on only one side.
    a_possible = required.issubset(baseline)
    b_possible = required.issubset(candidate)
    both_complete = a_possible and b_possible
    a_only = a_possible and (
        not b_possible or bool(unknown.intersection(baseline).difference(candidate))
    )
    b_only = b_possible and (
        not a_possible or bool(unknown.intersection(candidate).difference(baseline))
    )
    a_can_fail = not a_possible or not closed or bool(unknown.difference(baseline))
    b_can_fail = not b_possible or not closed or bool(unknown.difference(candidate))
    # If each side can fail, the union of their missing necessary tools
    # witnesses simultaneous failure; open scope also permits an outside
    # necessary tool absent from both rankings.
    both_incomplete = a_can_fail and b_can_fail
    outcomes = [
        name for name, possible in (
            ("both_complete", both_complete),
            ("baseline_only", a_only),
            ("candidate_only", b_only),
            ("both_incomplete", both_incomplete),
        ) if possible
    ]
    deltas = ([-1] if a_only else []) + ([1] if b_only else []) + (
        [0] if both_complete or both_incomplete else []
    )
    return min(deltas), max(deltas), outcomes


def _paired_precision(labels, unknown, baseline, candidate):
    # Common unknowns cancel in precision@k; missing slots contribute no
    # returned relevant tool, rather than being assigned a negative label.
    a_known = sum(labels[t] in ("necessary", "relevant") for t in baseline)
    b_known = sum(labels[t] in ("necessary", "relevant") for t in candidate)
    known_delta = b_known - a_known
    return (
        known_delta - len(unknown.intersection(baseline).difference(candidate)),
        known_delta + len(unknown.intersection(candidate).difference(baseline)),
    )


def _summary():
    return Counter()


def _add(total, report):
    for key in ("returned", "empty_slots", "judged", "known_required_hits"):
        total[key] += report[key]
    total["known_required_complete"] += int(report["known_required_complete"])
    for label in LABELS:
        total[label] += report["labels"][label]
    total["complete_lower"] += report["complete_task_possible"]["lower"]
    total["complete_upper"] += report["complete_task_possible"]["upper"]


def _finish(total, n, k):
    relevant = total["necessary"] + total["relevant"]
    return {
        "returned": total["returned"],
        "empty_slots": total["empty_slots"],
        "judged": total["judged"],
        "judged_fraction_of_returned": _fraction(total["judged"], total["returned"]),
        "labels": {label: total[label] for label in LABELS},
        "known_required_hits": total["known_required_hits"],
        "known_required_complete_count": total["known_required_complete"],
        "known_required_complete_rate": total["known_required_complete"] / n,
        "definitely_incomplete_count": n - total["complete_upper"],
        "uncertain_count": total["complete_upper"] - total["complete_lower"],
        "complete_task_count_bounds": {"lower": total["complete_lower"], "upper": total["complete_upper"]},
        "complete_task_rate_bounds": _bounds(total["complete_lower"], total["complete_upper"], n),
        "relevance_precision_at_k_bounds": _bounds(relevant, relevant + total["unjudged"], n * k),
    }


def audit(doc, *, k=5):
    """Return paired finite-task bounds. Inventory exhaustiveness is declared, not proven.

    A tool is necessary, relevant but not necessary, irrelevant, or unjudged.
    Missing records within the inventory are unjudged. All returned tools must
    belong to that inventory, and only the first k ranks count. Empty rankings
    and empty inventories are permitted. A known-required-set test is vacuously
    true if no tool is known necessary; the report counts such tasks separately.
    """
    if type(k) is not int or not 1 <= k <= MAX_K:
        raise ValueError("invalid rank cutoff")
    if not isinstance(doc, dict) or set(doc) != {"tasks"}:
        raise ValueError("expected a tasks object")
    rows = doc["tasks"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_TASKS:
        raise ValueError("invalid task count")
    seen = set()
    details = []
    scopes = Counter()
    n_tools = no_required = n_unjudged = n_missing = 0
    baselines, candidates = _summary(), _summary()
    complete_low = complete_high = precision_low = precision_high = 0
    outcome_counts = Counter()
    for position, row in enumerate(rows, 1):
        labels, baseline, candidate, missing = _parse_task(row)
        if row["id"] in seen:
            raise ValueError("duplicate task identifier")
        seen.add(row["id"])
        n_tools += len(labels)
        if n_tools > MAX_TOTAL_TOOLS:
            raise ValueError("total task-inventory limit exceeded")
        n_missing += missing
        closed = row["scope"] == "closed"
        scopes[row["scope"]] += 1

        required = {tool for tool, label in labels.items() if label == "necessary"}
        unknown = {tool for tool, label in labels.items() if label == "unjudged"}
        n_unjudged += len(unknown)
        no_required += not required
        baseline, candidate = set(baseline[:k]), set(candidate[:k])
        a = _retrieval(labels, required, unknown, baseline, k=k, closed=closed)
        b = _retrieval(labels, required, unknown, candidate, k=k, closed=closed)
        _add(baselines, a)
        _add(candidates, b)
        d_low, d_high, outcomes = _paired_completion(required, unknown, baseline, candidate, closed)
        p_low, p_high = _paired_precision(labels, unknown, baseline, candidate)
        complete_low += d_low
        complete_high += d_high
        precision_low += p_low
        precision_high += p_high
        outcome_counts.update(outcomes)
        details.append({
            "position": position,
            "scope": row["scope"],
            "inventory_count": len(labels),
            "known_required_count": len(required),
            "unjudged_inventory_count": len(unknown),
            "missing_judgment_records": missing,
            "baseline": a,
            "candidate": b,
            "possible_paired_completion_outcomes": outcomes,
            "paired_complete_task_delta_bounds": {"lower": d_low, "upper": d_high},
            "paired_relevance_precision_at_k_delta_bounds": _bounds(p_low, p_high, k),
        })
    n = len(rows)
    return {
        "schema": SCHEMA,
        "k": k,
        "tasks": n,
        "scopes": {scope: scopes[scope] for scope in ("closed", "open")},
        "inventory_entries_across_tasks": n_tools,
        "unjudged_inventory_entries": n_unjudged,
        "missing_judgment_records": n_missing,
        "tasks_without_known_required_tools": no_required,
        "baseline": _finish(baselines, n, k),
        "candidate": _finish(candidates, n, k),
        "paired": {
            "direction": "candidate_minus_baseline",
            "possible_outcome_counts": {name: outcome_counts[name] for name in (
                "both_complete", "baseline_only", "candidate_only", "both_incomplete"
            )},
            "complete_task_count_delta_bounds": {"lower": complete_low, "upper": complete_high},
            "complete_task_rate_delta_bounds": _bounds(complete_low, complete_high, n),
            "completion_verdict": _verdict(complete_low, complete_high),
            "relevance_precision_at_k_delta_bounds": _bounds(precision_low, precision_high, n * k),
            "relevance_verdict": _verdict(precision_low, precision_high),
        },
        "task_diagnostics": details,
        "note": (
            "Bounds enumerate possible assignments of unjudged task/tool labels, shared between both rankings. "
            "Open inventories may omit a necessary tool outside both rankings; declared closed inventories "
            "are assumed exhaustive, not verified. Known-required completeness includes vacuous empty sets. "
            "Completion measures set coverage, not execution success. Relevance precision uses k as denominator; "
            "empty slots are not judgments. Possible outcome counts can overlap. "
            "Metric bounds are separate, not joint confidence intervals or population guarantees. "
            "Task and tool identifiers are not reproduced."
        ),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--k", type=int, default=5)
    args = parser.parse_args(argv)
    try:
        result = audit(read_object(args.input, MAX_INPUT_BYTES), k=args.k)
    except (ValueError, OSError, RecursionError, OverflowError):
        parser.exit(2, "judgment-audit: invalid local input or rank cutoff\n")
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
