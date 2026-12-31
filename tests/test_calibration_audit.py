from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from decision_router import calibration_audit as cal


def row(group, correct, tier="first", confidence=0.8):
    return dict(tier=tier, group=group, correct=correct, confidence=confidence)


def doc(*rows):
    return dict(split="holdout", rows=list(rows))


class CalibrationTests(unittest.TestCase):
    def test_overall_cancellation(self):
        data = doc(*([row("A", 1)] * 50 + [row("B", True)] * 30 + [row("B", 0)] * 20))
        report = cal.audit(data)
        self.assertEqual(report["overall"]["ece"], 0)
        self.assertEqual(report["tiers"][0]["accuracy"], 0.8)
        self.assertEqual([x["ece"] for x in report["groups"]], [0.2, 0.2])
        self.assertEqual([x["accuracy_minus_confidence"] for x in report["groups"]], [0.2, -0.2])
        self.assertEqual(cal.audit(doc(*reversed(data["rows"]))), report)

    def test_small_groups_and_tiers_are_not_combined(self):
        report = cal.audit(doc(row("a", 0), row("a", 1, "second"),
                               row("b", 1), row("b", 1)), min_count=2)
        self.assertEqual(len(report["groups"]), 3)
        self.assertEqual(report["groups"][0], {"tier": "first", "group": "a", "n": 1,
                                               "status": "insufficient"})
        self.assertNotIn("accuracy", report["tiers"][1])
        self.assertEqual(report["groups"][1]["accuracy"], 1)
        self.assertEqual(report["overall"]["n"], 4)
        self.assertNotIn("ece", cal.audit(doc(row("a", 0)))["overall"])

    def test_ece_uses_bins_even_when_signed_gap_is_zero(self):
        rows = doc(row("a", 1, confidence=0), row("a", 0, confidence=1))
        self.assertEqual(cal.audit(rows, min_count=2, bins=2)["overall"]["ece"], 1)
        self.assertEqual(cal.audit(rows, min_count=2, bins=1)["overall"]["ece"], 0)

    def test_reject_raw_data_nonfinite_values_and_non_holdout(self):
        good = row("a", 1)
        for change in ({"prompt": "private"}, {"group": "a@example.com"}, {"tier": ""},
                       {"confidence": 1.001}, {"confidence": float("nan")}, {"confidence": False},
                       {"confidence": -1}, {"correct": 0.5}, {"correct": 2}):
            with self.assertRaises(ValueError):
                cal.audit(doc(dict(good, **change)))
        for x in (doc(), dict(doc(good), split="train"), {"rows": [good]}, None):
            with self.assertRaises(ValueError):
                cal.audit(x)
        for bad in (dict(min_count=0), dict(bins=101), dict(min_count=True), dict(bins=1.0)):
            with self.assertRaises(ValueError):
                cal.audit(doc(good), **bad)

    def test_cli_reads_only_finite_unambiguous_json_and_does_not_echo_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "private-file.json")
            path.write_text(json.dumps(doc(row("a", 1))), encoding="utf-8")
            with redirect_stdout(StringIO()) as out:
                self.assertEqual(cal.main([str(path), "--min-count", "1"]), 0)
                self.assertEqual(json.loads(out.getvalue())["overall"]["accuracy"], 1)
            for data in ('{"x":"private","x":0}', '{"x":1e999}', '{"x":NaN}',
                         '{"x":"\\udfff"}', 'private', '[]'):
                path.write_text(data, encoding="utf-8")
                with redirect_stderr(StringIO()) as err, self.assertRaises(SystemExit) as exit_code:
                    cal.main([str(path)])
                self.assertEqual(exit_code.exception.code, 2)
                self.assertNotIn("private", err.getvalue())
                self.assertNotIn(tmp, err.getvalue())
