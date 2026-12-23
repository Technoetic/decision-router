"""One catalog entry that is not valid is left out. It must not take the other settings, or the daily cap, with it."""

import json
import random
import string
import unittest
from unittest.mock import patch

from decision_router import catalog, code_search, host, index, inputs, providers, router
from decision_router.calibration import SettingError
from tests.test_v0110_daily_cap import _Wire
from tests.test_v0210_doctor_fixes import LocalCase


GOOD = {"name": "calendar.list", "description": "List events for a given date"}
SECRET = "ghp_" + "a1B2c3D4e5" * 4
BAD = (
    ("entry", "zzmark"),
    ("name", {"name": SECRET, "description": "zzmark"}),
    ("name", {"name": "zzmark tool", "description": "Has a space"}),
    ("name", {"description": "zzmark"}),
    ("description", {"name": "zzmark.mail", "description": "Mail zzowner@example.com"}),
    ("description", {"name": "zzmark.long", "description": "x" * 501}),
    ("duplicate", {"name": "calendar.list", "description": "zzmark again"}),
    ("examples", {"name": "zzmark.ex", "description": "A tool", "examples": ["zzmark " * 40]}),
    ("body", {"name": "zzmark.body", "description": "A tool", "body": " "}),
)
# Names that the official GitHub, Slack and Playwright MCP servers have in Claude Code.
LONG_NAMES = ("mcp__github__pull_request_read", "mcp__github__add_reply_to_pull_request_comment",
              "mcp__github__get_secret_scanning_alert", "mcp__claude_ai_Slack__slack_send_message",
              "mcp__plugin_playwright_playwright__browser_navigate", "mcp__aws-s3__list_buckets_with_region_info",
              "mcp__asana__update_task_description_text")


class EntryTests(unittest.TestCase):
    def test_each_kind_of_bad_entry_is_left_out_by_position(self):
        for part, bad in BAD:
            with self.subTest(part=part, bad=str(bad)[:40]):
                settings = {"catalog": [GOOD, bad, {"name": "orders.get", "description": "Get one order"}],
                            "daily_call_cap": 3}
                before = json.dumps(settings)
                usable, skipped = catalog.without_bad_entries(settings)
                self.assertEqual(skipped, ((2, part),))
                self.assertEqual(list(catalog.entries(usable)), ["calendar.list", "orders.get"])
                self.assertEqual(usable["daily_call_cap"], 3)
                self.assertEqual(json.dumps(settings), before)

    def test_valid_settings_come_back_unchanged(self):
        for settings in ({}, {"catalog": []}, {"catalog": [GOOD]}):
            self.assertIs(catalog.without_bad_entries(settings)[0], settings)

    def test_what_is_left_always_passes_the_validators(self):
        rng = random.Random(20261223)
        pool = [GOOD, *(bad for _, bad in BAD), *({"name": name, "description": "A tool"} for name in LONG_NAMES),
                None, 5, [], {"name": ["x"], "description": "d"}, {"name": "a.b", "description": None}]
        for _ in range(200):
            usable, skipped = catalog.without_bad_entries({"catalog": rng.choices(pool, k=12)})
            records, _ = catalog.entries_with_examples(usable)
            catalog.entry_bodies(usable)
            self.assertEqual(len(records) + len(skipped), 12)

    def test_entries_over_the_limit_are_left_out(self):
        settings = {"catalog": [{"name": f"tool.n{i}", "description": "A tool"} for i in range(1, 159)]}
        usable, skipped = catalog.without_bad_entries(settings)
        self.assertEqual(len(catalog.entries(usable)), catalog.MAX_ENTRIES)
        self.assertEqual((skipped[0], len(skipped)), ((129, "limit"), 30))
        self.assertEqual(catalog.skipped_text(skipped),
                         "129 (limit), 130 (limit), 131 (limit), 132 (limit), 133 (limit) and 25 more")

    def test_a_catalog_that_is_no_list_is_still_an_error(self):
        settings = {"catalog": "tools"}
        self.assertEqual(catalog.without_bad_entries(settings), (settings, ()))
        with self.assertRaises(SettingError):
            catalog.entries(settings)


