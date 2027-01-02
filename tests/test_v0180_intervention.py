"""v0.18.1: intervention-frequency guard, resolved-issue silence, calibration
profile freshness with recency-weighted refit, and temporal/update evaluation.

Every runtime feature is opt-in (default off), so the default routing path and
outputs stay identical to v0.17.0; locked SPEC_LOCK.sha256 is untouched.
"""

from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from decision_router import (bandit, calibration, catalog, doctor, evaluate, fit_profile, host,
                             inputs, intervention, providers, router)
from decision_router.calibration import SettingError
from decision_router.providers import JEV, PPLX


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
        digest = intervention.issue_digest("session", "request", "descriptors: code or tests", "task")
        self.assertIsNone(intervention.check(digest, config, now=1000.0))
        intervention.record_intervention(digest, now=1000.0)
        self.assertEqual(intervention.check(digest, config, now=1100.0), "cooldown")
        self.assertIsNone(intervention.check(digest, config, now=2000.0))
        intervention.mark_resolved(digest, config, now=2000.0)
        self.assertEqual(intervention.check(digest, config, now=3000.0), "resolved")
        # Expiry is mandatory: an old resolution never silences forever.
        self.assertIsNone(intervention.check(digest, config, now=2000.0 + 3601.0))

    def test_digest_stores_no_state_text(self):
        digest = intervention.issue_digest("secret-shaped session", "secret-shaped request",
                                           "secret-shaped descriptor text", "task")
        intervention.record_intervention(digest, now=1000.0)
        db_path = self.state / "intervention.sqlite3"
        raw = db_path.read_bytes()
        self.assertNotIn(b"secret-shaped", raw)
        with closing(sqlite3.connect(db_path)) as db:
            rows = db.execute("SELECT digest FROM interventions").fetchall()
        self.assertEqual(rows, [(digest,)])

    def test_digest_needs_every_part_and_differs_by_each(self):
        parts = ("session", "request", "state", "task")
        digest = intervention.issue_digest(*parts)
        for index in range(len(parts)):
            other, missing = list(parts), list(parts)
            other[index] += " 2"
            missing[index] = ""
            self.assertNotEqual(intervention.issue_digest(*other), digest)
            self.assertIsNone(intervention.issue_digest(*missing))
        # Moving text across a boundary makes another request, and a lone surrogate is still text.
        self.assertNotEqual(intervention.issue_digest("sessionr", "equest", "state", "task"), digest)
        self.assertIsNotNone(intervention.issue_digest("session", "\ud83d", "state", "task"))

    def test_forget_drops_one_request_and_never_raises(self):
        config = intervention.InterventionConfig()
        first, second = (intervention.issue_digest("session", text, "state", "task") for text in ("one", "two"))
        for digest in (first, second):
            intervention.record_intervention(digest)
        intervention.forget(first)
        self.assertIsNone(intervention.check(first, config))
        self.assertEqual(intervention.check(second, config), "cooldown")
        (self.state / "intervention.sqlite3").write_bytes(b"not a database" * 100)
        intervention.forget(second)
        intervention.forget(None)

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
        self.confidence, self.choice, self.failing, self.choices = 0.95, "code", (), {}
        for mock in (patch.object(catalog, "config", side_effect=lambda: self.settings),
                     patch.object(providers, "_exchange", side_effect=self._exchange)):
            mock.start()
            self.addCleanup(mock.stop)

    def _exchange(self, origin, path, key, body, deadline):
        payload = json.loads(body)
        self.calls.append(payload["model"])
        if payload["model"] in self.failing or "questions" not in payload:
            raise providers.ProviderError("timeout", stage="after_send")
        qid, question = next(iter(payload["questions"].items()))
        return {"model": payload["model"],
                "answers": {qid: _choice_answer(
                    question, self.choices.get(payload["model"], self.choice), self.confidence)},
                "usage": {"input_tokens": 200, "output_tokens": 0}}


