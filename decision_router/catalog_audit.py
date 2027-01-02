"""Preview the 128-tool cutoff and optionally export a reviewed catalog fragment.

A local inventory is the allowlist. An optional OpenAPI description can only
exclude operations from that inventory. Nothing here registers or calls tools.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict, deque
import heapq
import json
import os
from pathlib import Path

from . import catalog
from ._offline import read_object


MAX_ROWS = 10000
METHODS = {"get", "put", "post", "delete", "head", "options", "patch", "trace"}


def _id(value):
    return (isinstance(value, str) and catalog.IDENTIFIER.fullmatch(value)
            and not catalog.private_tool_name(value))


def _ids(items, *, empty=False):
    if (not isinstance(items, list) or len(items) > MAX_ROWS or not (items or empty)
            or not all(_id(x) for x in items) or len(set(items)) != len(items)):
        raise ValueError("expected a list of unique tool identifiers")
    return items


def _ops(spec):
    """Index literal (method, path) pairs, never operationId, URL or $ref."""
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        raise ValueError("expected local OpenAPI paths")
    operations = {}
    for path, block in spec["paths"].items():
        if not isinstance(path, str) or not path.startswith("/") or not isinstance(block, dict):
            raise ValueError("invalid OpenAPI path")
        for method, desc in block.items():
            if method not in METHODS:
                continue
            if not isinstance(desc, dict) or len(operations) >= MAX_ROWS:
                raise ValueError("invalid or excessive OpenAPI operations")
            responses = desc.get("responses", {})
            if not isinstance(responses, dict):
                raise ValueError("invalid OpenAPI responses")
            ok = {s for s in responses if s == "2XX" or
                  (isinstance(s, str) and len(s) == 3 and s.isascii() and s.isdigit() and s[0] == "2")}
            operations[(method.upper(), path)] = (
                "accepted_only" if ok == {"202"} else "declared" if ok else "no_success")
    return operations


def _order(rows, required):
    """Stable round robin among services after reserving every required slot."""
    first = sorted(name for name in rows if name in required)
    if len(first) > catalog.MAX_ENTRIES or len(first) != len(required):
        return []
    groups = defaultdict(deque)
    for name in sorted(rows):
        if name not in required:
            groups[rows[name]["service"]].append(name)
    # Count reservations too. Give the next slot to a least-represented
    # nonempty service, breaking ties by service id, then by tool id.
    reserved = Counter(rows[name]["service"] for name in first)
    pending = [(reserved[s], s) for s in groups]
    heapq.heapify(pending)
    while pending and len(first) < catalog.MAX_ENTRIES:
        count, service = heapq.heappop(pending)
        first.append(groups[service].popleft())
        if groups[service]:
            heapq.heappush(pending, (count + 1, service))
    return first


def _task_sets(tasks):
    """Validate declared dependencies and supplied rankings, once per task."""
    if not isinstance(tasks, list) or len(tasks) > MAX_ROWS:
        raise ValueError("invalid task list")
    parsed = []
    for row in tasks:
        if not isinstance(row, dict):
            raise ValueError("invalid task")
        needed = frozenset(_ids(row.get("needs")))
        ranked = _ids(row["ranked"], empty=True) if "ranked" in row else None
        parsed.append((needed, ranked))
    return parsed


def _fragment_row(item):
    return {key: value for key, value in item.items()
            if key in ("name", "description", "examples", "body")}


def _guarded_order(eligible, required, tasks, before, items):
    """Reserve baseline-complete tasks and required tools; add whole feasible bundles.

    This is a deterministic greedy proposal, not an optimization certificate.
    The original loader order defines the baseline, so reordering an input that
    exceeds the loader limit can change its baseline obligations.
    """
    complete = [(i, needed) for i, (needed, _) in enumerate(tasks, 1)
                if needed <= before]
    mandatory = required.union(*(needed for _, needed in complete))
    unavailable = mandatory - eligible.keys()
    report = {
        "strategy": "preserve-baseline-then-greedy-bundles-then-service-balance",
        "baseline_complete_tasks": len(complete),
        "mandatory_tools": len(mandatory),
        "unavailable_mandatory_tools": len(unavailable),
        "mandatory_over_limit": len(mandatory) > catalog.MAX_ENTRIES,
    }
    if unavailable:
        return [], report, "mandatory_unavailable"
    if len(mandatory) > catalog.MAX_ENTRIES:
        return [], report, "mandatory_slot_limit"

    # A nonempty fragment is its empty encoding plus the UTF-8 row encodings
    # and one comma between adjacent rows. Key order doesn't affect length.
    empty_bytes = len(_encode({"catalog": []}))
    row_bytes = {name: len(_encode({"catalog": [_fragment_row(items[row["position"] - 1])]}))
                 - empty_bytes + 1 for name, row in eligible.items()}
    max_cost = catalog.MAX_CONFIG_BYTES - empty_bytes + 1
    used = sum(row_bytes[name] for name in mandatory)
    report["mandatory_fragment_bytes"] = empty_bytes + used - bool(mandatory)
    if used > max_cost:
        return [], report, "config_byte_limit"

    selected = set(mandatory)
    order = sorted(mandatory)

    # A bundle that cannot fit at its turn can never fit in a later superset
    # of the selected tools. Sort by the initial new-tool count, bytes and
    # canonical names. Recompute the marginal union before each admission.
    bundles = set()
    for needed, _ in tasks:
        if len(needed) <= catalog.MAX_ENTRIES and needed <= eligible.keys():
            bundles.add(needed)
    def key(needed):
        missing = needed - mandatory
        return (len(missing), sum(row_bytes[name] for name in missing),
                tuple(sorted(needed)))

    for needed in sorted(bundles, key=key):
        missing = needed - selected
        cost = sum(row_bytes[name] for name in missing)
        if len(selected) + len(missing) <= catalog.MAX_ENTRIES and used + cost <= max_cost:
            order.extend(sorted(missing))
            selected.update(missing)
            used += cost

    # Fill any remaining byte/slot capacity using the existing fairness rule.
    groups = defaultdict(deque)
    for name in sorted(eligible.keys() - selected):
        groups[eligible[name]["service"]].append(name)
    reserved = Counter(eligible[name]["service"] for name in order)
    pending = [(reserved[service], service) for service in groups]
    heapq.heapify(pending)
    while pending and len(order) < catalog.MAX_ENTRIES:
        count, service = heapq.heappop(pending)
        name = groups[service].popleft()
        if used + row_bytes[name] <= max_cost:
            order.append(name)
            selected.add(name)
            used += row_bytes[name]
            count += 1
        if groups[service]:
            heapq.heappush(pending, (count, service))
    return order, report, None


def _coverage(tasks, before, after, k):
    result = {"tasks": len(tasks), "complete_before": 0, "complete_after": 0,
              "ranked_tasks": 0, "complete_at_k": 0, "k": k}
    for needed, ranked in tasks:
        result["complete_before"] += needed <= before
        result["complete_after"] += needed <= after
        if ranked is not None:
            result["ranked_tasks"] += 1
            result["complete_at_k"] += needed <= after.intersection(ranked[:k])
    return result


def plan(doc, *, specs=None, k=5, preserve_task_coverage=False):
    """Return aggregate diagnostics and an optional fragment, never a new configuration."""
    if type(preserve_task_coverage) is not bool:
        raise ValueError("preserve_task_coverage must be boolean")
    specs = {} if specs is None else specs
    if not isinstance(specs, dict) or not all(_id(s) for s in specs):
        raise ValueError("invalid service identifier")
    ops = {service: _ops(spec) for service, spec in specs.items()}
    items = doc.get("catalog") if isinstance(doc, dict) else None
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ROWS:
        raise ValueError("catalog must contain 1 to 10000 reviewed entries")
    if type(k) is not int or not 1 <= k <= catalog.MAX_ENTRIES:
        raise ValueError("invalid rank cutoff")
    priority = _ids(doc.get("required", []), empty=True)
    required = set(priority)
    if doc.get("catalog_lint", "off") not in ("off", "flag", "drop"):
        raise ValueError("invalid catalog_lint")
    drop_lint = doc.get("catalog_lint") == "drop"
    usable, skipped = catalog.without_bad_entries({"catalog": items})
    before = set(catalog.entries(usable))
    if drop_lint:
        before.difference_update(catalog.lint_catalog(catalog.entries(usable)))
    by_service = defaultdict(Counter)
    rejected = Counter()
    eligible = {}
    security = catalog.lint_catalog_security(items)
    names = Counter(item["name"] for item in items
                    if isinstance(item, dict) and isinstance(item.get("name"), str))
    identifiers = set()
    for pos, item in enumerate(items, 1):
        if not isinstance(item, dict):
            rejected["invalid"] += 1
            continue
        service = item.get("service", "local")
        if not _id(service):
            raise ValueError("invalid service identifier")
        summary = by_service[service]
        summary["submitted"] += 1
        name = item.get("name")
        row, bad = catalog.without_bad_entries({"catalog": [item]})
        if bad:
            rejected[bad[0][1]] += 1
            continue
        if names[name] != 1:
            rejected["duplicate"] += 1
            continue
        if doc.get("catalog_lint") in ("drop", "flag") and catalog.lint_catalog(catalog.entries(row)):
            summary["flagged"] += 1
            if drop_lint:
                rejected["lint"] += 1
                continue
        if service in ops or "method" in item or "path" in item:
            method, path = item.get("method"), item.get("path")
            if service not in ops or not isinstance(method, str) or not isinstance(path, str):
                raise ValueError("a mapped service requires a local spec, method and path")
            key = (method.upper(), path)
            status = ops[service].get(key)
            if status in (None, "no_success"):
                rejected[status or "missing_operation"] += 1
                continue
            if (service, key) in identifiers:
                raise ValueError("operation mapped more than once")
            identifiers.add((service, key))
            if status == "accepted_only":
                summary["accepted_only"] += 1
        eligible[name] = {"position": pos, "service": service}
        summary["eligible"] += 1
        summary["before"] += name in before
        summary["required"] += name in required
        summary["missing_required_before"] += name in required and name not in before
    if set(ops) - set(by_service):
        raise ValueError("unused spec service")
    effective_before = before.intersection(eligible)
    tasks = _task_sets(doc.get("tasks", []))
    guard, blocked = None, None
    if preserve_task_coverage:
        order, guard, blocked = _guarded_order(eligible, required, tasks, before, items)
    else:
        order = _order(eligible, required)
    after = set(order)
    if guard is not None:
        lost = [i for i, (needed, _) in enumerate(tasks, 1)
                if needed <= before and not needed <= after]
        guard.update(lost_baseline_task_positions=lost,
                     new_complete_tasks=sum(needed <= after and not needed <= before
                                            for needed, _ in tasks),
                     no_regression=bool(order) and not lost and required <= after)
        if order and not guard["no_regression"]:
            blocked = "task_coverage_regression"
            order = []
            after = set()
    for name in order:
        by_service[eligible[name]["service"]]["after"] += 1
    positions = [eligible[name]["position"] for name in order]
    stats = {}
    for service, counts in sorted(by_service.items()):
        stats[service] = {key: counts[key] for key in
                          ("submitted", "eligible", "before", "after", "accepted_only",
                           "flagged", "required", "missing_required_before")}
        stats[service]["omitted_before"] = counts["eligible"] - counts["before"]
        stats[service]["omitted_after"] = counts["eligible"] - counts["after"]
    coverage = _coverage(tasks, effective_before, after, k)
    report = {"schema": "avdr.catalog-audit/1", "limit": catalog.MAX_ENTRIES,
              "submitted": len(items), "loader_limit_skips": sum(r == "limit" for _, r in skipped),
              "required": len(required), "unavailable_required": len(required.difference(eligible)),
              "missing_required_before": len(required - effective_before),
              "missing_required_before_positions": [
                  i for i, name in enumerate(priority, 1) if name not in effective_before],
              "unavailable_required_positions": [
                  i for i, name in enumerate(priority, 1) if name not in eligible],
              "required_over_limit": len(required) > catalog.MAX_ENTRIES,
              "rejected": dict(rejected), "services": stats, "coverage": coverage,
              # Positions only, like the rest: wording or schema text that tries to steer the choice of a tool.
              "security_flags": [{"position": i, "kinds": list(security[item["name"]])}
                                 for i, item in enumerate(items, 1)
                                 if isinstance(item, dict) and isinstance(item.get("name"), str)
                                 and item["name"] in security],
              "selected_positions": positions, "exportable": bool(order)}
    if guard is not None:
        report["coverage_guard"] = guard
        if blocked:
            report["blocked"] = blocked
    fragment = None
    if order:
        fragment = {"catalog": [_fragment_row(items[i - 1]) for i in positions]}
        catalog.entries(fragment)
        size = len(_encode(fragment))
        report.update(fragment_bytes=size, max_config_bytes=catalog.MAX_CONFIG_BYTES,
                      remaining_config_bytes=max(0, catalog.MAX_CONFIG_BYTES - size))
        if size > catalog.MAX_CONFIG_BYTES:
            report.update(exportable=False, blocked="config_byte_limit")
            return report, None
    return report, fragment


def _encode(fragment):
    return (json.dumps(fragment, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            + "\n").encode("utf-8")


def _save(path, fragment):
    data = _encode(fragment)
    if len(data) > catalog.MAX_CONFIG_BYTES:
        raise ValueError("config byte limit")
    with open(path, "xb", opener=lambda file, flags: os.open(file, flags, 0o600)) as out:
        out.write(data)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("--spec", action="append", nargs=2, metavar=("SERVICE", "FILE"), default=[])
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--write-catalog", type=Path, help="write a new catalog fragment only")
    parser.add_argument("--preserve-task-coverage", action="store_true",
                        help="preserve every baseline-complete task before adding whole bundles")
    args = parser.parse_args(argv)
    try:
        specs = {}
        for service, path in args.spec:
            if service in specs:
                raise ValueError("duplicate service")
            specs[service] = read_object(path)
        report, fragment = plan(read_object(args.inventory), specs=specs, k=args.k,
                                preserve_task_coverage=args.preserve_task_coverage)
        if args.write_catalog is not None and fragment is not None:
            _save(args.write_catalog, fragment)
    except (ValueError, OSError, RecursionError, OverflowError):
        parser.exit(2, "catalog-audit: invalid inventory, local spec or output destination\n")
    print(json.dumps(report, sort_keys=True, indent=2))
    return 0 if fragment else 1


if __name__ == "__main__":
    raise SystemExit(main())