class NameTests(unittest.TestCase):
    def test_long_names_made_of_words_are_accepted(self):
        for name in LONG_NAMES:
            with self.subTest(name=name):
                self.assertTrue(len(name) < 30 or inputs.contains_private(name))
                self.assertFalse(inputs.private_tool_name(name))
                self.assertIn(name, catalog.entries({"catalog": [{"name": name, "description": "A tool"}]}))
        self.assertIsNotNone(code_search.load_config({"code_search": {"tools": {"definition": LONG_NAMES[0]}}}))

    def test_keys_and_ids_are_still_refused_as_names(self):
        names = [SECRET, "sk-proj-abcdefghijklmnopqrstuv", "sk_live_abcdefghijklmnopqrstuv",
                 "github_pat_abcdefghijklmnopqrstuvwx", "mcp__github__ghp_abcdefghijklmnopqrstuvwxyz",
                 "AKIAABCDEFGHIJKLMNOP", "password:letmein", "abcdefghijklmnopqrstuvwxyzabcdefgh",
                 "mcp__0d2f1c9e-8a7b-4c33-9f10-1a2b3c4d5e6f__search"]
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(inputs.private_tool_name(name))

    def test_random_keys_are_refused_as_before(self):
        rng = random.Random(7)
        word = string.ascii_letters + string.digits
        shapes = ((word, 40, ""), (word + "_-", 43, ""), ("0123456789abcdef", 32, ""), (word, 36, "ghp_"),
                  (word + "_-", 48, "sk-"), (word, 24, "sk_live_"), (word + "_", 82, "github_pat_"))
        for letters, size, prefix in shapes:
            for _ in range(2000):
                key = prefix + "".join(rng.choices(letters, k=size))
                self.assertTrue(inputs.private_tool_name(key) or not inputs.contains_private(key), key)

    def test_only_names_get_the_word_check(self):
        name = LONG_NAMES[1]
        self.assertTrue(inputs.contains_private(name))
        with self.assertRaises(SettingError):
            catalog.entries({"catalog": [{"name": "a.b", "description": "See " + name}]})
        with self.assertRaises(SettingError):
            router._labels({"labels": {name: "One", "other": "Two"}})


class CapTests(_Wire):
    """The hook with the real client and the real cap. Only the network step is replaced."""

    def test_the_daily_cap_holds_beside_every_bad_entry(self):
        for number, (part, bad) in enumerate(BAD):
            with self.subTest(part=part, bad=str(bad)[:40]):
                self.settings = {"daily_call_cap": 1, "catalog": [GOOD, bad]}
                self.now[0] += 86400
                first = self.submit(0.95)
                self.assertEqual((first.failed, len(self.calls)), (False, 1))
                self.assertEqual(first.notice, f"Decision Router skipped 1 catalog entry: 2 ({part}). "
                                               "The other settings apply.")
                second = self.submit()
                self.assertEqual(self.calls, [])
                self.assertIn("Local daily cap reached (1 call)", second.message)
                self.assertEqual(second.notice, first.notice)

    def test_no_value_reaches_the_host(self):
        self.settings = {"catalog": [bad for _, bad in BAD]}
        outcome = self.submit(0.95)
        for name in ("claude", "codex", "agy"):
            shown = json.dumps(host.output(name, outcome.message, outcome.failed, outcome.notice))
            self.assertIn("1 (entry), 2 (name), 3 (name), 4 (name), 5 (description) and 3 more", shown)
            for text in ("zzmark", "zzowner", SECRET, "calendar"):
                self.assertNotIn(text, shown)

    def test_the_note_stays_when_the_request_fails(self):
        self.settings = {"catalog": ["zzmark"]}
        outcome = self.submit("http_error", "http_error")
        self.assertTrue(outcome.failed)
        self.assertIn("skipped 1 catalog entry: 1 (entry)", outcome.notice)

    def test_valid_settings_give_no_note(self):
        self.settings = {"catalog": [GOOD, {"name": LONG_NAMES[0], "description": "Read a pull request"}]}
        self.assertEqual(self.submit(0.95).notice, "")

    def test_another_wrong_setting_still_drops_all_of_them(self):
        self.settings = {"catalog": ["zzmark"], "rrf_k": "60"}
        outcome = self.submit(0.95)
        self.assertTrue(outcome.message.startswith("Invalid local settings (rrf_k: "))
        self.assertEqual(outcome.notice, "")


class ReportTests(LocalCase):
    def test_doctor_lists_positions_and_shows_the_limits_that_apply(self):
        code, report, checks, raw = self.doctor({"catalog": [GOOD, *(bad for _, bad in BAD)], "daily_call_cap": 5})
        self.assertEqual(code, 0)
        self.assertEqual(checks["settings"], (
            "degraded", "skipped_catalog_entries=9:2 (entry), 3 (name), 4 (name), 5 (name), 6 (description) "
                        "and 4 more"))
        self.assertEqual(report["facts"]["daily_call_cap"], 5)
        self.assertEqual(report["facts"]["skipped_catalog_entries"][0], {"position": 2, "part": "entry"})
        self.assertEqual(report["measured"]["vector_index"]["catalog_entries"], 1)
        for text in ("zzmark", "zzowner", SECRET):
            self.assertNotIn(text, raw)
        self.assertEqual(self.doctor({"catalog": [GOOD]})[2]["settings"], ("ok", "valid"))

    def test_index_embeds_the_valid_entries(self):
        self.write({"catalog": [GOOD, BAD[1][1]]})
        sent = []
        with patch.object(catalog, "document_vectors", side_effect=lambda client, records, size, **_: sent.append(records)), \
                patch.object(providers, "_exchange", side_effect=AssertionError("network attempt")), \
                patch("sys.stdout"), patch("sys.stderr") as err:
            self.assertEqual(index.main(), 0)
        self.assertEqual([list(records) for records in sent], [["calendar.list"]])
        self.assertIn("2 (name)", "".join(call.args[0] for call in err.write.call_args_list))


if __name__ == "__main__":
    unittest.main()
