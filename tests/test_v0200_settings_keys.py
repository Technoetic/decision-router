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
    """Literal keys read from a name or attribute called `settings`, plus `_opt_bool("key")`."""
    found = set()
    for path in sorted((ROOT / "decision_router").glob("*.py")):
        if path.name == "evaluate.py":  # its `_SETTINGS` fixtures and reports are not user settings
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            key = None
            if isinstance(node, ast.Call) and node.args:
                func = node.func
                if isinstance(func, ast.Name) and func.id == "_opt_bool":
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
    return (isinstance(node, ast.Name) and node.id == "settings"
            or isinstance(node, ast.Attribute) and node.attr == "settings")


def _json_examples():
    """Every fenced JSON object in the README and the guides that parses on its own.

    Release notes are left out: they also show command output.
    """
    for path in [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]:
        for block in re.findall(r"```jsonc?\n(.*?)```", path.read_text(encoding="utf-8"), re.S):
            try:
                value = json.loads(block)
            except ValueError:
                continue
            if isinstance(value, dict):
                yield path.name, value


class SettingsKeysTests(unittest.TestCase):
    def test_the_list_equals_what_validation_asks_for(self):
        settings = Recorder()
        catalog.entries_with_examples(settings)
        router._labels(settings)
        router._policy(settings)
        catalog.entry_bodies(settings)
        self.assertEqual(settings.asked, set(router.SETTINGS_KEYS))

    def test_the_list_equals_the_literal_keys_in_the_source(self):
        self.assertEqual(_keys_in_source(), set(router.SETTINGS_KEYS))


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

    def test_a_misspelled_key_degrades_without_blocking(self):
        code, report, check, raw = self.doctor({"daily_call_cpa": 987654321, "fusion": "rrf"})
        self.assertEqual(code, 0)
        self.assertTrue(report["ready"])
        self.assertEqual(report["state"], "degraded")
        self.assertEqual(check["status"], "degraded")
        self.assertEqual(check["detail"], "unknown_keys=1:daily_call_cpa")
        self.assertTrue(report["facts"]["config_valid"])
        self.assertIsNone(report["facts"]["daily_call_cap"])
        self.assertNotIn("987654321", raw)

    def test_every_known_key_and_every_documented_example_is_accepted(self):
        self.assertEqual(doctor._unknown_settings(dict.fromkeys(router.SETTINGS_KEYS)), {"count": 0, "names": []})
        examples = list(_json_examples())
        self.assertGreaterEqual(len(examples), 2)
        for name, value in examples:
            with self.subTest(document=name):
                self.assertEqual(doctor._unknown_settings(value), {"count": 0, "names": []})
        full = [value for name, value in examples if name == "README.md" and "shadow_policy" in value]
        self.assertEqual(len(full), 1)
        self.assertLessEqual({"catalog", "labels", "shadow_policy"}, set(full[0]))
        _, report, check, _ = self.doctor(full[0])
        self.assertEqual((check["status"], check["detail"]), ("ok", "valid"))
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 0, "names": []})

    def test_an_empty_or_missing_file_is_ok(self):
        self.assertEqual(self.doctor({})[2]["status"], "ok")
        self.config.unlink()
        report = doctor.run_doctor()
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 0, "names": []})

    def test_names_that_are_not_plain_or_look_secret_are_counted_only(self):
        secret = "ghp_" + "a1B2" * 9
        hidden = [secret, "two words", "line\nbreak", "x" * 65, "zero\u200bwidth", ""]
        _, report, check, raw = self.doctor({**dict.fromkeys(hidden, 1), "typo": 1})
        self.assertEqual(check["detail"], "unknown_keys=7:typo")
        self.assertEqual(report["facts"]["unknown_settings_keys"], {"count": 7, "names": ["typo"]})
        for text in (secret, "two words", "x" * 65, "200b"):
            self.assertNotIn(text, raw)
        self.assertEqual(self.doctor({secret: 1})[2]["detail"], "unknown_keys=1")

    def test_the_name_list_is_bounded(self):
        _, report, _, _ = self.doctor({f"typo_{n:02d}": 1 for n in range(25)})
        found = report["facts"]["unknown_settings_keys"]
        self.assertEqual(found["count"], 25)
        self.assertEqual(found["names"], [f"typo_{n:02d}" for n in range(10)])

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

    def test_routing_settings_do_not_change(self):
        base = {"daily_call_cap": 5, "labels": {}}
        self.assertEqual(router._policy(base), router._policy({**base, "typo": 1}))


if __name__ == "__main__":
    unittest.main()
