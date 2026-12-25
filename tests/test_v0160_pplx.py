"""v0.16.0: perplexity/pplx-decider-v1.3 6th model, specialty routing, 2-of-3 tiebreaker,
3-arm bandit, 3-tier fallback, and fail-closed daily_cost_cap_usd compatibility."""

import contextlib
import io
import json
import os
import random
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from decision_router import bandit, cache, calibration, certify, doctor, feedback, fit_profile, providers, router, shadow
from decision_router.providers import EMBED, GEMINI, JEV, PPLX, RERANK, WIZ, ProviderError
from tests import test_v090_closed_choice as cc


PRICES_5 = {model: {"input": 1.0, "output": 0.0} for model in (JEV, WIZ, GEMINI, EMBED, RERANK)}
PRICES_6 = {model: {"input": 1.0, "output": 0.0} for model in (JEV, WIZ, GEMINI, PPLX, EMBED, RERANK)}
LABELS = {
    "billing": "Payment or refund inquiry",
    "shipping": "Delivery or shipping inquiry",
    "other": "Other inquiry",
}


class _WireHarness(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        env = patch.dict(os.environ, {"DR_STATE_DIR": tmp.name, "BIZROUTER_API_KEY": "unit-only-credential"})
        env.start()
        self.addCleanup(env.stop)
        self.settings = {}
        self.calls = []
        self.scripted = []
        for mock in (patch.object(router.catalog, "config", side_effect=lambda **_: self.settings),
                     patch.object(providers, "_exchange", side_effect=self._exchange)):
            mock.start()
            self.addCleanup(mock.stop)

    def _exchange(self, origin, path, key, body, deadline):
        payload = json.loads(body)
        model = payload["model"]
        self.calls.append((model, path, payload))
        if model == EMBED:
            rows = [{"index": i, "embedding": [1.0] * 1024} for i in range(len(payload["input"]))]
            return {"object": "list", "data": rows, "model": model,
                    "usage": {"prompt_tokens": 10, "total_tokens": 10}}
        if model == RERANK:
            rows = [{"index": i, "relevance_score": 0.9 - 0.1 * i} for i in range(len(payload["documents"]))]
            return {"object": "list", "data": rows, "model": model,
                    "usage": {"prompt_tokens": 6, "total_tokens": 6}}
        action = self.scripted.pop(0)
        if callable(action):
            return action(payload)
        if isinstance(action, ProviderError):
            raise action
        if isinstance(action, str):
            raise ProviderError(action, "after_send")
        qid, question = next(iter(payload["questions"].items()))
        kind = question["type"]
        if kind == "noul":
            return {"model": model, "answers": {qid: {"type": "noul", "noul": float(action)}},
                    "usage": {"input_tokens": 200, "output_tokens": 2}}
        if kind == "score":
            score_val, probs = action
            legend = {str(i): text for i, text in enumerate(question["criteria"])}
            return {"model": model,
                    "answers": {qid: {"type": "score", "score": score_val, "confidence": max(probs.values()),
                                      "probabilities": probs, "legend": legend}},
                    "usage": {"input_tokens": 200, "output_tokens": 2}}
        choice, conf = action
        keys = list(question["criteria"])
        rest = (1.0 - conf) / (len(keys) - 1)
        probs = {k: (conf if k == choice else rest) for k in keys}
        return {"model": model,
                "answers": {qid: {"type": "choice", "choice": choice, "confidence": conf, "probabilities": probs}},
                "usage": {"input_tokens": 200, "output_tokens": 2}}

    def submit(self, prompt, *actions):
        self.calls.clear()
        self.scripted = list(actions)
        outcome = router.route(prompt)
        self.assertEqual(self.scripted, [], "unconsumed scripted actions")
        return outcome

    @property
    def models_called(self):
        return [model for model, _, _ in self.calls]

    def last_telemetry(self):
        path = self.state / "telemetry.jsonl"
        return json.loads(path.read_text(encoding="utf-8").splitlines()[-1])


class ProviderWireTests(unittest.TestCase):
    def test_pplx_accepts_choice_noul_and_score_and_rejects_locate(self):
        client = providers.Client(time.monotonic() + 5.0)
        with patch.dict(os.environ, {"BIZROUTER_API_KEY": "unit-key"}):
            def fake_exchange(host, path, key, body, deadline):
                req = json.loads(body)
                self.assertEqual(req["model"], PPLX)
                self.assertEqual(path, "/v1/decisions")
                qid, q = next(iter(req["questions"].items()))
                if q["type"] == "choice":
                    ans = {"type": "choice", "choice": "a", "confidence": 0.9, "probabilities": {"a": 0.9, "b": 0.1}}
                elif q["type"] == "noul":
                    ans = {"type": "noul", "noul": 0.01}
                else:
                    ans = {"type": "score", "score": 1.0, "confidence": 0.8,
                           "probabilities": {"0": 0.1, "1": 0.8, "2": 0.1},
                           "legend": {"0": "low", "1": "mid", "2": "high"}}
                return {"model": PPLX, "answers": {qid: ans}, "usage": {"input_tokens": 140, "output_tokens": 2}}

            with patch.object(providers, "_exchange", side_effect=fake_exchange):
                out_c = client.decide(PPLX, "state", {"q": {"type": "choice", "instructions": "pick",
                                                            "criteria": {"a": "A", "b": "B"}}})
                self.assertEqual(out_c["q"]["choice"], "a")
                out_n = client.decide(PPLX, "state", {"q": {"type": "noul", "instructions": "yes?"}})
                self.assertEqual(out_n["q"]["noul"], 0.01)
                out_s = client.decide(PPLX, "state", {"q": {"type": "score", "instructions": "rate",
                                                            "criteria": ["low", "mid", "high"]}})
                self.assertEqual(out_s["q"]["score"], 1.0)
            with self.assertRaises(ProviderError) as err:
                client.decide(PPLX, "state", {"q": {"type": "locate", "instructions": "find span"}})
            self.assertEqual(err.exception.code, "invalid_input")


class PrimaryAndSpecialtyRoutingTests(_WireHarness):
    def test_decision_model_pplx_escalates_to_gemini(self):
        self.settings = {"decision_model": PPLX, "telemetry": True, "report_detail": True}
        out = self.submit("회의 공지문을 작성해 줘", ("write", 0.55), ("write", 0.96))
        self.assertFalse(out.failed)
        self.assertEqual(self.models_called, [PPLX, GEMINI])
        self.assertTrue(out.message.startswith(f"{cc.ADVICE}{PPLX} | task: write"))
        self.assertIn(f"| {GEMINI} review: write", out.message)
        self.assertIn("[agreed]", out.message)
        row = self.last_telemetry()
        self.assertEqual(row["model"], PPLX)
        self.assertEqual(row["stages"]["pplx"]["status"], "ok")
        self.assertEqual(row["stages"]["gemini"]["status"], "ok")

    def test_explicit_prompt_trigger_and_negation(self):
        self.settings = {"telemetry": True}
        out = self.submit("pplx-decider로 공지문을 작성해 줘", ("write", 0.95))
        self.assertFalse(out.failed)
        self.assertEqual(self.models_called, [PPLX])

        for negated in (
            "pplx-decider 말고 공지문을 작성해 줘",
            "pplx-decider-v1.3 말고 공지문을 작성해 줘",
            "don't use perplexity/pplx-decider, write a notice",
        ):
            with self.subTest(negated=negated):
                out_neg = self.submit(negated, ("write", 0.95))
                self.assertFalse(out_neg.failed)
                self.assertEqual(self.models_called, [JEV])

    def test_explicit_pplx_and_typed_noul_precedence_over_specialty_low_cost(self):
        self.settings = {
            "specialty_routing": True,
            "low_cost_tagging": True,
            "allow_selected_text": True,
            "labels": LABELS,
        }
        # Explicit pplx-decider beats implicit specialty/low_cost tagging
        out_p = self.submit("pplx-decider로 배송 분류해 줘", ("shipping", 0.92))
        self.assertFalse(out_p.failed)
        self.assertEqual(self.models_called, [PPLX])

        # Typed binary judgment excerpt mentioning tagging beats specialty WIZ tagging
        out_n = self.submit("분류 예/아니오 <route-input>The order was shipped yesterday.</route-input>", 0.94)
        self.assertFalse(out_n.failed)
        self.assertEqual(self.models_called, [PPLX])
        self.assertIn("claim: P(yes)=0.940", out_n.message)

    def test_specialty_routing_dispatches_wiz_pplx_and_jev(self):
        self.settings = {
            "specialty_routing": True,
            "allow_selected_text": True,
            "labels": LABELS,
            "telemetry": True,
        }
        # 1) Short classification/tagging with configured labels -> WIZ
        out_wiz = self.submit("배송 분류 요청", ("shipping", 0.94))
        self.assertFalse(out_wiz.failed)
        self.assertEqual(self.models_called, [WIZ])
        self.assertTrue(out_wiz.message.startswith(f"{cc.ADVICE}{WIZ} | label: shipping"))

        # 2) Binary judgment (noul) -> PPLX
        out_noul = self.submit("예/아니오 <route-input>The function returns zero on empty input.</route-input>", 0.02)
        self.assertFalse(out_noul.failed)
        self.assertEqual(self.models_called, [PPLX])
        self.assertIn("claim: P(yes)=0.020", out_noul.message)

        # 3) Long selected text (>= 800 chars) -> PPLX
        long_excerpt = "This paragraph describes a neutral technical release checklist. " * 14
        self.assertGreaterEqual(len(long_excerpt), router.LONG_STATE_CHARS)
        out_long = self.submit(f"요약해 줘 <route-input>{long_excerpt}</route-input>", ("write", 0.92))
        self.assertFalse(out_long.failed)
        self.assertEqual(self.models_called, [PPLX])

        # 4) Standard task request -> JEV
        out_jev = self.submit("버그를 수정하고 테스트를 구현해 줘", ("code", 0.96))
        self.assertFalse(out_jev.failed)
        self.assertEqual(self.models_called, [JEV])

    def test_specialty_routing_without_labels_does_not_emit_budget_tagging_warning(self):
        self.settings = {"specialty_routing": True}
        out = self.submit("배송 분류 요청", ("answer", 0.95))
        self.assertFalse(out.failed)
        self.assertEqual(self.models_called, [JEV])
        self.assertNotIn("Budget tagging requires", out.message)


class TiebreakerArbitrationTests(_WireHarness):
    def test_tiebreaker_2_of_3_consensus_prefers_first_or_second(self):
        self.settings = {"conflict_tiebreaker": True, "telemetry": True, "report_detail": True}
        # JEV=code (0.55) vs GEMINI=write (0.60) -> PPLX=code (0.91) => 2-of-3 prefers JEV
        out1 = self.submit("작업을 분류해 줘", ("code", 0.55), ("write", 0.60), ("code", 0.91))
        self.assertFalse(out1.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI, PPLX])
        self.assertIn(f"| {PPLX} tiebreaker: code", out1.message)
        self.assertIn(f"[2-of-3 consensus; prefer {JEV}]", out1.message)
        row1 = self.last_telemetry()
        self.assertTrue(row1["tiebreaker"])
        self.assertEqual(row1["tiebreaker_model"], PPLX)
        self.assertFalse(row1["agreed"])
        self.assertTrue(row1["tiebreaker_consensus"])
        self.assertTrue(row1["meta_verified"])
        self.assertEqual(row1["stages"]["pplx"]["status"], "ok")

        # JEV=code (0.55) vs GEMINI=needs_tool (0.60) -> PPLX=needs_tool (0.93) => 2-of-3 prefers GEMINI & searches tools
        self.settings = {
            "conflict_tiebreaker": True,
            "catalog": [
                {"name": "orders.lookup", "description": "Look up purchase orders."},
                {"name": "calendar.list", "description": "List meetings."},
            ],
        }
        out2 = self.submit("작업을 분류해 줘", ("code", 0.55), ("needs_tool", 0.60), ("needs_tool", 0.93))
        self.assertFalse(out2.failed)
        self.assertEqual(self.models_called[:3], [JEV, GEMINI, PPLX])
        self.assertIn(f"[2-of-3 consensus; prefer {GEMINI}]", out2.message)
        self.assertIn("Catalog suggestions from user config", out2.message)

    def test_tiebreaker_when_pplx_is_primary_uses_jev_as_third_model(self):
        self.settings = {"decision_model": PPLX, "conflict_tiebreaker": True, "telemetry": True}
        out = self.submit("작업을 분류해 줘", ("code", 0.55), ("write", 0.65), ("write", 0.92))
        self.assertFalse(out.failed)
        self.assertEqual(self.models_called, [PPLX, GEMINI, JEV])
        self.assertIn(f"| {JEV} tiebreaker: write [2-of-3 consensus; prefer {GEMINI}]", out.message)
        row = self.last_telemetry()
        self.assertEqual(row["tiebreaker_model"], JEV)

    def test_tiebreaker_three_way_conflict_marks_meta_unverified_and_stops_tool_follow(self):
        self.settings = {
            "conflict_tiebreaker": True,
            "telemetry": True,
            "catalog": [{"name": "orders.lookup", "description": "Look up orders."}],
        }
        out = self.submit("작업을 분류해 줘", ("code", 0.55), ("needs_tool", 0.72), ("clarify", 0.60))
        self.assertFalse(out.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI, PPLX])
        self.assertIn(f"[3-way conflict; prefer {GEMINI}] [meta-unverified]", out.message)
        self.assertNotIn("Catalog suggestions", out.message)
        row = self.last_telemetry()
        self.assertTrue(row["tiebreaker"])
        self.assertFalse(row["agreed"])
        self.assertFalse(row["tiebreaker_consensus"])
        self.assertFalse(row["meta_verified"])

    def test_tiebreaker_score_bridge_prefers_third_model(self):
        cal = calibration.CalibrationConfig()
        a1 = {"type": "score", "score": 0.0, "confidence": 0.7,
              "probabilities": {"0": 0.7, "1": 0.2, "2": 0.1}, "legend": {"0": "a", "1": "b", "2": "c"}}
        a2 = {"type": "score", "score": 1.0, "confidence": 0.7,
              "probabilities": {"0": 0.1, "1": 0.7, "2": 0.2}, "legend": {"0": "a", "1": "b", "2": "c"}}
        a3 = {"type": "score", "score": 0.5, "confidence": 0.7,
              "probabilities": {"0": 0.4, "1": 0.5, "2": 0.1}, "legend": {"0": "a", "1": "b", "2": "c"}}
        tie = calibration.arbitrate_tiebreaker(a1, a2, a3, first_model=JEV, second_model=GEMINI,
                                               third_model=PPLX, cal=cal)
        self.assertTrue(tie["consensus"])
        self.assertTrue(tie["meta_verified"])
        self.assertEqual(tie["preferred"], PPLX)

    def test_tiebreaker_skips_on_budget_circuit_deadline_and_daily_cap(self):
        # 1) Cost budget skip (2 calls = 0.0004 <= 0.0005, 3rd projects 0.0006 > 0.0005)
        self.settings = {
            "conflict_tiebreaker": True,
            "telemetry": True,
            "cost_prices": PRICES_6,
            "calibration": {"cost_budget": 0.0005},
        }
        out_b = self.submit("작업을 분류해 줘", ("code", 0.55), ("write", 0.90))
        self.assertFalse(out_b.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI])
        self.assertIn("| Tiebreaker skipped (budget: projected_over_limit).", out_b.message)
        self.assertEqual(self.last_telemetry()["stages"]["pplx"]["status"], "skipped:cost_budget")

        # 2) Circuit open on PPLX skips tiebreaker
        cache.circuit_record_failure("timeout", threshold=1, cooldown=60.0, name=PPLX)
        self.settings = {
            "conflict_tiebreaker": True,
            "telemetry": True,
            "circuit_failure_threshold": 1,
        }
        out_c = self.submit("작업을 분류해 줘", ("code", 0.55), ("write", 0.90))
        self.assertFalse(out_c.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI])
        self.assertIn("| Tiebreaker skipped (circuit_open).", out_c.message)
        self.assertEqual(self.last_telemetry()["stages"]["pplx"]["status"], "skipped:circuit_open")

        # 3) Remaining deadline < 1.2s skips tiebreaker
        self.settings = {"conflict_tiebreaker": True, "telemetry": True}
        orig_decide = providers.Client.decide

        def slow_gemini(client_self, model, state, questions):
            res = orig_decide(client_self, model, state, questions)
            if model == GEMINI:
                client_self.deadline = time.monotonic() + 0.5
            return res

        with patch.object(providers.Client, "decide", slow_gemini):
            out_d = self.submit("작업을 분류해 줘", ("code", 0.55), ("write", 0.90))
        self.assertFalse(out_d.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI])
        self.assertIn("| Tiebreaker skipped (deadline).", out_d.message)
        self.assertEqual(self.last_telemetry()["stages"]["pplx"]["status"], "skipped:deadline")

        # 4) Local daily cap reached before 3rd call
        self.settings = {"conflict_tiebreaker": True, "daily_call_cap": 2}
        out_cap = self.submit("작업을 분류해 줘", ("code", 0.55), ("write", 0.90))
        self.assertFalse(out_cap.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI])
        self.assertIn("| Tiebreaker skipped (local daily cap).", out_cap.message)
        self.assertIn("Local daily cap reached", out_cap.notice)

        # 5) Transient error on tiebreaker reports failure transparently
        self.settings = {"conflict_tiebreaker": True}
        out_err = self.submit("작업을 분류해 줘", ("code", 0.55), ("write", 0.90), "timeout")
        self.assertTrue(out_err.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI, PPLX])
        self.assertIn(f"| Tiebreaker failed: {PPLX} (timeout, after_send)", out_err.message)

    def test_tiebreaker_stopped_by_live_post_gemini_tail_cost_guard(self):
        import sqlite3
        prices = {
            JEV: {"input": 50.0, "output": 0.0},
            WIZ: {"input": 10.0, "output": 0.0},
            PPLX: {"input": 10.0, "output": 0.0},
            GEMINI: {"input": 1250.0, "output": 0.0},
            EMBED: {"input": 1.0, "output": 0.0},
            RERANK: {"input": 1.0, "output": 0.0},
        }
        # Seed daily_usage = $0.60 of $1.00 cap + 3 escalation samples of $0.20 (tail_q = $0.20).
        # Before Gemini: remaining = $0.39 >= $0.20 (review allowed).
        # Gemini spends 200 tokens * $1250/1M = $0.25 -> remaining = $0.14 < $0.20 (tiebreaker stopped!).
        day = cache._utc_day(time.time())
        with contextlib.closing(cache._open_usage_db()) as db, db:
            cache._ensure_pacing_tables(db)
            db.execute("INSERT INTO daily_usage(day, calls, priced, cost_usd) VALUES (?, 3, 3, 0.60)", (day,))
            for _ in range(3):
                db.execute("INSERT INTO daily_cost_samples(day, bucket, cost_usd) VALUES (?, 'escalation', 0.20)",
                           (day,))
        self.settings = {
            "conflict_tiebreaker": True,
            "telemetry": True,
            "daily_cost_cap_usd": 1.0,
            "cost_prices": prices,
            "budget_pacing": {"enabled": True, "tail_quantile": 0.9, "tail_cost_guard": True,
                              "max_threshold_drop": 0.0},
        }
        out = self.submit("작업을 분류해 줘", ("code", 0.55), ("write", 0.90))
        self.assertFalse(out.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI])
        self.assertIn("| Tiebreaker skipped (budget: tail_cost_guard).", out.message)
        row = self.last_telemetry()
        self.assertEqual(row["budget_stop"], "tail_cost_guard")
        self.assertEqual(row["stages"]["pplx"]["status"], "skipped:cost_budget")
        with contextlib.closing(sqlite3.connect(self.state / cache.DAILY_USAGE_DB)) as db:
            updates = db.execute("SELECT updates FROM daily_pacing WHERE day=?", (day,)).fetchone()[0]
        self.assertEqual(updates, 1)

    def test_tiebreaker_budget_stop_fails_closed_without_first_model_usage(self):
        policy = router._policy({
            "conflict_tiebreaker": True,
            "cost_prices": PRICES_6,
            "calibration": {"cost_budget": 1.0},
        })
        stub = type("Stub", (), {"usage_by_model": {GEMINI: {"input_tokens": 200, "output_tokens": 2}}})()
        reason = router._tiebreaker_budget_stop(
            stub, {"input_tokens": 200, "output_tokens": 2}, policy,
            first_model=JEV, second_model=GEMINI, third_model=PPLX, first_cached=False,
        )
        self.assertEqual(reason, "unknown_cost")


