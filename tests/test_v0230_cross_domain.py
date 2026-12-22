import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from decision_router import cross_domain, evaluate, providers


class CrossDomainTest(unittest.TestCase):
    def test_public_entrypoint_is_deterministic_and_offline(self):
        def run():
            out = io.StringIO()
            with redirect_stdout(out), patch.object(providers, "_exchange", side_effect=AssertionError("offline")):
                self.assertEqual(evaluate.main(["--cross-domain-tools"]), 0)
            return json.loads(out.getvalue())
        report = run()
        self.assertEqual(report, run())
        self.assertEqual(report["schema"], "avdr.cross-domain-tools/1")
        self.assertEqual((report["paired"]["queries"], report["paired"]["tasks"]), (18, 9))
        self.assertEqual(report["arms"]["pooled"]["successful"], 14)
        self.assertEqual(report["arms"]["domain_cued"]["successful"], 15)
        self.assertEqual(report["paired"]["interval_95"][0], 0)

    def test_coverage_and_termination_accounting(self):
        report = cross_domain.report()
        for arm in cross_domain.ARMS:
            summary = report["arms"][arm]
            self.assertEqual(sum(summary["outcomes"].values()), 20)
            self.assertEqual(summary["outcomes"]["error"], 2)
            self.assertEqual(summary["candidate_all_targets"], {"numerator": 10, "denominator": 10, "rate": 1.0})
            self.assertEqual(summary["stage_diagnostics"]["candidate_miss"]["numerator"], 0)
            self.assertEqual(summary["stage_diagnostics"]["supported_incomplete"]["numerator"], 1)
            self.assertEqual(summary["stage_diagnostics"]["unsafe_no_target_selection"]["denominator"], 8)
            self.assertEqual(summary["accepted_query_precision"]["denominator"], 12)
            for row in report["rows"]:
                observed = row["arms"][arm]
                self.assertNotIn("astroq_anomaly", observed["selected"])
                if row["kind"] == "simulated_error":
                    self.assertEqual(observed["outcome"], "error")
                if row["kind"] == "planned":
                    self.assertIn("astroq_anomaly", observed["candidates"])
                    self.assertEqual(observed["outcome"], "abstained")

    def test_cluster_equal_weight_and_undefined_interval(self):
        self.assertIsNone(cross_domain.paired_clusters([])["delta"])
        self.assertIsNone(cross_domain.paired_clusters([("a", False, True)])["interval_95"])
        rows = [("a", False, True)] * 50 + [("b", True, False)]
        self.assertEqual(cross_domain.paired_clusters(rows)["delta"], 0)
        self.assertEqual(cross_domain.paired_clusters(rows), cross_domain.paired_clusters(rows[::-1]))
