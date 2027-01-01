"""Exact replay and finite-family coverage for the offline review-evidence CLI."""
import copy
from fractions import Fraction
import json
from math import comb
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from decision_router import active_eval as active, review_evidence as evidence


def spec(kind="uniform"):
    result = {
        "schema": evidence.SPEC_SCHEMA,
        "kind": kind,
        "selection": {"budget": 3, "strategy": "uniform", "seed": 42},
        "pool": [
            {"id": f"opaque-{i}", "score": 0.95 if i < 8 else 0.05,
             "group": "a" if i < 8 else "b"}
            for i in range(10)
        ],
    }
    if kind == "uniform":
        result["looks"] = [1, 3]
    else:
        result["selection"]["strategy"] = "expected_error"
    return result


def labels(plan, losses):
    return {
        "schema": evidence.LABEL_SCHEMA,
        "plan_sha256": plan["plan_sha256"],
        "rows": [{"id": row["id"], "loss": loss} for row, loss in zip(plan["selected"], losses)],
    }


def check(source, plan, observations):
    return evidence.verify(source, plan, observations, expected_plan_sha256=plan["plan_sha256"])


class ReplayTests(unittest.TestCase):
    def test_weighted_sample_exact_replay_estimate_and_reordering(self):
        source = spec("lure")
        plan = evidence.make_plan(source)
        expected = active.select_labeling_batch(source["pool"], **source["selection"])
        self.assertEqual(
            plan["selected"],
            [{"id": row["id"], "draw_prob": row["draw_prob"]} for row in expected["selected"]],
        )
        observations = labels(plan, [1, 0, 0])
        observations["rows"].reverse()
        report = check(source, plan, observations)
        self.assertTrue(report["replay_verified"])
        for claim in ("precommitment_verified", "randomness_verified", "label_truth_verified"):
            self.assertFalse(report[claim])
        self.assertEqual(report["estimate"], active.lure_risk_estimate(
            [1, 0, 0], [row["draw_prob"] for row in expected["selected"]], 10))
        self.assertAlmostEqual(report["estimate"]["lure_risk"], 0.14198937)
        self.assertNotIn("opaque-", json.dumps(report))
        self.assertEqual(plan, evidence.make_plan(source))

    def test_uniform_prefix_uses_all_planned_looks(self):
        source = spec()
        plan = evidence.make_plan(source)
        first = check(source, plan, labels(plan, [0]))
        following = check(source, plan, labels(plan, [0, 1, 0]))
        self.assertEqual(first["uniform_audit"]["per_look_alpha"], {"numerator": 1, "denominator": 40})
        self.assertEqual(len(first["uniform_audit"]["completed_looks"]), 1)
        self.assertEqual(len(following["uniform_audit"]["completed_looks"]), 2)
        self.assertEqual(following["uniform_audit"]["completed_looks"][0],
                         first["uniform_audit"]["completed_looks"][0])
        self.assertEqual(following["uniform_audit"]["completed_looks"][-1]["observed_errors"], 1)
        self.assertNotIn("estimate", first)
        self.assertNotIn("opaque-", json.dumps(following))
        self.assertEqual(plan["algorithm"], "sha256-counter-rejection-swap/1")
        self.assertEqual([row["draw_prob"] for row in plan["selected"]], [1/10, 1/9, 1/8])

    def test_integer_rejection_discards_incomplete_residue_interval(self):
        source = spec()
        source["pool"] = source["pool"][:3]
        class Block:
            def __init__(self, value):
                self.value = value
            def digest(self):
                return self.value.to_bytes(8, "big") + bytes(24)
        # At n=3, 2**64-1 is the one incomplete residue; it must be
        # discarded rather than mapped to position zero.
        with patch.object(evidence.hashlib, "sha256",
                          side_effect=[Block(2**64-1), Block(2), Block(0), Block(0)]) as fake:
            selected = evidence._uniform_selection(source)
        self.assertEqual(fake.call_count, 4)
        self.assertEqual([row["id"] for row in selected], ["opaque-2", "opaque-0", "opaque-1"])
        self.assertEqual([row["draw_prob"] for row in selected], [1/3, 1/2, 1.0])

    def test_tampered_receipts_and_inputs_fail(self):
        source = spec("lure")
        plan = evidence.make_plan(source)
        observations = labels(plan, [1, 0, 0])
        alterations = (
            lambda x: x["selected"][0].update(draw_prob=0.1),
            lambda x: x["selected"].reverse(),
            lambda x: x["selected"][0].update(id=x["selected"][1]["id"]),
            lambda x: x.update(budget=True),
            lambda x: x.update(mode="schedule"),
            lambda x: x["selected"][0].update(draw_prob=True),
        )
        for mutate in alterations:
            changed = copy.deepcopy(plan)
            mutate(changed)
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                check(source, changed, observations)
        for mutate in (
            lambda x: x["pool"].reverse(),
            lambda x: x["selection"].update(seed=41),
            lambda x: x["selection"].update(budget=4),
            lambda x: x["pool"][0].update(score=0.92),
        ):
            changed = copy.deepcopy(source)
            mutate(changed)
            with self.assertRaises(ValueError):
                check(changed, plan, observations)
        with self.assertRaises(ValueError):
            evidence.verify(source, plan, observations, expected_plan_sha256="0"*64)

    def test_missing_duplicate_extra_and_cherry_picked_labels_fail(self):
        source = spec()
        plan = evidence.make_plan(source)
        correct = labels(plan, [0, 1, 0])
        invalid = [labels(plan, [0, 1]), labels(plan, []),
                   dict(correct, plan_sha256="0"*64)]
        duplicate = copy.deepcopy(correct)
        duplicate["rows"][1] = duplicate["rows"][0].copy()
        invalid.append(duplicate)
        extra = copy.deepcopy(correct)
        extra["rows"].append({"id": "unselected", "loss": 0})
        invalid.append(extra)
        outside_prefix = labels(plan, [0])
        outside_prefix["rows"][0]["id"] = plan["selected"][1]["id"]
        invalid.append(outside_prefix)
        invalid += [labels(plan, [x, 1, 0]) for x in (True, 1.0, -1, 2, 0.25, "0")]
        for observations in invalid:
            with self.assertRaises(ValueError):
                check(source, plan, observations)
        weighted = spec("lure")
        wplan = evidence.make_plan(weighted)
        with self.assertRaises(ValueError):
            check(weighted, wplan, labels(wplan, [0, 1]))
        with self.assertRaises(ValueError):
            check(weighted, wplan, labels(wplan, [0, float("nan"), 1]))

    def test_invalid_or_time_capped_design_fails(self):
        source = spec()
        for looks in ([3, 1], [1, 1, 3], [0, 3], [True, 3], [1, 2], [], "3"):
            with self.assertRaises(ValueError):
                evidence.make_plan(dict(source, looks=looks))
        for extra in ({"group_weights": {"a": 1, "b": 1}}, {"group_weights": None},
                      {"minute_budget": 3}, {"strategy": "boundary"},
                      {"explore_floor": 0.5}, {"threshold": 0.5},
                      {"budget": True}, {"seed": True}):
            with self.assertRaises(ValueError):
                evidence.make_plan(dict(source, selection=dict(source["selection"], **extra)))
        with self.assertRaises(ValueError):
            evidence.make_plan(dict(spec("lure"), looks=[3]))
        with self.assertRaises(ValueError):
            evidence.make_plan(dict(source, schema="avdr.review-plan/1"))
        with self.assertRaises(ValueError):
            evidence.make_plan(dict(source, pool=source["pool"]+[source["pool"][0]]))
        with self.assertRaises(ValueError):
            evidence.make_plan(dict(source, pool=[dict(row, text="not allowed") for row in source["pool"]]))
        with self.assertRaises(ValueError):
            evidence.make_plan(dict(source, pool=[dict(source["pool"][0], id="sk-"+"A"*32),
                                                   *source["pool"][1:]]))

    def test_canonical_digest_bound_and_changed_schedule_refused(self):
        source = spec()
        plan = evidence.make_plan(source)
        changed = dict(source, looks=[2, 3])
        changed_plan = evidence.make_plan(changed)
        self.assertNotEqual(plan["plan_sha256"], changed_plan["plan_sha256"])
        with self.assertRaises(ValueError):
            evidence.verify(changed, changed_plan, labels(changed_plan, [0, 0]),
                            expected_plan_sha256=plan["plan_sha256"])
        self.assertEqual(evidence.make_plan(dict(reversed(list(source.items())))), plan)

    def test_weighted_group_uses_existing_acquisition_and_lure(self):
        source = spec("lure")
        source["selection"].update(strategy="uniform", group_weights={"a": 1, "b": 4})
        plan = evidence.make_plan(source)
        actual = check(source, plan, labels(plan, [0.2, 0.5, 1.0]))
        self.assertEqual(actual["estimate"], active.lure_risk_estimate(
            [0.2, 0.5, 1.0], [r["draw_prob"] for r in plan["selected"]], len(source["pool"])))


