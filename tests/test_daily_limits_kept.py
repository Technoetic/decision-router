"""Settings that are wrong somewhere must not lift a daily limit.

A valid limit stays in force. A limit that is set, or may be, and cannot be applied stops sending. Without a limit
nothing changes. The hook runs with the real client and the real cap. Only the network step is replaced.
"""

import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from decision_router import cache, catalog, router
from decision_router.providers import EMBED, GEMINI, JEV, PPLX, RERANK, WIZ
from tests.test_v0110_daily_cap import ADVICE, _Wire
from tests.test_v0210_doctor_fixes import LocalCase


PRICES = {model: {"input": 1, "output": 0} for model in (JEV, WIZ, GEMINI, EMBED, RERANK)}
# One wrong setting for each part of the code that validates settings.
WRONG = (
    {"rrf_k": "60"}, {"fusion": "zz"}, {"catalog": "zz"}, {"labels": {"one": "Only one"}}, {"telemetry": "yes"},
    {"calibration": {"threshold": 2}}, {"bandit": {"enabled": "zz"}}, {"code_search": 5}, {"shadow_policy": 5},
    {"intervention_guard": 5}, {"budget_pacing": {"zz": 1}}, {"cost_prices": {"zz-model": {}}},
    {"fallback_models": []}, {"rerank_min_score": 10 ** 400},
)
LIMITS = (
    ({"daily_call_cap": 1}, "1 call"),
    ({"daily_bucket_caps": {"cheap": 1}}, "cheap"),
    # A decision reply costs 0.001 USD at these prices.
    ({"daily_cost_cap_usd": 0.0005, "cost_prices": PRICES}, "est. $0.001"),
)
BAD_LIMITS = (
    ({"daily_call_cap": 0}, "daily_call_cap"), ({"daily_call_cap": "10"}, "daily_call_cap"),
    ({"daily_call_cap": True}, "daily_call_cap"), ({"daily_call_cap": 987654}, "daily_call_cap"),
    ({"daily_cost_cap_usd": 5}, "daily_cost_cap_usd"),
    ({"daily_cost_cap_usd": 5, "cost_prices": {JEV: PRICES[JEV]}}, "daily_cost_cap_usd"),
    ({"daily_cost_cap_usd": 10 ** 400, "cost_prices": PRICES}, "daily_cost_cap_usd"),
    ({"daily_cost_cap_usd": 5, "cost_prices": {**PRICES, "zz-model": {}}}, "cost_prices"),
    ({"daily_bucket_caps": {"cheap": 0}}, "daily_bucket_caps"), ({"daily_bucket_caps": 5}, "daily_bucket_caps"),
)
STOPPED = "; nothing was sent or billed, because a daily cap is set or may be set and cannot be applied."


class LimitTests(_Wire):
    def daily_cap(self, policy):
        if router_has_no_limit(policy):
            return None
        return cache.DailyCap(policy.daily_call_cap, policy.daily_cost_cap_usd, policy.cost_prices,
                              bucket_caps=policy.daily_bucket_caps, clock=lambda: self.now[0])

    def test_a_valid_limit_holds_beside_every_wrong_setting(self):
        for limit, shown in LIMITS:
            for wrong in WRONG:
                if "cost_prices" in limit and "cost_prices" in wrong:
                    continue
                with self.subTest(limit=limit, wrong=str(wrong)[:50]):
                    self.now[0] += 86400
                    self.settings = {**limit, **wrong}
                    first = self.submit(0.95)
                    self.assertEqual(self.calls, [JEV])
                    self.assertIn("); using default routing under the daily cap. ", first.message)
                    self.assertTrue(first.failed)
                    second = self.submit()
                    self.assertEqual(self.calls, [])
                    self.assertIn("nothing was sent or billed for this submission", second.message)
                    self.assertIn(shown, second.message)

    def test_calls_made_before_the_mistake_count(self):
        self.settings = {"daily_call_cap": 2}
        self.submit(0.95)
        self.settings["rrf_k"] = "60"
        self.submit(0.95)
        self.assertEqual(self.calls, [JEV])
        self.submit()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.usage_rows(), [("2026-12-14", 2, 0, 0.0)])

    def test_a_limit_that_cannot_be_applied_stops_sending(self):
        for bad, key in BAD_LIMITS:
            for wrong in ({}, {"rrf_k": "60"}):
                with self.subTest(bad=str(bad)[:60], wrong=wrong):
                    self.settings = {**bad, **wrong}
                    outcome = self.submit()
                    self.assertEqual(self.calls, [])
                    self.assertTrue(outcome.message.startswith(f"Invalid local settings ({key}: "), outcome.message)
                    self.assertTrue(outcome.message.endswith(STOPPED), outcome.message)
                    self.assertEqual((outcome.failed, outcome.notice), (True, ""))

    def test_a_second_limit_that_is_wrong_stops_sending_too(self):
        self.settings = {"daily_call_cap": 5, "daily_cost_cap_usd": 5}
        self.assertTrue(self.submit().message.endswith(STOPPED))

    def test_without_a_limit_nothing_changes(self):
        for limits in ({}, {"daily_call_cap": None, "daily_cost_cap_usd": None, "daily_bucket_caps": None},
                       {"daily_bucket_caps": {"cheap": None}}):
            for wrong in WRONG:
                with self.subTest(limits=limits, wrong=str(wrong)[:50]):
                    self.settings = {**limits, **wrong}
                    outcome = self.submit(0.95)
                    self.assertEqual(self.calls, [JEV])
                    self.assertTrue(outcome.message.endswith("); using default routing. " + ADVICE + JEV + " | task: write"))
        self.assertEqual(list(self.state.iterdir()), [])

    def test_a_cost_cap_without_a_pplx_price_keeps_pplx_out(self):
        self.settings = {**LIMITS[2][0], "daily_cost_cap_usd": 1, "decision_model": PPLX}
        outcome = self.submit(0.95, text="pplx-decider: write a notice")
        self.assertEqual(self.calls, [JEV])
        self.assertIn("(daily_cost_cap_usd: ", outcome.message)

    def test_wrong_settings_keep_nothing_but_the_limits(self):
        policy, _, stopped = router.after_settings_error(
            {"daily_call_cap": 3, "telemetry": True, "decision_model": PPLX, "cost_prices": PRICES, "rrf_k": 0},
            ValueError())
        self.assertEqual((policy, stopped), (router.Policy(daily_call_cap=3), False))


