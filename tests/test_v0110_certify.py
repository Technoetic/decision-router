"""v0.11.0 certification upgrades: protocol block, stop witness, planned runs, gate coverage and audit events."""

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from decision_router import calibration, certify, gate, providers, router, spec
from decision_router.providers import JEV, WIZ

ROOT = Path(__file__).resolve().parents[1]
ROWS = [[0.95, True]] * 146 + [{"score": 0.95, "correct": False}] * 4 + [[0.6, 0]] * 50
NOTE = ("Holds only for inputs drawn like this sample, with the thresholds to try fixed before the labels "
        "were seen. Certify again after a model, prompt or calibration profile change.")
# What v0.8.0 printed for these inputs, without the spec digest (unchanged, since spec.py is unchanged).
V080_ROWS_MODEL = {
    "certified": True, "threshold": 0.65, "alpha": 0.1, "delta": 0.1, "samples": 200, "accepted": 150,
    "errors": 4, "coverage": 0.75, "upper_bound": 0.052584, "tested": 8, "stopped_at": 0.6,
    "stopped_with": {"accepted": 200, "errors": 54}, "reason": None,
    "certificate": {"spec_version": 1, "alpha": "0.1", "delta": "0.1",
                    "grid": [0.95, 0.9, 0.85, 0.8, 0.75, 0.7, 0.65, 0.6, 0.55, 0.5], "threshold": 0.65,
                    "samples": 200, "accepted": 150, "errors": 4},
    "checker": {"spec_version": 1, "verdict": "accepted", "reason": None},
    "apply": {"calibration": {"escalation_thresholds": {JEV: 0.65}}}, "note": NOTE,
}
V080_SHORT = {
    "certified": False, "threshold": None, "alpha": 0.1, "delta": 0.1, "samples": 10, "accepted": 0,
    "errors": 0, "coverage": 0.0, "upper_bound": None, "tested": 1, "stopped_at": 0.99,
    "stopped_with": {"accepted": 10, "errors": 0}, "reason": "bound_above_alpha_at_grid_top",
    "checker": {"spec_version": 1, "verdict": "nothing_to_check", "reason": None}, "note": NOTE,
}
V080_CHECK = {"holds": True, "reason": None, "failed_step": None, "spec_version": 1, "issued_under_this_spec": True,
              "note": certify.CHECK_NOTE}
NEW_CHECK_KEYS = {"protocol", "issued_under_this_protocol", "protocol_differs", "stopped_at",
                  "fixed_sequence_result", "protocol_note"}


@contextlib.contextmanager
def _settings(folder: Path, settings):
    """Point the router's settings file at `settings` (a dict, or raw text)."""
    path = folder / "config.json"
    path.write_text(settings if isinstance(settings, str) else json.dumps(settings), encoding="utf-8")
    with patch.dict(os.environ, {"DR_CONFIG": str(path)}):
        yield path


def _invoke(argv):
    out = io.StringIO()
    with patch.object(providers, "_exchange", side_effect=AssertionError("no network")), \
            contextlib.redirect_stdout(out):
        code = certify.main(argv)
    return code, json.loads(out.getvalue())


def _run(argv, settings=None):
    """Run the command with its own settings file, so a real one on this machine cannot leak in."""
    with tempfile.TemporaryDirectory() as tmp, _settings(Path(tmp), {} if settings is None else settings):
        return _invoke(argv)


def _pairs(rows):
    return [row if isinstance(row, list) else [row["score"], row["correct"]] for row in rows]


def _write(folder: Path, name: str, value) -> str:
    path = folder / name
    path.write_text(json.dumps(value), encoding="utf-8")
    return str(path)


def _without_new_keys(report: dict) -> dict:
    report = json.loads(json.dumps(report))
    for key in ("spec_sha256", "stopped_at", "discrepancy"):
        report.get("checker", {}).pop(key, None)
    for key in ("spec_sha256", "stopped_at", "protocol"):
        report.get("certificate", {}).pop(key, None)
    return report