class ExactFamilyTests(unittest.TestCase):
    def test_exhaustive_small_population_tail_inversion(self):
        for size in range(1, 13):
            for n in range(1, size+1):
                for denominator in (20, 40, 100):
                    for errors in range(n+1):
                        possible = []
                        for truth in range(errors, size-n+errors+1):
                            count = sum(comb(truth, j)*comb(size-truth, n-j)
                                        for j in range(errors+1))
                            if denominator*count >= comb(size, n):
                                possible.append(truth)
                        self.assertEqual(max(possible), active.uniform_error_upper_count(
                            size, n, errors, alpha_denominator=denominator))
        # A census never has sampling uncertainty.
        self.assertEqual(active.uniform_error_upper_count(13, 13, 7, alpha_denominator=100), 7)
        # Equality remains accepted; the 95% bound is unchanged.
        self.assertEqual(active.uniform_error_upper_count(20, 1, 0), 19)

    @staticmethod
    def false_exclusion_probability(size, truth, looks, denominator):
        """Exact dynamic program for the union of all false exclusions."""
        surviving = {0: Fraction(1)}
        excluded = Fraction(0)
        for n in range(1, max(looks)+1):
            next_surviving = {}
            for errors, probability in surviving.items():
                remaining = size-n+1
                bad = truth-errors
                for delta, available in ((0, remaining-bad), (1, bad)):
                    if available:
                        k = errors+delta
                        next_surviving[k] = next_surviving.get(k, Fraction(0)) + probability*Fraction(
                            available, remaining)
            if n in looks:
                for errors in list(next_surviving):
                    if active.uniform_error_upper_count(size, n, errors,
                                                        alpha_denominator=denominator) < truth:
                        excluded += next_surviving.pop(errors)
            surviving = next_surviving
        return excluded

    def test_five_look_control(self):
        looks = [10, 20, 30, 40, 50]
        nominal = self.false_exclusion_probability(100, 20, looks, 20)
        adjusted = self.false_exclusion_probability(100, 20, looks, 100)
        self.assertAlmostEqual(float(nominal), 0.0931, places=4)
        self.assertLessEqual(adjusted, Fraction(1, 20))
        # Non-trivial: smaller than repeated unadjusted confidence intervals.
        self.assertLess(adjusted, nominal)

    def test_small_population_simultaneous_coverage(self):
        for size in range(1, 11):
            for truth in range(size+1):
                looks = sorted({1, (size+1)//2, size})
                self.assertLessEqual(self.false_exclusion_probability(
                    size, truth, looks, 20*len(looks)), Fraction(1, 20))


class CLITests(unittest.TestCase):
    def test_bundled_example_has_reproducible_receipt(self):
        root = Path(__file__).resolve().parents[1] / "docs" / "examples" / "review"
        source, plan, observations = [json.loads((root / f"sequential-{name}.json").read_text(
            encoding="utf-8")) for name in ("spec", "plan", "labels")]
        digest = "d45801b758b17803aebe98d66886769549008db0028dc0cc947d03265e81ac94"
        self.assertEqual(plan, evidence.make_plan(source))
        self.assertEqual(plan["plan_sha256"], digest)
        report = evidence.verify(source, plan, observations, expected_plan_sha256=digest)
        self.assertEqual(report["uniform_audit"]["simultaneous_upper_error_count_95"], 5)
        self.assertEqual(report["uniform_audit"]["per_look_alpha"]["denominator"], 40)

    def test_real_cli_entry_points_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def put(name, value):
                path = root/name
                path.write_text(json.dumps(value), encoding="utf-8")
                return str(path)
            def run(*args):
                return subprocess.run([sys.executable, "-m", "decision_router.review_evidence", *args],
                                      capture_output=True, text=True, check=False)
            source = put("source.json", spec())
            proc = run("plan", source)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            plan = json.loads(proc.stdout)
            plan_path = put("plan.json", plan)
            label_path = put("labels.json", labels(plan, [0]))
            args = ["verify", source, "--plan", plan_path, "--labels", label_path,
                    "--expected-plan-sha256", plan["plan_sha256"]]
            result = run(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["sampled_count"], 1)
            self.assertNotIn("opaque-", result.stdout)
            plan["selected"][0]["draw_prob"] = 0.99
            put("plan.json", plan)
            invalid = run(*args)
            self.assertEqual(invalid.returncode, 2)
            self.assertFalse(invalid.stdout)
            self.assertNotIn(tmp, invalid.stderr)
            self.assertNotIn("opaque-", invalid.stderr)
            # The existing bounded strict reader rejects duplicate JSON keys.
            Path(source).write_text('{"schema":"a","schema":"b"}', encoding="utf-8")
            self.assertEqual(run("plan", source).returncode, 2)


if __name__ == "__main__":
    unittest.main()
