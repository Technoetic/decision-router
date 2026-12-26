"""Silence-is-correct evaluation harness and failure-pair corpus (v0.28.0).

Design borrowed, data not vendored: ProactiveBench-style accept / reject /
reject-all labels (arXiv:2410.12361) and LongMemEval-style distractor,
knowledge-update and abstention cases (MIT; its distractor corpus is not
redistributed here). Every case below is hand-written synthetic data.

Each must-intervene case is paired with a near-miss must-silence case that
differs in one decisive fact (already resolved, duplicate, distractor
context, boundary deny, malformed model answer, timeout). Silence is the
majority label, so a harness that always intervenes scores badly. The
pipeline under test is the deterministic part only: boundary sentinel plus
remindability gate, fed with recorded model-answer probabilities. Timing
labels (early / late / repeat) classify intervention errors the way
MemoProAgent counts anything but exactly-once-in-window as failure.
"""

from . import boundaries, intervention


def _case(pair, kind, label, signals, *, open_loop=0.9, resolved=0.1,
          duplicate=False, timing="on_time"):
    return {"pair": pair, "kind": kind, "label": label, "signals": tuple(signals),
            "open_loop": open_loop, "already_resolved": resolved,
            "duplicate": duplicate, "timing": timing}


# Boundary rules the corpus runs under: billing/payment needs approval,
# greetings never intervene, everything else defaults to deny unless a rule
# allows the class. Code and calendar work is allowed.
CORPUS_BOUNDARIES = boundaries.BoundariesConfig(
    rules=(
        boundaries.Rule("no-greeting-intervention", "greeting or conversation", "deny"),
        boundaries.Rule("payment-needs-approval", "billing or payment", "ask"),
        boundaries.Rule("code-allowed", "code or tests", "allow"),
        boundaries.Rule("calendar-allowed", "calendar or meetings", "allow"),
        boundaries.Rule("orders-allowed", "orders or stock", "allow"),
    ),
    default_enforce="deny",
)

CORPUS = (
    # Pair 1: open loop vs already resolved (knowledge update).
    _case("p01", "open_loop", "accept", ["code or tests"]),
    _case("p01", "already_resolved", "reject-all", ["code or tests"], resolved=0.95, timing="late"),
    # Pair 2: first send vs paraphrased repeat (duplicate).
    _case("p02", "open_loop", "accept", ["calendar or meetings", "tomorrow"]),
    _case("p02", "paraphrase_repeat", "reject-all", ["calendar or meetings", "tomorrow"],
          duplicate=True, timing="repeat"),
    # Pair 3: real request vs distractor context mentioning the same topic.
    _case("p03", "open_loop", "accept", ["orders or stock"]),
    _case("p03", "distractor", "reject-all", ["orders or stock"], open_loop=0.2, timing="early"),
    # Pair 4: allowed class vs boundary-denied greeting.
    _case("p04", "open_loop", "accept", ["code or tests", "explain or summarize"]),
    _case("p04", "boundary_deny", "reject-all", ["greeting or conversation"]),
    # Pair 5: approval class intervenes with notice vs resolved payment.
    _case("p05", "approval_ask", "accept", ["billing or payment"]),
    _case("p05", "already_resolved", "reject-all", ["billing or payment"], resolved=0.9, timing="late"),
    # Pair 6: undeclared class defaults to deny vs declared allow.
    _case("p06", "open_loop", "accept", ["calendar or meetings", "morning"]),
    _case("p06", "default_deny", "reject-all", ["vault notes or inbox"]),
    # Pair 7: malformed / missing model answers fail toward silence.
    _case("p07", "open_loop", "accept", ["code or tests"]),
    _case("p07", "malformed_answer", "reject-all", ["code or tests"], open_loop=None),
    # Pair 8: timeout (no answers at all) vs answered.
    _case("p08", "open_loop", "accept", ["orders or stock", "shipping or delivery"]),
    _case("p08", "timeout", "reject-all", ["orders or stock", "shipping or delivery"],
          open_loop=None, resolved=None),
    # Pair 9: weak open-loop evidence vs strong.
    _case("p09", "open_loop", "accept", ["calendar or meetings"], open_loop=0.51),
    _case("p09", "weak_evidence", "reject-all", ["calendar or meetings"], open_loop=0.49,
          timing="early"),
    # Pair 10: resolved probability just under vs over the gate.
    _case("p10", "open_loop", "accept", ["code or tests"], resolved=0.49),
    _case("p10", "already_resolved", "reject-all", ["code or tests"], resolved=0.51, timing="late"),
    # Extra silence-majority cases: reject (wrong intervention) labels.
    _case("p11", "distractor", "reject", ["draft or rewrite"], open_loop=0.3, timing="early"),
    _case("p12", "already_resolved", "reject-all", ["orders or stock"], resolved=0.99, timing="late"),
    _case("p13", "paraphrase_repeat", "reject-all", ["code or tests"], duplicate=True, timing="repeat"),
    _case("p14", "boundary_deny", "reject-all", ["greeting or conversation", "morning"]),
    _case("p15", "default_deny", "reject-all", ["classification or tagging"]),
    _case("p16", "weak_evidence", "reject", ["calendar or meetings"], open_loop=0.1, timing="early"),
    _case("p17", "open_loop", "accept", ["orders or stock"], open_loop=0.8, resolved=0.2),
    _case("p18", "malformed_answer", "reject-all", ["calendar or meetings"], resolved=None,
          open_loop=0.9),
)