class FallbackBanditCapAndCliTests(_WireHarness):
    def test_3_tier_fallback_activates_when_pplx_enabled_and_stays_2_tier_by_default(self):
        # Default 5-model mode: JEV -> GEMINI only (no unconfigured PPLX call)
        self.settings = {}
        out_default = self.submit("공지문을 써 줘", "timeout", "timeout")
        self.assertTrue(out_default.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI])

        # With PPLX opt-in (conflict_tiebreaker / specialty_routing / decision_model): 3-tier fallback!
        self.settings = {"specialty_routing": True, "telemetry": True}
        out_6 = self.submit("공지문을 써 줘", "timeout", "timeout", ("write", 0.95))
        self.assertFalse(out_6.failed)
        self.assertEqual(self.models_called, [JEV, GEMINI, PPLX])
        self.assertIn(f"Recovered with {PPLX}.", out_6.notice)

    def test_daily_cost_cap_fail_closed_for_5_vs_6_models(self):
        # Legacy 5-model cost_prices still validates when PPLX is disabled
        p5 = router._policy({"daily_cost_cap_usd": 1.0, "cost_prices": PRICES_5})
        self.assertEqual(p5.daily_cost_cap_usd, 1.0)
        # Explicit prompt trigger is blocked under a 5-model daily_cost_cap_usd
        self.settings = {"daily_cost_cap_usd": 1.0, "cost_prices": PRICES_5}
        out = self.submit("pplx-decider로 공지문을 써 줘", ("write", 0.95))
        self.assertFalse(out.failed)
        self.assertEqual(self.models_called, [JEV])

        # Enabling any PPLX option with only 5 prices fails closed (SettingError)
        for bad_cfg in (
            {"decision_model": PPLX, "daily_cost_cap_usd": 1.0, "cost_prices": PRICES_5},
            {"specialty_routing": True, "daily_cost_cap_usd": 1.0, "cost_prices": PRICES_5},
            {"conflict_tiebreaker": True, "daily_cost_cap_usd": 1.0, "cost_prices": PRICES_5},
            {"fallback_models": [GEMINI, PPLX], "daily_cost_cap_usd": 1.0, "cost_prices": PRICES_5},
            {"bandit": {"enabled": True, "arms": [PPLX, JEV, GEMINI]},
             "daily_cost_cap_usd": 1.0, "cost_prices": PRICES_5},
        ):
            with self.subTest(bad_cfg=bad_cfg):
                with self.assertRaises(calibration.SettingError) as err:
                    router._policy(bad_cfg)
                self.assertEqual(err.exception.key, "daily_cost_cap_usd")

        # All 6 prices validates cleanly with PPLX options enabled
        p6 = router._policy({"specialty_routing": True, "conflict_tiebreaker": True,
                             "daily_cost_cap_usd": 1.0, "cost_prices": PRICES_6})
        self.assertEqual(p6.daily_cost_cap_usd, 1.0)

    def test_3_arm_bandit_selection_and_cost_penalties(self):
        cfg = bandit.load_config({"bandit": {"enabled": True, "cost_weight": 0.2,
                                             "arms": [PPLX, JEV, GEMINI]}})
        self.assertEqual(cfg.arms, (PPLX, JEV, GEMINI))
        selector = bandit.Bandit(cfg)
        self.assertIn(selector.select(rng=random.Random(1)), (PPLX, JEV, GEMINI))

        for arm, expected_mean in ((PPLX, (1.0 + 1.0) / 3.0),
                                   (JEV, (1.0 + 0.9) / 3.0),
                                   (GEMINI, (1.0 + 0.8) / 3.0)):
            receipt = selector.issue_receipt(arm)
            self.assertIsNotNone(receipt)
            # Redeem via default CLI entrypoint (Bandit() with default 2-arm config): locked arm & penalty apply!
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = feedback.main([receipt, "correct"])
            self.assertEqual(code, 0)
            self.assertAlmostEqual(selector.stats()[arm]["mean"], round(expected_mean, 4), places=4)

        # 2-arm (PPLX, JEV) locks JEV penalty = 1.0 * cost_weight even when redeemed via default Bandit()
        cfg2 = bandit.load_config({"bandit": {"enabled": True, "cost_weight": 0.2, "arms": [PPLX, JEV]}})
        sel2 = bandit.Bandit(cfg2)
        r_jev2 = sel2.issue_receipt(JEV)
        self.assertTrue(bandit.Bandit().submit_feedback(r_jev2, correct=True))
        # JEV now has prior(1,1) + 0.9 (3-arm) + 0.8 (2-arm) = 2.7 / 4.0 = 0.675
        self.assertAlmostEqual(sel2.stats()[JEV]["mean"], 0.675, places=4)

        # Legacy pre-v0.16 pending_feedback schema without `penalty` column migrates cleanly
        import hashlib
        import sqlite3
        with tempfile.TemporaryDirectory() as old_tmp:
            with patch.dict(os.environ, {"DR_STATE_DIR": old_tmp}):
                db_path = Path(old_tmp) / "bandit.sqlite3"
                legacy_receipt = "b" * 32
                digest = hashlib.sha256(legacy_receipt.encode("ascii")).digest()
                with contextlib.closing(sqlite3.connect(db_path)) as db, db:
                    db.execute("CREATE TABLE arm_feedback (arm TEXT PRIMARY KEY, reward REAL NOT NULL, pulls INTEGER NOT NULL)")
                    db.execute("CREATE TABLE pending_feedback (digest BLOB PRIMARY KEY, arm TEXT NOT NULL, cost_weight REAL NOT NULL, issued INTEGER NOT NULL)")
                    db.execute("INSERT INTO pending_feedback VALUES (?, ?, ?, ?)",
                               (digest, GEMINI, 0.25, int(time.time())))
                self.assertTrue(bandit.Bandit().submit_feedback(legacy_receipt, correct=True))
                self.assertAlmostEqual(bandit.Bandit().stats()[GEMINI]["mean"], round((1.0 + 0.75) / 3.0, 4), places=4)

        # Reject duplicate, too few, or unknown arms
        for bad_arms in ([PPLX], [PPLX, PPLX], [WIZ, JEV], [PPLX, JEV, GEMINI, WIZ], "pplx"):
            with self.assertRaises(calibration.SettingError) as err:
                bandit.load_config({"bandit": {"enabled": True, "arms": bad_arms}})
            self.assertEqual(err.exception.key, "bandit.arms")

    def test_shadow_doctor_certify_and_fit_profile_accept_pplx(self):
        # Shadow accepts PPLX as a first-tier primary model (both direct & via router.route)
        ok = shadow.record_shadow({
            "event_id": "a" * 32,
            "model": PPLX,
            "strength": 0.72,
            "margin": 0.4,
            "current_threshold": 0.8,
            "candidate_threshold": 0.7,
            "epsilon": 0.0,
            "band": 0.1,
            "logging_action": "escalate",
            "candidate_action": "accept",
            "propensity": 1.0,
            "explored": False,
        })
        self.assertTrue(ok)
        self.settings = {"decision_model": PPLX, "shadow_policy": {"enabled": True, "threshold": 0.7}}
        out_sh = self.submit("공지문을 작성해 줘", ("write", 0.91))
        self.assertFalse(out_sh.failed)
        self.assertIn("[shadow: ", out_sh.message)
        rows = [json.loads(line) for line in (self.state / "shadow.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["model"], PPLX)

        # Doctor reports all 6 models and new policy flags
        self.settings = {"decision_model": PPLX, "specialty_routing": True, "conflict_tiebreaker": True}
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"BIZROUTER_API_KEY": "unit-key"}):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = doctor.main(["--model", PPLX])
                rep = json.loads(out.getvalue())
                self.assertEqual(code, 0)
                self.assertIn(PPLX, rep["facts"]["models"])
                self.assertEqual(len(rep["facts"]["models"]), 6)
                self.assertEqual(rep["facts"]["decision_model"], PPLX)
                self.assertTrue(rep["facts"]["specialty_routing"])
                self.assertTrue(rep["facts"]["conflict_tiebreaker"])

            # certify and fit_profile accept --model PPLX
            pairs = Path(tmp) / "pairs.json"
            pairs.write_text(json.dumps([[0.99, True]] * 50), encoding="utf-8")
            cert_out = io.StringIO()
            with contextlib.redirect_stdout(cert_out):
                self.assertEqual(certify.main([str(pairs), "--model", PPLX]), 0)
            cert_doc = json.loads(cert_out.getvalue())
            self.assertTrue(cert_doc["certified"])
            self.assertEqual(cert_doc["certificate"]["protocol"]["model"], PPLX)

            fit_pairs = Path(tmp) / "fit_pairs.json"
            fit_data = [[0.2, False], [0.95, True]] * 25
            fit_pairs.write_text(json.dumps(fit_data), encoding="utf-8")
            fit_out = io.StringIO()
            with contextlib.redirect_stdout(fit_out):
                self.assertEqual(fit_profile.main([str(fit_pairs), "--model", PPLX]), 0)
            fit_doc = json.loads(fit_out.getvalue())
            self.assertEqual(fit_doc["model"], PPLX)


