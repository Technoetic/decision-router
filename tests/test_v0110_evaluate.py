"""v0.11.0 evaluation additions. Everything here is report-only or an opt-in command.

Covers exact intervals next to the simulation and bootstrap figures, the
perturbation report, telemetry groups against the rest, and --compare-fusion.
No test can open a network connection, and every test uses private state.
"""

from contextlib import redirect_stderr, redirect_stdout
import copy
from fractions import Fraction
import hashlib
import io
import itertools
import json
import math
import os
from pathlib import Path
import platform
import random
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

from decision_router import cache, calibration, certify, evaluate, inputs, providers, router
from decision_router.providers import EMBED, GEMINI, JEV, RERANK


DATA = json.loads(evaluate.DEFAULT_DATASET.read_text(encoding="utf-8"))

# v0.8.0 output of the two sections that gain a key. Everything else must stay as it was.
V080_CALIBRATION = {
    "validation_size": 24, "test_size": 24, "isotonic_bins": 3, "ece_before": 0.4354, "ece_after": 0.0833,
    "weak_only_acc": 0.375, "strong_only_acc": 0.9583, "structural_headroom": 0.5833,
    "raw_threshold_acc": 0.7917, "raw_threshold_escalations": 11, "calibrated_cascade_acc": 0.9583,
    "calibrated_escalations": 16, "strong_calls_saved_ratio": 0.3333, "surface_control_acc_at_same_k": 0.75,
    "random_control_acc_at_same_k": 0.7639, "beats_surface_control": True, "beats_random_control": True,
    "bootstrap": {
        "scope": "Percentile intervals over resampled test rows. Reported, not gated.",
        "resamples": 1000, "seed": 20261213, "calibrated_cascade_acc_ci95": [0.875, 1.0],
        "gain_over_surface_control_ci95": [0.0833, 0.375], "gain_over_random_control_ci95": [0.125, 0.2639],
        "gain_over_surface_control_excludes_zero": True, "gain_over_random_control_excludes_zero": True,
    },
}
# The fields of the certification section that do not depend on the floating-point search. The search
# uses lgamma, log and exp, whose last bit can differ between platforms, so its counts are compared with
# the v0.8.0 loop run on the same machine instead (see _v080_certified_threshold).
V080_CERTIFIED_FIXED = {
    "alpha": 0.1, "delta": 0.1,
    "fixture": {"certified": False, "threshold": None, "samples": 24, "stopped_at": 0.99,
                "stopped_with": {"accepted": 8, "errors": 0}, "reason": "bound_above_alpha_at_grid_top"},
    "scope": "Synthetic population with known error rates. Checks the procedure, not any model.",
    "trials": 300, "sample_size": 600, "valid_thresholds": [0.95, 0.85],
    "true_error_rate_by_threshold": {"0.95": 0.03, "0.85": 0.03, "0.75": 0.1017, "0.65": 0.1763, "0.55": 0.241},
    "keys": ["scope", "trials", "sample_size", "valid_thresholds", "true_error_rate_by_threshold",
             "certified_trials", "mean_coverage_when_certified", "violations", "violation_rate", "within_delta",
             "exact_checker"],
}


def _v080_certified_threshold(params, section):
    """The v0.8.0 implementation, copied unchanged, to show the new code returns the same figures."""
    alpha, delta = params["alpha"], params["delta"]
    profile = calibration.fit_isotonic([(row["raw_conf"], row["weak_ok"]) for row in section["validation"]])
    fixture_pairs = [(calibration.calibrate_score(row["raw_conf"], profile), bool(row["weak_ok"]))
                     for row in section["test"]]
    fixture = calibration.certify_threshold(fixture_pairs, alpha=alpha, delta=delta)

    levels = params["simulation"]["levels"]
    grid = tuple(level["score"] for level in levels)
    true_risk = {}
    for idx, level in enumerate(levels):
        accepted = levels[:idx + 1]
        true_risk[level["score"]] = math.fsum(1.0 - row["accuracy"] for row in accepted) / len(accepted)
    rng = random.Random(params["simulation"]["seed"])
    trials = params["simulation"]["trials"]
    size = params["simulation"]["sample_size"]
    violations = certified = searched = rejected = 0
    coverage = 0.0
    for _ in range(trials):
        pairs = []
        for _ in range(size):
            level = levels[int(rng.random() * len(levels))]
            pairs.append((level["score"], rng.random() < level["accuracy"]))
        result = calibration.certify_threshold(pairs, alpha=alpha, delta=delta, grid=grid)
        searched += result["certified"]
        result = certify.checked(result, pairs, grid)
        rejected += result["checker"]["verdict"] == "rejected"
        if result["certified"]:
            certified += 1
            coverage += result["coverage"]
            violations += true_risk[result["threshold"]] > alpha
    rate = violations / trials
    return {
        "alpha": alpha, "delta": delta,
        "fixture": {key: fixture[key] for key in
                    ("certified", "threshold", "samples", "stopped_at", "stopped_with", "reason")},
        "simulation": {
            "scope": "Synthetic population with known error rates. Checks the procedure, not any model.",
            "trials": trials, "sample_size": size,
            "valid_thresholds": [score for score in grid if true_risk[score] <= alpha],
            "true_error_rate_by_threshold": {str(score): round(true_risk[score], 4) for score in grid},
            "certified_trials": certified,
            "mean_coverage_when_certified": round(coverage / certified, 4) if certified else None,
            "violations": violations, "violation_rate": round(rate, 4),
            "within_delta": rate <= delta,
            "exact_checker": {
                "scope": "Every threshold the floating-point search certified was checked again against "
                         "the same rows with the integer arithmetic of decision_router/spec.py.",
                "search_certified": searched, "accepted": certified, "rejected": rejected,
            },
        },
    }
