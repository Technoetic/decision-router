"""Opt-in, offline joint certificate audit and evidence binding (not a signature)."""

import argparse
import hashlib
import json
import math
from functools import lru_cache
from pathlib import Path

from . import certify, spec
from .providers import DECISION_MODELS

SCHEMA = "avdr.joint-certificate-receipt/1"
PLAN_KEYS = {"alpha", "delta", "max_escalation", "planned_runs", "grid", "model"}
MAX_CASE_ID = 128
MAX_RUNS = 10000


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _nonfinite(_):
    raise ValueError("nonfinite JSON value")


def _finite_float(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("nonfinite JSON value")
    return value


def load(path):
    with Path(path).open("rb") as stream:
        raw = stream.read(certify.MAX_INPUT_BYTES + 1)
    if len(raw) > certify.MAX_INPUT_BYTES:
        raise ValueError("input file too large")
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object, parse_constant=_nonfinite,
                      parse_float=_finite_float)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest()


def normalize_rows(value):
    if type(value) is not list or len(value) > spec.MAX_ROWS:
        raise ValueError("invalid rows")
    rows = [[r["score"], r["correct"]] if type(r) is dict and set(r) == {"score", "correct"}
            else r for r in value]
    if not spec._rows_ok(rows) or not rows:
        raise ValueError("invalid or empty rows")
    return [[float(score) or 0.0, bool(correct)] for score, correct in rows]


def _rate(value):
    rate = spec.read_rate(value)
    # The original issuer accepts float CLI rates; do not silently bind a different decimal.
    if rate is None or spec.read_rate(certify.plain_decimal(float(rate))) != rate:
        raise ValueError("plan rates must be plain decimal strings representable by the issuer")
    return rate


def normalize_plan(value):
    if type(value) is not dict or set(value) != PLAN_KEYS:
        raise ValueError("invalid plan fields")
    alpha, delta, escalation = (_rate(value[k]) for k in ("alpha", "delta", "max_escalation"))
    runs, grid, model = (value[k] for k in ("planned_runs", "grid", "model"))
    if (delta >= 1 / 2 or type(runs) is not int or not 1 <= runs <= MAX_RUNS
            or not spec._grid_ok(grid) or (model is not None and model not in DECISION_MODELS)):
        raise ValueError("invalid plan")
    return {"alpha": certify.plain_decimal(float(alpha)), "delta": certify.plain_decimal(float(delta)),
            "max_escalation": certify.plain_decimal(float(escalation)), "planned_runs": runs,
            "grid": [float(x) for x in grid], "model": model}


def exact_claim(rows, plan, protocol):
    """Reconstruct both walks from locked integer primitives, never call the search."""
    alpha, total, cap = (spec.read_rate(plan[k]) for k in ("alpha", "delta", "max_escalation"))
    split_text = certify.planned_delta(float(total), 2 * plan["planned_runs"])
    split = spec.read_rate(split_text)
    if split is None or 2 * plan["planned_runs"] * split > total:
        raise ValueError("risk allocation exceeds plan")
    grid, n = plan["grid"], len(rows)
    counts = {step: spec.counts_at(rows, step) for step in grid}
    err, esc = [], []
    error_stop, escalation_stop = certify.GRID_EXHAUSTED, {"step": None, "verdict": certify.GRID_EXHAUSTED}
    @lru_cache(maxsize=2 * spec.MAX_GRID)
    def passes(accepted, errors, rate):
        return spec.step_passes(accepted, errors, rate, split)

    for step in grid:
        accepted, errors = counts[step]
        if not passes(accepted, errors, alpha):
            error_stop = {"step": step, "accepted": accepted, "errors": errors}
            break
        err.append(step)
    for step in reversed(grid):
        escalated = n - counts[step][0]
        if not passes(n, escalated, cap):
            escalation_stop = {"step": step, "samples": n, "escalated": escalated, "verdict": "fails"}
            break
        esc.append(step)
    esc_set = set(esc)
    feasible = [step for step in err if step in esc_set]
    walks = {"error_steps": len(err), "escalation_steps": len(esc), "joint_steps": len(feasible)}
    if not feasible:
        return None, walks
    threshold = feasible[-1]
    accepted, errors = counts[threshold]
    certificate = {"spec_version": spec.SPEC_VERSION, "spec_sha256": certify.spec_sha256(),
                   "alpha": plan["alpha"], "delta": split_text, "grid": grid, "threshold": threshold,
                   "samples": n, "accepted": accepted, "errors": errors,
                   "stopped_at": error_stop, "protocol": protocol}
    if not spec.check_certificate(certificate, rows)["holds"]:
        raise ValueError("locked checker rejected joint claim")
    return {"certificate": certificate, "multi_risk": {
        "schema": certify.MULTI_RISK_SCHEMA, "max_escalation": float(cap), "user_delta": plan["delta"],
        "planned_runs": plan["planned_runs"], "delta_error": split_text, "delta_escalation": split_text,
        "error_certified_count": len(err), "escalation_certified_count": len(esc),
        "feasible_thresholds": feasible, "certified_both": True, "escalated": n - accepted,
        "escalation_walk_stopped_at": escalation_stop}}, walks


def _same(left, right):
    # JSON equality distinguishes booleans from numbers; numbers may be int or float.
    if type(right) is bool or right is None or type(right) is str or type(right) is int:
        return type(left) is type(right) and left == right
    if type(right) is float:
        return type(left) in (int, float) and left == right
    if type(right) is list:
        return type(left) is list and len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return type(left) is dict and set(left) == set(right) and all(_same(left[k], v) for k, v in right.items())


