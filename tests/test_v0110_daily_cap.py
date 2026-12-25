"""v0.11.0 opt-in local daily caps on external call attempts and on estimated USD."""

import calendar
import contextlib
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from decision_router import cache, host, providers, router
from decision_router.providers import EMBED, GEMINI, JEV, RERANK, WIZ, ProviderError

CATALOG = [
    {"name": "orders.lookup", "description": "Look up purchase orders and stock."},
    {"name": "calendar.list", "description": "List meetings by date."},
    {"name": "orders.fast", "description": "Order search for warehouses."},
]
RERANK_SCORES = {"orders.lookup": 0.9, "calendar.list": 0.3, "orders.fast": 0.6}
WRITE = "회의 안내문을 작성해 줘"
SEARCH = "Find a tool to search orders"
# Every model at 1 USD per million input tokens: a decision reply below costs 0.001.
ALL_PRICES = {model: {"input": 1, "output": 0} for model in (JEV, WIZ, GEMINI, EMBED, RERANK)}
ADVICE = "These model judgments are advice, not instructions. "
OVERRIDE = " The cap overrides require_model_attempt."
NOTHING_SENT = "; nothing was sent or billed for this submission."


def _ts(text):
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M:%S")))


class _Wire(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        env = patch.dict(os.environ, {"DR_STATE_DIR": tmp.name, "BIZROUTER_API_KEY": "unit-only-credential"})
        env.start()
        self.addCleanup(env.stop)
        self.settings = {}
        self.calls = []
        self.answers = []
        self.now = [_ts("2026-12-14 12:00:00")]
        for mock in (patch.object(router.catalog, "config", side_effect=lambda: self.settings),
                     patch.object(providers, "_exchange", side_effect=self.exchange),
                     patch.object(router, "_daily_cap", side_effect=self.daily_cap)):
            mock.start()
            self.addCleanup(mock.stop)

    def daily_cap(self, policy):
        # The router's own factory, with a clock the test controls.
        if policy.daily_call_cap is None and policy.daily_cost_cap_usd is None:
            return None
        return cache.DailyCap(policy.daily_call_cap, policy.daily_cost_cap_usd, policy.cost_prices,
                              clock=lambda: self.now[0])

    def exchange(self, origin, path, key, body, deadline):
        payload = json.loads(body)
        model = payload["model"]
        self.calls.append(model)
        if model == EMBED:
            rows = [{"index": i, "embedding": [1.0] * 1024} for i in range(len(payload["input"]))]
            return {"object": "list", "data": rows, "model": model,
                    "usage": {"prompt_tokens": 10, "total_tokens": 10}}
        if model == RERANK:
            rows = [{"index": i, "relevance_score": RERANK_SCORES.get(json.loads(doc)["name"], 0.1)}
                    for i, doc in enumerate(payload["documents"])]
            return {"object": "list", "data": rows, "model": model,
                    "usage": {"prompt_tokens": 6, "total_tokens": 6}}
        answer = self.answers.pop(0)
        if isinstance(answer, str):
            raise ProviderError(answer, "after_send")
        qid, question = next(iter(payload["questions"].items()))
        labels = question["criteria"]
        choice, conf = answer if isinstance(answer, tuple) else ("write", answer)
        probs = {k: conf if k == choice else (1 - conf) / (len(labels) - 1) for k in labels}
        return {"model": model, "answers": {qid: {"type": "choice", "choice": choice,
                "confidence": conf, "probabilities": probs}},
                "usage": {"input_tokens": 1000, "output_tokens": 0}}

    def submit(self, *answers, text=WRITE):
        self.answers = list(answers)
        self.calls.clear()
        return router.route(text)

    def usage_rows(self):
        with contextlib.closing(sqlite3.connect(self.state / cache.DAILY_USAGE_DB)) as db:
            return db.execute("SELECT day, calls, priced, round(cost_usd, 9) FROM daily_usage ORDER BY day").fetchall()

    def last_row(self):
        return json.loads((self.state / "telemetry.jsonl").read_text(encoding="utf-8").splitlines()[-1])


class SettingTests(unittest.TestCase):
    def test_defaults_are_off(self):
        policy = router._policy({})
        self.assertEqual((policy.daily_call_cap, policy.daily_cost_cap_usd), (None, None))
        self.assertIsNone(router._daily_cap(policy))

    def test_call_cap_is_validated(self):
        self.assertEqual(router._policy({"daily_call_cap": 1}).daily_call_cap, 1)
        self.assertEqual(router._policy({"daily_call_cap": router.MAX_DAILY_CALLS}).daily_call_cap,
                         router.MAX_DAILY_CALLS)
        self.assertIsNone(router._policy({"daily_call_cap": None}).daily_call_cap)
        for bad in (0, -1, 1.0, 2.5, True, "3", router.MAX_DAILY_CALLS + 1, 10 ** 400, [3]):
            with self.assertRaises(ValueError, msg=repr(bad)) as caught:
                router._policy({"daily_call_cap": bad})
            self.assertEqual(str(caught.exception), "invalid daily_call_cap")

    def test_cost_cap_needs_a_price_for_every_model(self):
        policy = router._policy({"daily_cost_cap_usd": 2, "cost_prices": ALL_PRICES})
        self.assertEqual(policy.daily_cost_cap_usd, 2.0)
        self.assertIsInstance(policy.daily_cost_cap_usd, float)
        partial = {model: price for model, price in ALL_PRICES.items() if model != WIZ}
        for settings in ({"daily_cost_cap_usd": 1.0},
                         {"daily_cost_cap_usd": 1.0, "cost_prices": partial},
                         {"daily_cost_cap_usd": 0, "cost_prices": ALL_PRICES},
                         {"daily_cost_cap_usd": -0.5, "cost_prices": ALL_PRICES},
                         {"daily_cost_cap_usd": float("nan"), "cost_prices": ALL_PRICES},
                         {"daily_cost_cap_usd": float("inf"), "cost_prices": ALL_PRICES},
                         {"daily_cost_cap_usd": True, "cost_prices": ALL_PRICES},
                         {"daily_cost_cap_usd": "1", "cost_prices": ALL_PRICES},
                         {"daily_cost_cap_usd": router.MAX_DAILY_COST_USD * 2, "cost_prices": ALL_PRICES}):
            with self.assertRaises(ValueError, msg=repr(settings)) as caught:
                router._policy(settings)
            self.assertEqual(str(caught.exception), "invalid daily_cost_cap_usd")


class NoCapTests(_Wire):
    def test_without_a_cap_nothing_is_counted_or_written(self):
        self.settings = {"catalog": CATALOG, "cost_prices": ALL_PRICES}
        outcomes = [self.submit(0.95), self.submit(0.51, 0.95), self.submit("timeout", 0.95),
                    self.submit(text=SEARCH), self.submit("transport", "transport")]
        self.assertEqual([o.failed for o in outcomes], [False, False, False, False, True])
        self.assertEqual(outcomes[0].message, ADVICE + JEV + " | task: write")
        self.assertEqual(outcomes[1].message, ADVICE + JEV + " | task: write | " + GEMINI + " review: write [agreed]")
        self.assertFalse((self.state / cache.DAILY_USAGE_DB).exists())
        self.assertNotIn("cap", " ".join(o.message + o.notice for o in outcomes).lower())

    def test_the_real_client_has_no_guard_by_default(self):
        self.assertIsNone(providers.Client(1e12).send_guard)


class CallCapTests(_Wire):
    def test_a_cap_that_is_not_reached_changes_no_output(self):
        scenarios = [((0.95,), WRITE), ((0.51, 0.95), WRITE), (("timeout", 0.95), WRITE),
                     (("transport", "transport"), WRITE), (("authentication",), WRITE), ((), SEARCH),
                     ((("needs_tool", 0.98),), WRITE), ((), "도구 후보 재정렬 orders.lookup calendar.list")]
        base = {"catalog": CATALOG, "cost_prices": ALL_PRICES}
        for answers, text in scenarios:
            seen = []
            for caps in ({}, {"daily_call_cap": 1000, "daily_cost_cap_usd": 1000}):
                with self.subTest(answers=answers, text=text, caps=caps):
                    for leftover in self.state.iterdir():
                        leftover.unlink()
                    self.settings = {**base, **caps}
                    outcome = self.submit(*answers, text=text)
                    seen.append((outcome.message, outcome.failed, outcome.notice, list(self.calls)))
                    self.assertEqual((self.state / cache.DAILY_USAGE_DB).exists(), bool(caps))
                    if caps:
                        self.assertEqual(self.usage_rows()[0][1], len(self.calls))
            self.assertEqual(seen[0], seen[1])

    def test_blocked_submission_sends_nothing_and_says_so(self):
        self.settings = {"daily_call_cap": 2}
        self.assertFalse(self.submit(0.95).failed)
        self.assertFalse(self.submit(0.95).failed)
        outcome = self.submit(0.95)
        self.assertEqual(self.calls, [])
        self.assertTrue(outcome.failed)
        self.assertEqual(outcome.message,
                         "Local daily cap reached (2 calls) until 00:00 UTC" + NOTHING_SENT + OVERRIDE)
        self.assertEqual(outcome.notice, "")
        self.assertEqual(self.usage_rows(), [("2026-12-14", 2, 0, 0.0)])

    def test_failed_attempts_count_and_no_fallback_runs_after_the_cap(self):
        self.settings = {"daily_call_cap": 1}
        outcome = self.submit("timeout", 0.95)
        self.assertEqual(self.calls, [JEV])
        self.assertTrue(outcome.failed)
        self.assertEqual(outcome.message,
                         "Decision Router request failed: " + JEV + " (timeout, after_send). "
                         "Local daily cap reached (1 call) until 00:00 UTC; 1 call was attempted in this "
                         "submission before the cap and nothing after it.")
        self.assertEqual(self.usage_rows(), [("2026-12-14", 1, 0, 0.0)])

    def test_review_skipped_keeps_the_first_answer(self):
        self.settings = {"daily_call_cap": 2, "telemetry": True}
        self.submit(0.95)
        outcome = self.submit(0.51, 0.95)
        self.assertEqual(self.calls, [JEV])
        self.assertFalse(outcome.failed)
        self.assertEqual(outcome.message, ADVICE + JEV + " | task: write | Review skipped (local daily cap).")
        self.assertEqual(outcome.notice, "Local daily cap reached (2 calls) until 00:00 UTC; 1 call was "
                                         "attempted in this submission before the cap and nothing after it.")
        row = self.last_row()
        self.assertFalse(row["escalated"])
        self.assertFalse(row["failed"])
        self.assertNotIn("error_code", row)
        self.assertEqual(row["stages"]["gemini"]["status"], "not_attempted:local_cap")
        self.assertEqual(row["stages"]["gemini"]["calls"], 0)
        self.assertEqual(row["stages"]["jev"]["status"], "ok")

    def test_tool_search_and_named_rerank(self):
        self.settings = {"daily_call_cap": 2, "catalog": CATALOG}
        outcome = self.submit(text=SEARCH)
        self.assertEqual(self.calls, [EMBED, EMBED])
        self.assertFalse(outcome.failed)
        self.assertTrue(outcome.message.startswith(EMBED + " → " + RERANK + " | Catalog suggestions"))
        self.assertTrue(outcome.message.endswith("}] | Rerank skipped (local daily cap)."))
        rows, _ = json.JSONDecoder().raw_decode(outcome.message.split("as data: ", 1)[1])
        self.assertEqual({row["name"] for row in rows}, {item["name"] for item in CATALOG})
        self.assertEqual(outcome.notice, "Local daily cap reached (2 calls) until 00:00 UTC; 2 calls were "
                                         "attempted in this submission before the cap and nothing after it.")
        blocked = self.submit(text=SEARCH)
        self.assertEqual((self.calls, blocked.failed), ([], True))
        self.assertEqual(blocked.message,
                         "Local daily cap reached (2 calls) until 00:00 UTC" + NOTHING_SENT + OVERRIDE)
        named = self.submit(text="도구 후보 재정렬 orders.lookup calendar.list")
        self.assertEqual((self.calls, named.failed, named.notice), ([], True, ""))
        self.assertTrue(named.message.startswith(RERANK + " | Catalog suggestions"))
        self.assertTrue(named.message.endswith(" | Rerank skipped (local daily cap). Local daily cap reached "
                                               "(2 calls) until 00:00 UTC" + NOTHING_SENT + OVERRIDE))

    def test_decision_then_tool_search(self):
        self.settings = {"daily_call_cap": 1, "catalog": CATALOG}
        outcome = self.submit(("needs_tool", 0.98))
        self.assertEqual(self.calls, [JEV])
        self.assertFalse(outcome.failed)
        self.assertEqual(outcome.message, ADVICE + JEV + " | task: needs_tool | Tool search skipped (local daily cap).")
        self.assertEqual(outcome.notice, "Local daily cap reached (1 call) until 00:00 UTC; 1 call was "
                                         "attempted in this submission before the cap and nothing after it.")

    def test_fallback_notice_and_cap_notice_are_both_kept(self):
        self.settings = {"daily_call_cap": 2, "catalog": CATALOG}
        outcome = self.submit("timeout", ("needs_tool", 0.98))
        self.assertEqual(self.calls, [JEV, GEMINI])
        self.assertEqual(outcome.message, ADVICE + GEMINI + " | task: needs_tool | Tool search skipped (local daily cap).")
        self.assertEqual(outcome.notice, "Decision Router failed: " + JEV + " (timeout, after_send). Recovered with "
                         + GEMINI + ". Local daily cap reached (2 calls) until 00:00 UTC; 2 calls were attempted "
                         "in this submission before the cap and nothing after it.")

    def test_without_require_model_attempt_the_notice_drops_the_override_sentence(self):
        self.settings = {"daily_call_cap": 1, "require_model_attempt": False}
        self.submit(0.95)
        outcome = self.submit(0.95)
        self.assertEqual(outcome.message, "Local daily cap reached (1 call) until 00:00 UTC" + NOTHING_SENT)

    def test_counter_resets_at_midnight_utc(self):
        self.settings = {"daily_call_cap": 1}
        self.now[0] = _ts("2026-12-14 23:59:59")
        self.assertFalse(self.submit(0.95).failed)
        self.assertTrue(self.submit(0.95).failed)
        self.now[0] = _ts("2026-12-15 00:00:00")
        self.assertFalse(self.submit(0.95).failed)
        self.assertEqual(self.calls, [JEV])
        self.assertEqual(self.usage_rows(), [("2026-12-14", 1, 0, 0.0), ("2026-12-15", 1, 0, 0.0)])

    def test_old_days_are_deleted(self):
        self.settings = {"daily_call_cap": 5}
        self.submit(0.95)
        with contextlib.closing(sqlite3.connect(self.state / cache.DAILY_USAGE_DB)) as db, db:
            db.executemany("INSERT INTO daily_usage VALUES (?, 3, 0, 0.0)", [("2026-11-03",), ("2026-11-05",)])
        self.submit(0.95)
        # 40 days before 2026-12-14 is 2026-11-04.
        self.assertEqual(self.usage_rows(), [("2026-11-05", 3, 0, 0.0), ("2026-12-14", 2, 0, 0.0)])

    def test_unreadable_state_fails_closed(self):
        self.settings = {"daily_call_cap": 100}
        with patch.object(cache, "_open_usage_db", side_effect=sqlite3.OperationalError("database is locked")):
            outcome = self.submit(0.95)
        self.assertEqual(self.calls, [])
        self.assertTrue(outcome.failed)
        self.assertEqual(outcome.message,
                         "Local daily cap could not be checked (state unavailable)" + NOTHING_SENT + OVERRIDE)
        with contextlib.closing(sqlite3.connect(self.state / cache.DAILY_USAGE_DB)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS daily_usage (day TEXT PRIMARY KEY, calls INTEGER NOT NULL,"
                       " priced INTEGER NOT NULL, cost_usd REAL NOT NULL)")
            db.execute("INSERT INTO daily_usage VALUES ('2026-12-14', -4, 0, 0.0)")
        self.assertTrue(self.submit(0.95).failed)
        self.assertEqual(self.calls, [])

    def test_blocked_submission_reaches_the_host_as_a_visible_notice(self):
        self.settings = {"daily_call_cap": 1, "telemetry": True}
        self.answers = [0.95]
        payload = {"hook_event_name": "UserPromptSubmit", "prompt": WRITE, "turn_id": "t1", "session_id": "s"}
        host.handle("codex", payload, router.route)
        self.answers = [0.95]
        text = "Local daily cap reached (1 call) until 00:00 UTC" + NOTHING_SENT + OVERRIDE
        self.assertEqual(host.handle("codex", {**payload, "turn_id": "t2"}, router.route),
                         {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text},
                          "systemMessage": text})
        row = self.last_row()
        self.assertEqual((row["failed"], row["error_code"]), (True, "local_cap"))
        self.assertEqual(row["stages"], {"jev": {"status": "not_attempted:local_cap", "ms": row["stages"]["jev"]["ms"],
                                                 "calls": 0}})
        self.assertNotIn(WRITE, (self.state / "telemetry.jsonl").read_text(encoding="utf-8"))


class CostCapTests(_Wire):
    def test_cost_cap_counts_priced_replies(self):
        self.settings = {"daily_cost_cap_usd": 0.0015, "cost_prices": ALL_PRICES}
        self.assertFalse(self.submit(0.95).failed)
        # 0.001 is below the cap, so one more call is sent; it crosses the cap.
        self.assertFalse(self.submit(0.95).failed)
        outcome = self.submit(0.95)
        self.assertEqual(self.calls, [])
        self.assertEqual(outcome.message,
                         "Local daily cap reached (2 calls, est. $0.002) until 00:00 UTC" + NOTHING_SENT + OVERRIDE)
        self.assertEqual(self.usage_rows(), [("2026-12-14", 2, 2, 0.002)])

    def test_failed_attempts_have_no_cost_estimate(self):
        self.settings = {"daily_call_cap": 2, "cost_prices": ALL_PRICES}
        self.submit("timeout", 0.95)
        outcome = self.submit(0.95)
        self.assertEqual(outcome.message, "Local daily cap reached (2 calls, est. $0.001, 1 without a cost "
                                          "estimate) until 00:00 UTC" + NOTHING_SENT + OVERRIDE)
        self.assertEqual(self.usage_rows(), [("2026-12-14", 2, 1, 0.001)])

    def test_a_cost_that_cannot_be_written_stops_the_rest_of_the_submission(self):
        # The first reply's cost write cannot open the state: the review is not
        # sent, the first answer is kept, and the day's row lacks that cost.
        self.settings = {"daily_cost_cap_usd": 1.0, "cost_prices": ALL_PRICES}
        real = cache._open_usage_db
        opened = []

        def write_fails():
            opened.append(None)
            if len(opened) == 2:
                raise sqlite3.OperationalError("database is locked")
            return real()

        with patch.object(cache, "_open_usage_db", side_effect=write_fails):
            outcome = self.submit(0.51, 0.95)
        self.assertEqual(self.calls, [JEV])
        self.assertFalse(outcome.failed)
        self.assertEqual(outcome.message, ADVICE + JEV + " | task: write | Review skipped (local daily cap).")
        self.assertEqual(outcome.notice, "Local daily cap could not be checked (state unavailable); 1 call was "
                                         "attempted in this submission before the cap and nothing after it.")
        self.assertEqual(self.usage_rows(), [("2026-12-14", 1, 0, 0.0)])
        # The next submission reads the state again; the lost cost stays missing.
        self.assertFalse(self.submit(0.95).failed)
        self.assertEqual(self.usage_rows(), [("2026-12-14", 2, 1, 0.001)])

    def test_tool_calls_are_priced_as_input_tokens(self):
        self.settings = {"daily_cost_cap_usd": 1.0, "cost_prices": ALL_PRICES, "catalog": CATALOG}
        self.submit(text=SEARCH)
        self.assertEqual(self.calls, [EMBED, EMBED, RERANK])
        self.assertEqual(self.usage_rows(), [("2026-12-14", 3, 3, 0.000026)])


class SharedStateTests(unittest.TestCase):
    def test_two_guards_share_one_count(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"DR_STATE_DIR": tmp}):
            first = cache.DailyCap(3, None, {})
            second = cache.DailyCap(3, None, {})
            first.reserve(JEV)
            second.reserve(GEMINI)
            first.reserve(EMBED)
            with self.assertRaises(ProviderError) as caught:
                second.reserve(RERANK)
            self.assertEqual((caught.exception.code, caught.exception.stage), ("local_cap", "before_send"))
            self.assertEqual((first.sent, second.sent), (2, 1))
            self.assertEqual(second.blocked["calls"], 3)
            # Once refused, the same submission does not read the state again.
            with patch.object(cache, "_open_usage_db", side_effect=AssertionError("no read")):
                with self.assertRaises(ProviderError):
                    second.reserve(JEV)

    def test_a_locked_cost_write_blocks_the_rest_of_the_submission(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"DR_STATE_DIR": tmp}):
            guard = cache.DailyCap(None, 1.0, ALL_PRICES)
            guard.reserve(JEV)
            path = Path(tmp) / cache.DAILY_USAGE_DB
            # Another process holds the write lock past the 0.15 s timeout.
            with contextlib.closing(sqlite3.connect(path, timeout=0)) as other:
                other.execute("BEGIN IMMEDIATE")
                guard.record_usage(JEV, {"input_tokens": 1000, "output_tokens": 0})
                other.rollback()
            self.assertEqual(guard.blocked, {"reason": "state_unavailable"})
            with self.assertRaises(ProviderError) as caught:
                guard.reserve(GEMINI)
            self.assertEqual((caught.exception.code, caught.exception.stage), ("local_cap", "before_send"))
            self.assertEqual(guard.sent, 1)
            with contextlib.closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute("SELECT calls, priced, cost_usd FROM daily_usage").fetchall(),
                                 [(1, 0, 0.0)])

    def test_usd_text(self):
        self.assertEqual([cache._usd(v) for v in (0.0, 0.002, 1.5, 12.0, 0.0000004, 3.1234567)],
                         ["0.00", "0.002", "1.50", "12.00", "0.00", "3.123457"])


if __name__ == "__main__":
    unittest.main()
