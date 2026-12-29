"""Offline fixed-bin score-shift diagnostics; no routing policy or certificate."""

import argparse
from bisect import bisect_right
from fractions import Fraction
import json
import math
from pathlib import Path

from . import weighted_crc

SCHEMA = "avdr.score-shift/1"
MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_ROWS = 100_000
MAX_COUNT = 1_000_000_000
MAX_BINS = 100
DEFAULT_MIN_SOURCE_LABELS = 20


def _ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def _number(value):
    return (type(value) in (int, float) and 0 <= value <= 1
            and math.isfinite(value))


def _count(value):
    return type(value) is int and 0 <= value <= MAX_COUNT


def _bins(values):
    if (not isinstance(values, list) or not 2 <= len(values) <= MAX_BINS + 1
            or any(not _number(v) for v in values)
            or values[0] != 0 or values[-1] != 1
            or any(a >= b for a, b in zip(values, values[1:]))):
        raise ValueError("bin_edges must be strictly increasing finite numbers from 0 to 1")
    return values


def _records(rows, edges, name):
    """Aggregate count/labeled/errors without expanding frequency records."""
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ValueError(f"{name} must be a bounded list of score-count records")
    # Extra final bucket represents missing scores, never a supported stratum.
    counts = [[0, 0, 0] for _ in edges]
    total = 0
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or set(row) != {"score", "count", "labeled", "errors"}:
            raise ValueError(f"{name}[{i}] must have score, count, labeled, errors only")
        score, count, labeled, errors = (row[key] for key in ("score", "count", "labeled", "errors"))
        if score is not None and not _number(score):
            raise ValueError(f"{name}[{i}] score must be null or finite in [0,1]")
        if not all(_count(v) for v in (count, labeled, errors)) or not 0 <= errors <= labeled <= count or not count:
            raise ValueError(f"{name}[{i}] counts must satisfy 0 <= errors <= labeled <= count and count > 0")
        total += count
        if total > MAX_COUNT:
            raise ValueError(f"{name} population exceeds the count limit")
        # [left,right) bins, last bin includes 1. Missing scores stay outside bins.
        bucket = len(edges) - 1 if score is None else min(bisect_right(edges, score) - 1, len(edges) - 2)
        for j, n in enumerate((count, labeled, errors)):
            counts[bucket][j] += n
    return counts


def _summary(counts):
    count, labeled, errors = counts
    return {"count": count, "labeled": labeled, "errors": errors,
            "label_coverage": _ratio(labeled, count),
            "labeled_subset_error_rate": _ratio(errors, labeled),
            "direct_error_rate": _ratio(errors, count) if count == labeled else None}


def _population(counts):
    summary = _summary(tuple(map(sum, zip(*counts))))
    summary["missing_score_count"] = counts[-1][0]
    summary["score_coverage"] = _ratio(summary["count"] - counts[-1][0], summary["count"])
    return summary


def _source_support(counts, minimum):
    count, labeled, _ = counts
    if not count:
        return "unseen_source_stratum"
    if not labeled:
        return "missing_source_labels"
    if labeled < count:
        return "partial_source_labels"
    if labeled < minimum:
        return "sparse_source_labels"
    return "supported"


