"""Opt-in offline reports. No provider clients or reads of the host's settings here."""

from collections import Counter
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from . import catalog, providers, shadow


RELEASE = "v0.27.0"
DEFAULT_BUDGETS = (1, 2, 3, 10)
CACHES = ("fresh", "shared", "warm")
REASONS = ("passed", "incorrect", "request_limit", "infrastructure", "ungraded")


def _fingerprint(public_inputs):
    payload = json.dumps(public_inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _content(context):
    return catalog.content_keys(context.records, examples=context.examples, bodies=context.aux["bodies"])


def compare_inputs(before, after):
    """Compare locally. Never emit private values, per-tool IDs or even their hashes."""
    def policy(ctx):
        return {k: v for k, v in ctx.settings.items() if k != "catalog"}

    changed = {
        "catalog_digest": catalog.catalog_digest(before.settings) != catalog.catalog_digest(after.settings),
        "effective_records": before.records != after.records,
        "retrieval_content": _content(before) != _content(after),
        "catalog_order": list(before.records) != list(after.records),
        "examples": before.examples != after.examples,
        "bodies": before.aux["bodies"] != after.aux["bodies"],
        "settings_except_catalog": policy(before) != policy(after),
    }
    return {
        "schema": "avdr.input-comparison/1", "release": RELEASE, "changed": changed,
        "scope": "Two local configurations. Order is tracked even where it cannot affect ties. "
                 "No runtime caches, provider behavior, usage history or outcomes compared.",
    }


def read_settings(path):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(catalog.MAX_CONFIG_BYTES + 1)
        if len(raw) <= catalog.MAX_CONFIG_BYTES:
            obj = json.loads(catalog.whole_text(raw.decode("utf-8-sig")))
            if isinstance(obj, dict):
                return obj
    except (OSError, ValueError, RecursionError):
        pass
    raise ValueError("invalid local configuration")


def _reason(row, trace):
    if row["passed"]:
        return "passed"
    if row["error"] == "request_limit":
        return "request_limit"
    if row["completed"]:
        return "incorrect"
    stage = next((t["send_stage"] for t in reversed(trace) if t.get("error") == row["error"]
                  and "send_stage" in t), None)
    if shadow.classify_failure(row["error"], stage) == "infra":
        return "infrastructure"
    return "ungraded"


def _run_block(cases, settings, run_case, limit, cache, reverse, prime):
    """The same production route and the same strict offline grader for every block."""
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp).resolve()
        cfg = directory / "public.json"
        cfg.write_text(json.dumps(settings), encoding="utf-8")

        def measure(case, cap):
            state = directory / (case.id if cache == "fresh" else "shared")
            trace = []
            with patch.dict(os.environ, {"DR_CONFIG": str(cfg), "DR_STATE_DIR": str(state)}):
                row = run_case(case, None, cap, trace=trace)
            return {"case": case.id, "reason": _reason(row, trace), "calls": len(row["models"]),
                    "stages": trace, "expected": row["expected"], "observed": row["actual"],
                    "path_ok": row["path_ok"], "candidate_rank": row["candidate_rank"]}

        setup = measure(prime, 10) if cache == "warm" else None
        ordered = list(reversed(cases)) if reverse else cases
        if setup and setup["reason"] != "passed":
            rows = [{"case": case.id, "reason": "ungraded", "calls": 0, "stages": []} for case in ordered]
        else:
            rows = [measure(case, limit) for case in ordered]
    counts = Counter(row["reason"] for row in rows)
    calls = sum(row["calls"] for row in rows)
    setup_calls = setup["calls"] if setup else 0
    return {
        "limit": limit, "cache": cache, "order": "reverse" if reverse else "forward",
        "planned": len(rows), "graded": counts["passed"] + counts["incorrect"],
        "outcomes": {k: counts[k] for k in REASONS},
        "attempts": {"cases": calls, "setup": setup_calls, "total": calls + setup_calls},
        "setup": setup, "cases": rows,
    }


def budget_sweep(cases, settings, run_case, budgets=DEFAULT_BUDGETS):
    if (not budgets or len(budgets) > 10 or any(type(b) is not int or not 1 <= b <= 10 for b in budgets)
            or len(set(budgets)) != len(budgets)):
        raise ValueError("expected unique integer budgets from 1 to 10")
    prime = next(case for case in cases if case.id == "calendar-ko")
    with patch.object(providers, "_exchange", side_effect=AssertionError("offline report")):
        blocks = [_run_block(cases, settings, run_case, limit, cache, reverse, prime)
                  for limit in budgets for reverse in (False, True) for cache in CACHES]
    return {
        "schema": "avdr.budget-sweep/1", "release": RELEASE,
        "scope": "Synthetic provider, public cases. Grades routing, never host task completion or actual spend.",
        "completed": all(not (b["outcomes"]["ungraded"] or b["outcomes"]["infrastructure"]) for b in blocks),
        "manifest": {
            "fixture_sha256": _fingerprint([asdict(case) for case in cases]),
            "public_settings_sha256": _fingerprint(settings),
            "case_order": [case.id for case in cases], "budgets": list(budgets),
            "cache_modes": list(CACHES), "orders": ["forward", "reverse"], "seed": None,
            "warmup": {"case": prime.id, "limit": 10, "counted_in": "attempts.total"},
            "exclusions": ["Setup is excluded from graded cases and included in total attempts.",
                           "Only passed and incorrect count as graded. Every case counts as planned."],
            "evidence": "Each /blocks/N/outcomes count is derived from /blocks/N/cases/*/reason.",
        },
        "blocks": blocks,
    }