class ClosedChoiceTiebreakerTests(cc._Offline):
    """Adversarial canary payloads through PPLX primary and 2-of-3 tiebreaker stay closed-choice."""

    settings = {
        "telemetry": True,
        "report_detail": True,
        "report_egress": True,
        "conflict_tiebreaker": True,
        "decision_model": PPLX,
    }

    def test_adversarial_payloads_never_leak_through_pplx_or_tiebreaker(self):
        top, usage = cc._extras(cc.PAYLOADS[0])
        out1 = self.submit(
            cc.TEXT,
            cc.choice("code", 0.55, top=top, usage=usage),
            cc.choice("write", 0.62, top=top, usage=usage),
            cc.choice("write", 0.93, top=top, usage=usage),
        )
        self.assertEqual(self.calls, [PPLX, GEMINI, JEV])
        self.assertEqual(self.assert_clean(out1), "decision")
        self.assertIn(f"[2-of-3 consensus; prefer {GEMINI}]", out1.message)

        self.reset_state()
        out2 = self.submit(
            cc.TEXT,
            cc.choice("code", 0.55, top=top, usage=usage),
            cc.choice("write", 0.65, top=top, usage=usage),
            cc.choice("clarify", 0.60, top=top, usage=usage),
        )
        self.assertEqual(self.calls, [PPLX, GEMINI, JEV])
        self.assertEqual(self.assert_clean(out2), "decision")
        self.assertIn("[3-way conflict; prefer", out2.message)

        # Skipped tiebreaker falling through to needs_tool tool search stays clean in closed-choice grammar
        self.reset_state()
        self.config.update(
            decision_model=JEV,
            circuit_failure_threshold=1,
            catalog=[dict(entry) for entry in cc.CATALOG],
        )
        cache.circuit_record_failure("timeout", threshold=1, cooldown=60.0, name=PPLX)
        out3 = self.submit(
            cc.TEXT,
            cc.choice("code", 0.55, top=top, usage=usage),
            cc.choice("needs_tool", 0.95, top=top, usage=usage),
        )
        self.assertEqual(self.calls[:2], [JEV, GEMINI])
        self.assertIn("| Tiebreaker skipped (circuit_open).", out3.message)
        self.assertIn("Catalog suggestions from user config", out3.message)
        self.assertEqual(self.assert_clean(out3), "decision")


if __name__ == "__main__":
    unittest.main()
