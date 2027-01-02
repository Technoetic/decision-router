"""v0.14.0 upgrades: Venn-Abers conformal arbitrage, C3PO unlabeled budget, bounded usage boost,
exact-name fast path, catalog digest, peak-rank fusion, permutation null report, k-NN density
familiarity tiers and stratified metrics.

Every runtime feature is opt-in (default off), so the default routing path and outputs stay
identical to v0.13.0; locked SPEC_LOCK.sha256 is untouched.
"""

import contextlib
import io
import json
import math
import os
from pathlib import Path
import random
import tempfile
import unittest
from unittest.mock import patch

from decision_router import calibration, catalog, certify, evaluate, fit_profile, inputs, providers, router, spec
from decision_router.calibration import SettingError
from decision_router.providers import EMBED, GEMINI, JEV, RERANK, WIZ


ROOT = Path(__file__).resolve().parents[1]


def _choice(confidence, choice="write"):
    labels = ["write", "code", "answer"]
    return {"type": "choice", "choice": choice, "confidence": confidence,
            "probabilities": {name: confidence if name == choice else (1.0 - confidence) / 2
                              for name in labels}}


class _FakeClient:
    def __init__(self, answers, *, query_vector=None, vectors=None):
        self.answers = list(answers)
        self.calls = []
        self.query_vector = query_vector if query_vector is not None else [1.0, 0.0]
        self.vectors = vectors or []

    def decide(self, model, state, questions):
        self.calls.append(("decide", model))
        qid = next(iter(questions))
        return {qid: self.answers.pop(0)}

    def embed(self, texts, *, query=False):
        self.calls.append(("embed", query))
        if query:
            return [list(self.query_vector) for _ in texts]
        return [list(vector) for vector in self.vectors[:len(texts)]]

    def rerank_scored(self, query, documents):
        names = [json.loads(doc)["name"] for doc in documents]
        self.calls.append(("rerank", names))
        return [(idx, 1.0 - 0.1 * idx) for idx in range(len(documents))]


SETTINGS = {
    "catalog": [
        {"name": "orders.lookup", "description": "Check purchase orders and stock."},
        {"name": "calendar.list", "description": "List calendar meetings by date."},
        {"name": "invoice.refund", "description": "Review billing and refunds."},
        {"name": "vault-recall", "description": "Search vault notes and evidence."},
    ],
}


def _run_route(prompt, settings, answers, *, vectors=None, query_vector=None):
    records, examples = catalog.entries_with_examples(settings)
    labels = router._labels(settings)
    policy = router._policy(settings)
    item = inputs.prepare(prompt)
    client = _FakeClient(answers, query_vector=query_vector, vectors=vectors)
    meta = {"escalated": False, "abstained": False, "cache_hit": False, "circuit_open": False, "failed": False}
    aux = {"bodies": catalog.entry_bodies(settings)}
    with patch.object(catalog, "document_vectors", lambda *a, **k: list(vectors or [[1.0, 0.0]] * len(records))):
        outcome = router._route(item, settings, policy, client, records, labels, examples, meta, aux)
    return outcome, meta, client