# Host measurements are optional, explicit and local. No inferred successes,
# matched task identifiers, user text or guessed token prices in the output.
_METRICS = ("calls", "tokens", "elapsed_ms", "cost_microusd")
_PHASES = ("task", "setup", "refresh")
_ARMS = ("baseline", "candidate")


def _validate_measurements(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 10000:
        raise ValueError("expected 1 to 10000 measurement rows")
    groups = {}
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or row.get("arm") not in _ARMS or row.get("phase") not in _PHASES:
            raise ValueError(f"measurement {index}: invalid arm or phase")
        keys = {"arm", "phase", "calls", "tokens", "elapsed_ms"}
        if row["phase"] == "task":
            keys.update(("task_id", "success"))
            task = row.get("task_id")
            if (not isinstance(task, str) or not task.strip() or len(task) > 128
                    or (row.get("success") is not None and type(row["success"]) is not bool)):
                raise ValueError(f"measurement {index}: invalid task_id or success")
        if set(row) - {"cost_microusd"} != keys:
            raise ValueError(f"measurement {index}: unexpected or missing field")
        for key in _METRICS:
            if key in row and (type(row[key]) is not int or not 0 <= row[key] <= 10**12):
                raise ValueError(f"measurement {index}: expected nonnegative integer units up to 10^12")
        groups.setdefault(row["arm"], []).append(row)
    matched = None
    for items in groups.values():
        ids = [r["task_id"] for r in items if r["phase"] == "task"]
        if not ids or len(set(ids)) != len(ids):
            raise ValueError("each arm must have unique task observations")
        if matched is not None and set(ids) != matched:
            raise ValueError("arms must cover the same task IDs")
        matched = set(ids)
    return groups


def _totals(rows):
    return {key: sum(r[key] for r in rows) if all(key in r for r in rows) else None
            for key in _METRICS}


def _arm_costs(rows):
    phases = {phase: [row for row in rows if row["phase"] == phase] for phase in _PHASES}
    tasks = phases["task"]
    completed = sum(t["success"] is True for t in tasks)
    unknown = sum(t["success"] is None for t in tasks)
    # Sum over the entire matched workload, including failed attempts,
    # setup and refresh. Unknown completion blocks ratios, not raw totals.
    totals = _totals(rows)
    per_success = {key: round(value / completed, 6)
                   if completed and not unknown and value is not None else None
                   for key, value in totals.items()}
    return {
        "tasks": len(tasks), "successful": completed, "ungraded": unknown,
        "failed": len(tasks) - completed - unknown,
        "success_rate": None if unknown else round(completed / len(tasks), 6),
        "by_phase": {phase: {"rows": len(items), **_totals(items)} for phase, items in phases.items()},
        "total": totals, "per_success": per_success,
    }


def _paired_changes(groups, arms):
    """Count task-level transitions without exporting IDs or treating unknown as failure."""
    values = [{r["task_id"]: r["success"] for r in groups[key] if r["phase"] == "task"} for key in _ARMS]
    transitions = Counter()
    base, candidate = values
    for task, old in base.items():
        new = candidate[task]
        if old is None or new is None:
            transitions["ungraded"] += 1
        elif old == new:
            transitions["both_succeeded" if old else "both_failed"] += 1
        else:
            transitions["gained" if new else "lost"] += 1

    def delta(key):
        a, b = (arms[arm]["per_success"][key] for arm in _ARMS)
        return None if a is None or b is None else round(b - a, 6)

    return {
        "outcomes": {name: transitions[name] for name in
                     ("both_succeeded", "both_failed", "gained", "lost", "ungraded")},
        "candidate_minus_baseline_per_success": {key: delta(key) for key in _METRICS},
    }


def task_costs(rows):
    groups = _validate_measurements(rows)
    arms = {key: _arm_costs(groups[key]) for key in _ARMS if key in groups}
    return {
        "schema": "avdr.task-costs/1", "release": RELEASE,
        "scope": "Host-reported outcomes. Totals include failures and recorded setup and refresh. "
                 "Elapsed time is summed, not wall time for parallel work. A missing price stays unknown. "
                 "No completion ratios for partially graded arms.",
        "completed": all(not arm["ungraded"] for arm in arms.values()),
        "paired": len(groups) == 2, "arms": arms,
        "comparison": _paired_changes(groups, arms) if len(groups) == 2 else None,
    }