def router_has_no_limit(policy):
    return (policy.daily_call_cap, policy.daily_cost_cap_usd, policy.daily_bucket_caps) == (None, None, None)


class FileCase(LocalCase):
    def assert_stopped(self, allowed):
        outcome = self.route("write a greeting")
        self.assertEqual(outcome.message, f"Invalid local settings (configuration: {allowed})" + STOPPED)
        self.assertTrue(outcome.failed)
        self.assertEqual(self.doctor()[2]["daily_usage"], ("failed", "nothing_is_sent:daily_limit_not_applied"))

    def link(self, link, target, *, folder=True):
        """A symbolic link. On Windows a folder gets a junction, which needs no special right."""
        if os.name == "nt" and folder:
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
            return
        try:
            link.symlink_to(target, target_is_directory=folder)
        except OSError:
            self.skipTest("this account cannot make symbolic links")

    def unlink_folder(self, link):
        os.rmdir(link) if os.name == "nt" else link.unlink()


class FileTests(FileCase):
    """A settings file that cannot be read as settings."""

    def outcome(self, data):
        self.config.write_bytes(data)
        return self.route("write a greeting")

    def test_text_that_names_a_limit_stops_sending(self):
        texts = ['{"daily_call_cap": 5,', '{"daily_call_cap": 5 "fusion": "rrf"}', "{'daily_cost_cap_usd': 5}",
                 '{daily_bucket_caps: {"cheap": 5}}', '{"daily_call_cap" 5}', '["daily_call_cap", 5',
                 '// caps\n{"daily_call_cap": 5}', '{"daily_call_cap": null, "daily_cost_cap_usd": 2,']
        cases = [text.encode() for text in texts] + [texts[0].encode("utf-16"), texts[0].encode("utf-16-le"),
                 b'{"x": "' + b"z" * catalog.MAX_CONFIG_BYTES + b'", "daily_call_cap": 5}']
        for data in cases:
            with self.subTest(data=data[:40]):
                outcome = self.outcome(data)
                self.assertTrue(outcome.message.endswith(STOPPED), outcome.message)
                self.assertTrue(outcome.failed)
                self.assertFalse(self.state.exists())

    def test_text_without_a_limit_goes_on_as_before(self):
        for text in ("", "{", '["x"]', "[" * 100000, '{"daily_call_cap": null, "fusion": }',
                     '{"daily_call_cap" : null, "daily_cost_cap_usd":null, "daily_bucket_caps":\n null,',
                     '{"my_daily_call_caps": 5,'):
            for encoding in ("utf-8", "utf-16"):
                with self.subTest(text=text[:40], encoding=encoding):
                    self.assertIn("; using default routing. ", self.outcome(text.encode(encoding)).message)

    def test_a_file_that_cannot_be_read_stops_sending(self):
        self.write({})
        with patch.object(Path, "open", side_effect=PermissionError(13, "denied")):
            self.assertTrue(self.route("write a greeting").message.endswith(STOPPED))
        os.environ["DR_CONFIG"] = "settings.json"
        self.assertTrue(self.route("write a greeting").message.endswith(STOPPED))
        os.environ["DR_CONFIG"] = str(self.config)
        with patch.object(catalog, "MAX_LIMIT_SEARCH_BYTES", 10):
            self.assertTrue(self.outcome(b"{" + b" " * 20).message.endswith(STOPPED))

    def test_no_settings_file_is_no_error(self):
        self.assertNotIn("Invalid", self.route("write a greeting").message)

    def test_a_named_path_that_is_no_file_stops_sending(self):
        self.config.mkdir()
        self.assert_stopped("a readable file")
        self.config.rmdir()
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.config)  # opening it would wait for a writer
            self.assert_stopped("a readable file")
            self.config.unlink()
        self.link(self.config, self.root / "gone.json", folder=False)
        self.assert_stopped("a readable file")
        self.config.unlink()
        if os.name == "posix":
            os.environ["DR_CONFIG"] = os.devnull
            self.assertNotIn("Invalid", self.route("write a greeting").message)

    def test_a_permission_error_is_not_taken_for_no_file(self):
        self.write({"daily_call_cap": 5})
        real = Path.stat

        def denied(path, **kwargs):
            if path == self.config:
                raise PermissionError(13, "denied")
            return real(path, **kwargs)

        # Path.is_file() says False here since Python 3.14.
        with patch.object(Path, "stat", denied), patch.object(Path, "is_file", return_value=False):
            self.assert_stopped("a readable file")