class ArbitrageGateTests(unittest.TestCase):
    def _settings(self, venn, gate):
        return {"calibration": {"threshold": 0.5, "venn_abers": venn, "arbitrage_gate": gate}}

    def _venn(self, p0, p1, max_x=1.0):
        return {JEV: [{"max_x": max_x, "p0": p0, "p1": p1}]}

    def test_gate_off_matches_v0130_calls_and_output(self):
        base_out, base_meta, base_client = _run_route("회의 안내문을 작성해 줘", {}, [_choice(0.9)])
        off = self._settings(self._venn(0.5, 0.99), {"enabled": False})
        off_out, off_meta, off_client = _run_route("회의 안내문을 작성해 줘", off, [_choice(0.9)])
        self.assertEqual(base_out, off_out)
        self.assertEqual(base_client.calls, off_client.calls)
        self.assertNotIn("arbitrage", off_meta)
        self.assertNotIn("escalated", off_out.message.lower())

    def test_width_only_min_p0_only_and_both_trigger_with_distinct_reasons(self):
        # width only: p0 >= min_p0 (0.8), width > lower max_width (0.1)
        out, meta, client = _run_route(
            "회의 안내문을 작성해 줘",
            self._settings(self._venn(0.85, 0.98), {"enabled": True, "max_width": 0.1, "min_p0": 0.8}),
            [_choice(0.9), _choice(0.95)],
        )
        self.assertEqual(meta["arbitrage"]["reason"], "width")
        self.assertEqual(client.calls, [("decide", JEV), ("decide", GEMINI)])
        self.assertTrue(meta["escalated"])

        # p0 only: width 0.1 <= 0.25 but p0 0.7 < 0.8
        out, meta, client = _run_route(
            "회의 안내문을 작성해 줘",
            self._settings(self._venn(0.7, 0.8), {"enabled": True, "max_width": 0.25, "min_p0": 0.8}),
            [_choice(0.9), _choice(0.95)],
        )
        self.assertEqual(meta["arbitrage"]["reason"], "min_p0")
        self.assertEqual(client.calls, [("decide", JEV), ("decide", GEMINI)])

        # both
        out, meta, client = _run_route(
            "회의 안내문을 작성해 줘",
            self._settings(self._venn(0.6, 0.95), {"enabled": True, "max_width": 0.1, "min_p0": 0.8}),
            [_choice(0.9), _choice(0.95)],
        )
        self.assertEqual(meta["arbitrage"]["reason"], "width_and_min_p0")
        self.assertTrue(meta["escalated"])

        # neither: reason ok, no escalation
        out, meta, client = _run_route(
            "회의 안내문을 작성해 줘",
            self._settings(self._venn(0.85, 0.9), {"enabled": True, "max_width": 0.25, "min_p0": 0.8}),
            [_choice(0.9)],
        )
        self.assertEqual(meta["arbitrage"]["reason"], "ok")
        self.assertEqual(client.calls, [("decide", JEV)])

    def test_zero_max_escalations_and_exhausted_cost_budget_prevent_escalation(self):
        settings = self._settings(self._venn(0.6, 0.95), {"enabled": True, "max_width": 0.1, "min_p0": 0.8})
        settings["calibration"]["max_escalations"] = 0
        out, meta, client = _run_route("회의 안내문을 작성해 줘", settings, [_choice(0.9)])
        self.assertEqual(client.calls, [("decide", JEV)])
        self.assertNotIn("arbitrage", meta)
        self.assertFalse(meta["escalated"])

        settings = self._settings(self._venn(0.6, 0.95), {"enabled": True, "max_width": 0.1, "min_p0": 0.8})
        settings["calibration"]["cost_budget"] = 0.0
        out, meta, client = _run_route("회의 안내문을 작성해 줘", settings, [_choice(0.9)])
        self.assertEqual(client.calls, [("decide", JEV)])
        self.assertFalse(meta["escalated"])
        self.assertIn("Review skipped (budget: zero_limit).", out.message)

    def test_missing_venn_profile_passes_silently(self):
        settings = {"calibration": {"threshold": 0.5, "arbitrage_gate": {"enabled": True, "max_width": 0.1,
                                                                          "min_p0": 0.8}}}
        out, meta, client = _run_route("회의 안내문을 작성해 줘", settings, [_choice(0.9)])
        self.assertNotIn("arbitrage", meta)
        self.assertEqual(client.calls, [("decide", JEV)])
        self.assertFalse(meta["escalated"])

    def test_validation_rejects_bad_venn_and_gate_without_leaking_values(self):
        for bad in (
            {"calibration": {"venn_abers": {"SECRET_MODEL": [{"max_x": 2, "p0": 0.5, "p1": 0.6}]}}},
            {"calibration": {"venn_abers": {JEV: [{"max_x": 0.5, "p0": 0.7, "p1": 0.6}]}}},
            {"calibration": {"venn_abers": {JEV: [{"max_x": 0.5, "p0": 0.5}]}}},
            {"calibration": {"arbitrage_gate": {"enabled": "SECRET_BOOL"}}},
            {"calibration": {"arbitrage_gate": {"unknown": 1}}},
            {"calibration": {"arbitrage_gate": {"enabled": True, "max_width": 5}}},
        ):
            with self.assertRaises(SettingError) as ctx:
                calibration.load_config(bad)
            self.assertNotIn("SECRET", str(ctx.exception))