class InterventionRouterTests(_RouterHarness):
    def _expire_short_cooldowns(self):
        # Some system clocks have 15.6 ms ticks. A second route may otherwise
        # see the first route's timestamp and suppress even an unresolved issue.
        import itertools
        ticks = itertools.count(intervention.time.time() + 1.0, 1.0)
        clock = patch.object(intervention, "time")
        clock.start().time.side_effect = ticks
        self.addCleanup(clock.stop)
        self.settings["intervention_guard"]["cooldown_seconds"] = 0.000001

    def test_repeat_submission_suppressed_without_remote_call(self):
        first = router.route("Fix the failing parser test", session="A")
        self.assertIn(JEV, first.message)
        self.assertEqual(len(self.calls), 1)
        # Opted-in report lines must not break the silence either.
        self.settings.update(report_egress=True, report_verification=True, telemetry=True)
        second = router.route("Fix the failing parser test", session="A")
        self.assertEqual(second, router.Outcome("", silent=True))
        self.assertEqual(len(self.calls), 1, "suppressed repeat must not call remotely")
        row = json.loads((self.state / "telemetry.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(row["intervention_suppressed"], "cooldown")
        self.assertEqual(row["stages"]["jev"]["status"], "skipped:intervention_cooldown")

    def test_only_the_same_request_in_the_same_session_is_a_repeat(self):
        # All of these share the markers "draft or rewrite", so the prepared state is equal.
        for session, prompt in (("A", "사과 메일 초안 써 줘"), ("A", "블로그 글 다듬어 줘"),
                                ("A", "사과 메일 초안을 써 줘"), ("B", "사과 메일 초안 써 줘")):
            with self.subTest(session=session, prompt=prompt):
                before = len(self.calls)
                self.assertIn(JEV, router.route(prompt, session=session).message)
                self.assertEqual(len(self.calls), before + 1)
        self.assertTrue(router.route("사과 메일 초안 써 줘", session="A").silent)
        self.assertEqual(len(self.calls), 4)

    def test_unknown_session_never_suppresses(self):
        for _ in range(2):
            self.assertIn(JEV, router.route("Fix the failing parser test").message)
        self.assertEqual(len(self.calls), 2)
        self.assertFalse((self.state / "intervention.sqlite3").exists())

    def test_row_of_an_earlier_release_suppresses_nothing(self):
        text = "Fix the failing parser test"
        old = hmac.new(bandit._group_salt(), ("intervention\x00task\x00" + inputs.prepare(text).state).encode(),
                       hashlib.sha256).hexdigest()[:32]
        config = intervention.InterventionConfig()
        intervention.record_intervention(old)
        intervention.mark_resolved(old, config)
        self.assertEqual(intervention.check(old, config), "resolved")
        self.assertIn(JEV, router.route(text, session="A").message)
        self.assertTrue(router.route(text, session="A").silent)

    def test_review_agreement_silences_only_that_request(self):
        self._expire_short_cooldowns()
        self.confidence = 0.4
        self.assertIn("[agreed]", router.route("사과 메일 초안 써 줘", session="A").message)
        self.assertEqual(len(self.calls), 2)
        self.assertTrue(router.route("사과 메일 초안 써 줘", session="A").silent)
        self.assertIn("[agreed]", router.route("블로그 글 다듬어 줘", session="A").message)
        self.assertEqual(len(self.calls), 4)

    def test_request_that_failed_can_be_sent_again(self):
        prompt = "사과 메일 초안 써 줘"
        self.settings["catalog"] = "agentic-vault"
        self.confidence, self.failing = 0.4, (providers.GEMINI,)
        for _ in range(2):  # The review fails after the first model answered.
            outcome = router.route(prompt, session="A")
            self.assertIn("Review failed", outcome.message)
        self.failing, self.choice = (), "needs_tool"
        for _ in range(2):  # The review agrees, then the tool search it leads to fails.
            outcome = router.route(prompt, session="A")
            self.assertIn("Tool search failed", outcome.message)
        self.choice = "code"
        self.assertFalse(router.route(prompt, session="A").silent)
        self.assertTrue(router.route(prompt, session="A").silent)

    def test_changed_catalog_notice_is_not_lost_to_a_repeat(self):
        self.settings["catalog_digest"] = True
        router.route("Fix the failing parser test", session="A")
        self.assertTrue(router.route("Fix the failing parser test", session="A").silent)
        self.settings["catalog"] = [{"name": "demo", "description": "A demo tool"}]
        self.assertIn("Catalog digest changed", router.route("Fix the failing parser test", session="A").message)
        self.assertTrue(router.route("Fix the failing parser test", session="A").silent)

    def test_changed_catalog_drops_the_result_it_replaces(self):
        prompt = "사과 메일 초안 써 줘"
        self.settings["catalog_digest"] = True

        def edit_catalog(name):
            self.settings["catalog"] = [{"name": name, "description": "A demo tool"}]

        self.confidence = 0.4
        self.assertIn("[agreed]", router.route(prompt, session="A").message)
        for name, failing in (("one", (JEV, providers.GEMINI)), ("two", (providers.GEMINI,))):
            with self.subTest(failing=failing):  # The first model fails, then only the review.
                edit_catalog(name)
                self.failing = failing
                self.assertTrue(router.route(prompt, session="A").failed)
                self.failing = ()
                self.assertIn("[agreed]", router.route(prompt, session="A").message)
                self.assertTrue(router.route(prompt, session="A").silent)
        # A review that now disagrees also ends the earlier agreement.
        self._expire_short_cooldowns()
        edit_catalog("three")
        self.choices = {providers.GEMINI: "answer"}
        for _ in range(2):
            self.assertIn("[conflict", router.route(prompt, session="A").message)

    def test_disagreeing_review_does_not_resolve_a_request(self):
        self._expire_short_cooldowns()
        self.confidence, self.choices = 0.4, {providers.GEMINI: "answer"}
        for _ in range(2):
            self.assertIn("[conflict", router.route("사과 메일 초안 써 줘", session="A").message)
        self.assertEqual(len(self.calls), 4)

    def test_only_a_tiebreaker_consensus_resolves_a_request(self):
        self.settings["conflict_tiebreaker"] = True
        self._expire_short_cooldowns()
        self.confidence = 0.4
        for third, silent in (("write", False), ("code", True)):
            with self.subTest(third=third):
                self.choices = {providers.GEMINI: "answer", PPLX: third}
                self.assertFalse(router.route("사과 메일 초안 써 줘", session=third).silent)
                self.assertEqual(self.calls[-1], PPLX)
                self.assertIs(router.route("사과 메일 초안 써 줘", session=third).silent, silent)

    def test_every_host_gets_an_empty_result_for_a_repeat(self):
        def payload(name, session, turn):
            if name == "agy":
                return {"hookEventName": "PreInvocation", "conversationId": session, "submissionId": turn,
                        "invocationNum": 0, "initialNumSteps": 1, "lastUserInput": "사과 메일 초안 써 줘"}
            return {"hook_event_name": "UserPromptSubmit", "session_id": session, "prompt": "사과 메일 초안 써 줘",
                    "prompt_id" if name == "claude" else "turn_id": turn}
        for name in ("claude", "codex", "agy"):
            with self.subTest(host=name):
                self.calls.clear()
                self.assertTrue(host.handle(name, payload(name, "PRIVATE-A", "1"), router.route))
                self.assertEqual(host.handle(name, payload(name, "PRIVATE-A", "2"), router.route), {})
                self.assertEqual(len(self.calls), 1)
                self.assertTrue(host.handle(name, payload(name, "PRIVATE-B", "3"), router.route))
                self.assertEqual(len(self.calls), 2)
        for file in self.state.iterdir():
            for private in ("PRIVATE-A", "사과 메일"):
                self.assertNotIn(private.encode(), file.read_bytes())

    def test_guard_off_by_default_repeats_normally(self):
        self.settings = {}
        router.route("Fix the failing parser test", session="A")
        router.route("Fix the failing parser test", session="A")
        self.assertEqual(len(self.calls), 2)

    def test_explicit_request_bypasses_guard(self):
        for request in ("정밀 재평가", "저비용 태깅", "pplx-decider"):
            with self.subTest(request=request):
                self.calls.clear()
                for _ in range(2):
                    self.assertFalse(router.route(request + ": Fix the failing parser test", session="A").silent)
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