class DefaultOutputTests(unittest.TestCase):
    """With no new option, every key v0.8.0 printed keeps its value; the additions are listed."""

    def test_certify_prints_what_v080_printed_plus_the_new_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            pairs = _write(Path(tmp), "pairs.json", ROWS)
            short = _write(Path(tmp), "short.json", [[0.99, True]] * 10)
            code, report = _run([pairs, "--top", "0.95", "--step", "0.05", "--model", JEV])
            self.assertEqual(code, 0)
            self.assertEqual(list(report), list(V080_ROWS_MODEL))
            self.assertEqual(_without_new_keys(report), V080_ROWS_MODEL)
            self.assertEqual(set(report["certificate"]) - set(V080_ROWS_MODEL["certificate"]),
                             {"spec_sha256", "stopped_at", "protocol"})
            self.assertEqual(set(report["checker"]) - set(V080_ROWS_MODEL["checker"]), {"spec_sha256", "stopped_at"})
            # Added keys come after the ones v0.8.0 printed, whose order is kept.
            self.assertEqual(list(report["certificate"])[-2:], ["stopped_at", "protocol"])
            self.assertEqual(list(report["checker"])[:4], ["spec_version", "spec_sha256", "verdict", "reason"])
            spec_digest = gate.file_sha256(ROOT / gate.SPEC_PATH)
            self.assertEqual((report["certificate"]["spec_sha256"], report["checker"]["spec_sha256"]),
                             (spec_digest, spec_digest))
            code, report = _run([short])
            self.assertEqual(code, 0)
            self.assertEqual(list(report), list(V080_SHORT))
            self.assertEqual(_without_new_keys(report), V080_SHORT)
            self.assertNotIn("planned_runs", report)

    def test_check_prints_what_v080_printed_plus_the_new_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            pairs = _write(Path(tmp), "pairs.json", ROWS)
            _, report = _run([pairs, "--top", "0.95", "--step", "0.05", "--model", JEV])
            certificate = _write(Path(tmp), "certificate.json", report["certificate"])
            code, verdict = _run([pairs, "--check", certificate])
        self.assertEqual(code, 0)
        for key, value in V080_CHECK.items():
            self.assertEqual(verdict[key], value, key)
        self.assertEqual(set(verdict) - set(V080_CHECK), NEW_CHECK_KEYS | {"spec_sha256"})
        self.assertEqual(list(verdict)[:7], ["holds", "reason", "failed_step", "spec_version", "spec_sha256",
                                             "issued_under_this_spec", "note"])

    def test_evaluation_style_calls_still_work_without_a_protocol(self):
        rows = [(0.995, True)] * 400
        with tempfile.TemporaryDirectory() as tmp, _settings(Path(tmp), {}):
            result = certify.checked(calibration.certify_threshold(rows, alpha=0.1, delta=0.1), rows)
        self.assertEqual(result["checker"]["verdict"], "accepted")
        self.assertEqual(tuple(result["certificate"]), certify.CERTIFICATE_KEYS)
        self.assertIsNone(result["certificate"]["protocol"]["model"])