class FitProfileApplyAndStratifiedTests(unittest.TestCase):
    def _rows(self):
        rng = random.Random(3)
        rows = []
        for _ in range(200):
            s = 0.55 + 0.44 * rng.random()
            p = 1.0 / (1.0 + math.exp(-math.log(s / (1.0 - s)) / 2.0))
            rows.append([s, int(rng.random() < p)])
        return rows

    def test_apply_adds_venn_abers_keeping_models_shape(self):
        rows = self._rows()
        res = fit_profile.fit_profile(rows)
        self.assertTrue(res["accepted"])
        apply_cal = res["apply"]["calibration"]
        self.assertEqual(set(apply_cal), {"models", "venn_abers", "profile_meta"})  # v0.18.1 freshness meta
        for bins in apply_cal["models"].values():
            for row in bins:
                self.assertEqual(set(row), {"max_x", "p"})
        intervals = apply_cal["venn_abers"][JEV]
        self.assertTrue(1 <= len(intervals) <= calibration.MAX_BINS)
        xs = [entry["max_x"] for entry in intervals]
        self.assertEqual(xs, sorted(xs))
        self.assertEqual(len(set(xs)), len(xs))
        for entry in intervals:
            self.assertLessEqual(entry["p0"], entry["p1"])
        loaded = calibration.load_config(res["apply"])
        self.assertEqual(len(loaded.profiles[JEV]), len(apply_cal["models"][JEV]))
        self.assertEqual(len(loaded.venn_abers[JEV]), len(intervals))
        self.assertFalse(loaded.arbitrage_gate["enabled"])

    def test_stratified_metrics_sum_to_global(self):
        predictions = [0.9, 0.8, 0.7, 0.6, 0.55, 0.95]
        labels = [1, 1, 0, 1, 0, 1]
        tiers = ["familiar", "familiar", "related", "related", "novel", "familiar"]
        report = fit_profile.stratified_metrics(predictions, labels, tiers)
        tiers_block = report["tiers"]
        totals = report["totals"]
        self.assertEqual(sum(t["n"] for t in tiers_block.values()), totals["n"])
        self.assertEqual(sum(t["errors"] for t in tiers_block.values()), totals["errors"])
        self.assertAlmostEqual(sum(t["brier_sum"] for t in tiers_block.values()), totals["brier_sum"], places=6)
        self.assertAlmostEqual(
            math.fsum(t["errors"] for t in tiers_block.values()) / totals["n"], totals["error_rate"], places=8)
        self.assertAlmostEqual(
            math.fsum(t["brier_sum"] for t in tiers_block.values()) / totals["n"], totals["brier"], places=6)
        self.assertIn("familiar", tiers_block)
        self.assertIn("net_benefit", tiers_block["familiar"])

    def test_fit_profile_with_tiers_reports_stratified_validation(self):
        rows = self._rows()
        tiers = ["familiar" if idx % 2 else "related" for idx in range(len(rows))]
        res = fit_profile.fit_profile(rows, tiers=tiers)
        self.assertIn("stratified_validation", res)
        block = res["stratified_validation"]
        self.assertEqual(sum(t["n"] for t in block["tiers"].values()), block["totals"]["n"])
        with self.assertRaises(ValueError):
            fit_profile.fit_profile(rows, tiers=tiers[:-1])