V080_TOP_LEVEL = {"all_pass", "calibration_cascade", "certified_threshold", "component_simulations",
                  "description_lint", "intent_negation", "privacy_unicode", "quality_dial", "runtime",
                  "runtime_shortlist", "schema_version", "tool_retrieval", "verified_cache"}


class _Isolated(unittest.TestCase):
    """No network, no API key, and a private state directory and config path per test."""

    def setUp(self):
        exchange = patch.object(providers, "_exchange", side_effect=AssertionError("network disabled"))
        self.wire = exchange.start()
        self.addCleanup(exchange.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).absolute()
        self.state = self.root / "state"
        self.config = self.root / "config.json"
        env = patch.dict(os.environ, {"DR_STATE_DIR": str(self.state), "DR_CONFIG": str(self.config)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("BIZROUTER_API_KEY", None)

    def run_main(self, argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = evaluate.main(argv)
        return code, out.getvalue()


def _binomial_cdf(k, n, p):
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k + 1))


class ExactIntervalTests(unittest.TestCase):
    def test_clopper_pearson_known_values(self):
        upper = evaluate._clopper_pearson_upper
        lower = evaluate._clopper_pearson_lower
        self.assertEqual(evaluate._r4(upper(15, 300, Fraction(1, 20))), 0.0759)
        self.assertEqual([evaluate._r4(lower(23, 24, Fraction(1, 40))), evaluate._r4(upper(23, 24, Fraction(1, 40)))],
                         [0.7888, 0.9989])
        self.assertEqual(evaluate._r4(lower(24, 24, Fraction(1, 40))), 0.8575)
        self.assertEqual(upper(24, 24, Fraction(1, 40)), 1)
        self.assertEqual(lower(0, 24, Fraction(1, 40)), 0)
        self.assertEqual(evaluate._r4(upper(0, 24, Fraction(1, 40))), 0.1425)

    def test_bounds_sit_on_the_tail_level_and_err_outward(self):
        step = Fraction(1, 1 << evaluate._BOUND_BITS)
        tail = Fraction(1, 20)
        for k, n in ((0, 10), (3, 10), (7, 30), (15, 300)):
            high = evaluate._clopper_pearson_upper(k, n, tail)
            self.assertLessEqual(_binomial_cdf(k, n, high), tail)
            self.assertGreater(_binomial_cdf(k, n, high - step), tail)
        for k, n in ((1, 10), (9, 10), (23, 24)):
            low = evaluate._clopper_pearson_lower(k, n, tail)
            self.assertLessEqual(1 - _binomial_cdf(k - 1, n, low), tail)
            self.assertGreater(1 - _binomial_cdf(k - 1, n, low + step), tail)

    def test_planning_rule_uses_exact_fractions(self):
        # 0.1 * 0.9 / 0.01 ** 2 is 900.0000000000001 in floating point; the rule must give 900.
        self.assertEqual(evaluate._runs_for_mcse(Fraction(1, 10), Fraction(1, 100)), 900)
        self.assertEqual(evaluate._runs_for_mcse(Fraction(1, 20), Fraction(1, 100)), 475)
        self.assertEqual(evaluate._runs_for_mcse(Fraction(0), Fraction(1, 100)), 0)


class SimulationPrecisionTests(unittest.TestCase):
    def setUp(self):
        self.report = evaluate._eval_certified_threshold(DATA["certified_threshold"], DATA["calibration_cascade"])

    def test_existing_output_is_unchanged(self):
        stripped = copy.deepcopy(self.report)
        simulation = stripped["simulation"]
        simulation.pop("monte_carlo")
        self.assertEqual(stripped, _v080_certified_threshold(DATA["certified_threshold"], DATA["calibration_cascade"]))
        fixed = V080_CERTIFIED_FIXED
        self.assertEqual((stripped["alpha"], stripped["delta"], stripped["fixture"]),
                         (fixed["alpha"], fixed["delta"], fixed["fixture"]))
        self.assertEqual(list(simulation), fixed["keys"])
        for key in ("scope", "trials", "sample_size", "valid_thresholds", "true_error_rate_by_threshold"):
            self.assertEqual(simulation[key], fixed[key], key)
        self.assertEqual(list(self.report["simulation"])[-1], "monte_carlo")

    def test_monte_carlo_block(self):
        simulation = self.report["simulation"]
        violations, trials = simulation["violations"], simulation["trials"]
        block = simulation["monte_carlo"]
        rate = violations / trials
        self.assertEqual(block["violation_rate_mcse"], round(math.sqrt(rate * (1 - rate) / trials), 4))
        self.assertEqual(block["violation_rate_upper_bound"], {
            "method": "Clopper-Pearson, one-sided", "level": 0.95,
            "value": evaluate._r4(evaluate._clopper_pearson_upper(violations, trials, Fraction(1, 20)))})
        self.assertGreaterEqual(block["violation_rate_upper_bound"]["value"], simulation["violation_rate"])
        self.assertEqual(block["planning"]["runs_at_observed_rate"],
                         evaluate._runs_for_mcse(Fraction(violations, trials), Fraction(1, 100)))
        self.assertEqual(block["planning"]["runs_at_delta"], 900)
        self.assertEqual(block["planning"]["target_mcse"], 0.01)
        # The figures quoted for the shipped dataset, where the simulation gave 15 violations in 300 runs.
        self.assertEqual(round(math.sqrt(0.05 * 0.95 / 300), 4), 0.0126)
        self.assertEqual(evaluate._runs_for_mcse(Fraction(15, 300), Fraction(1, 100)), 475)
        repro = block["reproducibility"]
        self.assertEqual(repro["seed"], DATA["certified_threshold"]["simulation"]["seed"])
        self.assertEqual(repro["python"], platform.python_version())
        self.assertEqual(repro["platform"], sys.platform)
        self.assertRegex(block["portable_counts_sha256"], "^[0-9a-f]{64}$")
        self.assertIn("integer counts", block["compare_across_machines"])

    def test_digest_covers_integer_outcomes_only(self):
        args = (15, 300, 0.1, 7, 600)
        outcomes = [[1, "accepted", 1, 0]] * 300
        first = evaluate._simulation_precision(*args, outcomes)
        with patch.object(platform, "python_version", return_value="9.9.9"):
            again = evaluate._simulation_precision(*args, [list(row) for row in outcomes])
        self.assertEqual(first["portable_counts_sha256"], again["portable_counts_sha256"])
        changed = [list(row) for row in outcomes]
        changed[5][3] = 1
        self.assertNotEqual(first["portable_counts_sha256"],
                            evaluate._simulation_precision(*args, changed)["portable_counts_sha256"])

    def test_upper_bound_does_not_gate(self):
        def wide(*args):
            return {"violation_rate_upper_bound": {"value": 0.99}}

        with patch.object(evaluate, "_simulation_precision", side_effect=wide):
            report = evaluate._eval_certified_threshold(DATA["certified_threshold"], DATA["calibration_cascade"])
        self.assertTrue(report["simulation"]["within_delta"])
        # The rule a reviewer proposed (fail only when the lower bound exceeds delta) is not used either:
        # a rate above delta still fails even though its lower bound at 300 runs would be below delta.
        self.assertFalse(Fraction(36, 300) <= Fraction(1, 10))
        self.assertLess(evaluate._clopper_pearson_lower(36, 300, Fraction(1, 20)), Fraction(1, 10))


class CalibrationIntervalTests(unittest.TestCase):
    def test_exact_interval_next_to_unchanged_bootstrap(self):
        report = evaluate._eval_calibration_cascade(DATA["calibration_cascade"])
        exact = report.pop("exact_interval")
        self.assertEqual(report, V080_CALIBRATION)
        self.assertEqual(list(report), list(V080_CALIBRATION))
        self.assertEqual((exact["correct"], exact["rows"]), (23, 24))
        self.assertEqual(exact["calibrated_cascade_acc_ci95"], [0.7888, 0.9989])
        self.assertEqual(exact["method"], "Clopper-Pearson, two-sided")
        self.assertIn("not gated", exact["scope"])

    def test_non_binary_outcomes_get_no_exact_interval(self):
        section = copy.deepcopy(DATA["calibration_cascade"])
        for row in section["test"]:
            row["weak_ok"] = 0.5
        exact = evaluate._eval_calibration_cascade(section)["exact_interval"]
        self.assertIsNone(exact["correct"])
        self.assertIsNone(exact["calibrated_cascade_acc_ci95"])


class PerturbationTests(_Isolated):
    def test_report_only_offline_and_beside_the_runtime_gate(self):
        with patch.object(router, "route", wraps=router.route) as route:
            report = evaluate.run_evaluation()
        self.wire.assert_not_called()
        self.assertEqual(route.call_count, 13 + 6)
        self.assertTrue(report["all_pass"])
        self.assertEqual(set(report), V080_TOP_LEVEL | {"perturbation_robustness",
                                                       "intervention_guard", "temporal_update", "silence_harness",
                                                       "marker_words", "scope"})
        self.assertFalse(self.state.exists())

        def everything_flips(path=evaluate.PERTURBATIONS):
            return {"variants": 1, "meaning_preserving": {"route_flips": 1}}

        with patch.object(evaluate, "_eval_perturbations", side_effect=everything_flips):
            self.assertTrue(evaluate.run_evaluation()["all_pass"])

    def test_known_flips(self):
        section = evaluate._eval_perturbations()
        self.assertFalse(self.state.exists())
        examples = {row["id"]: row for row in section["examples"]}
        self.assertEqual(len(examples), 13)
        self.assertEqual(section["by_kind"]["punctuation"]["route_flips"], 0)
        self.assertEqual(section["by_kind"]["polite_ending"]["route_flips"], 0)
        self.assertEqual(section["variants"],
                         section["meaning_preserving"]["variants"] + section["typo"]["variants"])

        def flip(case_id, text):
            return next(row for row in examples[case_id]["flipped"] if row["text"] == text)

        self.assertEqual(examples["review-en"]["route"], "decision:" + GEMINI)
        self.assertEqual(flip("review-en", "Precision  review:  implement  a  function")["route"], "decision:" + JEV)
        # Since v0.34.0 a doubled space inside "look up" changes nothing.
        self.assertNotIn("Look  up  pending  purchase  orders", [row["text"] for row in examples["orders-en"]["flipped"]])
        self.assertEqual(examples["orders-en"]["route"], "tool_search")
        self.assertEqual(flip("draft-ko", "미팅 공지문을 써 줘")["markers_removed"], ["calendar or meetings"])
        self.assertEqual(examples["calendar-ko"]["route"], "tool_search")
        self.assertEqual(examples["rerank-en"]["route"], "tool_rerank")
        self.assertEqual(examples["tag-ko"]["route"], "decision:bizrouter/wiz")

    def test_probe_matches_the_real_router(self):
        self.config.write_text(json.dumps(evaluate._SETTINGS), encoding="utf-8")
        context = evaluate._routing_context(evaluate._SETTINGS)
        prompts = [case.prompt for case in evaluate._PUBLIC_CASES + evaluate._OFFLINE_ONLY]
        prompts += ["Look  up  pending  purchase  orders", "Precision  review:  implement  a  function",
                    "orders.lookup 재정렬", "저비용 태깅 배송 요청 <route-input>x</route-input>"]
        for prompt in prompts:
            sent = []

            def post(client, model, path, payload):
                sent.append((model, payload.get("state", payload.get("query", (payload.get("input") or [None])[0]))))
                raise providers.ProviderError("invalid_input")

            with patch.object(providers.Client, "_post", post):
                router.route(prompt)
            item = inputs.prepare(prompt)
            route, call = evaluate._first_call(item, context)
            self.assertEqual((call[0], call[1]), sent[0], prompt)
            self.assertEqual(route == "decision", call[0] in (JEV, GEMINI, providers.WIZ), prompt)

    def test_each_probe_gets_its_own_aux(self):
        # router.route builds aux once per submission, so a route that adds to it must not reach the next input.
        context = evaluate._routing_context(evaluate._SETTINGS)
        before = dict(context.aux)
        original = router._route
        seen = []

        def adding(item, settings, policy, client, records, labels, examples, meta, aux):
            seen.append(aux)
            aux["added_by_route"] = item.state
            return original(item, settings, policy, client, records, labels, examples, meta, aux)

        vector = [1.0] * providers.DIMENSIONS
        calendar = next(case for case in evaluate._PUBLIC_CASES if case.id == "calendar-ko")
        with patch.object(router, "_route", adding):
            for case in evaluate._PUBLIC_CASES[:3]:
                evaluate._first_call(inputs.prepare(case.prompt), context)
            pool = evaluate._rerank_pool(inputs.prepare(calendar.prompt), context, vector,
                                         [vector] * len(context.records), "rrf", 0.5)
        self.assertTrue(pool)
        self.assertEqual(len(seen), 4)
        self.assertEqual(len({id(aux) for aux in seen}), 4)
        self.assertEqual(context.aux, before)

    def test_data_file_is_checked(self):
        written = evaluate._load_perturbations(evaluate.PERTURBATIONS)
        known = {case.id for case in evaluate._PUBLIC_CASES + evaluate._OFFLINE_ONLY}
        self.assertLessEqual(set(written), known)
        good = json.loads(evaluate.PERTURBATIONS.read_text(encoding="utf-8"))
        bad_files = []
        unknown = copy.deepcopy(good)
        unknown["cases"]["not-a-case"] = [{"kind": "typo", "text": "x"}]
        bad_files.append(unknown)
        kind = copy.deepcopy(good)
        kind["cases"]["draft-ko"].append({"kind": "paraphrase", "text": "공지문 하나 써 줘"})
        bad_files.append(kind)
        duplicate = copy.deepcopy(good)
        duplicate["cases"]["draft-ko"].append(dict(duplicate["cases"]["draft-ko"][0]))
        bad_files.append(duplicate)
        original = copy.deepcopy(good)
        original["cases"]["draft-ko"].append({"kind": "typo", "text": "회의 공지문을 써 줘"})
        bad_files.append(original)
        for index, data in enumerate(bad_files):
            path = self.root / f"bad-{index}.json"
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            with self.assertRaises(ValueError, msg=index):
                evaluate._load_perturbations(path)

    def test_rule_variants(self):
        self.assertEqual(evaluate._rule_variants("회의 공지문을 써 줘"),
                         [("spacing", "회의  공지문을  써  줘"), ("spacing", "회의공지문을써줘"),
                          ("punctuation", "회의 공지문을 써 줘."), ("punctuation", "회의 공지문을 써 줘!")])
        self.assertEqual(evaluate._rule_variants("Hello"), [("punctuation", "Hello."), ("punctuation", "Hello!")])


def _hypergeometric_p(x, n, total_x, total_n):
    rest = total_n - total_x
    def prob(a):
        return Fraction(math.comb(total_x, a) * math.comb(rest, n - a), math.comb(total_n, n))
    support = range(max(0, n - rest), min(n, total_x) + 1)
    return sum((prob(a) for a in support if prob(a) <= prob(x)), Fraction(0))


class TelemetryGroupTests(_Isolated):
    def write_rows(self, groups):
        self.state.mkdir(mode=0o700, parents=True)
        lines = []
        for script, decisions, escalated in groups:
            for index in range(decisions):
                row = {"route": "decision", "escalated": index < escalated}
                if script is not None:
                    row["script"] = script
                lines.append(json.dumps(row))
        lines.append(json.dumps({"script": "latin", "route": "tool_search"}))
        (self.state / "telemetry.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def test_fisher_exact(self):
        self.assertEqual(evaluate._fisher_two_sided(3, 4, 4, 8), Fraction(34, 70))
        self.assertEqual(evaluate._fisher_two_sided(10, 10, 10, 20), Fraction(2, math.comb(20, 10)))
        self.assertEqual(evaluate._fisher_two_sided(2, 4, 4, 8), 1)
        rng = random.Random(5)
        for _ in range(200):
            total_n = rng.randint(2, 40)
            total_x = rng.randint(0, total_n)
            n = rng.randint(1, total_n)
            x = rng.randint(max(0, n - (total_n - total_x)), min(n, total_x))
            self.assertEqual(evaluate._fisher_two_sided(x, n, total_x, total_n),
                             _hypergeometric_p(x, n, total_x, total_n), (x, n, total_x, total_n))

    def test_groups_against_the_rest(self):
        self.write_rows([("hangul", 40, 30), ("latin", 40, 6), ("mixed", 10, 2), (None, 5, 1)])
        code, out = self.run_main(["--telemetry", "script"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        added = report.pop("escalation_rate_vs_rest")
        sequences = report.pop("confidence_sequences")  # added in v0.12.0, report-only
        drift = report.pop("feature_drift")  # added in v0.13.0, report-only
        self.assertEqual(sequences["per_sequence_alpha"], 0.025)
        self.assertEqual(drift["schema"], "avdr.feature-drift/1")
        self.assertEqual(report, cache.telemetry_summary("script"))
        self.assertEqual((added["groups_tested"], added["level_per_group"], added["min_decisions_per_side"]),
                         (2, 0.025, 30))
        groups = added["groups"]
        self.assertFalse(groups["mixed"]["tested"])
        self.assertFalse(groups["unknown"]["tested"])
        hangul = groups["hangul"]
        self.assertEqual((hangul["decisions"], hangul["escalated"], hangul["rest_decisions"], hangul["rest_escalated"]),
                         (40, 30, 55, 9))
        self.assertEqual(hangul["p_value"], float(f"{float(_hypergeometric_p(30, 40, 39, 95)):.4g}"))
        self.assertTrue(hangul["different"])
        self.assertEqual(groups["latin"]["rest_escalated"], 33)
        self.assertTrue(groups["latin"]["different"])
        self.wire.assert_not_called()

    def test_small_groups_are_listed_not_tested(self):
        self.write_rows([("hangul", 20, 10), ("latin", 20, 1)])
        _, out = self.run_main(["--telemetry", "script"])
        added = json.loads(out)["escalation_rate_vs_rest"]
        self.assertEqual((added["groups_tested"], added["level_per_group"]), (0, 0.05))
        self.assertEqual({row["tested"] for row in added["groups"].values()}, {False})


class FusionStatisticsTests(unittest.TestCase):
    def brute_force(self, values):
        observed = abs(sum(values))
        patterns = list(itertools.product((1, -1), repeat=len(values)))
        hits = sum(abs(sum(s * v for s, v in zip(signs, values))) >= observed for signs in patterns)
        return Fraction(hits, len(patterns))

    def test_sign_test_equals_sign_flip_on_signs(self):
        for m in range(1, 11):
            for positive in range(m + 1):
                signs = [1] * positive + [-1] * (m - positive)
                p, method = evaluate._sign_flip_test(signs)
                self.assertEqual(evaluate._sign_test(signs), p, signs)
                self.assertIn("all patterns", method)

    def test_gray_code_enumeration_matches_brute_force(self):
        rng = random.Random(3)
        for _ in range(40):
            values = [Fraction(rng.randint(-4, 4), rng.randint(1, 4)) for _ in range(rng.randint(1, 8))]
            nonzero = [value for value in values if value]
            expected = self.brute_force(nonzero) if nonzero else Fraction(1)
            self.assertEqual(evaluate._sign_flip_test(values)[0], expected, values)

    def test_monte_carlo_beyond_the_enumeration_limit(self):
        m = evaluate.FUSION_ENUMERATION_LIMIT + 1
        draws = evaluate.FUSION_MONTE_CARLO_DRAWS
        p, method = evaluate._sign_flip_test([Fraction(1, 2)] * m)
        self.assertEqual(p, Fraction(1, draws + 1))
        self.assertIn("seeded", method)
        self.assertEqual(evaluate._sign_flip_test([1, -1] * 10 + [1])[0], 1)
        values = [Fraction(index % 5 - 2, 3) for index in range(40)]
        self.assertEqual(evaluate._sign_flip_test(values), evaluate._sign_flip_test(values))

    def test_minimum_states_and_verdicts(self):
        self.assertEqual(evaluate._min_states(Fraction(1, 20)), 6)
        self.assertEqual(evaluate._min_states(Fraction(1, 60)), 7)

        def verdict(m, level, test="sign"):
            by_state = {f"s{i}": [(f"s{i}", "gold")] for i in range(m)}
            rrf = {pair[0]: Fraction(0) for pair in by_state.values()}
            convex = {pair[0]: Fraction(1) for pair in by_state.values()}
            return evaluate._metric(by_state, rrf, convex, test, level)

        self.assertEqual(verdict(5, Fraction(1, 20))["verdict"], "undecidable")
        six = verdict(6, Fraction(1, 20))
        self.assertEqual((six["verdict"], six["p_value"], six["states_convex_better"]), ("convex_better", 0.03125, 6))
        self.assertEqual(verdict(6, Fraction(1, 60))["verdict"], "undecidable")
        self.assertEqual(verdict(7, Fraction(1, 60))["verdict"], "convex_better")
        self.assertEqual(verdict(7, Fraction(1, 60), "sign_flip")["verdict"], "convex_better")

    def test_sign_test_direction_follows_state_counts(self):
        # One state gains three hits, two states lose one each: the sum favours convex, the states do not.
        by_state = {"a": [("a", 1), ("a", 2), ("a", 3)], "b": [("b", 1)], "c": [("c", 1)]}
        rrf = {pair: Fraction(0) for pairs in by_state.values() for pair in pairs}
        convex = dict(rrf)
        for pair in by_state["a"]:
            convex[pair] = Fraction(1)
        rrf[("b", 1)] = rrf[("c", 1)] = Fraction(1)
        block = evaluate._metric(by_state, rrf, convex, "sign", Fraction(1))
        self.assertEqual((block["states_convex_better"], block["states_rrf_better"]), (1, 2))
        self.assertEqual(block["verdict"], "rrf_better")


SECRET = "zebra7781"
CATALOG = [
    {"name": "calendar.list", "description": "List calendar meetings by date.",
     "examples": ["find tomorrow's meetings"], "body": "Calendar body that mentions meetings and schedules."},
    {"name": "orders.lookup", "description": "Check purchase orders and stock."},
    {"name": "invoice.refund", "description": "Review billing and refunds."},
    {"name": "vault-recall", "description": "Search vault notes and find evidence.",
     "examples": ["find vault evidence"]},
] + [{"name": f"tool-{index:02d}", "description": f"Synthetic helper {index} for {topic}."}
     for index, topic in zip(range(26), itertools.cycle(["shipping", "meetings", "orders", "notes", "billing"]))]
LABELS = [
    {"query": f"find tomorrow morning meetings {SECRET}", "gold": "calendar.list"},
    {"query": f"look up tomorrow morning meetings {SECRET} please", "gold": "calendar.list"},
    {"query": f"find tomorrow morning meetings {SECRET}", "gold": "tool-01"},
    {"query": f"search purchase orders {SECRET}", "gold": "orders.lookup"},
    {"query": f"find vault notes evidence {SECRET}", "gold": "vault-recall"},
    {"query": f"orders stock tomorrow {SECRET}", "gold": "orders.lookup"},
    {"query": f"use orders.lookup for stock {SECRET}", "gold": "orders.lookup"},
    {"query": f"find the missing tool {SECRET}", "gold": "missing.tool"},
    {"query": f"태깅 배송 {SECRET}", "gold": "tool-00"},
]


def _vector(text):
    data = b"".join(hashlib.sha256(f"{text}\0{j}".encode("utf-8")).digest() for j in range(32))
    return [(byte - 127.5) / 127.5 for byte in data]


class CompareFusionTests(_Isolated):
    settings = {"catalog": CATALOG, "labels": {"shipping": "Delivery status", "billing": "Billing"},
                "fusion": "convex", "fusion_alpha": 0.3}

    def setUp(self):
        super().setUp()
        self.config.write_text(json.dumps(self.settings, ensure_ascii=False), encoding="utf-8")
        self.labels = self.root / "labels.json"
        self.labels.write_text(json.dumps(LABELS, ensure_ascii=False), encoding="utf-8")
        self.bodies = []
        self.reranked = []

    def exchange(self, host, path, key, body, deadline):
        self.bodies.append(body.decode("utf-8"))
        data = json.loads(body)
        if data["model"] == EMBED:
            return {"model": EMBED, "object": "list", "usage": {"prompt_tokens": 1, "total_tokens": 1},
                    "data": [{"index": i, "embedding": _vector(text)} for i, text in enumerate(data["input"])]}
        if data["model"] == RERANK:
            self.reranked.append([json.loads(doc)["name"] for doc in data["documents"]])
            return {"model": RERANK, "object": "list", "usage": {"prompt_tokens": 1, "total_tokens": 1},
                    "data": [{"index": i, "relevance_score": 1.0 - i / 100} for i in range(len(data["documents"]))]}
        probabilities = {"answer": 0.01, "write": 0.01, "code": 0.01, "needs_tool": 0.96, "clarify": 0.01}
        return {"model": data["model"], "usage": {"input_tokens": 1, "output_tokens": 1},
                "answers": {"task": {"type": "choice", "choice": "needs_tool", "confidence": 0.96,
                                     "probabilities": probabilities}}}

    def compare(self, *extra, live=False):
        argv = ["--compare-fusion", str(self.labels), *extra] + (["--live"] if live else [])
        if live:
            with patch.object(providers, "_exchange", side_effect=self.exchange), \
                    patch.dict(os.environ, {"BIZROUTER_API_KEY": "offline-unit-credential"}):
                code, out = self.run_main(argv)
        else:
            code, out = self.run_main(argv)
        self.assertNotIn(SECRET, out)
        return code, json.loads(out)

    def test_offline_lists_the_plan_and_sends_nothing(self):
        code, report = self.compare()
        self.assertEqual(code, 1)
        self.assertFalse(report["completed"])
        self.wire.assert_not_called()
        self.assertFalse(self.state.exists())
        self.assertEqual(report["labels"], {
            "rows": 9, "included": 6, "included_by_route": {"tool_search": 5, "decision_first": 1},
            "excluded": {"gold_not_in_catalog": 1, "names_tool_or_asks_rerank": 1, "no_tool_search": 1},
            "duplicate_pairs_removed": 1, "pairs": 5, "states": 4})
        plan = report["live_plan"]
        self.assertEqual((plan["document_requests"], plan["query_requests"], plan["labelled_queries_sent"]),
                         (3, 4, 0))
        self.assertEqual(len(plan["documents"]), 30)
        self.assertIn("Local intent descriptors: calendar or meetings, find tools or information, morning, tomorrow",
                      plan["query_states"])
        self.assertEqual(report["live_requests"], {"document_requests": 0, "query_requests": 0})

    def test_live_without_key_sends_nothing(self):
        code, out = self.run_main(["--compare-fusion", str(self.labels), "--live"])
        report = json.loads(out)
        self.assertEqual((code, report["error"], report["completed"]), (1, "missing_api_key", False))
        self.wire.assert_not_called()

    def test_live_fills_the_cache_then_offline_repeats_it(self):
        code, live = self.compare(live=True)
        self.assertEqual(code, 0, live)
        self.assertEqual(live["live_requests"], {"document_requests": 3, "query_requests": 4})
        self.assertEqual(len(self.bodies), 7)
        for body in self.bodies:
            self.assertNotIn(SECRET, body)
            self.assertNotIn("Calendar body", body)
        queries = [json.loads(body)["input"] for body in self.bodies if '"input_type":"query"' in body]
        self.assertEqual(len(queries), 4)
        self.assertTrue(all(len(batch) == 1 and batch[0].startswith("Local intent descriptors: ")
                            for batch in queries))
        self.assertTrue(live["completed"])
        self.assertEqual(len(live["results"]), 1)
        result = live["results"][0]
        self.assertEqual(result["alpha"], 0.3)
        for metric in ("gold_in_rerank_pool", "reciprocal_rank"):
            self.assertIn(result[metric]["verdict"], ("undecidable", "convex_better", "rrf_better"))
            self.assertEqual(result[metric]["verdict"], "undecidable")  # four states can never decide
        self.assertEqual(live["min_states_that_differ"], 6)

        code, offline = self.compare()
        self.assertEqual(code, 0)
        self.wire.assert_not_called()
        for key in ("labels", "results", "notes", "settings"):
            self.assertEqual(offline[key], live[key])
        self.assertEqual(offline["live_requests"], {"document_requests": 0, "query_requests": 0})

        connection = sqlite3.connect(self.state / "vectors.sqlite3")
        try:
            stored = dict(connection.execute("SELECT digest, value FROM vectors").fetchall())
        finally:
            connection.close()
        state = "Local intent descriptors: find tools or information, orders or stock"
        self.assertEqual(json.loads(stored[evaluate._query_digest(state)]), _vector(state))

        code, three = self.compare("--alphas", "0.2,0.5,0.8")
        self.assertEqual(code, 0)
        self.assertEqual([row["alpha"] for row in three["results"]], [0.2, 0.5, 0.8])
        self.assertEqual((three["level_per_alpha"], three["min_states_that_differ"]), (0.016667, 7))

    def test_rerank_pool_mirrors_the_hook(self):
        code, _ = self.compare(live=True)
        self.assertEqual(code, 0)
        for fusion, alpha in (("convex", 0.3), ("convex", 0.8), ("rrf", 0.5)):
            settings = dict(self.settings, fusion=fusion, fusion_alpha=alpha)
            self.config.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
            context = evaluate._routing_context(settings)
            digests = evaluate._document_digests(context)
            cached = evaluate._read_cached_vectors(digests)
            documents = [cached[digest] for digest in digests]
            for label in LABELS[:6]:
                item = inputs.prepare(label["query"])
                self.reranked.clear()
                with patch.object(providers, "_exchange", side_effect=self.exchange), \
                        patch.dict(os.environ, {"BIZROUTER_API_KEY": "offline-unit-credential"}):
                    outcome = router.route(label["query"])
                self.assertFalse(outcome.failed, outcome.message)
                pool = evaluate._rerank_pool(item, context, _vector(item.state), documents, fusion, alpha)
                self.assertEqual(len(pool), 25)
                self.assertEqual(pool, self.reranked[-1], (fusion, alpha, label["gold"]))

    def test_query_vector_cache_follows_the_hook_retention(self):
        self.assertEqual(evaluate._read_cached_vectors(["a"]), {})
        self.assertFalse(self.state.exists())
        self.assertTrue(evaluate._store_query_vectors([("a", [0.5] * 1024)]))
        connection = sqlite3.connect(self.state / "vectors.sqlite3")
        try:
            with connection:
                connection.execute("INSERT INTO vectors(digest, value, touched) VALUES (?, ?, ?)",
                                   ("old", json.dumps([0.25] * 1024), 1))
        finally:
            connection.close()
        self.assertEqual(set(evaluate._read_cached_vectors(["a", "old"])), {"a", "old"})
        self.assertTrue(evaluate._store_query_vectors([("b", [0.75] * 1024)]))
        found = evaluate._read_cached_vectors(["a", "b", "old"])
        self.assertEqual(set(found), {"a", "b"})
        self.assertEqual(found["b"], [0.75] * 1024)

    def test_invalid_input_never_quotes_a_query(self):
        self.labels.write_text(json.dumps([{"query": SECRET, "gold": 5}]), encoding="utf-8")
        code, report = self.compare()
        self.assertEqual(code, 2)
        self.assertIn("label 0", report["error"])
        self.labels.write_text(json.dumps([{"query": SECRET, "gold": "x", "extra": 1}]), encoding="utf-8")
        self.assertEqual(self.compare()[0], 2)
        self.config.write_text(json.dumps({"catalog": "not a list"}), encoding="utf-8")
        self.labels.write_text(json.dumps(LABELS), encoding="utf-8")
        code, report = self.compare()
        self.assertEqual(code, 2)
        self.assertIn("settings", report["error"])

    def test_argument_combinations(self):
        for argv in (["--alphas", "0.5"],
                     ["--compare-fusion", str(self.labels), "--telemetry", "script"],
                     ["--compare-fusion", str(self.labels), "--alphas", "0.1,0.2,0.3,0.4"],
                     ["--compare-fusion", str(self.labels), "--alphas", "1.5"],
                     ["--compare-fusion", str(self.labels), "--alphas", "nan"]):
            with self.assertRaises(SystemExit, msg=argv), redirect_stderr(io.StringIO()):
                evaluate.main(argv)
        self.assertEqual(evaluate._parse_alphas("0.5,0.5,0.2"), (0.5, 0.2))
        self.wire.assert_not_called()


if __name__ == "__main__":
    unittest.main()
