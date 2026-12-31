"""Time scheduling and fixed, equal-probability samples must remain separate."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from math import comb
from pathlib import Path
import tempfile
import unittest

from decision_router import active_eval as active


def run(doc, *args, invalid=False):
    with tempfile.TemporaryDirectory() as tmp, redirect_stdout(StringIO()) as out, \
            redirect_stderr(StringIO()) as err:
        path = Path(tmp, "sample.json")
        path.write_text(json.dumps(doc), encoding="utf-8")
        if invalid:
            with unittest.TestCase().assertRaises(SystemExit) as info:
                active.main([str(path), *args])
            assert info.exception.code == 2 and not out.getvalue() and tmp not in err.getvalue()
            return
        assert active.main([str(path), *args]) == 0
        return json.loads(out.getvalue())


def audit(size, n, errors):
    return active.fixed_uniform_audit(design=active.UNIFORM_DESIGN, pool_size=size,
                                      sampled_count=n, observed_errors=errors)["upper_error_count_95"]


class ReviewTests(unittest.TestCase):
    def test_minutes_and_count_are_different(self):
        pool = [{"id": str(i), "score": 0.5, "review_minutes": 9} for i in range(5)]
        sample = active.select_labeling_batch(pool, budget=2)
        self.assertEqual(len(sample["selected"]), 2)
        self.assertAlmostEqual(sample["selected"][0]["draw_prob"], 0.2)
        plan = run({"pool": pool}, "--minute-budget", "10", "--budget", "2")
        self.assertEqual(plan["planned_minutes"], 9)
        self.assertEqual(plan["remaining_minutes"], 1)
        self.assertEqual(plan["deferred"], {"insufficient_minutes": 4, "count_limit": 0})
        self.assertEqual(len(plan["selected"]), 1)
        self.assertNotIn("draw_prob", plan["selected"][0])
        self.assertFalse(plan["eligible_for_lure"])
        self.assertEqual(plan, active.select_labeling_batch(pool, budget=2, minute_budget=10))
        run(dict(plan, sampled_losses=[1], draw_probs=[0.2]), "--mode", "estimate", invalid=True)
        run(plan, "--mode", "audit", invalid=True)

    def test_skip_unaffordable_work_fit_boundary_and_count(self):
        pool = [{"id": str(i), "score": 0.4, "review_minutes": x}
                for i, x in enumerate((11, 7, 3))]
        out = run({"pool": pool}, "--minute-budget", "10")
        self.assertEqual(out["planned_minutes"], 10)
        self.assertEqual({r["id"] for r in out["selected"]}, {"1", "2"})
        out = active.select_labeling_batch(pool, budget=1, minute_budget=99)
        self.assertEqual(out["deferred"]["count_limit"], 2)
        out = active.select_labeling_batch(pool, budget=1, minute_budget=2)
        self.assertEqual(out["selected"], [])
        self.assertEqual(out["remaining_minutes"], 2)

    def test_no_hidden_inverse_duration_priority(self):
        pool = [{"id": str(i), "score": 0.6, "review_minutes": t} for i, t in enumerate([1, 9])]
        first = set()
        for seed in range(32):
            a = active.select_labeling_batch(pool, seed=seed, budget=1, minute_budget=10)
            b = active.select_labeling_batch([dict(r, review_minutes=1) for r in pool],
                                             seed=seed, budget=1, minute_budget=10)
            self.assertEqual(a["selected"][0]["id"], b["selected"][0]["id"])
            first.add(a["selected"][0]["id"])
        self.assertEqual(first, {"0", "1"})

    def test_invalid_cost_and_precision(self):
        row = {"id": "a", "score": 0.5}
        for bad in (0, -1, True, 0.5, "2", None):
            with self.assertRaises(ValueError):
                active.select_labeling_batch([dict(row, review_minutes=bad)], budget=1, minute_budget=5)
            if bad is not None:
                with self.assertRaises(ValueError):
                    active.select_labeling_batch([dict(row, review_minutes=1)], budget=1, minute_budget=bad)
        with self.assertRaises(ValueError):
            active.select_labeling_batch([row], budget=1, minute_budget=2)
        out = active.select_labeling_batch([dict(row, id=i) for i in "abc"], budget=1)
        self.assertEqual(out["selected"][0]["draw_prob"], 1 / 3)

    def test_very_small_draw_probabilities_are_finite_or_fail_cleanly(self):
        doc = dict(sampled_losses=[1], draw_probs=[1e-180], pool_size=2)
        result = run(doc, "--mode", "estimate")
        self.assertEqual(result["effective_sample_size"], 1)
        self.assertGreater(result["lure_risk"], 1e179)
        run(dict(doc, draw_probs=[1e-310]), "--mode", "estimate", invalid=True)
        with self.assertRaises(ValueError):
            active.lure_risk_estimate([1], [1e-310], 2)

    def test_uniform_with_weights_is_not_simple_random_sampling(self):
        out = active.acquisition_proposals([dict(id=x, group=x, score=0.8) for x in "AB"],
                                           strategy="uniform", group_weights={"A": 1, "B": 9})
        self.assertAlmostEqual(out[0]["proposal_prob"], 0.14)
        self.assertAlmostEqual(out[1]["proposal_prob"], 0.86)


class FixedAuditTests(unittest.TestCase):
    def test_zero_errors_is_not_zero_upper_bound(self):
        self.assertEqual(audit(100, 20, 0), 12)
        self.assertGreater(20 * comb(88, 20), comb(100, 20))
        self.assertLess(20 * comb(87, 20), comb(100, 20))
        self.assertEqual(audit(100, 20, 20), 100)
        self.assertEqual(audit(100, 100, 13), 13)
        self.assertEqual(audit(20, 1, 0), 19)  # P=0.05 exactly

    def test_exhaustive_small_populations_against_direct_inversion(self):
        for size in range(1, 16):
            for n in range(1, size + 1):
                upper = [audit(size, n, x) for x in range(n + 1)]
                total = comb(size, n)
                for k in range(size + 1):
                    weights = [comb(k, x) * comb(size - k, n - x) for x in range(n + 1)]
                    misses = sum(w for w, u in zip(weights, upper) if u < k)
                    self.assertLessEqual(20 * misses, total)
                    for x, w in enumerate(weights):
                        if w:
                            self.assertEqual(upper[x] >= k, 20 * sum(weights[:x+1]) >= total)

    def test_requires_explicit_design_and_valid_counts(self):
        doc = dict(design=active.UNIFORM_DESIGN, pool_size=100, sampled_count=20, observed_errors=0)
        self.assertEqual(run(doc, "--mode", "audit")["upper_error_count_95"], 12)
        for change in (dict(design="uniform"), dict(group_weights={}), dict(draw_probs=[]),
                       dict(minute_budget=2), dict(sampled_count=0), dict(observed_errors=True),
                       dict(pool_size=19), dict(pool_size=50001), dict(observed_errors=-1),
                       dict(observed_errors=21), dict(sampled_count=20.0)):
            run(dict(doc, **change), "--mode", "audit", invalid=True)
        for option in ("--minute-budget", "--budget", "--seed"):
            run(doc, "--mode", "audit", option, "1", invalid=True)

    def test_bundled_cli_examples(self):
        from decision_router import calibration_audit, catalog_audit

        root = Path(__file__).resolve().parents[1] / "docs" / "examples" / "review"

        def invoke(module, name, *args):
            with redirect_stdout(StringIO()) as stream:
                self.assertEqual(module.main([str(root / name), *args]), 0)
            return json.loads(stream.getvalue())

        first = invoke(catalog_audit, "inventory.json", "--k", "1")
        self.assertEqual(first["coverage"]["complete_at_k"], 0)
        with tempfile.TemporaryDirectory() as tmp:
            second = invoke(catalog_audit, "inventory.json", "--k", "2",
                            "--write-catalog", str(Path(tmp, "reviewed.json")))
            self.assertEqual(second["coverage"]["complete_at_k"], 1)
        plan = invoke(active, "review.json", "--budget", "2", "--minute-budget", "10", "--seed", "7")
        self.assertEqual((plan["planned_minutes"], plan["remaining_minutes"]), (9, 1))
        audit = invoke(active, "audit.json", "--mode", "audit")
        self.assertEqual(audit["upper_error_count_95"], 12)
        report = invoke(calibration_audit, "holdout.json", "--min-count", "2", "--bins", "10")
        self.assertEqual([x["accuracy_minus_confidence"] for x in report["groups"]], [0.25, -0.25])