class UnlabeledBudgetTests(unittest.TestCase):
    def _rows(self):
        rows = []
        for idx in range(100):
            s_jev = 0.5 + 0.005 * idx
            agreed = s_jev >= 0.6
            rows.append({"s_jev": round(s_jev, 4), "s_gemini": 0.9, "agreed": agreed})
        return rows

    def test_search_respects_rate_and_is_deterministic(self):
        rows = self._rows()
        first = calibration.unlabeled_budget_search(rows, rate=0.25)
        second = calibration.unlabeled_budget_search(rows, rate=0.25)
        self.assertEqual(first, second)
        self.assertEqual(first["schema"], "avdr.unlabeled-budget/1")
        self.assertEqual(first["guarantee"], "none")
        self.assertIn("no finite-sample guarantee", first["note"])
        self.assertIsNotNone(first["threshold"])
        self.assertLessEqual(first["escalation_rate"], 0.25 + 1e-9)
        self.assertEqual(first["samples"], 100)
        self.assertEqual(first["escalated"] + first["accepted"], 100)
        self.assertEqual(first["reason"], "searched")

    def test_cli_unlabeled_budget_same_log_same_output_and_rejects_mixed_options(self):
        rows = self._rows()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "log.json"
            path.write_text(json.dumps(rows), encoding="utf-8")
            outputs = []
            for _ in range(2):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = certify.main([str(path), "--unlabeled-budget", "0.2"])
                self.assertEqual(code, 0)
                outputs.append(json.loads(out.getvalue()))
            self.assertEqual(outputs[0], outputs[1])
            self.assertEqual(outputs[0]["guarantee"], "none")
            self.assertLessEqual(outputs[0]["escalation_rate"], 0.2 + 1e-9)
            self.assertIn("apply", outputs[0])
            self.assertNotIn("certificate", outputs[0])

            err = io.StringIO()
            with contextlib.redirect_stdout(err):
                code = certify.main([str(path), "--unlabeled-budget", "0.2", "--alpha", "0.1"])
            self.assertEqual(code, 2)