class ProtocolTests(unittest.TestCase):
    """C007: a certificate names the model, the question templates and the calibration profile."""

    def test_the_certificate_names_its_protocol(self):
        with tempfile.TemporaryDirectory() as tmp:
            pairs = _write(Path(tmp), "pairs.json", ROWS)
            _, report = _run([pairs, "--top", "0.95", "--step", "0.05", "--model", JEV])
            _, plain = _run([pairs, "--top", "0.95", "--step", "0.05"])
        protocol = report["certificate"]["protocol"]
        self.assertEqual(tuple(protocol), certify.PROTOCOL_FIELDS)
        self.assertEqual(protocol["model"], JEV)
        self.assertRegex(protocol["question_templates_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(protocol["question_templates_sha256"], certify.question_templates_sha256())
        self.assertIsNone(protocol["calibration_profile_sha256"])
        self.assertIsNone(plain["certificate"]["protocol"]["model"])
        # The checker does not read the added fields.
        self.assertTrue(spec.check_certificate(report["certificate"], _pairs(ROWS))["holds"])

    def test_the_templates_are_the_questions_the_router_sends(self):
        templates = dict(certify.question_templates())
        self.assertEqual([qid for qid, _ in certify.question_templates()], ["task", "label", "claim", "clarity"])
        self.assertEqual(templates["task"], router._choice(router.TASKS))
        self.assertEqual(templates["label"]["criteria"],
                         {key: f"{key}: {value}" for key, value in certify.PLACEHOLDER_LABELS.items()})
        self.assertEqual((templates["claim"]["type"], templates["clarity"]["type"]), ("noul", "score"))

        class Stub:
            def __init__(self):
                self.questions = []

            def decide(self, model, state, questions):
                self.questions.append(questions)
                qid = next(iter(questions))
                return {qid: {"type": "choice", "choice": "write", "confidence": 0.99}}

        stub = Stub()
        with tempfile.TemporaryDirectory() as tmp, _settings(Path(tmp), {}), \
                patch.dict(os.environ, {"DR_STATE_DIR": tmp}), patch.object(router, "Client", return_value=stub):
            outcome = router.route("이 문단을 짧게 다듬어 줘")
        self.assertFalse(outcome.failed)
        self.assertEqual(stub.questions, [{"task": templates["task"]}])

    def test_the_template_digest_changes_with_any_template_change(self):
        before = certify.question_templates_sha256()
        self.assertEqual(certify.question_templates_sha256(), before)
        with patch.dict(router.TASKS, {"answer": "Respond directly."}):
            self.assertNotEqual(certify.question_templates_sha256(), before)
        self.assertEqual(certify.question_templates_sha256(), before)
        # Order is part of what is sent, so it is part of the digest.
        with patch.object(router, "TASKS", dict(reversed(list(router.TASKS.items())))):
            self.assertNotEqual(certify.question_templates_sha256(), before)
        original = router._choice
        with patch.object(router, "_choice", lambda labels: dict(original(labels), instructions="Pick one.")):
            self.assertNotEqual(certify.question_templates_sha256(), before)

    def test_the_profile_digest_follows_the_settings(self):
        bins = [{"max_x": 0.5, "p": 0.4}, {"max_x": 1, "p": 0.9}]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with _settings(folder, {"calibration": {"models": {JEV: bins}}}):
                digest = certify.protocol_for()["calibration_profile_sha256"]
                self.assertEqual(certify.protocol_for(JEV)["calibration_profile_sha256"], digest)
                self.assertIsNone(certify.protocol_for(WIZ)["calibration_profile_sha256"])
            loaded = calibration.load_config({"calibration": {"models": {JEV: bins}}}).profiles[JEV]
            self.assertEqual(digest, hashlib.sha256(json.dumps(loaded, separators=(",", ":")).encode()).hexdigest())
            # 1 and 1.0 load as the same profile.
            with _settings(folder, {"calibration": {"models": {JEV: [bins[0], {"max_x": 1.0, "p": 0.9}]}}}):
                self.assertEqual(certify.protocol_for()["calibration_profile_sha256"], digest)
            with _settings(folder, {"calibration": {"models": {JEV: [bins[0], {"max_x": 1, "p": 0.95}]}}}):
                self.assertNotEqual(certify.protocol_for()["calibration_profile_sha256"], digest)
            # Settings the router would not use give no profile, as the router then uses none.
            for broken in ('{"calibration": {"models": {"x": "no bins"}}}', "{not json", "[]"):
                with _settings(folder, broken):
                    self.assertIsNone(certify.protocol_for()["calibration_profile_sha256"])

    def test_check_reports_whether_the_protocol_matches(self):
        settings = {"calibration": {"models": {JEV: [{"max_x": 1, "p": 0.9}]}}}
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            pairs = _write(folder, "pairs.json", ROWS)
            with _settings(folder, settings):
                _, report = _invoke([pairs, "--top", "0.95", "--step", "0.05", "--model", JEV])
                issued = report["certificate"]
                self.assertIsNotNone(issued["protocol"]["calibration_profile_sha256"])
                certificate = _write(folder, "certificate.json", issued)
                code, verdict = _invoke([pairs, "--check", certificate, "--model", JEV])
                self.assertEqual((code, verdict["holds"], verdict["issued_under_this_protocol"],
                                  verdict["protocol_differs"]), (0, True, True, []))
                self.assertEqual(verdict["protocol"], issued["protocol"])
                self.assertIn("alias", verdict["protocol_note"])
                # The model to compare with is the one given to --check.
                code, verdict = _invoke([pairs, "--check", certificate])
                self.assertEqual((code, verdict["holds"], verdict["protocol_differs"]), (0, True, ["model"]))
                with patch.dict(router.TASKS, {"answer": "Respond directly."}):
                    _, verdict = _invoke([pairs, "--check", certificate, "--model", JEV])
                self.assertEqual(verdict["protocol_differs"], ["question_templates_sha256"])
                # A certificate from before this field differs in every field and still holds.
                old = _write(folder, "old.json", {k: v for k, v in issued.items() if k != "protocol"})
                code, verdict = _invoke([pairs, "--check", old, "--model", JEV])
                self.assertEqual((code, verdict["holds"], verdict["issued_under_this_protocol"]), (0, True, False))
                self.assertEqual(verdict["protocol_differs"], list(certify.PROTOCOL_FIELDS))
                extra = _write(folder, "extra.json", dict(issued, protocol=dict(issued["protocol"], seed=7)))
                _, verdict = _invoke([pairs, "--check", extra, "--model", JEV])
                self.assertEqual(verdict["protocol_differs"], ["seed"])
            with _settings(folder, {"calibration": {"models": {JEV: [{"max_x": 1, "p": 0.8}]}}}):
                _, verdict = _invoke([pairs, "--check", certificate, "--model", JEV])
            self.assertEqual(verdict["protocol_differs"], ["calibration_profile_sha256"])
            with _settings(folder, {}):
                code, verdict = _invoke([pairs, "--check", certificate, "--model", JEV])
            self.assertEqual((code, verdict["protocol_differs"]), (0, ["calibration_profile_sha256"]))

    def test_check_takes_the_model_and_no_other_option(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            pairs = _write(folder, "pairs.json", ROWS)
            _, report = _run([pairs, "--top", "0.95", "--step", "0.05"])
            certificate = _write(folder, "certificate.json", report["certificate"])
            for extra in (["--alpha", "0.1"], ["--planned-runs", "2"], ["--top", "0.9"], ["--delta", "0.1"]):
                code, verdict = _run([pairs, "--check", certificate] + extra)
                self.assertEqual(code, 2, extra)
                self.assertEqual(verdict["error"], "--check takes only the rows file, the certificate and --model")
            code, verdict = _run([pairs, "--check", certificate, "--model", WIZ])
            self.assertEqual((code, verdict["protocol_differs"]), (0, ["model"]))

    def test_the_hook_path_still_skips_certify_spec_and_gate(self):
        code = ("import sys, json; sys.path.insert(0, sys.argv[1]); import decision_router.host, "
                "decision_router.router; print(json.dumps(sorted(sys.modules)))")
        done = subprocess.run([sys.executable, "-I", "-B", "-c", code, str(ROOT)],
                              capture_output=True, text=True, timeout=60, check=True)
        loaded = json.loads(done.stdout)
        for name in ("decision_router.certify", "decision_router.spec", "decision_router.gate",
                     "decision_router.evaluate"):
            self.assertNotIn(name, loaded)


def _sums_a_hair_above():
    """The float search sees every tail a hair too large, whatever the last digits of this system's math library are."""
    real = calibration.binomial_cdf
    return patch.object(calibration, "binomial_cdf", lambda *args: min(1.0, real(*args) + 1e-12))


class StopWitnessTests(unittest.TestCase):
    """C077: where the walk stopped is recorded and confirmed with the specification's own primitives."""

    def test_the_certificate_records_the_failing_step_below_the_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report = _run([_write(Path(tmp), "pairs.json", ROWS), "--top", "0.95", "--step", "0.05"])
        self.assertEqual(code, 0)
        self.assertEqual(report["certificate"]["stopped_at"], {"step": 0.6, "accepted": 200, "errors": 54})
        self.assertEqual(report["checker"]["stopped_at"],
                         {"step": 0.6, "accepted": 200, "errors": 54, "verdict": "fails"})
        self.assertNotIn("discrepancy", report["checker"])
        # The same facts from the specification's primitives.
        self.assertEqual(spec.counts_at(_pairs(ROWS), 0.6), (200, 54))
        self.assertFalse(spec.step_passes(200, 54, Fraction(1, 10), Fraction(1, 10)))

    def test_a_walk_through_the_whole_grid_says_so(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, report = _run([_write(Path(tmp), "pairs.json", [[0.99, True]] * 100)])
        self.assertEqual((code, report["threshold"]), (0, 0.5))
        self.assertEqual(report["certificate"]["stopped_at"], certify.GRID_EXHAUSTED)
        self.assertEqual(report["checker"]["stopped_at"], {"step": None, "verdict": "grid_exhausted"})

    def test_certifying_nothing_is_checked_at_the_top_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            _, short = _run([_write(folder, "short.json", [[0.99, True]] * 10)])
            _, empty = _run([_write(folder, "low.json", [[0.3, True]] * 40)])
        self.assertEqual(short["checker"]["verdict"], "nothing_to_check")
        self.assertEqual(short["checker"]["stopped_at"], {"step": 0.99, "accepted": 10, "errors": 0, "verdict": "fails"})
        self.assertEqual(empty["checker"]["stopped_at"], {"step": 0.99, "accepted": 0, "errors": 0, "verdict": "fails"})
        for report in (short, empty):
            self.assertNotIn("discrepancy", report["checker"])
            self.assertNotIn("apply", report)

    def test_a_search_that_stops_before_the_walk_must_is_reported(self):
        # At step 0.9 the exact tail is 7/64 = 0.109375 = delta, which passes. A float sum can be a hair above.
        rows = [[0.95, True]] * 5 + [[0.9, False]]
        self.assertAlmostEqual(calibration.binomial_cdf(1, 6, 0.5), 0.109375, places=12)
        self.assertTrue(spec.step_passes(6, 1, Fraction(1, 2), spec.read_rate("0.109375")))
        with tempfile.TemporaryDirectory() as tmp, _sums_a_hair_above():
            folder = Path(tmp)
            pairs = _write(folder, "pairs.json", rows)
            code, report = _run([pairs, "--alpha", "0.5", "--delta", "0.109375", "--top", "0.95",
                                 "--bottom", "0.9", "--step", "0.05"])
            self.assertEqual((code, report["certified"], report["threshold"]), (0, True, 0.95))
            self.assertEqual(report["checker"]["verdict"], "accepted")
            self.assertEqual(report["checker"]["stopped_at"],
                             {"step": 0.9, "accepted": 6, "errors": 1, "verdict": "passes"})
            self.assertEqual(report["checker"]["discrepancy"], "checker_disagrees_with_search")
            self.assertIn("apply", report)
            certificate = _write(folder, "certificate.json", report["certificate"])
            code, verdict = _run([pairs, "--check", certificate])
        self.assertEqual((code, verdict["holds"], verdict["fixed_sequence_result"]), (0, True, False))
        self.assertEqual(verdict["stopped_at"]["verdict"], "passes")

    def test_a_top_step_the_float_search_failed_but_the_exact_test_passes_is_reported(self):
        # P(Bin(3, 1/2) <= 0) is exactly 1/8. A float sum can be a hair above.
        with tempfile.TemporaryDirectory() as tmp, _sums_a_hair_above():
            code, report = _run([_write(Path(tmp), "pairs.json", [[0.9, True]] * 3), "--alpha", "0.5",
                                 "--delta", "0.125", "--top", "0.9", "--bottom", "0.9"])
        self.assertEqual((code, report["certified"], report["reason"]), (0, False, "bound_above_alpha_at_grid_top"))
        self.assertEqual(report["checker"]["verdict"], "nothing_to_check")
        self.assertEqual(report["checker"]["stopped_at"], {"step": 0.9, "accepted": 3, "errors": 0, "verdict": "passes"})
        self.assertEqual(report["checker"]["discrepancy"], "checker_disagrees_with_search")
        self.assertNotIn("apply", report)

    def test_check_confirms_the_recorded_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            pairs = _write(folder, "pairs.json", ROWS)
            _, report = _run([pairs, "--top", "0.95", "--step", "0.05"])
            issued = report["certificate"]
            cases = {
                "honest": (issued, ("fails", True)),
                "wrong counts": (dict(issued, stopped_at={"step": 0.6, "accepted": 200, "errors": 53}),
                                 ("claim_differs", False)),
                "wrong step": (dict(issued, stopped_at={"step": 0.55, "accepted": 200, "errors": 54}),
                               ("claim_differs", False)),
                # Counts must be integers, as in the certificate itself: 200.0 equals 200 but is not a count.
                "float count": (dict(issued, stopped_at={"step": 0.6, "accepted": 200.0, "errors": 54}),
                                ("claim_differs", False)),
                "says exhausted": (dict(issued, stopped_at=certify.GRID_EXHAUSTED), ("claim_differs", False)),
                # A more cautious threshold from the same grid is valid, and is not where the walk stops.
                "cautious": (dict(issued, threshold=0.7, stopped_at={"step": 0.65, "accepted": 150, "errors": 4}),
                             ("passes", False)),
            }
            for name, (document, (stop, fixed)) in cases.items():
                code, verdict = _run([pairs, "--check", _write(folder, "certificate.json", document)])
                self.assertEqual((code, verdict["holds"]), (0, True), name)
                self.assertEqual((verdict["stopped_at"]["verdict"], verdict["fixed_sequence_result"]),
                                 (stop, fixed), name)
            # Recorded before this field existed: the stop is worked out from the rows.
            old = {key: value for key, value in issued.items() if key != "stopped_at"}
            code, verdict = _run([pairs, "--check", _write(folder, "old.json", old)])
            self.assertEqual(verdict["stopped_at"],
                             {"step": 0.6, "accepted": 200, "errors": 54, "verdict": "fails", "recorded": False})
            self.assertTrue(verdict["fixed_sequence_result"])
            # A certificate that does not hold has no stop to confirm.
            lowered = dict(issued, threshold=0.6, accepted=200, errors=54)
            code, verdict = _run([pairs, "--check", _write(folder, "lowered.json", lowered)])
            self.assertEqual((code, verdict["stopped_at"], verdict["fixed_sequence_result"]), (1, None, False))


class PlannedRunsTests(unittest.TestCase):
    """C094 option: certify with delta / M, rounded down to a decimal the checker reads."""

    def test_delta_is_divided_and_rounded_down(self):
        cases = {(0.1, 1): "0.1", (0.1, 2): "0.05", (0.1, 3): "0.0333333", (0.1, 4): "0.025",
                 (0.1, 7): "0.0142857", (0.05, 3): "0.0166666", (0.3, 1): "0.3", (0.25, 8): "0.03125",
                 (0.30000000000000004, 1): "0.30000000000000004", (0.123456789012345, 1024): "0.000120563"}
        for (delta, runs), text in cases.items():
            effective = certify.planned_delta(delta, runs)
            self.assertEqual(effective, text, (delta, runs))
            exact = Fraction(certify.plain_decimal(delta)) / runs
            rate = spec.read_rate(effective)
            self.assertIsNotNone(rate)
            self.assertLessEqual(rate, exact)
            self.assertLess(exact - rate, exact / 10 ** (certify.PLANNED_DELTA_DIGITS - 1))
            # The float the search uses names the same decimal, so the certificate states it unchanged.
            self.assertEqual(certify.plain_decimal(float(effective)), effective)

    def test_bad_runs_or_delta_are_refused(self):
        for delta, runs, message in ((0.1, 0, "--planned-runs must be an integer of at least 1"),
                                     (0.1, -2, "--planned-runs must be an integer of at least 1"),
                                     (0.1, True, "--planned-runs must be an integer of at least 1"),
                                     (0.6, 2, "delta must be in (0, 0.5)"), (-0.1, 2, "delta must be in (0, 0.5)"),
                                     (float("nan"), 2, "delta must be in (0, 0.5)"),
                                     (0.1, 10 ** 40, "delta / --planned-runs is too small to write as a rate")):
            with self.assertRaises(ValueError) as caught:
                certify.planned_delta(delta, runs)
            self.assertEqual(str(caught.exception), message)
        # The checker reads at most 40 characters, the limit planned_delta writes to.
        self.assertIsNotNone(spec.read_rate("0." + "0" * 37 + "1"))
        self.assertIsNone(spec.read_rate("0." + "0" * 38 + "1"))
        self.assertEqual(len("0." + "0" * 37 + "1"), certify.MAX_RATE_CHARS)

    def test_the_command_prints_both_deltas_and_certifies_at_the_smaller_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            pairs = _write(folder, "pairs.json", ROWS)
            code, report = _run([pairs, "--top", "0.95", "--step", "0.05", "--planned-runs", "3"])
            self.assertEqual(code, 0)
            planned = report["planned_runs"]
            self.assertEqual({key: planned[key] for key in ("runs", "user_delta", "effective_delta")},
                             {"runs": 3, "user_delta": "0.1", "effective_delta": "0.0333333"})
            self.assertIn("union bound", planned["note"])
            self.assertEqual((report["delta"], report["certificate"]["delta"]), (0.0333333, "0.0333333"))
            self.assertEqual(report["checker"]["verdict"], "accepted")
            code, verdict = _run([pairs, "--check", _write(folder, "certificate.json", report["certificate"])])
            self.assertEqual((code, verdict["holds"]), (0, True))
            # One planned run is the same certificate as no option.
            _, one = _run([pairs, "--top", "0.95", "--step", "0.05", "--planned-runs", "1"])
            _, none = _run([pairs, "--top", "0.95", "--step", "0.05"])
            self.assertEqual(one["certificate"], none["certificate"])
            self.assertEqual(one["planned_runs"]["effective_delta"], one["planned_runs"]["user_delta"])
            self.assertNotIn("planned_runs", none)
            code, error = _run([pairs, "--planned-runs", "0"])
            self.assertEqual((code, error["error"]), (2, "--planned-runs must be an integer of at least 1"))

    def test_more_runs_need_more_kept_judgments(self):
        # With no errors at alpha 0.1: 22 kept judgments at delta 0.1, 38 at delta 0.1 / 5.
        tenth, fifth_of_delta = Fraction(1, 10), spec.read_rate(certify.planned_delta(0.1, 5))
        self.assertEqual(fifth_of_delta, Fraction(1, 50))
        self.assertTrue(spec.step_passes(22, 0, tenth, tenth))
        self.assertFalse(spec.step_passes(37, 0, tenth, fifth_of_delta))
        self.assertTrue(spec.step_passes(38, 0, tenth, fifth_of_delta))


def _copy_gate_tree(target: Path) -> Path:
    for name in gate.LOCKED + (gate.LOCK_NAME, "decision_router/__init__.py"):
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target / name)
    return target


def _edit_spec(root: Path, marker: str, insert: str, before: bool = False) -> str:
    path = root / gate.SPEC_PATH
    source = path.read_text(encoding="utf-8")
    if marker not in source:
        raise AssertionError(f"marker not found: {marker!r}")
    changed = source.replace(marker, insert + marker if before else marker + insert)
    with path.open("w", encoding="utf-8", newline="\n") as fp:
        fp.write(changed)
    return changed


class GateProbeTests(unittest.TestCase):
    """C079: the gate's probe reaches every statement of the specification, and audit events are recorded."""

    def test_the_samples_reach_every_statement_and_raise_no_audit_event(self):
        report = gate.run()
        self.assertTrue(report["all_pass"], report)
        coverage = report["line_coverage"]
        self.assertTrue(coverage["all_pass"], coverage)
        self.assertEqual((coverage["covered"], coverage["missing"]), (coverage["total"], []))
        self.assertGreater(coverage["total"], 50)
        audit = report["audit_events"]
        self.assertTrue(audit["all_pass"], audit)
        self.assertEqual(audit["imports"], gate.EXPECTED_MODULES)
        self.assertEqual(audit["events_during_checks"], [])
        self.assertTrue(audit["traced_run_same"])
        # One sample for every verdict the checker can give.
        self.assertEqual({reason for _, reason in gate.EXPECTED_VERDICTS},
                         {None, "step_fails", "unknown_spec_version", "malformed_certificate", "malformed_rows",
                          "threshold_not_in_grid", "counts_differ"})

    def test_executable_lines_leave_out_docstrings_comments_and_blank_lines(self):
        source = ('"""Module text."""\n\n# comment\nX = 1\n\ndef f(a):\n    """Function text."""\n'
                  "    if a:\n        return 1\n    return 2\n")
        self.assertEqual(gate.executable_lines(source), [4, 6, 8, 9, 10])
        spec_source = (ROOT / gate.SPEC_PATH).read_text(encoding="utf-8")
        lines = gate.executable_lines(spec_source)
        start = spec_source.splitlines().index("def read_rate(text):") + 1
        self.assertNotIn(1, lines)
        self.assertEqual([start in lines, start + 1 in lines, start + 2 in lines], [True, False, True])

    def test_a_statement_no_sample_reaches_fails_the_coverage_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_gate_tree(Path(tmp))
            changed = _edit_spec(root, "    if type(text) is not str or len(text) > 40:\n",
                                 '    if text == "never":\n        return None\n', before=True)
            line = changed.splitlines().index('    if text == "never":') + 2
            report = gate.run(root)
            self.assertEqual(report["line_coverage"]["missing"], [line])
            self.assertFalse(report["line_coverage"]["all_pass"])
            self.assertFalse(report["all_pass"])
            # The other checks do not see it: the verdicts and the modules are the same.
            self.assertTrue(report["loaded_modules"]["all_pass"])
            self.assertTrue(report["static_scan"]["all_pass"])
            self.assertTrue(report["audit_events"]["all_pass"])

    def test_a_vacuous_checker_leaves_the_exact_test_unrun(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_gate_tree(Path(tmp))
            changed = _edit_spec(root, '    """The test one grid step must pass."""\n', "    return True\n")
            unrun = changed.splitlines().index("    p, q = alpha.numerator, alpha.denominator") + 1
            coverage = gate.check_line_coverage(root)
            self.assertIn(unrun, coverage["missing"])
            self.assertFalse(coverage["all_pass"])

    def test_the_audit_hook_sees_what_the_module_list_cannot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_gate_tree(Path(tmp))
            _edit_spec(root, "def counts_at(rows, step):\n", '    import os\n    os.listdir(".")\n')
            report = gate.run(root)
            # os is loaded before the probe starts, so the module list stays the same.
            self.assertTrue(report["loaded_modules"]["all_pass"])
            self.assertIn("os.listdir", report["audit_events"]["events_during_checks"])
            self.assertFalse(report["audit_events"]["all_pass"])
            self.assertIn("import", [item["rule"] for item in report["static_scan"]["violations"]])
            self.assertFalse(report["all_pass"])

    def test_an_import_while_checking_is_an_audit_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = _copy_gate_tree(Path(tmp))
            _edit_spec(root, "def counts_at(rows, step):\n", "    import colorsys\n")
            audit = gate.check_audit_events(root)
            self.assertIn("import", audit["events_during_checks"])
            self.assertFalse(audit["all_pass"])

    def test_a_probe_that_does_not_finish_fails_every_probe_check(self):
        with patch.object(gate, "run_probe", return_value=None):
            report = gate.run()
            for name in ("loaded_modules", "line_coverage", "audit_events"):
                self.assertFalse(report[name]["all_pass"], name)
                self.assertEqual(report[name]["error"], "the probe did not finish")
            self.assertFalse(report["all_pass"])


if __name__ == "__main__":
    unittest.main()
