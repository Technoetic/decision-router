"""Offline score-stratified risk shift does not certify transfer."""
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

from decision_router import providers, score_shift

ROOT = Path(__file__).resolve().parents[1]


def rec(score, count, labeled=0, errors=0):
    return {"score": score, "count": count, "labeled": labeled, "errors": errors}


def sample(source, target, edges=None):
    return {"bin_edges": [0, 0.5, 1] if edges is None else edges, "source": source, "target": target}


class ScoreShiftTest(unittest.TestCase):
    def test_cli_authored_illustration_is_deterministic_offline(self):
        fixture = ROOT / "eval" / "score-shift.example.json"
        def run():
            out = io.StringIO()
            with redirect_stdout(out), patch.object(providers, "_exchange", side_effect=AssertionError("offline")):
                self.assertEqual(score_shift.main([str(fixture)]), 0)
            return json.loads(out.getvalue())
        report = run()
        self.assertEqual(report, run())
        self.assertEqual(report["schema"], "avdr.score-shift/1")
        self.assertEqual(report["source"]["direct_error_rate"], 0.048)
        self.assertEqual(report["reweighted_target_point_risk"], 0.272)
        self.assertEqual(report["supported_target_subset_point_risk"], 0.272)
        self.assertEqual(report["target_support"]["coverage"], 1.0)
        self.assertEqual(report["histogram_total_variation"], 0.8)
        self.assertIsNone(report["direct_target_error_rate"])
        self.assertIsNone(report["protocol"]["uncertainty_bound"])
        self.assertFalse(report["certified"])
        self.assertEqual(report["threshold_application"], "none")
        self.assertEqual(report["protocol"]["conditional_error_invariance"], "not_established")

    def test_same_histogram_can_hide_conditional_risk_change(self):
        fixture = ROOT / "eval" / "score-shift-conditional.example.json"
        observed = score_shift.report(json.loads(fixture.read_text(encoding="utf-8")))
        self.assertEqual(observed["histogram_total_variation"], 0.0)
        self.assertEqual(observed["reweighted_target_point_risk"], 0.048)
        self.assertEqual(observed["direct_target_error_rate"], 0.15)
        self.assertAlmostEqual(observed["direct_target_minus_reweighted_point_risk"], 0.102)
        self.assertAlmostEqual(observed["strata"][0]["direct_target_minus_source_error_rate"], 0.3)
        self.assertAlmostEqual(observed["strata"][1]["direct_target_minus_source_error_rate"], 0.08)
        self.assertTrue(observed["source_supported_bin_monotonicity"]["nonincreasing_error_with_strength"])
        self.assertFalse(observed["certified"])

    def test_unseen_sparse_missing_labels_missing_score_and_coverage(self):
        data = sample(
            [rec(.1, 20, 20, 2), rec(.3, 2, 2, 0), rec(.5, 20),
             rec(.7, 20, 19, 1), rec(None, 10, 10, 2)],
            [rec(.1, 10), rec(.3, 10), rec(.5, 10), rec(.7, 10), rec(.9, 10), rec(None, 10)],
            [0, .2, .4, .6, .8, 1],
        )
        result = score_shift.report(data)
        self.assertIsNone(result["reweighted_target_point_risk"])
        self.assertEqual(result["supported_target_subset_point_risk"], .1)
        self.assertEqual(result["target_support"], {
            "supported_count": 10, "total_count": 60, "coverage": 1 / 6, "unsupported_count": 50,
            "shortfalls": {"sparse_source_labels": 10, "missing_source_labels": 10,
                           "partial_source_labels": 10, "unseen_source_stratum": 10,
                           "missing_target_score": 10}, "status": "incomplete",
        })
        self.assertEqual(result["missing_score"]["target"]["count"], 10)
        self.assertEqual(result["missing_score"]["source"]["count"], 10)
        self.assertIsNone(result["source_supported_bin_monotonicity"]["nonincreasing_error_with_strength"])
        self.assertIsNone(result["direct_target_error_rate"])

    def test_partially_labeled_target_is_not_population_risk(self):
        result = score_shift.report(sample([rec(.1, 50, 50, 5)], [rec(.1, 50, 2, 1)]))
        self.assertEqual(result["reweighted_target_point_risk"], .1)
        self.assertEqual(result["target"]["label_coverage"], .04)
        self.assertEqual(result["target"]["labeled_subset_error_rate"], .5)
        self.assertIsNone(result["direct_target_error_rate"])
        self.assertIsNone(result["direct_target_minus_reweighted_point_risk"])

    def test_direct_risk_can_be_observed_even_when_no_score_support(self):
        result = score_shift.report(sample([], [rec(.1, 5, 5, 1), rec(None, 5, 5, 2)]))
        self.assertIsNone(result["reweighted_target_point_risk"])
        self.assertIsNone(result["supported_target_subset_point_risk"])
        self.assertEqual(result["direct_target_error_rate"], .3)
        self.assertEqual(result["target_support"]["unsupported_count"], 10)
        self.assertIsNone(result["histogram_total_variation"])

    def test_empty_and_no_source_labels_are_never_zero_risk(self):
        empty = score_shift.report(sample([], []))
        self.assertEqual(empty["target_support"]["status"], "no_target_rows")
        self.assertIsNone(empty["target_support"]["coverage"])
        self.assertIsNone(empty["direct_target_error_rate"])
        unlabeled = score_shift.report(sample([rec(.1, 100)], [rec(.1, 100)]))
        self.assertIsNone(unlabeled["reweighted_target_point_risk"])
        self.assertEqual(unlabeled["target_support"]["shortfalls"], {"missing_source_labels": 100})

    def test_fixed_edge_convention_zero_one_and_observed_nonmonotone(self):
        result = score_shift.report(sample(
            [rec(0, 20, 20, 1), rec(.5, 20, 20, 2), rec(1, 20, 20, 4)],
            [rec(0, 2), rec(.5, 2), rec(1, 2)],
        ))
        a, b = result["strata"]
        self.assertEqual((a["target"]["count"], b["target"]["count"]), (2, 4))
        self.assertEqual((a["right_inclusive"], b["right_inclusive"]), (False, True))
        self.assertFalse(result["source_supported_bin_monotonicity"]["nonincreasing_error_with_strength"])
        self.assertFalse(result["certified"])
        self.assertEqual(result["reweighted_target_point_risk"], 7 / 60)

    def test_unsupported_source_bin_with_zero_target_mass_is_not_shortfall(self):
        result = score_shift.report(sample([rec(.1, 20, 20, 0)], [rec(.1, 10)]))
        self.assertEqual(result["target_support"]["status"], "complete")
        self.assertEqual(result["target_support"]["shortfalls"], {})
        self.assertEqual(result["reweighted_target_point_risk"], 0)
        self.assertFalse(result["certified"])

    def test_reject_invalid_shapes_counts_and_nonfinite(self):
        for row in (
            rec(True, 20, 20), rec(float("nan"), 20, 20), rec(float("inf"), 20, 20),
            rec(-.01, 20, 20), rec(1.01, 20, 20), rec(.1, True, 0), rec(.1, 0),
            rec(.1, 20, True), rec(.1, 20, 0, True), rec(.1, 20, 21),
            rec(.1, 20, 0, 1), rec(.1, 20, -1), rec(.1, 20, 20, -1),
            rec(.1, 20.0, 20), rec(.1, 1_000_000_001), {"score": .1},
        ):
            with self.subTest(row=row), self.assertRaises(ValueError):
                score_shift.report(sample([row], []))
        for edges in ([0, 1, 1], [0, .7, .6, 1], [0, True], [0, .5], [.1, 1], [0, float("nan"), 1]):
            with self.subTest(edges=edges), self.assertRaises(ValueError):
                score_shift.report(sample([], [], edges))
        with self.assertRaises(ValueError):
            score_shift.report(sample([rec(.1, 1_000_000_000), rec(.1, 1)], []))
        with self.assertRaises(ValueError):
            score_shift.report(sample([], []), min_source_labels=True)
        with self.assertRaises(ValueError):
            score_shift.report(sample([], []), min_source_labels=0)

    def test_cli_rejects_duplicate_keys_and_nonfinite_constants(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "data.json"
            for raw in ('{"bin_edges":[0,1],"source":[],"source":[],"target":[]}',
                        '{"bin_edges":[0,NaN,1],"source":[],"target":[]}'):
                p.write_text(raw, encoding="utf-8")
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
                    score_shift.main([str(p)])
                self.assertEqual(cm.exception.code, 2)

    def test_count_records_and_split_counts_equivalent(self):
        a = sample([rec(.1, 30, 30, 3)], [rec(.1, 30, 30, 5)])
        b = copy.deepcopy(a)
        b["source"] = [rec(.1, 10, 10, 1), rec(.1, 20, 20, 2)]
        b["target"] = [rec(.1, 10, 10, 2), rec(.1, 20, 20, 3)]
        self.assertEqual(score_shift.report(a), score_shift.report(b))

    def test_subprocess_public_module_can_run_without_state_or_provider(self):
        result = subprocess.run([sys.executable, "-B", "-m", "decision_router.score_shift",
                                 str(ROOT / "eval" / "score-shift.example.json")],
                                cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["reweighted_target_point_risk"], .272)


if __name__ == "__main__":
    unittest.main()