class UsageBoostAndFusionTests(unittest.TestCase):
    def test_boost_cap_total_never_exceeds_6_percent_of_best_fused_score(self):
        order = ["a", "b", "c", "d"]
        fused = {"a": 1.0, "b": 0.9, "c": 0.5, "d": 0.1}
        usage = {"c": 1000, "d": 1}
        boosted, info = catalog.apply_usage_boost(order, fused, usage, cap=0.06)
        self.assertTrue(info["applied"])
        self.assertLessEqual(info["total_boost"], 0.06 * 1.0 + 1e-12)
        self.assertAlmostEqual(info["total_boost"], 0.06, places=9)
        self.assertEqual(boosted[0], "a")  # 0.5 + 0.06 stays below 1.0: the head keeps its place
        # A candidate close to the head can move ahead only within the 6% ceiling.
        near = {"a": 1.0, "b": 0.99, "c": 0.98}
        moved, info_near = catalog.apply_usage_boost(["a", "b", "c"], near, {"c": 1000}, cap=0.06)
        self.assertEqual(moved[0], "c")
        self.assertLessEqual(info_near["total_boost"], 0.06 * 1.0 + 1e-12)
        # Single usage on the head: boundary equals the 6% ceiling exactly.
        boosted2, info2 = catalog.apply_usage_boost(order, fused, {"a": 5}, cap=0.06)
        self.assertAlmostEqual(info2["total_boost"], 0.06, places=12)
        self.assertLessEqual(info2["total_boost"], info2["limit"] + 1e-12)
        self.assertEqual(boosted2, order)

    def test_boost_only_top_20_and_zero_cap_is_identity(self):
        order = [f"t{i}" for i in range(30)]
        fused = {name: 1.0 - idx * 0.01 for idx, name in enumerate(order)}
        unchanged, info0 = catalog.apply_usage_boost(order, fused, {"t25": 100}, cap=0.0)
        self.assertEqual(unchanged, order)
        self.assertFalse(info0["applied"])
        outside, info_out = catalog.apply_usage_boost(order, fused, {"t25": 100}, cap=0.06)
        self.assertEqual(outside, order)  # rank 26 is outside the top 20
        self.assertFalse(info_out["applied"])
        self.assertEqual(info_out["boosted"], 0)

    def test_ranked_candidates_boost_off_matches_v0130_and_on_is_bounded(self):
        records = catalog.entries(SETTINGS)
        names = list(records.keys())
        docs = [[1.0, float(idx)] for idx in range(len(names))]

        class _Client:
            def embed(self, texts, *, query=False):
                return [[1.0, 0.0]]

        with patch.object(catalog, "document_vectors", lambda *a, **k: docs):
            base_order, _ = catalog.ranked_candidates(_Client(), "Look up orders and refunds", records, hybrid=True)
            same_order, _ = catalog.ranked_candidates(
                _Client(), "Look up orders and refunds", records, hybrid=True,
                usage_counts={"vault-recall": 50}, usage_boost_cap=0.0)
            info = {}
            boosted_order, _ = catalog.ranked_candidates(
                _Client(), "Look up orders and refunds", records, hybrid=True,
                usage_counts={"vault-recall": 50}, usage_boost_cap=0.06, info=info)
        self.assertEqual(base_order, same_order)
        self.assertTrue(info["usage_boost"]["applied"])
        self.assertLessEqual(info["usage_boost"]["total_boost"], info["usage_boost"]["limit"] + 1e-12)
        self.assertEqual(set(boosted_order), set(base_order))

    def test_peak_fusion_is_deterministic_and_does_not_change_rrf_or_convex(self):
        dense = ["a", "b", "c", "d"]
        lex = {"a": 0.0, "b": 0.0, "c": 0.0, "d": 5.0}
        peak1 = catalog.fusion_order_scores(dense, {}, lex, fusion="peak")[0]
        peak2 = catalog.fusion_order_scores(dense, {}, lex, fusion="peak")[0]
        self.assertEqual(peak1, peak2)
        self.assertEqual(peak1, ["a", "d", "b", "c"])
        # RRF sums both lists and puts d first; peak keeps each tool's best rank and ties go to dense order.
        self.assertEqual(catalog.reciprocal_rank_fusion(dense, lex, rrf_k=60),
                         ["d", "a", "b", "c"])
        # With a tie in best rank, dense position breaks it deterministically.
        dense2 = ["a", "b", "c"]
        lex2 = {"c": 1.0, "b": 0.5}
        self.assertEqual(catalog.fusion_order_scores(dense2, {}, lex2, fusion="peak")[0], ["a", "c", "b"])
        self.assertEqual(catalog.FUSIONS, ("rrf", "convex", "peak"))
        order, scores = catalog.fusion_order_scores(dense, {"a": 0.9, "b": 0.8, "c": 0.7, "d": 0.1},
                                                    lex, fusion="convex", alpha=0.5)
        self.assertEqual(order, catalog.convex_fusion(dense, {"a": 0.9, "b": 0.8, "c": 0.7, "d": 0.1}, lex, alpha=0.5))
        self.assertEqual(len(scores), 4)
        policy = router._policy({"fusion": "peak"})
        self.assertEqual(policy.fusion, "peak")
        with self.assertRaises(SettingError):
            router._policy({"fusion": "bad"})


