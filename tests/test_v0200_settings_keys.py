"""v0.20.0: the offline doctor reports top-level settings keys that nothing reads."""

import ast
import contextlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from decision_router import catalog, doctor, providers, router


ROOT = Path(__file__).resolve().parents[1]


class Recorder(dict):
    """A settings object that remembers which top-level keys the code asked for."""

    def __init__(self, *args):
        super().__init__(*args)
        self.asked = set()

    def get(self, key, default=None):
        self.asked.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.asked.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.asked.add(key)
        return super().__contains__(key)


def _keys_in_source():
    """Keys written out where the code reads them: `settings.get("key")`, `settings["key"]`,
    `"key" in settings`, the same on `config()`, and helpers such as `_opt_bool("key")`.

    A key held in a variable is not seen here. The two Recorder tests cover those on the paths they run.
    """
    found = set()
    for path in [ROOT / "hook.py", *sorted((ROOT / "decision_router").glob("*.py"))]:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            key = None
            if isinstance(node, ast.Call) and node.args:
                func = node.func
                if isinstance(func, ast.Name) and func.id.startswith("_opt_"):
                    key = node.args[0]
                elif isinstance(func, ast.Attribute) and func.attr == "get" and _is_settings(func.value):
                    key = node.args[0]
            elif isinstance(node, ast.Subscript) and _is_settings(node.value):
                key = node.slice
            elif isinstance(node, ast.Compare) and any(_is_settings(c) for c in node.comparators):
                key = node.left
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                found.add(key.value)
    return found


def _is_settings(node):
    if isinstance(node, ast.Call):
        node = node.func
        return (node.id if isinstance(node, ast.Name) else getattr(node, "attr", None)) == "config"
    return (isinstance(node, ast.Name) and node.id.startswith("settings")
            or isinstance(node, ast.Attribute) and node.attr == "settings")


def _every_setting():
    """A valid settings file that sets every top-level key, with the optional features on."""
    models = ["typesafe/jev-latest", "google/gemini-decision-1", "perplexity/pplx-decider-v1.3"]
    priced = [*models, "bizrouter/wiz", "bizrouter/opentoolsearch-embed-0.6b", "bizrouter/opentoolsearch-rerank-0.6b"]
    return {
        "allow_selected_text": True, "ask_without_text": True, "bandit": {"enabled": True},
        "boundaries": {"enabled": True, "path": "boundaries.toml"}, "budget_pacing": {"enabled": True},
        "calibration": {"quality_dial": "quality"},
        "catalog": [{"name": "orders.find", "description": "Find an order", "examples": ["find order"]},
                    {"name": "calendar.list", "description": "List events", "body": "Events of one day."}],
        "catalog_digest": True, "catalog_lint": "flag", "circuit_allowed_fails": 2, "circuit_cooldown_seconds": 20,
        "circuit_failure_threshold": 3, "code_search": {"tools": {"explore": "orders.find"}},
        "conflict_tiebreaker": True, "content_key_order": True,
        "cost_prices": {model: {"input": 1, "output": 1} for model in priced},
        "daily_bucket_caps": {"cheap": 50}, "daily_call_cap": 100, "daily_cost_cap_usd": 5,
        "decision_cache_delta": 0.05, "decision_cache_ttl": 60, "decision_model": models[2],
        "exact_name_fast_path": True, "fallback_models": models[:2], "familiarity": {"k": 3},
        "first_attempt_seconds": 3, "fusion": "convex", "fusion_alpha": 0.4, "hubness_norm": "csls",
        "hybrid_search": True, "intervention_guard": {"enabled": True},
        "labels": {"orders": "Order questions", "other": "Anything else"}, "low_cost_tagging": True,
        "ood_escalate": True, "remindability": {"enabled": True}, "report_detail": True, "report_egress": True, "report_verification": True,
        "require_model_attempt": True, "rerank_max_results": 3, "rerank_min_gap_ratio": 0.5, "rerank_min_score": 0,
        "rrf_k": 60, "sanitize_selected_text": True, "score_axes": True, "score_bands": {"high": 1, "medium": 0},
        "shadow_policy": {"enabled": True}, "specialty_routing": True, "telemetry": True,
        "tool_adjust": {"enabled": True}, "tool_need_check": True, "tool_provenance": True, "usage_boost_cap": 0.5,
    }