def report(document, *, min_source_labels=DEFAULT_MIN_SOURCE_LABELS,
           wcrc_alpha=None, wcrc_weight_cap=weighted_crc.DEFAULT_WEIGHT_CAP):
    """Compute descriptive estimates conditional on a caller-fixed score partition.

    When `wcrc_alpha` is supplied (opt-in v0.31.0), also computes stratum-weighted
    conformal risk control diagnostics (Kish ESS, capped importance weights, and
    TVD-penalized upper diagnostic risk bound). Output remains `certified: false`.
    """
    if not isinstance(document, dict) or set(document) != {"bin_edges", "source", "target"}:
        raise ValueError("input must contain bin_edges, source and target only")
    if not _count(min_source_labels) or min_source_labels < 1:
        raise ValueError("min_source_labels must be a positive bounded integer")
    edges = _bins(document["bin_edges"])
    source = _records(document["source"], edges, "source")
    target = _records(document["target"], edges, "target")
    source_pop, target_pop = _population(source), _population(target)
    source_n, target_n = source_pop["count"], target_pop["count"]
    bins = []
    supported_mass = 0
    weighted_errors = Fraction(0)
    source_risks = []
    shortfalls = {}
    for i, (s, t) in enumerate(zip(source[:-1], target[:-1])):
        s_stats, t_stats = _summary(s), _summary(t)
        support = _source_support(s, min_source_labels)
        contribution = None
        gap = None
        if support == "supported":
            risk = Fraction(s[2], s[1])
            source_risks.append(risk)
            supported_mass += t[0]
            weighted_errors += risk * t[0]
            contribution = float(risk * t[0] / target_n) if target_n else None
            if t[0] and t[0] == t[1]:
                gap = float(Fraction(t[2], t[1]) - risk)
        elif t[0]:
            shortfalls[support] = shortfalls.get(support, 0) + t[0]
        bins.append({
            "left": edges[i], "right": edges[i + 1], "right_inclusive": i == len(edges) - 2,
            "source": s_stats, "target": t_stats, "source_support": support,
            "source_histogram_mass": _ratio(s[0], source_n),
            "target_histogram_mass": _ratio(t[0], target_n),
            "reweighted_contribution_to_total": contribution,
            "direct_target_minus_source_error_rate": gap,
        })
    if target[-1][0]:
        shortfalls["missing_target_score"] = target[-1][0]
    full_estimate = (float(weighted_errors / target_n)
                     if target_n and supported_mass == target_n else None)
    # Includes missing-score bucket: drift does not silently discard those rows.
    tvd = (float(sum(abs(Fraction(s[0], source_n) - Fraction(t[0], target_n))
                     for s, t in zip(source, target)) / 2) if source_n and target_n else None)
    comparisons = max(0, len(source_risks) - 1)
    direct = target_pop["direct_error_rate"]
    result = {
        "schema": SCHEMA, "scope": "descriptive_offline_diagnostic",
        "certified": False, "threshold_application": "none",
        "protocol": {
            "bin_edges": list(edges), "min_source_labels": min_source_labels,
            "bin_convention": "[left,right), last includes 1; null score outside strata",
            "assumptions": [
                "Bins fixed before examining outcome labels; caller must establish this.",
                "Source and target score definitions, policies, label semantics and populations comparable.",
                "Caller preselects the same decision cohort, e.g. accepted decisions under one frozen threshold.",
                "Source within-bin error rates representative of target within-bin error rates.",
                "No unlabeled-score histogram can establish conditional error invariance.",
                "Complete support and source labels are required by this diagnostic, not proof of transfer."
            ],
            "conditional_error_invariance": "not_established",
            "uncertainty_bound": None,
            "monotonicity": "descriptive check on supported source bins, not a population guarantee",
        },
        "source": source_pop, "target": target_pop,
        "strata": bins,
        "missing_score": {"source": _summary(source[-1]), "target": _summary(target[-1])},
        "histogram_total_variation": tvd,
        "source_supported_bin_monotonicity": {
            "compared_pairs": comparisons,
            "nonincreasing_error_with_strength": (
                all(a >= b for a, b in zip(source_risks, source_risks[1:])) if comparisons else None),
        },
        "target_support": {
            "supported_count": supported_mass, "total_count": target_n,
            "coverage": _ratio(supported_mass, target_n),
            "unsupported_count": target_n - supported_mass,
            "shortfalls": shortfalls,
            "status": ("no_target_rows" if not target_n else
                       "complete" if supported_mass == target_n else "incomplete"),
        },
        "reweighted_target_point_risk": full_estimate,
        "supported_target_subset_point_risk": (
            float(weighted_errors / supported_mass) if supported_mass else None),
        "direct_target_error_rate": direct,
        "direct_target_minus_reweighted_point_risk": (
            direct - full_estimate if direct is not None and full_estimate is not None else None),
        "interpretation": (
            "Point estimates, not confidence bounds or certificates. Missing support is not zero risk. "
            "Target labels, when fully present, provide a separate observed error rate, not a future guarantee."
        ),
    }
    if wcrc_alpha is not None:
        result["wcrc"] = weighted_crc.stratum_wcrc_from_score_shift(
            result, alpha=wcrc_alpha, weight_cap=wcrc_weight_cap
        )
    return result


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate input JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("nonfinite JSON constant")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="JSON score-count input")
    parser.add_argument("--min-source-labels", type=int, default=DEFAULT_MIN_SOURCE_LABELS,
                        help="minimum fully labeled observations per contributing source bin (default: 20)")
    parser.add_argument("--wcrc-alpha", type=float, default=None,
                        help="optional target risk alpha in (0, 1) to attach stratum-weighted CRC diagnostics")
    parser.add_argument("--wcrc-weight-cap", type=float, default=weighted_crc.DEFAULT_WEIGHT_CAP,
                        help="maximum stratum importance weight ratio for --wcrc-alpha (default: 10.0)")
    args = parser.parse_args(argv)
    try:
        with args.input.open("rb") as stream:
            raw = stream.read(MAX_INPUT_BYTES + 1)
        if len(raw) > MAX_INPUT_BYTES:
            raise ValueError("input exceeds byte limit")
        doc = json.loads(raw, object_pairs_hook=_unique, parse_constant=_reject_constant)
        result = report(doc, min_source_labels=args.min_source_labels,
                        wcrc_alpha=args.wcrc_alpha, wcrc_weight_cap=args.wcrc_weight_cap)
    except (ValueError, OSError, UnicodeError, RecursionError) as exc:
        parser.exit(2, f"score-shift: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
