"""Certify an escalation threshold from locally labelled answers. Reads local files, sends nothing.

The search for a threshold (`calibration.certify_threshold`) uses floating-point
arithmetic and is not trusted. Its result is printed as certified only after the
exact checker in `decision_router/spec.py` accepts it against the same rows.
`--check` runs that checker alone on a certificate printed earlier.

A certificate also records where the walk down the grid stopped (`stopped_at`)
and the protocol it was issued under (`protocol`). Both are confirmed here,
outside `spec.check_certificate`, with the specification's own `counts_at` and
`step_passes`, so the locked definition of "certified" does not change.
"""

import argparse
import hashlib
import json
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

from . import calibration, catalog, router, spec
from .providers import DECISION_MODELS, GEMINI, JEV, PPLX, WIZ

MAX_INPUT_BYTES = 4 * 1024 * 1024
CERTIFICATE_KEYS = ("spec_version", "spec_sha256", "alpha", "delta", "grid", "threshold",
                    "samples", "accepted", "errors", "stopped_at", "protocol")
PROTOCOL_FIELDS = ("model", "question_templates_sha256", "calibration_profile_sha256")
GRID_EXHAUSTED = "grid_exhausted"
# The longest rate `spec.read_rate` accepts.
MAX_RATE_CHARS = 40
# delta / planned runs keeps this many significant digits when it has no short exact decimal form.
PLANNED_DELTA_DIGITS = 6
# Two placeholder labels stand in for the user's own when the label question is built.
PLACEHOLDER_LABELS = {"label_a": "first placeholder label", "label_b": "second placeholder label"}
CHECK_NOTE = ("Checks the counts and the exact binomial test against these rows. It cannot check that the rows "
              "were drawn like the inputs the router sees, that their labels are right, or that the thresholds "
              "to try were fixed before the labels were seen.")
PROTOCOL_NOTE = ("The protocol block names the model given with --model, a digest of the questions the router "
                 "sends and a digest of the calibration profile the settings give that model. A matching model "
                 "name does not prove the same model: typesafe/jev-latest is an alias the provider can move.")
PLANNED_NOTE = ("Each run is certified at effective_delta. When the number of runs or models was fixed before any "
                "label was seen, all of their statements hold together with probability at least 1 - user_delta "
                "(union bound). A further run, or a run timed by looking at the labels, is not covered.")
MULTI_RISK_SCHEMA = "avdr.multi-risk-ltt/1"
MULTI_RISK_NOTE = ("Joint FWER <= user_delta via union bound over the downward fixed-sequence test for "
                   "accepted error rate (<= alpha at delta_error) and the upward fixed-sequence test for "
                   "escalation rate (<= max_escalation at delta_escalation), using the exact integer test "
                   "of decision_router/spec.py (Learn then Test, arXiv:2110.01052).")


def _load_json(path: Path):
    with path.open("rb") as fp:
        data = fp.read(MAX_INPUT_BYTES + 1)
    if len(data) > MAX_INPUT_BYTES:
        raise ValueError("input file is too large")
    return json.loads(data.decode("utf-8-sig"))


def _load_pairs(path: Path):
    rows = _load_json(path)
    if not isinstance(rows, list):
        raise ValueError("input must be a JSON list")
    pairs = []
    for row in rows:
        if isinstance(row, dict) and set(row) == {"score", "correct"}:
            row = [row["score"], row["correct"]]
        pairs.append(row)
    return pairs


def _grid(top, bottom, step):
    if top is None and bottom is None and step is None:
        return None
    top = 0.99 if top is None else top
    bottom = 0.5 if bottom is None else bottom
    step = 0.01 if step is None else step
    if not (0.0 < bottom <= top <= 1.0) or not 0.001 <= step <= 0.5:
        raise ValueError("invalid grid options")
    values = []
    index = 0
    while True:
        value = round(top - index * step, 6)
        if value < bottom - 1e-9:
            break
        values.append(value)
        index += 1
        if len(values) > calibration.MAX_CERTIFY_GRID:
            raise ValueError("grid has too many steps")
    return tuple(values)


