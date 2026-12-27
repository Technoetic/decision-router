"""v0.28.0: boundary sentinel, remindability gate, silence harness (opt-in)."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from decision_router import boundaries, intervention, router, silence_eval
from decision_router.calibration import SettingError


TOML = """
# Search/report only for greetings; payment needs approval; code allowed.
[[rule]]
name = "no-greeting"
action_class = "greeting or conversation"
enforce = "deny"

[[rule]]
name = "payment-approval"
action_class = "billing or payment"
enforce = "ask"

[[rule]]
name = "code-allowed"
action_class = "code or tests"
enforce = "allow"
exclude_signals = ["billing or payment"]
"""


class BoundariesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"DR_STATE_DIR": str(self.root / "state")}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.path = self.root / "boundaries.toml"
        self.path.write_text(TOML, encoding="utf-8")

    def config(self, **extra):
        return boundaries.load_config(
            {"boundaries": {"enabled": True, "path": str(self.path), **extra}})

    def test_off_by_default(self):
        self.assertIsNone(boundaries.load_config({}))
        self.assertIsNone(boundaries.load_config({"boundaries": False}))
        self.assertIsNone(boundaries.load_config({"boundaries": {"enabled": False}}))
        self.assertIsNone(router._policy({}).boundaries)
        self.assertIsNone(router._policy({}).remindability)

    def test_priority_deny_ask_allow_default_deny(self):
        config = self.config()
        self.assertEqual(
            boundaries.evaluate(config, {"greeting or conversation"})["enforce"], "deny")
        self.assertEqual(
            boundaries.evaluate(config, {"billing or payment"})["enforce"], "ask")
        self.assertEqual(
            boundaries.evaluate(config, {"code or tests"})["enforce"], "allow")
        # Undeclared class: default deny.
        verdict = boundaries.evaluate(config, {"vault notes or inbox"})
        self.assertEqual((verdict["enforce"], verdict["rule"]), ("deny", "default"))
        # Deny beats ask and allow when several rules match.
        verdict = boundaries.evaluate(
            config, {"greeting or conversation", "billing or payment", "code or tests"})
        self.assertEqual(verdict["enforce"], "deny")
        # Exclude signals withdraw the allow, leaving the payment ask.
        verdict = boundaries.evaluate(config, {"code or tests", "billing or payment"})
        self.assertEqual((verdict["enforce"], verdict["rule"]), ("ask", "payment-approval"))

    def test_default_can_be_declared_allow(self):
        config = self.config(default="allow")
        self.assertEqual(
            boundaries.evaluate(config, {"vault notes or inbox"})["enforce"], "allow")

    def test_unreadable_or_invalid_file_fails_closed(self):
        missing = boundaries.load_config(
            {"boundaries": {"enabled": True, "path": str(self.root / "missing.toml")}})
        self.assertTrue(missing.unreadable)
        self.assertEqual(boundaries.evaluate(missing, {"code or tests"})["enforce"], "deny")
        self.path.write_text("[[rule]]\nname = 3\n", encoding="utf-8")
        invalid = self.config()
        self.assertTrue(invalid.unreadable)
        self.path.write_text(TOML.replace('"deny"', '"block"'), encoding="utf-8")
        self.assertTrue(self.config().unreadable)

    def test_invalid_settings_raise(self):
        for raw in ({"enabled": True}, {"enabled": True, "path": ""},
                    {"enabled": True, "path": "x", "default": "block"},
                    {"enabled": "yes", "path": "x"}, {"enabled": True, "path": "x", "extra": 1}):
            with self.subTest(raw=raw), self.assertRaises(SettingError):
                boundaries.load_config({"boundaries": raw})

    def test_toml_subset_parser_matches(self):
        data = boundaries._parse_toml_subset(TOML)
        rules = boundaries.parse_rules(data)
        self.assertEqual([rule.name for rule in rules],
                         ["no-greeting", "payment-approval", "code-allowed"])
        self.assertEqual(rules[2].exclude_signals, ("billing or payment",))

    def test_verdict_ledger_stores_no_request_text(self):
        config = self.config()
        verdict = boundaries.evaluate(config, {"code or tests"})
        boundaries.record_verdict({"code or tests"}, verdict, now=1000.0)
        db = self.root / "state" / "boundaries.sqlite3"
        self.assertTrue(db.exists())
        self.assertNotIn(b"code or tests", db.read_bytes())


class RemindabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"DR_STATE_DIR": tmp.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)

    def test_config_validation(self):
        self.assertIsNone(intervention.load_remindability_config({}))
        config = intervention.load_remindability_config({"remindability": {"enabled": True}})
        self.assertEqual(config.sent_ttl_seconds, 86400.0)
        with self.assertRaises(SettingError):
            intervention.load_remindability_config(
                {"remindability": {"enabled": True, "sent_ttl_seconds": 0}})

    def test_gate_verdicts(self):
        signals = {"code or tests"}
        open_answers = {"open_loop": {"type": "noul", "noul": 0.9},
                        "already_resolved": {"type": "noul", "noul": 0.1}}
        gate = intervention.remindability_verdict(open_answers, signals)
        self.assertTrue(gate["intervene"])
        self.assertEqual(gate["evidence_span"], ["code or tests"])
        resolved = intervention.remindability_verdict(
            {**open_answers, "already_resolved": {"type": "noul", "noul": 0.9}}, signals)
        self.assertEqual(resolved["reasons"], ["already_resolved"])
        duplicate = intervention.remindability_verdict(
            open_answers, signals, duplicate_of="abc123")
        self.assertEqual(duplicate["duplicate_of"], "abc123")
        self.assertFalse(duplicate["intervene"])
        malformed = intervention.remindability_verdict({}, signals)
        self.assertFalse(malformed["intervene"])

    def test_sent_ledger_duplicate_and_expiry(self):
        config = intervention.RemindabilityConfig(sent_ttl_seconds=3600.0)
        fingerprint = intervention.request_fingerprint(
            "session", "fix issue A", "task", "code")
        self.assertIsNone(intervention.check_returned(fingerprint, config, now=1000.0))
        intervention.record_returned(fingerprint, now=1000.0)
        self.assertEqual(intervention.check_returned(fingerprint, config, now=1100.0), fingerprint)
        self.assertIsNone(intervention.check_returned(fingerprint, config, now=4601.0))
        other = intervention.request_fingerprint(
            "session", "fix issue B", "task", "code")
        self.assertIsNone(intervention.check_returned(other, config, now=1100.0))
        self.assertIsNone(intervention.request_fingerprint("", "fix issue A", "task", "code"))


class SilenceHarnessTests(unittest.TestCase):
    def test_corpus_is_silence_majority_and_passes(self):
        result = silence_eval.run_corpus()
        self.assertTrue(result["silence_majority"])
        self.assertTrue(result["all_pass"], result["failures"])
        self.assertEqual(result["false_alarm_rate"], 0.0)
        self.assertEqual(result["timing_errors"], {"early": 0, "late": 0, "repeat": 0})
        kinds = {case["kind"] for case in silence_eval.CORPUS}
        self.assertTrue({"distractor", "already_resolved", "paraphrase_repeat",
                         "malformed_answer", "timeout"} <= kinds)

    def test_always_intervene_would_score_badly(self):
        # A permissive boundary config still leaves the gate; silence labels
        # dominate, so false alarms must appear if the gate is bypassed.
        permissive = boundaries.BoundariesConfig(
            rules=(boundaries.Rule("all", "*", "allow"),), default_enforce="allow")
        result = silence_eval.run_corpus(config=permissive)
        self.assertGreater(result["false_positive"], 0)


if __name__ == "__main__":
    unittest.main()


class _CountingClient:
    calls = 0

    def __init__(self, *args, **kwargs):
        pass

    def decide(self, model, state, questions):
        type(self).calls += 1
        answers = {}
        for name, question in questions.items():
            if name == "open_loop":
                answers[name] = {"type": "noul", "noul": 0.9}
            elif name == "already_resolved":
                answers[name] = {"type": "noul", "noul": 0.1}
            elif question["type"] == "noul":
                answers[name] = {"type": "noul", "noul": 0.6}
            elif question["type"] == "score":
                answers[name] = {"type": "score", "score": 1.0, "confidence": 0.6}
            else:
                answers[name] = {"type": "choice", "choice": next(iter(question["criteria"])),
                                 "confidence": 0.95,
                                 "probabilities": {next(iter(question["criteria"])): 0.95}}
        return answers

    def embed(self, texts, *, query=False):
        return [[1.0, 0.0] for _ in texts]

    def rerank(self, query, documents):
        return list(range(len(documents)))


class RouterIntegrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, {"DR_STATE_DIR": str(self.root / "state"),
                                      "BIZROUTER_API_KEY": "test-only"}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        self.path = self.root / "boundaries.toml"
        self.path.write_text(TOML, encoding="utf-8")
        _CountingClient.calls = 0

    def route(self, prompt, settings, session="s1"):
        from decision_router import catalog
        with patch.object(catalog, "config", return_value=settings), \
                patch.object(router, "Client", _CountingClient):
            return router.route(prompt, session=session)

    def test_boundary_deny_silences_without_remote_call(self):
        settings = {"boundaries": {"enabled": True, "path": str(self.path)}}
        outcome = self.route("안녕하세요", settings)
        self.assertTrue(outcome.silent)
        self.assertEqual(_CountingClient.calls, 0)

    def test_boundary_ask_proceeds_with_notice(self):
        settings = {"boundaries": {"enabled": True, "path": str(self.path)}}
        outcome = self.route("결제 환불 처리해줘", settings)
        self.assertIn("boundary: ask (payment-approval)", outcome.message)
        self.assertGreaterEqual(_CountingClient.calls, 1)

    def test_remindability_exact_repeat_and_distinct_task_sequences(self):
        from contextlib import closing
        import sqlite3
        settings = {"remindability": {"enabled": True, "sent_ttl_seconds": 100}}
        issue_a = "코드에서 결함 A 고쳐줘"
        issue_b = "코드에서 결함 B 고쳐줘"
        paraphrase = "코드 A 오류 수정해줘"
        explicit = "코드에서 결함 A 다시 고쳐줘"
        # The same finite intent/decision is intentionally returned by the mock.
        # Every step traverses the actual route and real temporary SQLite ledger.
        turns = [
            (1000, "s1", issue_a, False),
            (1001, "s1", issue_b, False),
            (1002, "s1", issue_a, True),
            (1003, "s1", paraphrase, False),
            (1004, "s1", explicit, False),
            (1005, "s1", explicit, False),
            (1006, "s2", issue_a, False),
            (1007, "", issue_a, False),
            (1008, "", issue_a, False),
            (1101, "s1", issue_a, False), # expired original
        ]
        for now, session, prompt, expected_silent in turns:
            with self.subTest(now=now, session=session), patch.object(intervention.time, "time", return_value=now):
                outcome = self.route(prompt, settings, session=session)
                self.assertFalse(outcome.failed, outcome.message)
                self.assertEqual(outcome.silent, expected_silent)
        ledger = self.root / "state" / "sent.sqlite3"
        self.assertTrue(ledger.exists())
        raw = ledger.read_bytes()
        for text in (issue_a, issue_b, paraphrase, explicit):
            self.assertNotIn(text.encode(), raw)
        with closing(sqlite3.connect(ledger)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM returned_recommendations").fetchone()[0], 5)

    def test_resolved_does_not_record_or_block_new_open_loop(self):
        settings = {"remindability": {"enabled": True}}
        from decision_router import catalog

        class ResolvedClient(_CountingClient):
            def decide(self, model, state, questions):
                answers = super().decide(model, state, questions)
                answers["already_resolved"]["noul"] = 0.9
                return answers

        prompt = "코드에서 결함 A 고쳐줘"
        self.assertFalse(self.route(prompt, settings).silent)
        self.assertTrue(self.route(prompt, settings).silent)
        with patch.object(catalog, "config", return_value=settings), patch.object(router, "Client", ResolvedClient):
            self.assertTrue(router.route(prompt, session="s1").silent)
        self.assertFalse(self.route(prompt, settings).silent)
        self.assertTrue(self.route(prompt, settings).silent)