class OfflineClient:
    """Answers every request locally, so that routing runs to its end."""

    def decide(self, model, state, questions):
        answers = {}
        for name, question in questions.items():
            answers[name] = {"score": {"type": "score", "score": 1.0, "confidence": 0.6},
                             "noul": {"type": "noul", "noul": 0.6}}.get(question["type"]) or {
                                 "type": "choice", "choice": next(iter(question["criteria"])), "confidence": 0.6}
        return answers

    def embed(self, texts, *, query=False):
        return [[1.0, 0.0] for _ in texts]

    def rerank(self, query, documents):
        return list(range(len(documents)))


def _json_examples():
    """Every fenced JSON object in the README and the guides that parses on its own.

    Release notes are left out: they also show command output. So is the job file of the label tool.
    """
    for path in [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]:
        for block in re.findall(r"```jsonc?\n(.*?)```", path.read_text(encoding="utf-8"), re.S):
            try:
                value = json.loads(block)
            except ValueError:
                continue
            if isinstance(value, dict) and set(value) != {"question", "labels"}:
                yield path.name, value


class SettingsKeysTests(unittest.TestCase):
    def setUp(self):
        # Routing leaves SQLite files behind, and Windows can hold them for a moment after they are closed.
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"DR_CONFIG": str(Path(tmp.name).resolve() / "none.json"),
                                      "DR_STATE_DIR": tmp.name, "BIZROUTER_API_KEY": "test-only"})
        env.start()
        self.addCleanup(env.stop)

    def test_the_list_equals_what_validation_asks_for(self):
        settings = Recorder()
        catalog.entries_with_examples(settings)
        router._labels(settings)
        router._policy(settings)
        catalog.entry_bodies(settings)
        self.assertEqual(settings.asked, set(router.SETTINGS_KEYS))

    def test_the_list_equals_the_literal_keys_in_the_source(self):
        self.assertEqual(_keys_in_source(), set(router.SETTINGS_KEYS))

    def test_routing_reads_no_key_outside_the_list(self):
        prompts = ("find a tool to search orders", "주문 조회 도구 찾아줘", "write a greeting",
                   "classify <route-input>delivery question</route-input>",
                   "low-cost tagging <route-input>delivery question</route-input>",
                   "is this correct? <route-input>two plus two is four</route-input>")
        for base in ({}, _every_setting()):
            for prompt in prompts:
                with self.subTest(settings=len(base), prompt=prompt):
                    settings = Recorder(base)
                    with patch.object(catalog, "config", return_value=settings), \
                            patch.object(router, "Client", return_value=OfflineClient()):
                        outcome = router.route(prompt)
                    self.assertFalse(outcome.failed, outcome.message)
                    self.assertEqual(settings.asked - router.SETTINGS_KEYS, set())

    def test_an_unknown_key_changes_neither_the_policy_nor_the_answer(self):
        base = {"daily_call_cap": 5, "labels": {}}
        self.assertEqual(router._policy(base), router._policy({**base, "typo": 1}))
        outcomes = []
        for settings in ({}, {"typo": 1}):
            with patch.object(catalog, "config", return_value=settings), \
                    patch.object(router, "Client", return_value=OfflineClient()):
                outcomes.append(router.route("write a greeting"))
        self.assertFalse(outcomes[0].failed, outcomes[0].message)
        self.assertEqual(outcomes[0], outcomes[1])


class DoctorUnknownKeyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.config = root / "config.json"
        env = patch.dict(os.environ, {"DR_CONFIG": str(self.config), "DR_STATE_DIR": str(root / "state"),
                                      "BIZROUTER_API_KEY": "test-only"})
        env.start()
        self.addCleanup(env.stop)
        network = patch.object(providers, "_exchange", side_effect=AssertionError("network attempt"))
        network.start()
        self.addCleanup(network.stop)

    def doctor(self, settings):
        self.config.write_text(settings if isinstance(settings, str) else json.dumps(settings), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = doctor.main([])
        report = json.loads(out.getvalue())
        check = next(c for c in report["checks"] if c["name"] == "settings")
        return code, report, check, out.getvalue()

    # A misspelled daily limit is the exception: it stops sending (tests/test_misspelled_daily_limits.py). The two
    # lists of names below hold some, so they are written with null, which sets no limit.
    def test_a_misspelled_key_degrades_without_blocking(self):
        # With an empty catalog every other check passes, so the overall state shows this check alone.
        self.assertEqual(self.doctor({"catalog": []})[1]["state"], "passed")
        code, report, check, raw = self.doctor({"catalog": [], "decision_modle": 987654321})
        self.assertEqual(report["schema"], "avdr.doctor/1")
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"])
        self.assertEqual(report["state"], "degraded")
        self.assertEqual(check["status"], "degraded")
        self.assertEqual(check["detail"], "unknown_keys=1:decision_modle")
        self.assertTrue(report["facts"]["config_valid"])
        self.assertIsNone(report["facts"]["decision_model"])
        self.assertNotIn("987654321", raw)

    def test_every_known_key_and_every_documented_example_is_accepted(self):
        every = _every_setting()
        self.assertEqual(set(every), set(router.SETTINGS_KEYS))
        _, report, check, _ = self.doctor(every)
        self.assertEqual((check["status"], check["detail"]), ("ok", "valid"))
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 0, "names": []})
        examples = list(_json_examples())
        self.assertGreaterEqual(len(examples), 2)
        for name, value in examples:
            with self.subTest(document=name):
                self.assertEqual(doctor._unknown_settings(value), {"count": 0, "names": []})
        full = [value for name, value in examples if name == "hook.md" and "shadow_policy" in value]
        self.assertEqual(len(full), 1)
        self.assertLessEqual({"catalog", "labels", "shadow_policy"}, set(full[0]))
        _, report, check, _ = self.doctor(full[0])
        self.assertEqual((check["status"], check["detail"]), ("ok", "valid"))
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 0, "names": []})

    def test_an_empty_or_missing_file_has_no_unknown_key(self):
        self.assertEqual(self.doctor({})[2]["status"], "ok")
        self.config.unlink()
        report = doctor.run_doctor()
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 0, "names": []})

    def test_a_name_that_is_not_plain_words_is_counted_only(self):
        # Token shapes are assembled here so that no secret scanner mistakes this file for a leak.
        hidden = ["ghp_" + "a1B2" * 9, "sk-br-" + "9f3c" * 6, "MTk4" + "NjIy" * 4 + ".Gx1" + "abc.defGHI",
                  "Zk3vQ9xLm2Rt7PbW", "password-hunter2", "admin:pass", "two words", "line\nbreak",
                  "daily_call_cap ", "zero\u200bwidth", "caf\u00e9", "\ud800", "a" * 41, "//", ""]
        self.assertEqual(len(hidden), len(set(hidden)))
        _, report, check, raw = self.doctor({**dict.fromkeys(hidden), "typo": 1})
        self.assertEqual(check["detail"], f"unknown_keys={len(hidden) + 1}:typo")
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": len(hidden) + 1, "names": ["typo"]})
        for text in hidden:
            if len(text) > 2:
                self.assertNotIn(json.dumps(text)[1:-1], raw)
        self.assertEqual(self.doctor({hidden[0]: 1})[2]["detail"], "unknown_keys=1")

    def test_names_people_really_type_are_shown(self):
        shown = ["$schema", "Telemetry", "_comment", "a" * 40, "daily-call-cap", "dailyCallCap",
                 "daily__call_cap", "decision.model", "task_timeout_seconds", "메모ㅋㅠ"]
        _, report, check, _ = self.doctor(dict.fromkeys(shown))
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 10, "names": sorted(shown)})
        self.assertEqual(check["detail"], "unknown_keys=10:" + ",".join(sorted(shown)))
        # The rule fits the real keys, so a misspelling of one keeps a form that is shown.
        self.assertTrue(all(doctor._SHOWN_NAME.fullmatch(key) for key in router.SETTINGS_KEYS))

    def test_the_name_list_is_bounded(self):
        names = [f"typo_{letter}" for letter in "abcdefghijklmnopqrstuvwxy"]
        _, report, _, _ = self.doctor(dict.fromkeys(names, 1))
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 25, "names": names[:10]})
        # Hidden names do not use up the ten places.
        hidden = [f"0{letter}" for letter in "abcdefghijkl"]
        _, report, _, _ = self.doctor({**dict.fromkeys(hidden, 1), "typo": 1})
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 13, "names": ["typo"]})

    def test_an_invalid_value_still_fails_and_an_unreadable_file_reports_no_count(self):
        code, report, check, _ = self.doctor({"fusion": "nope", "typo": 1})
        self.assertEqual((code, check["status"], check["detail"]), (1, "failed", "invalid:fusion"))
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 1, "names": ["typo"]})
        code, report, check, _ = self.doctor("{")
        self.assertEqual((code, check["status"]), (1, "failed"))
        self.assertIsNone(report["facts"]["unknown_settings_keys"])

    def test_nested_and_catalog_item_keys_are_not_in_scope(self):
        entry = {"name": "a.tool", "description": "Test tool", "desciption": "typo"}
        self.assertEqual(self.doctor({"catalog": [entry]})[2]["status"], "ok")
        self.assertEqual(self.doctor({"bandit": {"typo": 1}})[2]["status"], "failed")


if __name__ == "__main__":
    unittest.main()