class ExactNameAndDigestTests(unittest.TestCase):
    def test_match_exact_names_rejects_partial_and_longer_names(self):
        records = catalog.entries(SETTINGS)
        self.assertEqual(catalog.match_exact_names("please run orders.lookup now", records), ["orders.lookup"])
        self.assertEqual(catalog.match_exact_names("orders.lookupx now", records), [])
        self.assertEqual(catalog.match_exact_names("orders now", records), [])
        self.assertEqual(catalog.match_exact_names("xorders.lookup", records), [])

    def test_fast_path_skips_embed_and_rerank_and_returns_only_that_name(self):
        settings = {**SETTINGS, "exact_name_fast_path": True, "tool_provenance": True}
        vectors = [[1.0, float(idx)] for idx in range(len(SETTINGS["catalog"]))]
        out, meta, client = _run_route("orders.lookup 도구를 찾아줘", settings, [], vectors=vectors)
        self.assertEqual(client.calls, [])
        self.assertIn('"name": "orders.lookup"', out.message)
        self.assertIn('"found_by": "exact-name"', out.message)
        self.assertTrue(out.message.startswith("exact-name | "))

        # partial and unregistered names take the existing embed+rerank path
        for prompt in ("orders 도구를 찾아줘", "orders.lookupx 도구를 찾아줘"):
            out, meta, client = _run_route(prompt, settings, [], vectors=vectors)
            ops = [call[0] for call in client.calls]
            self.assertIn("embed", ops)
            self.assertIn("rerank", ops)
            self.assertNotEqual(out.message.split(" | ")[0], "exact-name")

    def test_catalog_digest_reports_only_when_changed_and_cache_keys_untouched(self):
        records = catalog.entries(SETTINGS)
        doc = records["orders.lookup"]
        key_before = catalog._key(doc)
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"DR_STATE_DIR": tmp}):
                first = catalog.check_catalog_digest(SETTINGS)
                self.assertIsNone(first["changed"])
                second = catalog.check_catalog_digest(SETTINGS)
                self.assertEqual(second["changed"], False)
                changed = json.loads(json.dumps(SETTINGS))
                changed["catalog"][0]["description"] = "Check purchase orders, stock and suppliers."
                third = catalog.check_catalog_digest(changed)
                self.assertTrue(third["changed"])
                self.assertNotEqual(third["digest"], second["digest"])
        self.assertEqual(catalog._key(doc), key_before)
        as_catalog = {"catalog": [json.loads(record) for record in records.values()]}
        self.assertEqual(catalog.catalog_digest(as_catalog), catalog.catalog_digest(SETTINGS))


