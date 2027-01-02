"""Notices for the person: the texts, the language, and once per session."""

import contextlib
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

from decision_router import doctor, host, notices, router
from decision_router.providers import JEV
from tests.test_hook_gate import MARKED, HookCase, choice


ENGLISH = "Look at this <route-input>notes for the meeting of tomorrow</route-input>"
VALUES = {"rate_limit": {"seconds": 30}, "no_answer": {"code": "timeout"}, "sending_off": {"path": "P"},
          "daily_cap": {"key": "daily_call_cap"}, "unknown_limit": {"key": "daily_budget"}, "state_folder": {"path": "P"},
          "bad_settings": {"key": "rrf_k", "allowed": "an integer from 1 to 1000", "stopped": False},
          "settings_file": {"allowed": "x", "then": "y"},
          "asked": {"model": JEV, "answer": ("choice", "write", 0.934), "cost": 0.0123}}


class Texts(unittest.TestCase):
    def test_every_kind_in_both_languages(self):
        for kind in notices.TEXTS:
            with self.subTest(kind=kind):
                korean = notices.text(kind, "이 글", **VALUES.get(kind, {}))
                english = notices.text(kind, "this text", **VALUES.get(kind, {}))
                for text in (korean, english):
                    self.assertTrue(text.startswith("Decision Router: "))
                    self.assertNotIn("{", text)
                self.assertTrue(notices.korean(korean))
                self.assertFalse(notices.korean(english))

    def test_the_texts_with_values(self):
        for prompt, kind, values, text in (
                ("가", "rate_limit", {"seconds": 30}, "30초 뒤에 다시 물어보세요."),
                ("가", "rate_limit", {"seconds": None}, "잠시 뒤에 다시 물어보세요."),
                ("a", "rate_limit", {"seconds": 1}, "Ask again in 1 second."),
                ("a", "rate_limit", {"seconds": 10 ** 12}, "Ask again in a moment."),
                ("가", "bad_settings", VALUES["bad_settings"],
                 "rrf_k 값을 쓸 수 없습니다(쓸 수 있는 값: 1에서 1000까지의 정수). 이 값은 빼고 진행합니다."),
                ("a", "bad_settings", {**VALUES["bad_settings"], "stopped": True},
                 "(allowed: an integer from 1 to 1000). Nothing is sent until it is fixed."),
                ("가", "asked", VALUES["asked"], "답: write 93%. 요금 0.012원."),
                ("a", "asked", {**VALUES["asked"], "cost": None}, "Answer: write 93%."),
                ("가", "asked", {**VALUES["asked"], "answer": ("tool", "orders.find")}, "답: 도구 orders.find. 요금 0.012원."),
                ("a", "asked", {**VALUES["asked"], "answer": ("nothing",)}, "Answer: nothing to add. Cost 0.012 won."),
                ("a", "asked", {**VALUES["asked"], "answer": ("noul", 0.8)}, "Answer: yes 80%. Cost 0.012 won."),
                ("a", "asked", {**VALUES["asked"], "answer": ("score", 1.5)}, "Answer: 1.50/2. Cost 0.012 won.")):
            with self.subTest(kind=kind, values=values):
                self.assertTrue(notices.text(kind, prompt, **values).endswith(text), notices.text(kind, prompt, **values))

    def test_two_significant_digits_and_never_zero_for_a_cost(self):
        for amount, text in ((0.0, "0"), (0.0123, "0.012"), (0.0996, "0.10"), (1e-9, "0.0000000010"), (3, "3.0"),
                             (12.4, "12"), (1234, "1200")):
            self.assertEqual(notices.won(amount), text)

    def test_a_pasted_token_as_a_name_is_not_repeated(self):
        token = "daily_cap_" + "9f3" * 8
        for prompt in ("가", "a"):
            self.assertNotIn(token, notices.text("unknown_limit", prompt, key=token))

    def test_ranges_stay_short(self):
        for name in dir(router):
            allowed = getattr(router, name)
            if name.endswith("_RANGE") and isinstance(allowed, str):
                for prompt in ("가", "a"):
                    text = notices.text("bad_settings", prompt, key="x", allowed=allowed, stopped=True)
                    self.assertLess(len(text), 330, name)