class HomeFolderTests(FileCase):
    """Something in a settings folder's place in the home folder that is not read."""

    FOLDERS = (".decision-router", *catalog._LEGACY_FOLDERS)

    def setUp(self):
        super().setUp()
        del os.environ["DR_CONFIG"]
        self.real = self.root / "real"
        self.real.mkdir()

    def goes_on(self):
        outcome = self.route("write a greeting")
        self.assertNotIn("Invalid", outcome.message)
        self.assertNotIn("nothing was sent", outcome.message)

    def test_a_linked_folder_stops_sending_only_with_a_settings_file_in_it(self):
        for name in self.FOLDERS:
            with self.subTest(folder=name):
                link = self.root / name
                self.link(link, self.real)
                self.goes_on()
                (self.real / "config.json").write_text('{"daily_call_cap": 5}', encoding="utf-8")
                self.assert_stopped(catalog._HOME_FILE_RANGE)
                (self.real / "config.json").unlink()
                self.unlink_folder(link)

    def test_a_link_to_no_folder_stops_sending(self):
        for name in self.FOLDERS:
            with self.subTest(folder=name):
                gone = self.root / "gone"
                gone.mkdir()
                link = self.root / name
                self.link(link, gone)
                gone.rmdir()
                self.assert_stopped(catalog._HOME_FILE_RANGE)
                self.unlink_folder(link)

    def test_a_file_in_the_place_of_the_folder_stops_sending(self):
        for name in self.FOLDERS:
            with self.subTest(folder=name):
                (self.root / name).write_text('{"daily_call_cap": 5}', encoding="utf-8")
                self.assert_stopped(catalog._HOME_FILE_RANGE)
                (self.root / name).unlink()

    def test_a_folder_or_a_dead_link_in_the_place_of_the_file_stops_sending(self):
        for name in self.FOLDERS:
            with self.subTest(folder=name):
                path = self.root / name / "config.json"
                path.mkdir(parents=True)
                self.assert_stopped(catalog._FILE_RANGE)
                path.rmdir()
                self.link(path, self.root / "gone.json", folder=False)
                self.assert_stopped(catalog._HOME_FILE_RANGE)
                path.unlink()
                path.parent.rmdir()

    def test_an_older_settings_file_behind_an_empty_linked_folder_stops_sending(self):
        self.link(self.root / self.FOLDERS[0], self.real)
        (self.root / self.FOLDERS[2]).mkdir()
        self.goes_on()
        (self.root / self.FOLDERS[2] / "config.json").write_text('{"daily_call_cap": 5}', encoding="utf-8")
        self.assert_stopped(catalog._HOME_FILE_RANGE)

    def test_a_linked_file_in_a_real_folder_is_read(self):
        (self.real / "config.json").write_text('{"daily_call_cap": 5}', encoding="utf-8")
        (self.root / self.FOLDERS[0]).mkdir()
        self.link(self.root / self.FOLDERS[0] / "config.json", self.real / "config.json", folder=False)
        self.assertEqual(catalog.config(), {"daily_call_cap": 5})

    def test_nothing_there_is_no_error(self):
        self.goes_on()
        for name in self.FOLDERS:
            (self.root / name).mkdir()
        self.goes_on()


class DoctorTests(LocalCase):

    def test_doctor_says_which_limits_the_hook_applies(self):
        _, report, checks, _ = self.doctor({"daily_call_cap": 5, "rrf_k": "60"})
        self.assertEqual(checks["settings"], ("failed", "invalid:rrf_k"))
        self.assertEqual((report["facts"]["daily_call_cap"], checks["daily_usage"]), (5, ("ok", "calls=0")))
        for bad, key in BAD_LIMITS:
            with self.subTest(key=key):
                _, _, checks, _ = self.doctor({**bad, "rrf_k": "60"})
                self.assertEqual(checks["settings"], ("failed", "invalid:" + key))
                self.assertEqual(checks["daily_usage"], ("failed", "nothing_is_sent:daily_limit_not_applied"))
        self.config.write_bytes(b'{"daily_call_cap": 5,')
        self.assertEqual(self.doctor()[2]["daily_usage"], ("failed", "nothing_is_sent:daily_limit_not_applied"))
        self.config.write_bytes(b"{")
        self.assertEqual(self.doctor()[2]["daily_usage"], ("skipped", "caps_disabled"))


if __name__ == "__main__":
    unittest.main()
