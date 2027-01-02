"""Exercise the real submission boundary and provider validators with offline responses."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from decision_router import bandit, cache, host, providers, router
from decision_router.providers import EMBED, GEMINI, JEV, RERANK, WIZ, ProviderError


class SubmissionGuarantees(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        env = patch.dict(os.environ, {"DR_STATE_DIR": tmp.name, "BIZROUTER_API_KEY": "unit-only-credential"})
        env.start()
        self.addCleanup(env.stop)
        self.settings = {"telemetry": True, "catalog": "agentic-vault"}
        self.calls = []
        self.answers = []
        for mock in (patch.object(router.catalog, "config", return_value=self.settings),
                     patch.object(providers, "_exchange", side_effect=self.exchange)):
            mock.start()
            self.addCleanup(mock.stop)

    def exchange(self, origin, path, key, body, deadline):
        payload = json.loads(body)
        model = payload["model"]
        self.calls.append(model)
        if model in (EMBED, RERANK):
            rows = [{"index": i, **({"embedding": [1.0] * 1024} if model == EMBED
                                     else {"relevance_score": 1.0 / (i + 1)})}
                    for i in range(len(payload.get("input", payload.get("documents"))))]
            return {"object": "list", "data": rows, "model": model,
                    "usage": {"prompt_tokens": 10, "total_tokens": 10}}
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

    def submit(self, *answers, text="회의 안내문을 작성해 줘"):
        self.answers = list(answers)
        self.calls.clear()
        return router.route(text)

    def metrics(self):
        return json.loads((self.state / "telemetry.jsonl").read_text(encoding="utf-8").splitlines()[-1])

    def test_recovery_visible_without_self_review(self):
        self.answers = ["rate_limit", 0.51]
        response = host.handle("codex", {"hook_event_name": "UserPromptSubmit",
                                        "prompt": "write", "turn_id": "new", "session_id": "session"},
                               router.route)
        self.assertEqual(self.calls, [JEV, GEMINI])
        self.assertIn("rate_limit", response["systemMessage"])
        self.assertIn(GEMINI, response["systemMessage"])
        self.assertNotIn("agreed", str(response))
        self.assertNotIn("decision", response)
        self.assertEqual(self.metrics()["model"], GEMINI)
        self.assertFalse(self.metrics()["failed"])

    def test_reverse_fallback_never_retries_failed_reviewer(self):
        result = self.submit("transport", 0.52, text="precision review")
        self.assertEqual(self.calls, [GEMINI, JEV])
        self.assertIn("transport", result.notice)
        self.assertFalse(result.failed)

    def test_recovered_answer_never_mislabeled_even_in_economy_mode(self):
        self.settings.update(require_model_attempt=False, decision_cache_ttl=60)
        self.assertIn(GEMINI, self.submit("timeout", 0.99).message)
        self.assertNotIn("[cached]", self.submit(0.99).message)
        self.assertEqual(self.calls, [JEV])
        self.assertIn("[cached]", self.submit().message)
        self.assertEqual(self.calls, [])

    def test_legacy_cache_entry_with_ambiguous_origin_never_replayed(self):
        import hashlib
        questions = {"task": router._choice(router.TASKS)}
        state = "Local intent descriptors: draft or rewrite"
        old = hashlib.sha256(json.dumps([JEV, state, questions, "default"], ensure_ascii=True,
                                       sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertNotEqual(old, cache._cache_key(JEV, state, questions, "default"))

    def test_fresh_attempt_overrides_both_optional_shortcuts(self):
        self.settings.update(decision_cache_ttl=60, circuit_failure_threshold=1)
        self.submit(0.99)
        self.submit(0.99)
        self.assertEqual(self.calls, [JEV])
        self.assertTrue(self.submit("rate_limit", "rate_limit").failed)
        self.assertTrue(cache.circuit_is_open())
        self.assertFalse(self.submit(0.99).failed)
        self.assertEqual(self.calls, [JEV])
        self.assertFalse(cache.circuit_is_open(name=JEV))

    def test_budget_prices_next_model_and_refuses_unknown_spend(self):
        self.settings.update(calibration={"cost_budget": 0.003},
                             cost_prices={JEV: {"input": 1, "output": 0},
                                          GEMINI: {"input": 100, "output": 0}})
        self.assertIn("budget", self.submit(0.51).message.lower())
        self.assertEqual(self.calls, [JEV])
        self.assertEqual(self.metrics()["cost_usd"], 0.001)
        self.settings["cost_prices"].pop(GEMINI)
        self.assertIn("budget", self.submit(0.51).message.lower())
        self.assertEqual(self.calls, [JEV])
        self.settings["cost_prices"] = {}
        self.settings["calibration"]["cost_budget"] = 0
        self.submit(0.51)
        self.assertEqual(self.calls, [JEV])
        self.assertNotIn("cost_usd", self.metrics())

    def test_budget_allows_affordable_second_model(self):
        self.settings.update(calibration={"cost_budget": 0.003},
                             cost_prices={JEV: {"input": 2, "output": 0},
                                          GEMINI: {"input": 1, "output": 0}})
        self.assertIn("[agreed]", self.submit(0.51, 0.95).message)
        self.assertEqual(self.calls, [JEV, GEMINI])
        self.assertEqual(self.metrics()["cost_usd"], 0.003)

    def test_tool_and_decision_costs_are_included(self):
        self.settings.update(cost_prices={m: {"input": 1000, "output": 0}
                                          for m in (JEV, EMBED, RERANK)})
        self.submit(("needs_tool", 0.98))
        self.assertEqual(self.calls, [JEV, EMBED, EMBED, RERANK])
        self.assertEqual(self.metrics()["cost_usd"], 1.03)
        self.submit(text="find a tool")
        self.assertEqual(self.calls, [EMBED, RERANK])
        self.assertEqual(self.metrics()["cost_usd"], 0.02)

    def test_rejected_controls_do_not_force_model_selection(self):
        self.settings["labels"] = {"write": "Writing", "other": "Other"}
        for prompt in ("정밀 검토 말고 안내문을 써 줘", "저비용 태깅 말고 그냥 안내문을 작성해줘",
                       "도구 재정렬하지 말고 그냥 안녕", "do not rerank, just write a memo",
                       "skip precision review and write a greeting"):
            with self.subTest(prompt=prompt):
                self.submit(0.99, text=prompt)
                self.assertEqual(self.calls, [JEV])

    def test_bandit_does_not_reward_itself_or_issue_receipt_on_fallback(self):
        self.settings["bandit"] = {"enabled": True}
        with patch.object(bandit.Bandit, "select", return_value=JEV):
            result = self.submit(0.99)
            self.assertRegex(result.message, r"\[feedback: [0-9a-f]{32}\]")
            self.assertNotIn("feedback:", self.submit("timeout", 0.99).message)
            self.assertNotIn("feedback", json.dumps(self.metrics()))
            self.assertEqual(bandit.Bandit().stats()[JEV]["pulls"], 0)

    def test_selected_gemini_can_search_tools_without_rewarding_itself(self):
        self.settings["bandit"] = {"enabled": True}
        with patch.object(bandit.Bandit, "select", return_value=GEMINI):
            result = self.submit(("needs_tool", 0.98))
        self.assertEqual(self.calls, [GEMINI, EMBED, EMBED, RERANK])
        self.assertIn("feedback:", result.message)
        self.assertEqual(self.metrics()["model"], GEMINI)

    def test_prices_must_be_finite(self):
        for value in (float("nan"), float("inf"), -1):
            with self.assertRaises(ValueError):
                router._policy({"cost_prices": {WIZ: {"input": value, "output": 0}}})

    def test_equal_budget_roundoff_and_tool_input_charges(self):
        self.settings.update(calibration={"cost_budget": 0.3},
                             cost_prices={JEV: {"input": 100, "output": 0},
                                          GEMINI: {"input": 200, "output": 0}})
        self.submit(0.51, 0.95)
        self.assertEqual(self.calls, [JEV, GEMINI])
        self.assertEqual(self.metrics()["cost_usd"], 0.3)
        for model in (EMBED, RERANK):
            self.assertEqual(providers.estimate_cost(
                model, {"prompt_tokens": 8, "total_tokens": 10},
                {model: {"input": 1, "output": 0}}), 0.00001)

    def test_unknown_retry_cost_and_failed_review_are_visible(self):
        self.settings["calibration"] = {"cost_budget": 0.01}
        outcome = self.submit("rate_limit")
        self.assertTrue(outcome.failed)
        self.assertIn("budget", outcome.message)
        self.assertIn("rate_limit", outcome.message)
        self.assertEqual(self.calls, [JEV])
        self.settings["cost_prices"] = {JEV: {"input": 1, "output": 0},
                                        GEMINI: {"input": 1, "output": 0}}
        self.assertTrue(self.submit(0.51, "timeout").failed)
        self.assertEqual(self.metrics()["cost_usd"], 0.001)
        self.assertTrue(self.metrics()["cost_incomplete"])

    def test_huge_configuration_value_warns_and_attempts(self):
        self.settings["decision_cache_ttl"] = 10 ** 400
        outcome = self.submit(0.99)
        self.assertIn("Invalid local settings", outcome.message)
        self.assertEqual(self.calls, [JEV])

    def test_topic_uses_public_descriptors_without_private_text(self):
        self.settings["labels"] = {"billing": "Payment inquiry", "other": "Other topic"}
        with patch.object(providers, "_exchange", wraps=self.exchange) as send:
            self.submit(("billing", 0.95), text="저비용 태깅 결제 문의 LocalFixtureOnly")
            wire = json.loads(send.call_args.args[3])
            self.assertEqual(wire["state"], "The request concerns billing or payment.")
            self.assertNotIn("LocalFixtureOnly", str(wire))
            self.assertEqual(wire["model"], WIZ)

    def test_original_six_queries_via_runtime_candidate_selection(self):
        # Keep the original dataset. Five examples explicitly name a registered
        # tool. Test actual local routing and shortlist membership, not API quality.
        from decision_router import evaluate
        examples = json.loads(evaluate.DEFAULT_DATASET.read_text(encoding="utf-8"))["tool_retrieval"]
        self.settings["catalog"] = examples["catalog"]
        self.assertEqual(len(examples["hybrid_cases"]), 6)
        for case in examples["hybrid_cases"]:
            with self.subTest(query=case["query"]):
                with patch.object(providers, "_exchange", wraps=self.exchange) as send:
                    answer = self.submit(text=case["query"])
                self.assertFalse(answer.failed)
                self.assertEqual(self.calls[-1], RERANK)
                request = json.loads(send.call_args.args[3])
                names = [json.loads(doc)["name"] for doc in request["documents"]]
                self.assertIn(case["expected"], names[:3])
                self.assertNotIn(case["query"], request["query"])
                if case["expected"] in case["query"]:
                    self.assertEqual(names, [case["expected"]])
                    self.assertEqual(self.calls, [RERANK])
                else:
                    self.assertEqual(self.calls[0], EMBED)

    def test_qualified_tool_is_not_a_raw_substring_or_a_negated_request(self):
        self.settings["catalog"] = [{"name": "notes.list", "description": "List items"}]
        for text in ("skip notes.list, just say hello", "mynotes.list", "notes.listing",
                     "explain notes.list", "notes.list 말고 안녕",
                     "don't rerank notes.list", "notes.list 재정렬하지 마"):
            self.submit(0.99, text=text)
            self.assertEqual(self.calls, [JEV])