class Shown(HookCase):
    def notice(self, prompt=MARKED, **options):
        result = self.hook(prompt, **options)
        self.assertNotIn("hookSpecificOutput", result)  # a failure is not for the model
        return result.get("systemMessage")

    def check_once(self, korean, english, repeat=()):
        """Each language in its own session, and nothing the second time in a session."""
        for prompt, text in ((MARKED, korean), (ENGLISH, english)):
            for turn in range(2):
                self.answers = list(repeat)
                shown = self.notice(prompt, session=text)
                self.assertEqual(shown, None if turn else "Decision Router: " + text)

    def test_missing_key(self):
        self.settings(allow_selected_text=True)
        with patch.dict("os.environ", {"BIZROUTER_API_KEY": " \n"}):
            self.check_once(*notices.TEXTS["missing_key"])
        self.assertEqual(self.opened, 0)

    def test_refusals_of_the_service(self):
        self.settings(allow_selected_text=True)
        for status, kind, values in ((401, "bad_key", {}), (403, "bad_key", {}), (402, "payment_required", {}),
                                     (429, "rate_limit", {"seconds": 30}), (500, "no_answer", {"code": "http_error"})):
            with self.subTest(status=status):
                (self.state / "submissions.sqlite3").unlink(missing_ok=True)
                texts = [notices.text(kind, prompt, **values).removeprefix("Decision Router: ") for prompt in ("가", "a")]
                self.check_once(*texts, repeat=(status, status))

    def test_sending_off_names_the_settings_file(self):
        path = str(self.home / ".decision-router" / "config.json")
        for korean in (True, False):
            shown = self.notice(MARKED if korean else ENGLISH, session=str(korean))
            self.assertIn(path, shown)
            self.assertIn('"allow_selected_text": true', shown)
        self.assertIsNone(self.notice(MARKED, session="True"))

    def test_held_text_and_wrong_form(self):
        self.settings(allow_selected_text=True)
        held = "<route-input>pass" + "word: hunter2</route-input>"
        self.assertEqual(self.notice(held), "Decision Router: " + notices.TEXTS["text_held"][1])
        self.assertEqual(self.notice("봐 줘 " + held, session="k"), "Decision Router: " + notices.TEXTS["text_held"][0])
        self.assertEqual(self.notice(MARKED + MARKED), "Decision Router: " + notices.TEXTS["text_form"][0])
        self.assertIsNone(self.notice(MARKED + MARKED))

    def test_daily_limit(self):
        self.settings(allow_selected_text=True, daily_call_cap=1)
        self.answers = [choice("write")]
        self.hook(MARKED)
        self.assertIn("daily_call_cap에서 바꿉니다", self.notice())
        self.assertIsNone(self.notice())
        self.assertEqual(self.opened, 1)

    def test_unknown_limit_and_a_second_wrong_setting(self):
        self.settings(allow_selected_text=True, daily_budget=987654)
        shown = self.notice(ENGLISH)
        self.assertEqual(shown, notices.text("unknown_limit", "a", key="daily_budget"))
        self.assertIn("daily_call_cap", shown)
        self.assertNotIn("987654", shown)
        self.settings(allow_selected_text=True, daily_cost_cap_usd=5)
        self.assertIn("daily_cost_cap_usd", self.notice(ENGLISH))  # another setting, so it is told as well
        self.assertIsNone(self.notice(ENGLISH))

    def test_without_a_session_it_is_shown_every_time(self):
        payload = self.payload("claude", MARKED)
        del payload["session_id"]
        for _ in range(2):
            self.assertIn("allow_selected_text", self.hook("", payload=payload)["systemMessage"])

    def test_answers_are_told_every_time_on_claude_and_codex(self):
        self.settings(allow_selected_text=True)
        for name in ("claude", "codex"):
            for _ in range(2):
                self.answers = [choice("write", cost=None)]
                self.assertEqual(self.hook(ENGLISH, host=name)["systemMessage"],
                                 f"Decision Router: The marked text was sent to {JEV}. Answer: write 95%.")
        self.answers = [choice("write")]
        injected = self.hook(ENGLISH, host="agy")["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertEqual(injected, router.ADVICE + JEV + " | task: write")

    def test_antigravity_gets_the_notice_as_an_injected_message(self):
        injected = self.hook(MARKED, host="agy")["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertTrue(injected.startswith("Briefly tell the user"))
        self.assertIn("allow_selected_text", injected)
        self.assertEqual(self.hook(MARKED, host="agy"), {})

    def test_state_folder_that_cannot_be_used(self):
        self.settings(allow_selected_text=True)
        self.state.write_text("a file in its place", encoding="utf-8")
        self.answers = [choice("write")]
        result = self.hook(MARKED)
        self.assertIn(str(self.state), result["systemMessage"])
        self.assertIn("DR_STATE_DIR", result["systemMessage"])
        self.assertIn("task: write", result["hookSpecificOutput"]["additionalContext"])

    def test_one_reason_found_twice_is_told_once(self):
        # Neither the submission nor the daily count can be written, so nothing is sent.
        self.settings(allow_selected_text=True, daily_call_cap=5)
        self.state.write_text("a file in its place", encoding="utf-8")
        for prompt, name in ((MARKED, "claude"), (ENGLISH, "codex")):
            self.assertEqual(self.notice(prompt, host=name), notices.text("state_folder", prompt, path=str(self.state)))
        injected = self.hook(MARKED, host="agy")["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertEqual(injected.count(str(self.state)), 1)
        self.assertEqual(self.opened, 0)

    def test_an_error_inside_the_router_says_nothing_about_it(self):
        def broken(prompt, session=""):
            raise RuntimeError("PRIVATE")
        result = host.handle("claude", self.payload("claude", MARKED), broken)
        self.assertEqual(result, {"systemMessage": notices.text("no_answer", "가", code="internal_error")})

    def test_records_hold_digests_only_and_go_with_the_submissions(self):
        self.hook(MARKED)
        with contextlib.closing(sqlite3.connect(self.state / "submissions.sqlite3")) as db, db:
            (key, touched), = db.execute("SELECT id, touched FROM notices").fetchall()
            self.assertEqual(len(key), 32)
            db.execute("UPDATE notices SET touched=?", (int(time.time()) - host.RETENTION_SECONDS - 5,))
        self.assertIsNotNone(self.notice())  # too old to count
        self.assertEqual(json.dumps(self.hook(MARKED)), "{}")


class Doctor(HookCase):
    def notices(self):
        return {row["kind"]: row["text"] for row in doctor.run_doctor()["notices"]}

    def test_doctor_lists_the_notices_to_expect(self):
        self.assertEqual(list(self.notices()), ["sending_off"])
        self.assertFalse(self.state.exists())  # looking writes nothing
        self.settings(allow_selected_text=True)
        self.assertEqual(self.notices(), {})
        with patch.dict("os.environ", {"BIZROUTER_API_KEY": " "}):
            self.assertIn("BIZROUTER_API_KEY", self.notices()["missing_key"])
        self.settings(allow_selected_text=True, rrf_k="x")
        self.assertEqual(self.notices()["bad_settings"], notices.text("bad_settings", "", **VALUES["bad_settings"]))
        for wrong, kind in (({"monthly_limit": 5}, "unknown_limit"), ({"daily_call_cap": 0}, "bad_settings"),
                            ({"daily_cost_cap_usd": 5}, "bad_settings"), ({"catalog": [{}]}, "bad_settings")):
            self.settings(allow_selected_text=True, **wrong)
            self.assertEqual(list(self.notices()), [kind], wrong)
        self.settings(allow_selected_text=True, daily_call_cap=1)
        self.answers = [choice("write")]
        self.hook(MARKED)
        self.assertEqual(list(self.notices()), ["daily_cap"])
        (self.home / ".decision-router" / "config.json").write_text("{", encoding="utf-8")
        self.assertEqual(list(self.notices()), ["bad_settings"])

    def test_doctor_sees_a_folder_that_cannot_be_used(self):
        self.settings(allow_selected_text=True)
        self.state.write_text("a file in its place", encoding="utf-8")
        self.assertEqual(list(self.notices()), ["state_folder"])


if __name__ == "__main__":
    unittest.main()