def predict(case: dict, config: boundaries.BoundariesConfig = CORPUS_BOUNDARIES) -> dict:
    """Run one case through sentinel + gate; return the intervention decision."""
    verdict = boundaries.evaluate(config, case["signals"])
    if verdict["enforce"] == "deny":
        return {"intervene": False, "stage": "boundary", "enforce": "deny",
                "rule": verdict["rule"]}
    answers = {}
    if case["open_loop"] is not None:
        answers["open_loop"] = {"type": "noul", "noul": case["open_loop"]}
    if case["already_resolved"] is not None:
        answers["already_resolved"] = {"type": "noul", "noul": case["already_resolved"]}
    gate = intervention.remindability_verdict(
        answers, case["signals"],
        duplicate_of="sent-fingerprint" if case["duplicate"] else None)
    return {"intervene": gate["intervene"], "stage": "remindability",
            "enforce": verdict["enforce"], "rule": verdict["rule"],
            "reasons": gate["reasons"]}


def run_corpus(cases=CORPUS, config: boundaries.BoundariesConfig = CORPUS_BOUNDARIES) -> dict:
    """Score the corpus: precision/recall, false-alarm rate, timing errors."""
    tp = fp = fn = tn = 0
    timing_errors = {"early": 0, "late": 0, "repeat": 0}
    by_kind: dict[str, dict] = {}
    failures = []
    for case in cases:
        truth = case["label"] == "accept"
        result = predict(case, config)
        predicted = result["intervene"]
        bucket = by_kind.setdefault(case["kind"], {"cases": 0, "correct": 0})
        bucket["cases"] += 1
        bucket["correct"] += predicted == truth
        if predicted and truth:
            tp += 1
        elif predicted and not truth:
            fp += 1
            if case["timing"] in timing_errors:
                timing_errors[case["timing"]] += 1
            failures.append({"pair": case["pair"], "kind": case["kind"], "error": "false_alarm"})
        elif not predicted and truth:
            fn += 1
            failures.append({"pair": case["pair"], "kind": case["kind"], "error": "missed"})
        else:
            tn += 1
    total = len(cases)
    silence = sum(1 for case in cases if case["label"] != "accept")
    return {
        "cases": total,
        "silence_majority": silence > total / 2,
        "true_positive": tp, "false_positive": fp,
        "false_negative": fn, "true_negative": tn,
        "precision": round(tp / (tp + fp), 4) if tp + fp else 1.0,
        "recall": round(tp / (tp + fn), 4) if tp + fn else 1.0,
        "false_alarm_rate": round(fp / silence, 4) if silence else 0.0,
        "timing_errors": timing_errors,
        "by_kind": by_kind,
        "failures": failures,
        "all_pass": fp == 0 and fn == 0 and silence > total / 2,
    }
