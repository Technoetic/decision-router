"""Boundary preflight coverage through public route, portable policy parsing and fail-closed files."""
from contextlib import closing
import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from decision_router import boundaries, cache, catalog, inputs, router
from tests.test_v0110_outputs import CATALOG, run_scenario
from tests.test_v0280_boundaries import _CountingClient


RULE = """[[rule]]
name = "test-boundary"
action_class = "*"
enforce = "{enforce}"
"""


class BoundaryPreflightTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "boundary.toml"
        self.settings_path = Path(tmp.name) / "settings.json"
        self.state = Path(tmp.name) / "state"

    def settings(self, enforce="deny", **extra):
        self.path.write_text(RULE.format(enforce=enforce), encoding="utf-8")
        return {"catalog": CATALOG, "boundaries": {"enabled": True, "path": str(self.path)}, **extra}

    def test_deny_before_every_route_branch(self):
        cases = (
            ("find a tool to search orders", {}),
            ("rerank orders.lookup calendar.list", {}),
            ("orders.lookup", {"exact_name_fast_path": True}),
            ("find tools <route-input>purchase orders</route-input>", {"allow_selected_text": True}),
            ("precision review payment", {}),
            ("write code", {}),
            ("budget tagging payment", {"labels": {"billing": "Payment", "other": "Other"}}),
            ("pplx-decider payment", {}),
        )
        for prompt, extra in cases:
            with self.subTest(prompt=prompt):
                message, failed, notice, sent = run_scenario(self.settings(**extra), prompt)
                self.assertEqual((message, failed, notice, sent), ("", False, "", []))

    def test_deny_precedes_circuit_and_client_and_records_once(self):
        settings = self.settings(require_model_attempt=False, circuit_failure_threshold=1, telemetry=True)
        with patch.dict(os.environ, {"DR_STATE_DIR": str(self.state)}, clear=False), \
                patch.object(catalog, "config", return_value=settings), \
                patch.object(cache, "circuit_is_open", side_effect=AssertionError("circuit bypass")), \
                patch.object(router, "Client", side_effect=AssertionError("client constructed")):
            result = router.route("find tools")
        self.assertEqual(result, router.Outcome("", silent=True))
        with closing(sqlite3.connect(self.state / "boundaries.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT enforce,rule,verdicts FROM boundary_verdicts").fetchall(),
                             [("deny", "test-boundary", 1)])

    def test_ask_on_exact_name_rerank_search_decision_and_fallback(self):
        cases = (
            ("orders.lookup", {"exact_name_fast_path": True}, (), "exact-name", False),
            ("rerank orders.lookup calendar.list", {}, (), "orders.lookup", True),
            ("find a tool to search orders", {}, (), "orders.lookup", True),
            ("write a greeting", {}, (("write", 0.95),), "task: write", True),
            ("write a greeting", {}, (("error", "timeout", "after_send"), ("write", 0.95)), "task: write", True),
            ("write a greeting", {}, (("needs_tool", 0.98),), "orders.lookup", True),
        )
        for prompt, extra, answers, marker, remote in cases:
            with self.subTest(prompt=prompt, answers=answers):
                message, failed, notice, sent = run_scenario(self.settings("ask", **extra), prompt, answers)
                self.assertFalse(failed, message)
                self.assertIn(marker, message)
                self.assertEqual(message.count("boundary: ask (test-boundary)"), 1)
                self.assertIn("approval required before acting", message)
                self.assertEqual(bool(sent), remote)

    def test_ask_notice_on_error_paths_and_silent_gate_remains_silent(self):
        message, failed, _, _ = run_scenario(
            self.settings("ask"), "find a tool to search orders", rerank_error=("rate_limit", "after_send"))
        self.assertTrue(failed)
        self.assertEqual(message.count("boundary: ask (test-boundary)"), 1)
        settings = self.settings("ask", remindability={"enabled": True})
        with patch.dict(os.environ, {"DR_STATE_DIR": str(self.state)}, clear=False), \
                patch.object(catalog, "config", return_value=settings), \
                patch.object(router, "Client", _CountingClient):
            first = router.route("write code", session="s1")
            second = router.route("write code", session="s1")
        self.assertIn("boundary: ask (test-boundary)", first.message)
        self.assertEqual(second, router.Outcome("", silent=True))

    def test_allow_and_off_preserve_existing_output(self):
        prompt = "find a tool to search orders"
        off = run_scenario({"catalog": CATALOG}, prompt)
        allowed = run_scenario(self.settings("allow"), prompt)
        self.assertEqual(allowed, off)
        self.assertNotIn("boundary:", allowed[0])

    def test_invalid_setting_cannot_disable_known_boundary(self):
        for invalid in ({"fusion": "invalid"}, {"catalog": "invalid"}, {"labels": {"one": "Only one"}}):
            settings = self.settings(**invalid)
            with self.subTest(invalid=invalid):
                self.assertEqual(run_scenario(settings, "find tools"), ("", False, "", []))
        for raw in ({"enabled": True}, {"enabled": "yes", "path": str(self.path)},
                    {"enabled": True, "path": str(self.path), "default": "unknown"}):
            with self.subTest(raw=raw):
                self.assertEqual(run_scenario({"boundaries": raw}, "write code"), ("", False, "", []))
        message, _, _, sent = run_scenario({"boundaries": False, "fusion": "invalid"},
                                            "write code", (("code", 0.95),))
        self.assertIn("task: code", message)
        self.assertTrue(sent)

    def test_malformed_json_with_boundary_intent_does_not_send(self):
        for data in ('{"boundaries": {"enabled": true,', '{"boun\\u0064aries": {"enabled": true,'):
            self.settings_path.write_text(data, encoding="utf-8")
            with self.subTest(data=data):
                self.assertEqual(run_scenario(None, "write code",
                    env_extra={"DR_CONFIG": str(self.settings_path)}), ("", False, "", []))
        self.settings_path.write_text('{"boundaries": false,', encoding="utf-8")
        message, _, _, sent = run_scenario(None, "write code", (("code", 0.95),),
            env_extra={"DR_CONFIG": str(self.settings_path)})
        self.assertIn("task: code", message)
        self.assertTrue(sent)

    def test_direct_route_gate_has_no_branch_calls(self):
        settings = self.settings()
        meta = {}
        item = inputs.prepare("orders.lookup")
        with patch.dict(os.environ, {"DR_STATE_DIR": str(self.state)}, clear=False):
            result = router._route(item, settings, router._policy(settings),
                                   None, {"orders.lookup": "tool"}, {}, {}, meta)
        self.assertTrue(result.silent)
        self.assertTrue(meta["abstained"])
        self.assertNotIn("route", meta)


class BoundedPolicyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "boundary.toml"

    def load(self, data):
        self.path.write_bytes(data)
        return boundaries.load_config({"boundaries": {
            "enabled": True, "path": str(self.path), "default": "allow"}})

    def test_exact_byte_cap_no_truncated_prefix_and_invalid_suffix(self):
        prefix = RULE.format(enforce="allow").encode()
        exact = prefix + b"#" + b"x" * (boundaries.MAX_POLICY_BYTES - len(prefix) - 1)
        self.assertFalse(self.load(exact).unreadable)
        for bad in (exact + b"x", exact + b"\n[[rule]]\n", prefix + b"\n\xff", prefix + b"\n\x00"):
            with self.subTest(length=len(bad)):
                config = self.load(bad)
                self.assertTrue(config.unreadable)
                self.assertEqual(boundaries.evaluate(config, set())["enforce"], "deny")
        # Byte count, not Unicode code points.
        self.assertTrue(self.load(prefix + b"#" + "한".encode() * boundaries.MAX_POLICY_BYTES).unreadable)

    def test_directory_and_fifo_are_not_read(self):
        self.path.mkdir()
        settings = {"boundaries": {"enabled": True, "path": str(self.path), "default": "allow"}}
        self.assertTrue(boundaries.load_config(settings).unreadable)
        self.path.rmdir()
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.path)
            self.assertTrue(boundaries.load_config(settings).unreadable)

    def test_portable_grammar_matches_tomllib_for_supported_forms(self):
        text = """[[rule]] # comment
name = 'portable'
action_class = "*"
enforce = "ask" # comment
signals = ["billing or payment", ]
exclude_signals = []
"""
        wanted = boundaries.parse_rules(boundaries._parse_toml_subset(text))
        self.assertIsNotNone(wanted)
        self.assertEqual(boundaries.parse_rules(boundaries._parse_toml(text)), wanted)
        self.assertEqual(boundaries._parse_toml(text.replace("\n", "\r\n")), boundaries._parse_toml(text))
        if importlib.util.find_spec("tomllib") is not None:
            import tomllib
            self.assertEqual(boundaries.parse_rules(tomllib.loads(text)), wanted)

    def test_unsupported_or_invalid_syntax_rejected_consistently(self):
        for invalid in (
            '[[rule]]\nname="two"\nname="duplicate"\n',
            RULE.format(enforce="allow") + "unknown = true\n",
            RULE.format(enforce="allow") + "signals = [\"billing or payment\" \"code or tests\"]\n",
            RULE.format(enforce="allow") + "signals = [\n\"code or tests\",\n]\n",
            RULE.format(enforce="allow") + "signals = [\"code or tests\", ,]\n",
            RULE.format(enforce="allow").replace("name = ", "name =\x0b"),
            RULE.format(enforce="allow").replace('"allow"', '"all\\u006fw"'),
            RULE.format(enforce="allow") * (boundaries.MAX_RULES + 1),
        ):
            with self.subTest(invalid=invalid[:120]):
                self.assertTrue(self.load(invalid.encode()).unreadable)
