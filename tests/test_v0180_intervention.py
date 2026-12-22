"""v0.18.1: intervention-frequency guard, resolved-issue silence, calibration
profile freshness with recency-weighted refit, and temporal/update evaluation.

Every runtime feature is opt-in (default off), so the default routing path and
outputs stay identical to v0.17.0; locked SPEC_LOCK.sha256 is untouched.
"""

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from decision_router import (calibration, catalog, doctor, evaluate, fit_profile,
                             intervention, providers, router)
from decision_router.calibration import SettingError
from decision_router.providers import JEV


def _choice_answer(question, choice, confidence):
    keys = list(question["criteria"])
    rest = (1.0 - confidence) / max(1, len(keys) - 1)
    return {"type": "choice", "choice": choice, "confidence": confidence,
            "probabilities": {key: (confidence if key == choice else rest) for key in keys}}


class _Isolated(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).absolute() / "state"
        env = patch.dict(os.environ, {"DR_STATE_DIR": str(self.state),
                                      "BIZROUTER_API_KEY": "unit-only-credential"})
        env.start()
        self.addCleanup(env.stop)


class InterventionConfigTests(unittest.TestCase):
    def test_default_off_and_explicit_off(self):
        self.assertIsNone(intervention.load_config({}))
        self.assertIsNone(intervention.load_config({"intervention_guard": False}))
        self.assertIsNone(intervention.load_config(
            {"intervention_guard": {"enabled": False, "cooldown_seconds": 60}}))

    def test_enabled_defaults_and_bounds(self):
        config = intervention.load_config({"intervention_guard": {"enabled": True}})
        self.assertEqual(config.cooldown_seconds, 900.0)
        self.assertEqual(config.resolved_ttl_seconds, 86400.0)
        for bad in ({"enabled": True, "cooldown_seconds": 0},
                    {"enabled": True, "cooldown_seconds": 86401},
                    {"enabled": True, "resolved_ttl_seconds": -1},
                    {"enabled": True, "unknown": 1},
                    {"enabled": "yes"}):
            with self.assertRaises(SettingError):
                intervention.load_config({"intervention_guard": bad})


class InterventionLedgerTests(_Isolated):
    def test_cooldown_resolved_and_expiry(self):
        config = intervention.InterventionConfig(cooldown_seconds=900.0,
                                                 resolved_ttl_seconds=3600.0)
        digest = intervention.issue_digest("descriptors: code or tests", "task")
        self.assertIsNone(intervention.check(digest, config, now=1000.0))
        intervention.record_intervention(digest, now=1000.0)
        self.assertEqual(intervention.check(digest, config, now=1100.0), "cooldown")
        self.assertIsNone(intervention.check(digest, config, now=2000.0))
        intervention.mark_resolved(digest, config, now=2000.0)
        self.assertEqual(intervention.check(digest, config, now=3000.0), "resolved")
        # Expiry is mandatory: an old resolution never silences forever.
        self.assertIsNone(intervention.check(digest, config, now=2000.0 + 3601.0))

    def test_digest_stores_no_state_text(self):
        digest = intervention.issue_digest("secret-shaped descriptor text", "task")
        intervention.record_intervention(digest, now=1000.0)
        db_path = self.state / "intervention.sqlite3"
        raw = db_path.read_bytes()
        self.assertNotIn(b"secret-shaped", raw)
        with closing(sqlite3.connect(db_path)) as db:
            rows = db.execute("SELECT digest FROM interventions").fetchall()
        self.assertEqual(rows, [(digest,)])

    def test_simulate_reports_suppression_and_missed(self):
        config = intervention.InterventionConfig(cooldown_seconds=900.0,
                                                 resolved_ttl_seconds=3600.0)
        events = [{"digest": "a", "ts": step * 60.0, "needs_escalation": step == 0,
                   "resolved": step == 0} for step in range(10)]
        replay = intervention.simulate(events, config)
        self.assertEqual(replay["intervened"], 1)
        self.assertEqual(replay["suppressed"], 9)
        self.assertEqual(replay["missed_escalations"], 0)


class _RouterHarness(_Isolated):
    def setUp(self):
        super().setUp()
        self.settings = {"intervention_guard": {"enabled": True, "cooldown_seconds": 900,
                                                "resolved_ttl_seconds": 3600}}
        self.calls = []
        for mock in (patch.object(catalog, "config", side_effect=lambda: self.settings),
                     patch.object(providers, "_exchange", side_effect=self._exchange)):
            mock.start()
            self.addCleanup(mock.stop)

    def _exchange(self, origin, path, key, body, deadline):
        payload = json.loads(body)
        self.calls.append(payload["model"])
        qid, question = next(iter(payload["questions"].items()))
        return {"model": payload["model"],
                "answers": {qid: _choice_answer(question, "code", 0.95)},
                "usage": {"input_tokens": 200, "output_tokens": 0}}


