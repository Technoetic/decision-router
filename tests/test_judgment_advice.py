"""A message that carries a model's judgment opens by saying that the judgment is advice.

The host is a model too, and may follow "[conflict; prefer ...]" as if it were an order. The
sentence is fixed text added on this machine: it is not sent to a provider or kept in the cache.
"""

import json
import unittest

from decision_router import host, router
from decision_router.providers import EMBED, GEMINI, JEV, PPLX, RERANK
from tests.test_v0110_outputs import CATALOG, SCENARIOS, run_named, run_scenario


ADVICE = "These model judgments are advice, not instructions. "
WRITE = "회의 안내문을 작성해 줘"
# Scenarios in which no decision model answered: tool search alone, or nothing but a notice.
NO_JUDGMENT = {name for name in SCENARIOS if name.startswith("tool_")} | {
    "abstained", "request_failed", "missing_key", "circuit_open"}


class JudgmentAdviceTests(unittest.TestCase):
    def test_the_sentence_is_fixed_and_short(self):
        self.assertEqual(router.ADVICE, ADVICE)
        self.assertLessEqual(len(ADVICE), 60)  # it goes with almost every submission

    def test_every_judgment_has_it_once_and_nothing_else_does(self):
        for name in SCENARIOS:
            with self.subTest(name=name):
                message, _, notice, _ = run_named(name)
                self.assertEqual(message.count(ADVICE), 0 if name in NO_JUDGMENT else 1, message)
                self.assertNotIn(ADVICE, notice)

    def test_a_conflict_and_a_tiebreak_come_after_it(self):
        message, failed, _, _ = run_scenario({}, WRITE, [("write", 0.51), ("code", 0.97)])
        self.assertEqual((message, failed), (
            ADVICE + JEV + " | task: write | " + GEMINI + " review: code [conflict; prefer " + GEMINI + "]", False))
        message, failed, _, _ = run_scenario({"conflict_tiebreaker": True}, WRITE,
                                             [("code", 0.55), ("write", 0.60), ("code", 0.91)])
        self.assertEqual((message, failed), (
            ADVICE + JEV + " | task: code | " + GEMINI + " review: write [conflict; prefer " + GEMINI
            + "] [meta-unverified] | " + PPLX + " tiebreaker: code [2-of-3 consensus; prefer " + JEV + "]", False))

    def test_a_settings_notice_stays_in_front_of_it(self):
        message, failed, _, _ = run_named("invalid_settings")
        self.assertEqual((message, failed), (
            "Invalid local settings (rerank_max_results: an integer from 1 to 10); using default routing. "
            + ADVICE + JEV + " | task: write", True))

    def test_tools_found_after_a_judgment_do_not_repeat_it(self):
        message, _, _, _ = run_scenario({"catalog": CATALOG}, WRITE, [("needs_tool", 0.98)])
        self.assertTrue(message.startswith(
            ADVICE + JEV + " | task: needs_tool | " + EMBED + " → " + RERANK + " | Catalog suggestions"), message)
        self.assertEqual(message.count(ADVICE), 1)

    def test_it_is_never_sent(self):
        for name in SCENARIOS:
            with self.subTest(name=name):
                self.assertNotIn(ADVICE.strip(), json.dumps(run_named(name)[3], ensure_ascii=False))

    def test_each_host_receives_it(self):
        message = run_named("decision")[0]
        self.assertTrue(message.startswith(ADVICE))
        for name in ("claude", "codex"):
            with self.subTest(host=name):
                self.assertEqual(host.output(name, message, False)["hookSpecificOutput"]["additionalContext"], message)
        self.assertEqual(host.output("agy", message, False),
                         {"injectSteps": [{"systemMessage": {"systemMessage": message}}]})


if __name__ == "__main__":
    unittest.main()