class FamiliarityAndOodTests(unittest.TestCase):
    def test_unknown_without_enough_vectors_and_deterministic_tiers(self):
        self.assertIsNone(catalog.knn_density([1.0, 0.0], [[1.0, 0.0]], k=5))
        self.assertEqual(catalog.classify_familiarity(None), "unknown")
        docs = [[1.0, 0.0], [0.0, 1.0], [0.0, 1.0], [0.0, 1.0], [0.0, 1.0], [0.0, 1.0]]
        first = catalog.knn_density([1.0, 0.0], docs, k=5)
        self.assertAlmostEqual(first, 0.8, places=9)
        self.assertEqual(catalog.classify_familiarity(first, familiar_max=0.25, related_max=0.5), "novel")
        self.assertEqual(catalog.classify_familiarity(first, familiar_max=0.25, related_max=0.5), "novel")
        thresholds = catalog.familiarity_thresholds(docs, k=5)
        self.assertIsNotNone(thresholds)
        self.assertLessEqual(thresholds["familiar_max"], thresholds["related_max"])

    def test_ranked_candidates_adds_no_extra_embed_calls_and_unknown_changes_nothing(self):
        records = catalog.entries(SETTINGS)
        small_docs = [[1.0, 0.0], [0.0, 1.0]]  # fewer than k=5 -> unknown

        class _Client:
            def __init__(self):
                self.embed_calls = 0

            def embed(self, texts, *, query=False):
                self.embed_calls += 1
                return [[1.0, 0.0]]

        with patch.object(catalog, "document_vectors", lambda *a, **k: small_docs):
            c1, c2 = _Client(), _Client()
            base, _ = catalog.ranked_candidates(c1, "find orders", records, hybrid=True)
            info = {}
            with_fam, _ = catalog.ranked_candidates(
                c2, "find orders", records, hybrid=True,
                familiarity_cfg={"k": 5, "familiar_max": 0.25, "related_max": 0.5}, info=info)
        self.assertEqual(c1.embed_calls, c2.embed_calls)
        self.assertEqual(base, with_fam)
        self.assertEqual(info["familiarity"], "unknown")
        self.assertIsNone(info["knn_distance"])

    def test_ood_escalate_default_off_is_bit_identical_and_on_abstains_novel(self):
        vectors = [[0.0, 1.0]] * len(SETTINGS["catalog"])
        prompt = "도구를 찾아줘"
        base_out, base_meta, _ = _run_route(prompt, SETTINGS, [], vectors=vectors)
        report_only = {**SETTINGS, "familiarity": {"k": 3, "familiar_max": 0.25, "related_max": 0.5}}
        off_out, off_meta, _ = _run_route(prompt, report_only, [], vectors=vectors)
        self.assertEqual(base_out, off_out)
        self.assertEqual(off_meta["familiarity"], "novel")
        self.assertFalse(off_meta["abstained"])

        on_settings = {**report_only, "ood_escalate": True}
        on_out, on_meta, on_client = _run_route(prompt, on_settings, [], vectors=vectors)
        self.assertTrue(on_meta["abstained"])
        self.assertIn("abstained: unfamiliar input", on_out.message)
        self.assertNotIn("rerank", [call[0] for call in on_client.calls])

    def test_evaluate_tool_retrieval_reports_null_and_reproduces_with_seed(self):
        first = evaluate.evaluate_tool_retrieval(permutations=40, seed=evaluate.TOOL_RETRIEVAL_SEED)
        second = evaluate.evaluate_tool_retrieval(permutations=40, seed=evaluate.TOOL_RETRIEVAL_SEED)
        self.assertEqual(first, second)
        self.assertEqual(first["schema"], "avdr.tool-retrieval-report/1")
        for name in ("baseline_rrf_off", "usage_boost_on", "exact_name_fast_path_on", "peak_fusion_on"):
            self.assertIn(name, first["variants"])
        for change in ("usage_boost_on", "exact_name_fast_path_on", "peak_fusion_on"):
            self.assertIn(change, first["permutation_null"])
            self.assertIn(first["permutation_null"][change]["mrr_at_3"]["verdict"],
                          ("no_improvement", "improvement_exceeds_null"))
        self.assertEqual(sum(first["familiarity_tiers"]["counts"].values()), first["fixture"]["cases"])
        stratified = first["familiarity_stratified_calibration"]
        self.assertEqual(sum(t["n"] for t in stratified["tiers"].values()), stratified["totals"]["n"])
        self.assertEqual(sum(t["errors"] for t in stratified["tiers"].values()), stratified["totals"]["errors"])

        # CLI mode is offline, exits 0 and prints JSON.
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text("{}", encoding="utf-8")
            with patch.dict(os.environ, {"DR_CONFIG": str(cfg), "DR_STATE_DIR": str(Path(tmp) / "state")}):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = evaluate.main(["--tool-retrieval"])
            self.assertEqual(code, 0)
            report = json.loads(out.getvalue())
            self.assertEqual(report["schema"], evaluate.TOOL_RETRIEVAL_SCHEMA)

    def test_router_settings_validation_for_new_keys(self):
        policy = router._policy({})
        self.assertEqual(policy.usage_boost_cap, 0.0)
        self.assertFalse(policy.exact_name_fast_path)
        self.assertFalse(policy.catalog_digest)
        self.assertIsNone(policy.familiarity)
        self.assertFalse(policy.ood_escalate)
        ok = router._policy({"usage_boost_cap": 0.06, "exact_name_fast_path": True, "catalog_digest": True,
                             "familiarity": {"k": 3, "familiar_max": 0.2, "related_max": 0.4},
                             "ood_escalate": True})
        self.assertEqual(ok.usage_boost_cap, 0.06)
        self.assertTrue(ok.exact_name_fast_path)
        self.assertEqual(ok.familiarity["k"], 3)
        self.assertTrue(ok.ood_escalate)
        for bad in ({"usage_boost_cap": 2}, {"usage_boost_cap": "no"}, {"exact_name_fast_path": 1},
                    {"catalog_digest": "yes"}, {"ood_escalate": 1},
                    {"familiarity": {"k": 0}}, {"familiarity": {"unknown": 1}},
                    {"familiarity": {"familiar_max": 0.6, "related_max": 0.4}},
                    {"familiarity": {"familiar_max": 3}}):
            with self.assertRaises(SettingError):
                router._policy(bad)

    def test_router_usage_boost_reads_and_records_local_counts(self):
        from decision_router import cache
        settings = {"catalog": [{"name": f"tool{i}", "description": f"Helper tool {i} for orders"} for i in range(6)],
                    "usage_boost_cap": 0.06, "tool_provenance": True}

        def post(client, model, path, payload):
            return evaluate._simulate("shortlist", model, payload)

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            cfg.write_text(json.dumps(settings), encoding="utf-8")
            env = {"DR_CONFIG": str(cfg), "DR_STATE_DIR": str(Path(tmp) / "state"),
                   "BIZROUTER_API_KEY": "unit-key"}
            with patch.dict(os.environ, env), patch.object(providers.Client, "_post", post):
                first = router.route("도구를 찾아줘")
                self.assertFalse(first.failed)
                counts = cache.tool_usage_counts()
                self.assertTrue(counts)
                self.assertEqual(sum(counts.values()), 5)  # rerank_max_results shown names recorded
                with patch.object(catalog, "ranked_candidates", wraps=catalog.ranked_candidates) as ranked:
                    second = router.route("도구를 찾아줘")
                self.assertFalse(second.failed)
                self.assertEqual(ranked.call_args.kwargs["usage_boost_cap"], 0.06)
                self.assertEqual(ranked.call_args.kwargs["usage_counts"], counts)

    def test_router_reports_catalog_digest_only_when_changed(self):
        settings = {"catalog_digest": True, "catalog": [
            {"name": "orders.lookup", "description": "Check purchase orders and stock."}]}

        def post(client, model, path, payload):
            qid, question = next(iter(payload["questions"].items()))
            labels = list(question["criteria"])
            conf = 0.95
            return {"model": model, "answers": {qid: {"type": "choice", "choice": "write", "confidence": conf,
                                                     "probabilities": {k: conf if k == "write"
                                                                       else (1.0 - conf) / (len(labels) - 1)
                                                                       for k in labels}}},
                    "usage": {"input_tokens": 10, "output_tokens": 2}}

        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "config.json"
            state = Path(tmp) / "state"
            cfg.write_text(json.dumps(settings), encoding="utf-8")
            env = {"DR_CONFIG": str(cfg), "DR_STATE_DIR": str(state), "BIZROUTER_API_KEY": "unit-key"}
            with patch.dict(os.environ, env), patch.object(providers.Client, "_post", post):
                first = router.route("회의 안내문을 작성해 줘")
                self.assertFalse(first.failed)
                self.assertNotIn("Catalog digest changed", first.message)
                second = router.route("회의 안내문을 작성해 줘")
                self.assertNotIn("Catalog digest changed", second.message)
                changed = json.loads(json.dumps(settings))
                changed["catalog"][0]["description"] = "Check purchase orders, stock and suppliers."
                cfg.write_text(json.dumps(changed), encoding="utf-8")
                third = router.route("회의 안내문을 작성해 줘")
                self.assertFalse(third.failed)
                self.assertIn("Catalog digest changed since last run.", third.message)

    def test_gate_and_spec_lock_still_pass(self):
        from decision_router import gate
        self.assertTrue(gate.run()["all_pass"])
        verdict = spec.check_certificate(
            {"spec_version": spec.SPEC_VERSION, "alpha": "0.5", "delta": "0.1", "grid": [0.9],
             "threshold": 0.9, "samples": 31, "accepted": 31, "errors": 1},
            [[0.9, True]] * 30 + [[0.9, False]])
        self.assertTrue(verdict["holds"])


if __name__ == "__main__":
    unittest.main()
