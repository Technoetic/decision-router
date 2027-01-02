"""A misspelled name of a daily limit stops sending. Before, the settings had no limit and nothing said so."""

import json
import unittest

from decision_router import router
from decision_router.calibration import SettingError
from decision_router.providers import JEV
from tests import test_daily_limits_kept as kept
from tests.test_v0110_daily_cap import _Wire
from tests.test_v0210_doctor_fixes import LocalCase


CALL, COST, BUCKETS = "daily_call_cap", "daily_cost_cap_usd", "daily_bucket_caps"
MISSPELLED = {
    CALL: ("daily_call_cpa", "daly_call_cap", "daily_calls_cap", "daily_cap", "dailyCallCap", "DAILY_CALL_CAP",
           "daily-call-cap", "daily call cap", "daily_call_cap ", "\u200bdaily_call_cap", "daily_call_cap_old"),
    COST: ("daily_cost_cpa_usd", "daily_cost_cap", "daily_cost_usd", "dailyCostCapUsd"),
    BUCKETS: ("daily_bucket_cap", "daily_buckets_caps", "dailyBucketCaps"),
}
# Any other unknown name that speaks of a cap, a limit or a budget. The notice names daily_call_cap.
UNKNOWN = ("monthly_call_cap", "daily_call_limit", "DailyBudget", "max-budget", "\uff23\uff21\uff30", "b\u200budget",
           "limits", "spendLimitUsd")
# Names that mean something else, notes, and limits set aside with a comment mark.
OTHER = ("_comment", "$schema", "note", "version", "daily_note", "_monthly_budget", "#limit", "_daily_call_cap", "__daily_cost_cap_usd", "//daily_call_cap", "#daily_bucket_caps", "하루_상한", "")


def one_letter_typos(name):
    for i in range(len(name) + 1):
        yield name[:i] + name[i + 1:]
        yield name[:i] + name[i + 1:i + 2] + name[i:i + 1] + name[i + 2:]
        for letter in "aeqxz_-":
            yield name[:i] + letter + name[i:]
            yield name[:i] + letter + name[i + 1:]


class NameTests(unittest.TestCase):
    def named(self, settings):
        try:
            router._check_limit_names(settings)
        except SettingError as error:
            self.assertEqual(error.allowed, router.LIMIT_NAME_RANGE)
            return error.key
        return None

    def test_every_typo_of_one_letter_names_the_limit(self):
        for limit in MISSPELLED:
            for typo in set(one_letter_typos(limit)) - router.SETTINGS_KEYS:
                if not typo.startswith("_"):
                    self.assertEqual(self.named({typo: 5}), limit, typo)

    def test_names_that_stop_and_names_that_do_not(self):
        for limit, names in MISSPELLED.items():
            for name in names:
                self.assertEqual(self.named({name: 5}), limit, name)
        for name in UNKNOWN:
            self.assertEqual(self.named({name: 5}), CALL, name)
            self.assertEqual(self.named({name: 5, CALL: 5}), CALL, name)  # the other limit still does not apply
            self.assertIsNone(self.named({name: None}), name)
        self.assertIsNone(self.named(dict.fromkeys(OTHER, 5)))

    def test_no_real_setting_is_near_a_limit(self):
        for key in router.SETTINGS_KEYS - set(MISSPELLED) - {"usage_boost_cap", "budget_pacing"}:
            self.assertIsNone(self.named({key + "s": 5}), key)


class HookTests(_Wire):
    daily_cap = kept.LimitTests.daily_cap

    def assert_stopped(self, limit):
        outcome = self.submit()
        self.assertEqual(self.calls, [])
        self.assertEqual(outcome.message, f"Invalid local settings ({limit}: {router.LIMIT_NAME_RANGE})" + kept.STOPPED)
        self.assertEqual((outcome.failed, outcome.notice), (True, ""))

    def test_nothing_is_sent_and_the_message_names_the_limit_only(self):
        for limit, names in MISSPELLED.items():
            for name in names:
                with self.subTest(name=name):
                    self.settings = {name: 5}
                    self.assert_stopped(limit)
        self.assertEqual(list(self.state.iterdir()), [])

    def test_a_wrong_setting_beside_it_does_not_hide_it(self):
        for wrong in (*kept.WRONG, {"budget_pacing": {"enabled": True}}):
            with self.subTest(wrong=str(wrong)[:50]):
                self.settings = {"daily_call_cpa": 5, **wrong}
                self.assert_stopped(CALL)

    def test_a_misspelled_limit_stops_beside_another_valid_limit(self):
        self.settings = {CALL: 5, "daily_cost_cpa_usd": 5}
        self.assert_stopped(COST)

    def test_the_limit_under_its_own_name_makes_the_other_key_harmless(self):
        for limit, _ in kept.LIMITS:
            name = next(iter(limit))
            with self.subTest(limit=name):
                self.now[0] += 86400
                self.settings = {**limit, name + "_old": 5}
                self.assertNotIn("Invalid", self.submit(0.95).message)
                self.assertEqual(self.calls, [JEV])
                self.submit()
                self.assertEqual(self.calls, [])
        self.settings = {CALL: None, "daily_call_cpa": 5}  # null means that no limit is set
        self.assert_stopped(CALL)

    def test_other_names_and_null_change_nothing(self):
        self.settings = {}
        plain = self.submit(0.95)
        for settings in (dict.fromkeys(OTHER, 5), {"daily_call_cpa": None}):
            self.settings = settings
            self.assertEqual(self.submit(0.95), plain)
            self.assertEqual(self.calls, [JEV])
        self.assertEqual(list(self.state.iterdir()), [])

    def test_a_misspelled_bucket_stops_too(self):
        self.settings = {BUCKETS: {"cheep": 5}}
        outcome = self.submit()
        self.assertEqual(self.calls, [])
        self.assertTrue(outcome.message.endswith(kept.STOPPED), outcome.message)


class DoctorTests(LocalCase):
    def test_doctor_fails_and_shows_the_name_by_its_own_rule(self):
        secret = "daily_call_cap_" + "9f3"
        for name, shown in (("daily_call_cpa", "unknown_keys=1:daily_call_cpa"), (secret, "unknown_keys=1")):
            with self.subTest(name=name):
                code, report, checks, raw = self.doctor({name: 987654321})
                self.assertEqual((code, report["ready"]), (1, False))
                self.assertEqual(checks["settings"], ("failed", f"invalid:{CALL};{shown}"))
                self.assertEqual(checks["daily_usage"], ("failed", "nothing_is_sent:daily_limit_not_applied"))
                self.assertFalse(report["facts"]["config_valid"])
                self.assertNotIn("987654321", raw)
                self.assertNotIn(secret, raw)
                self.assertNotIn(json.dumps(name), self.route("write a greeting").message)

    def test_a_limit_set_aside_is_only_an_unknown_key(self):
        code, _, checks, _ = self.doctor({"_daily_call_cap": 5})
        self.assertEqual((code, checks["settings"]), (0, ("degraded", "unknown_keys=1:_daily_call_cap")))


if __name__ == "__main__":
    unittest.main()