def match_report(report, claim):
    if type(report) is not dict or report.get("certified") is not True:
        return False
    certificate, multi = claim["certificate"], claim["multi_risk"]
    actual = report.get("multi_risk")
    # The approximate upper bounds/rates and prose are deliberately outside this receipt.
    # The outer issuer summary must also agree on checked arithmetic, not only the nested certificate.
    expected_stop = certificate["stopped_at"]
    stop_step = None if expected_stop == certify.GRID_EXHAUSTED else expected_stop["step"]
    stop_counts = None if stop_step is None else {k: expected_stop[k] for k in ("accepted", "errors")}
    return (_same(report.get("certificate"), certificate) and type(actual) is dict
            and _same(report.get("alpha"), float(certificate["alpha"]))
            and _same(report.get("delta"), float(certificate["delta"]))
            and _same(report.get("stopped_at"), stop_step)
            and _same(report.get("stopped_with"), stop_counts)
            and _same({k: actual.get(k) for k in multi}, multi)
            and all(_same(report.get(k), certificate[k]) for k in ("threshold", "samples", "accepted", "errors")))


def separation(manifest, rows):
    if manifest is None:
        return {"status": "not_verified", "reason": "no_case_manifest", "overlap": None}
    if (type(manifest) is not dict or set(manifest) != {"namespace", "fit_cases", "certification_cases"}
            or type(manifest["namespace"]) is not str or not 1 <= len(manifest["namespace"]) <= MAX_CASE_ID
            or not manifest["namespace"].isprintable()):
        raise ValueError("invalid case manifest")
    fit, cert = manifest["fit_cases"], manifest["certification_cases"]
    for cases in (fit, cert):
        if (type(cases) is not list or not 1 <= len(cases) <= spec.MAX_ROWS or
                any(type(x) is not str or not 1 <= len(x) <= MAX_CASE_ID or not x.isprintable() for x in cases)
                or len(set(cases)) != len(cases)):
            raise ValueError("invalid or duplicate case IDs")
    if len(cert) != len(rows):
        raise ValueError("certification case count differs from rows")
    overlap = len(set(fit) & set(cert))
    return {"status": "mismatch" if overlap else "checked", "overlap": overlap,
            "fit_count": len(fit), "certification_count": len(cert),
            "reason": "supplied_case_ids_only"}


def audit(rows, plan, *, report=None, receipt=None, manifest=None):
    rows, plan = normalize_rows(rows), normalize_plan(plan)
    protocol = certify.protocol_for(plan["model"])
    claim, walks = exact_claim(rows, plan, protocol)
    split_scope = separation(manifest, rows)
    evidence = {"rows_sha256": digest(rows), "plan_sha256": digest(plan),
                "case_manifest_sha256": None if manifest is None else digest(manifest)}
    expected = {"schema": SCHEMA, "evidence": evidence, "claim": claim}
    receipt_matches = claim is not None and receipt is not None and _same(receipt, expected)
    report_matches = claim is not None and report is not None and match_report(report, claim)
    binding = ("checked" if receipt_matches else "mismatch" if receipt is not None else
               "created" if report_matches and split_scope["status"] != "mismatch" else "not_verified")
    holds = (claim is not None and (receipt_matches or report_matches) and split_scope["status"] != "mismatch")
    presented = report if report is not None else receipt.get("claim") if type(receipt) is dict else None
    presented_certificate = presented.get("certificate") if type(presented) is dict else None
    identifiers = ("checked" if _same(presented_certificate.get("spec_sha256"), certify.spec_sha256()) else "mismatch",
                   "checked" if _same(presented_certificate.get("protocol"), protocol) else "mismatch") if type(presented_certificate) is dict else ("not_verified", "not_verified")
    recorded = receipt.get("evidence") if type(receipt) is dict else None
    evidence_fields = {k: ("checked" if _same(recorded.get(k), v) and k in recorded else "mismatch")
                       for k, v in evidence.items()} if type(recorded) is dict else None
    result = {"schema": SCHEMA, "holds": holds, "walks": walks,
              "scope": {"joint_arithmetic": "checked" if claim is not None else "no_joint_certificate",
                        "presented_claim": "checked" if receipt_matches or report_matches else "mismatch",
                        "evidence_binding": binding, "evidence_fields": evidence_fields,
                        "spec_identity": identifiers[0], "protocol_identity": identifiers[1],
                        "sample_separation": split_scope,
                        "sampling_independence": "not_verified", "labels_correct": "not_verified",
                        "plan_predeclared": "not_verified", "provider_revision": "not_verified",
                        "host_behavior": "not_verified", "receipt_authenticity": "not_verified"},
              "threshold": claim["certificate"]["threshold"] if holds else None}
    if holds and report is not None:
        result["receipt"] = expected
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("pairs")
    parser.add_argument("plan", help="Separately supplied expected joint risk plan JSON")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--bind", metavar="CERTIFY_REPORT", help="Check full report, then issue a local receipt")
    action.add_argument("--check", metavar="RECEIPT", help="Check a previously bound receipt against inputs")
    parser.add_argument("--case-manifest", help="Optional local opaque case IDs for fit/certification")
    args = parser.parse_args(argv)
    try:
        report = load(args.bind) if args.bind else None
        receipt = load(args.check) if args.check else None
        if args.check and type(receipt) is dict and "receipt" in receipt:
            receipt = receipt["receipt"]
        result = audit(load(args.pairs), load(args.plan), report=report, receipt=receipt,
                       manifest=load(args.case_manifest) if args.case_manifest else None)
    except (OSError, ValueError, RecursionError, OverflowError, TypeError, KeyError):
        print(json.dumps({"schema": SCHEMA, "holds": False, "error": "invalid_input"}))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 0 if result["holds"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
