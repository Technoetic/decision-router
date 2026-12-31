"""Check calibration within predefined groups of each tier on a held-out set.

Use short anonymous tier and group codes. The caller owns the split and group
definitions. There is no model fitting, threshold adjustment or online routing.
"""
import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re

from ._offline import read_object
from .calibration import expected_calibration_error
from .catalog import private_tool_name


_CODE = re.compile(r"[a-zA-Z0-9가-힣][a-zA-Z0-9가-힣_-]{0,31}")
MAX_ROWS = 50_000
MAX_GROUPS = 512


def _code(value):
    if not isinstance(value, str) or not _CODE.fullmatch(value) or private_tool_name(value):
        raise ValueError("use short anonymous tier and group codes")
    return value


def _summary(pairs, minimum, bins):
    n = len(pairs)
    if n < minimum:
        return {"n": n, "status": "insufficient"}
    confidence = math.fsum(p for p, _ in pairs) / n
    accuracy = sum(y for _, y in pairs) / n
    return {
        "n": n,
        "status": "reported",
        "mean_confidence": round(confidence, 8),
        "accuracy": round(accuracy, 8),
        "accuracy_minus_confidence": round(accuracy - confidence, 8),
        "ece": round(expected_calibration_error(pairs, bins=bins), 8),
    }


def audit(doc, *, min_count=20, bins=10):
    """Summarize binary correctness in disjoint (tier, group) cells."""
    if (not isinstance(doc, dict) or set(doc) != {"split", "rows"} or doc["split"] != "holdout"):
        raise ValueError("supply a declared holdout split and rows")
    if type(min_count) is not int or not 1 <= min_count <= MAX_ROWS:
        raise ValueError("invalid min_count")
    if type(bins) is not int or not 1 <= bins <= 100:
        raise ValueError("bins must be between 1 and 100")
    rows = doc["rows"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError("expected 1 to 50000 rows")
    all_pairs = []
    tiers = defaultdict(list)
    cells = defaultdict(list)
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"tier", "group", "confidence", "correct"}:
            raise ValueError("expected only tier, group, confidence and correct")
        tier, group = _code(row["tier"]), _code(row["group"])
        score, correct = row["confidence"], row["correct"]
        if type(score) not in (int, float) or not 0 <= score <= 1:
            raise ValueError("confidence must be a probability")
        if type(correct) not in (int, bool) or correct not in (0, 1):
            raise ValueError("correct must be a binary label")
        pair = (float(score), int(correct))
        all_pairs.append(pair)
        tiers[tier].append(pair)
        cells[tier, group].append(pair)
        if len(cells) > MAX_GROUPS:
            raise ValueError("too many tier/group combinations")
    return {
        "schema": "avdr.calibration-audit/1",
        "split": "holdout",
        "min_count": min_count,
        "bins": bins,
        "overall": _summary(all_pairs, min_count, bins),
        "tiers": [{"tier": t, **_summary(x, min_count, bins)} for t, x in sorted(tiers.items())],
        "groups": [{"tier": t, "group": g, **_summary(x, min_count, bins)}
                   for (t, g), x in sorted(cells.items())],
        "note": "Descriptive only. Negative accuracy minus confidence indicates overconfidence. "
                "Split independence and group definitions must be checked separately.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--min-count", type=int, default=20)
    parser.add_argument("--bins", type=int, default=10)
    args = parser.parse_args(argv)
    try:
        result = audit(read_object(args.input), min_count=args.min_count, bins=args.bins)
    except ValueError as exc:
        parser.exit(2, f"calibration-audit: {exc}\n")
    print(json.dumps(result, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