class InterventionRouterTests(_RouterHarness):
    def test_repeat_submission_suppressed_without_remote_call(self):
        first = router.route("Fix the failing parser test")
        self.assertIn(JEV, first.message)
        self.assertEqual(len(self.calls), 1)
        second = router.route("Fix the failing parser test")
        self.assertIn("suppressed a repeat intervention (cooldown)", second.message)
        self.assertEqual(len(self.calls), 1, "suppressed repeat must not call remotely")

    def test_guard_off_by_default_repeats_normally(self):
        self.settings = {}
        router.route("Fix the failing parser test")
        router.route("Fix the failing parser test")
        self.assertEqual(len(self.calls), 2)

    def test_explicit_precision_request_bypasses_guard(self):
        router.route("Fix the failing parser test")
        outcome = router.route("정밀 재평가: Fix the failing parser test")
        self.assertNotIn("suppressed", outcome.message)
        self.assertEqual(len(self.calls), 2)


class ProfileFreshnessTests(unittest.TestCase):
    def test_profile_meta_parsing_and_staleness(self):
        now = 1_800_000_000.0
        cal = calibration.load_config({"calibration": {
            "models": {JEV: [{"max_x": 1.0, "p": 0.9}]},
            "profile_meta": {JEV: {"fitted_at": now - 90 * 86400.0, "samples": 400}},
            "profile_max_age_days": 30,
        }})
        report = calibration.profile_staleness(cal, now=now)
        self.assertTrue(report["any_stale"])
        self.assertEqual(report["models"][JEV]["age_days"], 90.0)
        self.assertEqual(report["models"][JEV]["samples"], 400)

    def test_profile_without_meta_is_unknown_age_not_fresh(self):
        cal = calibration.load_config({"calibration": {
            "models": {JEV: [{"max_x": 1.0, "p": 0.9}]},
            "profile_max_age_days": 30,
        }})
        report = calibration.profile_staleness(cal, now=1_800_000_000.0)
        self.assertIsNone(report["models"][JEV]["age_days"])
        self.assertFalse(report["any_stale"])

    def test_bad_profile_meta_rejected(self):
        for bad in ({"fitted_at": -1, "samples": 10},
                    {"fitted_at": 1000, "samples": 0},
                    {"fitted_at": 1000},
                    {"fitted_at": 1000, "samples": 10, "extra": 1}):
            with self.assertRaises(SettingError):
                calibration.load_config({"calibration": {"profile_meta": {JEV: bad}}})

    def test_weighted_isotonic_discounts_old_rows(self):
        pairs = [(0.9, 0.0)] * 10 + [(0.9, 1.0)] * 10
        plain = calibration.fit_isotonic(pairs)
        weights = fit_profile.recency_weights(len(pairs), half_life_rows=2.0)
        weighted = calibration.fit_isotonic(pairs, weights=weights)
        self.assertAlmostEqual(plain[-1]["p"], 0.5)
        self.assertGreater(weighted[-1]["p"], 0.9)

    def test_recency_candidate_and_profile_meta_in_apply(self):
        rows = []
        for index in range(120):
            score = 0.55 + 0.4 * ((index * 37) % 100) / 100.0
            correct = 1 if (index * 53) % 100 < score * 70 else 0
            rows.append([round(score, 4), correct])
        result = fit_profile.fit_profile(rows, recency_half_life_rows=20.0,
                                         fitted_at=1_800_000_000.0)
        methods = [candidate["method"] for candidate in result["candidates"]]
        self.assertIn("isotonic_recency", methods)
        if result["accepted"]:
            meta = result["apply"]["calibration"]["profile_meta"][JEV]
            self.assertEqual(meta, {"fitted_at": 1_800_000_000.0, "samples": 120})


class DoctorProfileTests(_Isolated):
    def test_stale_profile_degrades_doctor(self):
        now = 1_800_000_000.0
        settings = {"calibration": {
            "models": {JEV: [{"max_x": 1.0, "p": 0.9}]},
            "profile_meta": {JEV: {"fitted_at": now - 90 * 86400.0, "samples": 400}},
            "profile_max_age_days": 30,
        }}
        with patch.object(catalog, "config", side_effect=lambda **_: settings):
            report = doctor.run_doctor(now=now)
        check = next(c for c in report["checks"] if c["name"] == "calibration_profile")
        self.assertEqual(check["status"], "degraded")
        self.assertIn("stale_profile", check["detail"])
        self.assertTrue(report["measured"]["calibration_profile"]["any_stale"])


class EvaluateBlockTests(unittest.TestCase):
    def test_intervention_and_temporal_blocks_pass(self):
        guard = evaluate._eval_intervention_guard()
        self.assertTrue(guard["all_pass"])
        self.assertGreater(guard["suppression_rate"], 0.0)
        temporal = evaluate._eval_temporal_update()
        self.assertTrue(temporal["all_pass"])
        self.assertTrue(temporal["expired_decision_not_reused"])
        self.assertTrue(temporal["changed_description_new_key"])


if __name__ == "__main__":
    unittest.main()