def spec_sha256() -> str:
    """Digest of the specification file this process loaded, so a certificate names what checked it."""
    return hashlib.sha256(Path(spec.__file__).read_bytes()).hexdigest()


def plain_decimal(value: float) -> str:
    """Write a rate as the shortest plain decimal that names the float: 0.1 becomes "0.1"."""
    text = format(Decimal(repr(float(value))), "f")
    return text if "." in text else text + ".0"


def _decimal_text(digits: int, places: int) -> str:
    """`digits` / 10**places as a plain decimal without trailing zeros."""
    text = str(digits).rjust(places + 1, "0")
    whole, tail = text[:len(text) - places], text[len(text) - places:].rstrip("0")
    return whole + "." + (tail or "0")


def _exact_decimal(value: Fraction):
    """The plain decimal equal to `value`, or None when its expansion does not end."""
    rest, twos, fives = value.denominator, 0, 0
    while rest % 2 == 0:
        rest, twos = rest // 2, twos + 1
    while rest % 5 == 0:
        rest, fives = rest // 5, fives + 1
    if rest != 1:
        return None
    places = max(twos, fives)
    return _decimal_text(value.numerator * 10 ** places // value.denominator, places)


def planned_delta(delta: float, runs: int) -> str:
    """delta / runs as a plain decimal the checker reads, never larger than delta / runs.

    The quotient is kept exactly when it is a short decimal that a float names
    without change, so one run leaves delta as it is and 0.1 / 4 is 0.025.
    Otherwise it is rounded down to six significant digits: 0.1 / 3 is 0.0333333.
    """
    if type(delta) not in (int, float) or not 0.0 < delta < 0.5:
        raise ValueError("delta must be in (0, 0.5)")
    if type(runs) is not int or runs < 1:
        raise ValueError("--planned-runs must be an integer of at least 1")
    exact = Fraction(plain_decimal(delta)) / runs
    text = _exact_decimal(exact)
    if text is None or len(text) > MAX_RATE_CHARS or plain_decimal(float(text)) != text:
        zeros = 0
        while exact * 10 ** (zeros + 1) < 1:
            zeros += 1
        places = zeros + PLANNED_DELTA_DIGITS
        text = _decimal_text(exact.numerator * 10 ** places // exact.denominator, places)
    if len(text) > MAX_RATE_CHARS or spec.read_rate(text) is None:
        raise ValueError("delta / --planned-runs is too small to write as a rate")
    return text


def _sha256_json(value) -> str:
    text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def question_templates() -> list:
    """The questions the router sends, built by `router._question` itself, as [question id, question] pairs.

    Each branch is built with fixed placeholder inputs (two placeholder labels for
    the label question), so the result changes exactly when an instruction, a
    criterion or the label formatting in the router changes. Key order is kept,
    as it is in the request body.
    """
    def item(selected, *signals):
        return SimpleNamespace(selected=selected, signals=frozenset(signals))

    built = (router._question(item(False), {}, False),
             router._question(item(False), PLACEHOLDER_LABELS, True),
             router._question(item(True, "binary judgment"), {}, False),
             router._question(item(True, "rubric score"), {}, False))
    return [[qid, question] for qid, question in built]


def question_templates_sha256() -> str:
    return _sha256_json(question_templates())


def calibration_profile(model=None):
    """The isotonic profile the settings give `model`, or None.

    The settings are read the way the router reads them (`catalog.config`, then
    `calibration.load_config`). Without a model, the profile of the first
    decision model is used: the router compares only that model's first
    judgments with a threshold. Settings that cannot be read, or whose
    calibration block is invalid, give no profile, as the router then routes
    with defaults, which have none.
    """
    try:
        cal = calibration.load_config(catalog.config())
    except (OSError, ValueError, RuntimeError, OverflowError):
        # RuntimeError: settings nested too deeply, or a path under "~" that leads to no home folder.
        return None
    return cal.profiles.get(model or JEV)


def protocol_for(model=None) -> dict:
    """What a certificate is bound to besides the specification: model, question templates, profile."""
    profile = calibration_profile(model)
    return {"model": model, "question_templates_sha256": question_templates_sha256(),
            "calibration_profile_sha256": None if profile is None else _sha256_json(profile)}


def protocol_differences(issued, current: dict) -> list:
    """Names of the protocol fields whose recorded value is not the current one. A missing field differs."""
    if not isinstance(issued, dict):
        return list(PROTOCOL_FIELDS)
    missing = object()
    names = list(PROTOCOL_FIELDS) + sorted(str(key) for key in issued if key not in PROTOCOL_FIELDS)
    return [name for name in names if issued.get(name, missing) != current.get(name, missing)]


def stop_claim(result: dict):
    """Where the search says its walk stopped: the failing step with its counts, or GRID_EXHAUSTED."""
    if result.get("stopped_at") is None:
        return GRID_EXHAUSTED
    counts = result.get("stopped_with") or {}
    return {"step": result["stopped_at"], "accepted": counts.get("accepted"), "errors": counts.get("errors")}


def _same_claim(claim, expected) -> bool:
    if expected == GRID_EXHAUSTED:
        return claim == GRID_EXHAUSTED
    return (isinstance(claim, dict) and set(claim) == set(expected)
            and type(claim["accepted"]) is int and type(claim["errors"]) is int
            and type(claim["step"]) in (int, float) and claim == expected)


def confirm_stop(alpha: str, delta: str, grid, threshold, rows, claim) -> dict:
    """Confirm with `spec.counts_at` and `spec.step_passes` where the fixed-sequence walk stops.

    `threshold` is the certified threshold, or None when nothing was certified;
    the step looked at is the one after it, or the top step. `claim` is what the
    certificate or the search recorded (None when nothing was recorded). The
    counts come from the rows and the test is the specification's exact one.
    The verdict is "fails" (the walk stops at that step), "grid_exhausted" (the
    threshold is the last step), "passes" (the walk would have gone on: the
    search stopped early) or "claim_differs" (the recorded step or counts are not
    what the rows give). Needs rows, rates and grid the checker accepts.
    """
    if threshold is None:
        step = grid[0]
    else:
        index = list(grid).index(threshold)
        step = grid[index + 1] if index + 1 < len(grid) else None
    if step is None:
        found, expected = {"step": None, "verdict": GRID_EXHAUSTED}, GRID_EXHAUSTED
    else:
        accepted, errors = spec.counts_at(rows, step)
        passes = spec.step_passes(accepted, errors, spec.read_rate(alpha), spec.read_rate(delta))
        found = {"step": step, "accepted": accepted, "errors": errors, "verdict": "passes" if passes else "fails"}
        expected = {"step": step, "accepted": accepted, "errors": errors}
    if claim is None:
        found["recorded"] = False
    elif not _same_claim(claim, expected):
        found.update(verdict="claim_differs", stated=claim)
    return found


def certificate_for(result: dict, grid=None, protocol=None) -> dict:
    """Restate a certified search result as the claim `spec.check_certificate` decides.

    `stopped_at` and `protocol` ride along. The checker does not read them.
    """
    sequence = calibration.DEFAULT_CERTIFY_GRID if grid is None else grid
    return {
        "spec_version": spec.SPEC_VERSION, "spec_sha256": spec_sha256(),
        "alpha": plain_decimal(result["alpha"]), "delta": plain_decimal(result["delta"]),
        "grid": list(sequence), "threshold": result["threshold"],
        "samples": result["samples"], "accepted": result["accepted"], "errors": result["errors"],
        "stopped_at": stop_claim(result),
        "protocol": protocol_for() if protocol is None else dict(protocol),
    }


def checked(result: dict, pairs, grid=None, protocol=None) -> dict:
    """Run the exact checker on a search result and fail closed when it does not accept.

    A certified result the checker rejects is reported as not certified, with the
    search's claim kept under `search_claimed` for diagnosis and no threshold to
    apply. Where the walk stopped is confirmed with exact arithmetic for an
    accepted result (the step after the threshold) and for a result that
    certified nothing (the top step). When that step passes, the search was more
    cautious than the walk: the result stands and `discrepancy` says so.
    """
    result = dict(result)
    checker = {"spec_version": spec.SPEC_VERSION, "spec_sha256": spec_sha256(),
               "verdict": "nothing_to_check", "reason": None}
    if result["certified"]:
        certificate = certificate_for(result, grid, protocol)
        verdict = spec.check_certificate(certificate, pairs)
        if verdict["holds"]:
            checker["verdict"] = "accepted"
            result["certificate"] = certificate
            checker["stopped_at"] = confirm_stop(certificate["alpha"], certificate["delta"], certificate["grid"],
                                                 certificate["threshold"], pairs, certificate["stopped_at"])
        else:
            checker.update(verdict="rejected", reason=verdict["reason"], failed_step=verdict["failed_step"])
            result["search_claimed"] = {key: result[key] for key in
                                        ("threshold", "accepted", "errors", "coverage", "upper_bound")}
            result.update(certified=False, threshold=None, accepted=0, errors=0, coverage=0.0,
                          upper_bound=None, reason="checker_rejected")
    else:
        alpha, delta = plain_decimal(result["alpha"]), plain_decimal(result["delta"])
        sequence = list(calibration.DEFAULT_CERTIFY_GRID if grid is None else grid)
        if spec.read_rate(alpha) is not None and spec.read_rate(delta) is not None:
            checker["stopped_at"] = confirm_stop(alpha, delta, sequence, None, pairs, stop_claim(result))
    if checker.get("stopped_at", {}).get("verdict") in ("passes", "claim_differs"):
        checker["discrepancy"] = "checker_disagrees_with_search"
    result["checker"] = checker
    return result


def _check(pairs_path: Path, certificate_path: Path, model=None) -> int:
    document = _load_json(certificate_path)
    if isinstance(document, dict) and isinstance(document.get("certificate"), dict):
        document = document["certificate"]
    rows = _load_pairs(pairs_path)
    verdict = spec.check_certificate(document, rows)
    digest = spec_sha256()
    issued = document.get("spec_sha256") if isinstance(document, dict) else None
    current = protocol_for(model)
    differs = protocol_differences(document.get("protocol") if isinstance(document, dict) else None, current)
    stop = None
    if verdict["holds"]:
        stop = confirm_stop(document["alpha"], document["delta"], document["grid"], document["threshold"],
                            rows, document.get("stopped_at"))
    verdict.update(spec_version=spec.SPEC_VERSION, spec_sha256=digest, issued_under_this_spec=issued == digest,
                   note=CHECK_NOTE)
    # Added after the keys v0.8.0 printed, which keep their order.
    verdict.update(
        protocol=current, issued_under_this_protocol=not differs, protocol_differs=differs,
        stopped_at=stop, fixed_sequence_result=stop is not None and stop["verdict"] in ("fails", GRID_EXHAUSTED),
        protocol_note=PROTOCOL_NOTE)
    print(json.dumps(verdict, ensure_ascii=False, indent=2))
    return 0 if verdict["holds"] else 1


def certify_multi_risk(pairs, *, alpha: float, delta: float, max_escalation: float,
                       grid=None, planned_runs: int = 1, protocol=None) -> dict:
    """Certify a threshold meeting both accepted error <= alpha and escalation <= max_escalation.

    Uses exact integer arithmetic from ``spec.counts_at`` and ``spec.step_passes``
    without modifying locked ``decision_router/spec.py``. Splits the failure
    probability equally between the downward fixed-sequence walk (accepted
    error rate) and the upward fixed-sequence walk (escalation rate, which is
    monotone in threshold), multiplied by ``planned_runs`` via union bound
    (Learn then Test, arXiv:2110.01052).
    """
    if type(max_escalation) not in (int, float) or not 0.0 < max_escalation < 1.0:
        raise ValueError("--max-escalation must be in (0, 1)")
    if type(planned_runs) is not int or planned_runs < 1:
        raise ValueError("--planned-runs must be an integer of at least 1")
    max_esc_text = plain_decimal(max_escalation)
    max_esc_rate = spec.read_rate(max_esc_text)
    if max_esc_rate is None:
        raise ValueError("--max-escalation must be a plain decimal in (0, 1)")
    half_delta_text = planned_delta(delta, 2 * planned_runs)
    half_delta_rate = spec.read_rate(half_delta_text)
    half_delta = float(half_delta_text)

    sequence = list(calibration.DEFAULT_CERTIFY_GRID if grid is None else grid)
    base = calibration.certify_threshold(pairs, alpha=alpha, delta=half_delta, grid=sequence)
    result = checked(base, pairs, sequence, protocol)

    n = len(pairs)
    esc_certified = []
    esc_stopped = {"step": None, "verdict": GRID_EXHAUSTED}
    for step in reversed(sequence):
        accepted, _ = spec.counts_at(pairs, step)
        escalated = n - accepted
        if spec.step_passes(n, escalated, max_esc_rate, half_delta_rate):
            esc_certified.append(step)
        else:
            esc_stopped = {"step": step, "samples": n, "escalated": escalated, "verdict": "fails"}
            break
    esc_set = set(esc_certified)

    err_prefix = []
    if result["certified"]:
        for step in sequence:
            err_prefix.append(step)
            if step == result["threshold"]:
                break
    feasible = [step for step in err_prefix if step in esc_set]
    certified_both = bool(feasible)

    if certified_both:
        chosen = feasible[-1]
        accepted_c, _ = spec.counts_at(pairs, chosen)
        escalated_c = n - accepted_c
        esc_rate = round(escalated_c / n, 6) if n else None
        esc_ub = round(calibration.binomial_upper_bound(escalated_c, n, half_delta), 6) if n else None
    else:
        escalated_c = None
        esc_rate = None
        esc_ub = None
        if result["certified"]:
            result["error_risk_certified_threshold"] = result["threshold"]
            result.pop("certificate", None)
            result.update(certified=False, threshold=None, accepted=0, errors=0, coverage=0.0,
                          upper_bound=None, reason="escalation_bound_above_max")

    result["multi_risk"] = {
        "schema": MULTI_RISK_SCHEMA,
        "max_escalation": float(max_escalation),
        "user_delta": plain_decimal(delta),
        "planned_runs": planned_runs,
        "delta_error": half_delta_text,
        "delta_escalation": half_delta_text,
        "error_certified_count": len(err_prefix),
        "escalation_certified_count": len(esc_certified),
        "feasible_thresholds": feasible,
        "certified_both": certified_both,
        "escalated": escalated_c,
        "escalation_rate": esc_rate,
        "escalation_upper_bound": esc_ub,
        "escalation_walk_stopped_at": esc_stopped,
        "note": MULTI_RISK_NOTE,
    }
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("pairs", help="JSON list of [score, correct] or {\"score\", \"correct\"} rows "
                                      "for the first model, labelled independently of the router.")
    parser.add_argument("--alpha", type=float,
                        help="Largest tolerated error rate among answers accepted without review (default 0.1).")
    parser.add_argument("--delta", type=float,
                        help="Chance that the statement fails for this sample (default 0.1, must be below 0.5).")
    parser.add_argument("--max-escalation", type=float, metavar="RATE",
                        help="Opt-in 2D Learn-then-Test bound: also certify that escalation rate P(score < threshold) "
                             "is at most RATE, splitting delta equally between error and escalation walks.")
    parser.add_argument("--model", choices=DECISION_MODELS,
                        help="Write the result as a per-model threshold for this model and name it in the "
                             "certificate's protocol block. With --check: the model to compare that block with.")
    parser.add_argument("--planned-runs", type=int, metavar="M",
                        help="Certify with delta / M, rounded down, for M runs or models planned before any "
                             "label was seen. Prints both deltas.")
    parser.add_argument("--unlabeled-budget", type=float, metavar="RATE",
                        help="Opt-in C3PO-style search on an unlabeled log of {s_jev, s_gemini, agreed} rows: "
                             "pick the threshold within escalation rate RATE with the fewest agreements false "
                             "among accepted rows. Reports guarantee none (avdr.unlabeled-budget/1).")
    parser.add_argument("--top", type=float, help="Highest threshold tried (default 0.99).")
    parser.add_argument("--bottom", type=float, help="Lowest threshold tried (default 0.5).")
    parser.add_argument("--step", type=float, help="Distance between tried thresholds (default 0.01).")
    parser.add_argument("--check", metavar="CERTIFICATE",
                        help="Check a certificate printed earlier (the whole output or its \"certificate\" "
                             "object) against the rows, with the exact checker only. Exit status 0 when it "
                             "holds, 1 when it does not. Takes no other option except --model.")
    args = parser.parse_args(argv)
    try:
        if args.check is not None:
            if any(value is not None for value in
                   (args.alpha, args.delta, args.max_escalation, args.planned_runs, args.top, args.bottom, args.step,
                    args.unlabeled_budget)):
                raise ValueError("--check takes only the rows file, the certificate and --model")
            return _check(Path(args.pairs), Path(args.check), args.model)
        if args.unlabeled_budget is not None:
            if any(value is not None for value in (args.alpha, args.delta, args.max_escalation,
                                                   args.planned_runs)):
                raise ValueError("--unlabeled-budget takes only the rows file, the rate, grid options and --model")
            rows = _load_json(Path(args.pairs))
            grid = _grid(args.top, args.bottom, args.step)
            result = calibration.unlabeled_budget_search(rows, rate=args.unlabeled_budget, grid=grid)
            if result["threshold"] is not None:
                setting = ({"escalation_thresholds": {args.model: result["threshold"]}} if args.model
                           else {"threshold": result["threshold"]})
                result["apply"] = {"calibration": setting}
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        pairs = _load_pairs(Path(args.pairs))
        grid = _grid(args.top, args.bottom, args.step)
        delta = 0.1 if args.delta is None else args.delta
        alpha = 0.1 if args.alpha is None else args.alpha
        planned = None
        if args.max_escalation is not None:
            runs = 1 if args.planned_runs is None else args.planned_runs
            result = certify_multi_risk(
                pairs, alpha=alpha, delta=delta, max_escalation=args.max_escalation,
                grid=grid, planned_runs=runs, protocol=protocol_for(args.model))
            if args.planned_runs is not None:
                planned = {"runs": runs, "user_delta": plain_decimal(delta),
                           "effective_delta": result["multi_risk"]["delta_error"], "note": PLANNED_NOTE}
        else:
            if args.planned_runs is not None:
                effective = planned_delta(delta, args.planned_runs)
                planned = {"runs": args.planned_runs, "user_delta": plain_decimal(delta),
                           "effective_delta": effective, "note": PLANNED_NOTE}
                delta = float(effective)
            result = calibration.certify_threshold(
                pairs, alpha=alpha, delta=delta, grid=grid)
            result = checked(result, pairs, grid, protocol_for(args.model))
        if planned is not None:
            result["planned_runs"] = planned
    except (OSError, ValueError, RecursionError) as error:
        print(json.dumps({"error": str(error) or type(error).__name__}, ensure_ascii=False))
        return 2
    if result["certified"]:
        setting = ({"escalation_thresholds": {args.model: result["threshold"]}} if args.model
                   else {"threshold": result["threshold"]})
        result["apply"] = {"calibration": setting}
    result["note"] = ("Holds only for inputs drawn like this sample, with the thresholds to try fixed before "
                      "the labels were seen. Certify again after a model, prompt or calibration profile change.")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
