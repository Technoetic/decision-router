"""Offline component simulations and route regressions. Only --live may contact BizRouter."""

import argparse
import dataclasses
from dataclasses import dataclass
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
import re
import sqlite3
import sys
import tempfile
import time
from unittest.mock import patch

from . import (bandit, boundaries, cache, calibration, catalog, certify, code_search, evidence, fit_profile, host, inputs, intervention, silence_eval,
               monitor, providers, router, shadow)
from .host import state_db_path
from .providers import EMBED, GEMINI, JEV, RERANK, WIZ


DEFAULT_DATASET = Path(__file__).resolve().parents[1] / "eval" / "dataset.json"
PERTURBATIONS = Path(__file__).resolve().parents[1] / "eval" / "perturbations.json"
# Printed first in the offline report.
OFFLINE_SCOPE = ("This offline run checks the local rules and the program's own steps with simulated answers. No model "
                 "is asked. It says nothing about how often the models or the markers are right on real requests.")
MAX_LIVE_REQUESTS = 20
# Fixed seeds keep every resampled figure identical from run to run.
BOOTSTRAP_SEED = 20261213
BOOTSTRAP_RESAMPLES = 1000

# Report-only statistics added in v0.11.0. None of them feeds all_pass. Bounds
# and p-values are computed with exact integers, so they match on every platform.
SIMULATION_TARGET_MCSE = Fraction(1, 100)
# Fixed before any telemetry was read. A convention, not a power calculation.
TELEMETRY_MIN_DECISIONS = 30
TELEMETRY_LEVEL = Fraction(1, 20)
# --compare-fusion: level before Bonferroni, test sizes and the fixed seed.
FUSION_LEVEL = Fraction(1, 20)
FUSION_MAX_ALPHAS = 3
FUSION_ENUMERATION_LIMIT = 20
FUSION_MONTE_CARLO_DRAWS = 20000
FUSION_SEED = 20261214
MAX_LABEL_BYTES = 4 * 1024 * 1024
MAX_LABEL_ITEMS = 2000
MAX_LIVE_QUERY_EMBEDDINGS = 100
LIVE_CALL_SECONDS = 20.0
# --tool-retrieval: fixed seed and permutation count so the null baseline reproduces.
TOOL_RETRIEVAL_SEED = 20261217
TOOL_RETRIEVAL_PERMUTATIONS = 200
TOOL_RETRIEVAL_SCHEMA = "avdr.tool-retrieval-report/1"
TOOL_RETRIEVAL_BOOST_CAP = 0.06
TOOL_RETRIEVAL_EXACT_NULL_LEVEL = 0.05
# v0.17.0 report-only blocks: separate seeds so earlier null figures do not move.
TOOL_RETRIEVAL_ORDER_SEED = 20261218
TOOL_RETRIEVAL_ORDER_SHUFFLES = 20
TRUNCATION_K_VALUES = (25, 20, 10, 5)
TRUNCATION_M_VALUES = (1, 5)
BANDIT_REWARD_SCHEMA = "avdr.bandit-reward/1"


@dataclass(frozen=True)
class _Case:
    id: str
    prompt: str
    descriptors: str
    first: str
    expected: str
    preferred: str = ""


# Fixed public inputs. The live path has no user prompt, dataset or config argument.
_PUBLIC_CASES = (
    _Case("draft-ko", "회의 공지문을 써 줘", "calendar or meetings, draft or rewrite", JEV, "write"),
    _Case("code-en", "Implement a function and add tests", "code or tests", JEV, "code"),
    _Case("no-review-ko", "정밀 검토 말고 공지문 초안을 작성해 줘", "draft or rewrite", JEV, "write"),
    _Case("no-rerank-en", "Don't rerank the tools, just say hello", "greeting or conversation", JEV, "answer"),
    _Case("review-en", "Precision review: implement a function", "code or tests", GEMINI, "code"),
    _Case("tag-ko", "저비용 태깅 배송 요청", "shipping or delivery", WIZ, "shipping"),
    _Case("calendar-ko", "내일 오전 회의 일정을 찾아 줘",
          "calendar or meetings, find tools or information, morning, tomorrow", EMBED, "calendar.list"),
    _Case("orders-en", "Look up pending purchase orders",
          "find tools or information, orders or stock", EMBED, "orders.lookup"),
)
_OFFLINE_ONLY = (
    _Case("no-tag-ko", "저비용 태깅 말고 그냥 안내문을 작성해줘", "draft or rewrite", JEV, "write"),
    _Case("rerank-en", "Rerank calendar candidates for meetings",
          "calendar or meetings, compare or rank candidates", RERANK, "calendar.list"),
    _Case("prefer-first", "버그를 수정하고 테스트를 구현해 줘", "code or tests", JEV, "code", JEV),
    _Case("prefer-review", "Draft a notice", "draft or rewrite", JEV, "write", GEMINI),
    _Case("fallback", "Hello", "greeting or conversation", JEV, "answer"),
)
_SETTINGS = {
    "labels": {"shipping": "Delivery status", "billing": "Billing or payment", "other": "Other topic"},
    "catalog": [
        {"name": "invoice.refund", "description": "Review billing and refunds."},
        {"name": "orders.lookup", "description": "Check purchase orders and stock."},
        {"name": "calendar.list", "description": "List calendar meetings by date."},
        {"name": "vault-recall", "description": "Search vault notes and find evidence."},
    ],
}


def _features(text):
    # A small deterministic stand-in for embedding and reranking. Never use the gold label.
    words = set(re.findall("[a-z]+", text.casefold()))
    return [1] + [int(word in words) for word in
                  ("calendar", "meetings", "orders", "stock", "vault", "notes", "billing", "refunds")]


def _simulate(case_id, model, payload):
    """Return wire-shaped synthetic responses, leaving validation and arbitration to the plugin."""
    if model in (EMBED, RERANK):
        rows = []
        if model == EMBED:
            for idx, text in enumerate(payload["input"]):
                vector = _features(text)
                rows.append({"index": idx, "embedding": vector + [0] * (providers.DIMENSIONS - len(vector))})
        else:
            query = _features(payload["query"])
            for idx, doc in enumerate(payload["documents"]):
                overlap = sum(a * b for a, b in zip(query, _features(doc))) - 1
                rows.append({"index": idx, "relevance_score": min(1, overlap / 2)})
        return {"model": model, "object": "list", "data": rows,
                "usage": {"prompt_tokens": 10, "total_tokens": 10}}

    if case_id == "fallback" and model == JEV:
        raise providers.ProviderError("timeout")
    qid, question = next(iter(payload["questions"].items()))
    labels = question["criteria"]
    state = payload["state"]
    choice = next((name for hint, name in (("code or tests", "code"), ("draft or rewrite", "write"),
                                           ("shipping or delivery", "shipping")) if hint in state), "answer")
    confidence = 0.95
    if case_id == "prefer-first":
        choice, confidence = ("code", 0.79) if model == JEV else ("write", 0.51)
    elif case_id == "prefer-review":
        choice, confidence = ("code", 0.51) if model == JEV else ("write", 0.97)
    answer = {"type": "choice", "choice": choice, "confidence": confidence,
              "probabilities": {k: confidence if k == choice else (1 - confidence) / (len(labels) - 1)
                                for k in labels}}
    return {"model": model, "answers": {qid: answer}, "usage": {"input_tokens": 10, "output_tokens": 2}}


def _advisory(message):
    """Grade the host-visible recommendation, including conflicts favoring the first answer."""
    if "as data: " in message:
        rows, _ = json.JSONDecoder().raw_decode(message.split("as data: ", 1)[1])
        names = {r["name"] for r in _SETTINGS["catalog"]}
        return (rows[0]["name"] if rows and rows[0]["name"] in names else None), ""
    first = re.search(r"\| (?:task|label): ([\w.-]+)", message)
    conflict = re.search(r"\[conflict; prefer ([^\]]+)\]", message)
    preferred = conflict[1] if conflict and conflict[1] in (JEV, GEMINI) else ""
    if preferred == GEMINI:
        first = re.search(re.escape(GEMINI) + r" review: ([\w.-]+)", message)
    allowed = router.TASKS.keys() | _SETTINGS["labels"].keys()
    return (first[1] if first and first[1] in allowed else None), preferred


def _run_case(case, transport, remaining, *, trace=None):
    calls = []
    errors = []
    states = []
    candidates = []
    public_docs = set(catalog.entries(_SETTINGS).values())

    def post(client, model, path, payload):
        if len(calls) >= remaining:
            errors.append("request_limit")
            raise providers.ProviderError("invalid_input")
        calls.append(model)
        if trace is not None:
            stage = (payload["input_type"] if model == EMBED else "rerank" if model == RERANK else "decision")
            trace.append({"stage": stage, "model": model})
        if model == EMBED:
            if payload["input_type"] == "query":
                states.extend(payload["input"])
            elif not set(payload["input"]) <= public_docs:
                raise providers.ProviderError("sensitive_input")
        elif model == RERANK:
            if not set(payload["documents"]) <= public_docs:
                raise providers.ProviderError("sensitive_input")
            states.append(payload["query"])
            candidates.extend(json.loads(doc)["name"] for doc in payload["documents"])
        else:
            states.append(payload["state"])
        expected_state = ("The request concerns " + case.descriptors + "." if case.first == WIZ
                          else "Local intent descriptors: " + case.descriptors)
        if any(state != expected_state for state in states):
            errors.append("unexpected_input")
            raise providers.ProviderError("sensitive_input")
        try:
            return transport(client, model, path, payload) if transport else _simulate(case.id, model, payload)
        except providers.ProviderError as error:
            errors.append(error.code)
            if trace is not None:
                trace[-1].update(error=error.code, send_stage=error.stage)
            raise

    with patch.object(providers.Client, "_post", post):
        outcome = router.route(case.prompt)
    actual, preferred = _advisory(outcome.message)
    correct_path = bool(states) and calls[:1] == [case.first]
    if case.first == EMBED:
        correct_path &= calls[-1:] == [RERANK] and case.expected in candidates
        if transport is None:
            correct_path &= candidates[:1] == [case.expected]
    elif transport is None and not case.preferred and case.id != "fallback":
        correct_path &= calls == [case.first]
    if case.preferred:
        correct_path &= calls == [JEV, GEMINI] and preferred == case.preferred
    if case.id == "fallback":
        correct_path &= (calls == [JEV, GEMINI] and outcome.message.startswith(router.ADVICE + GEMINI)
                         and bool(outcome.notice) and errors == ["timeout"])
    complete = not outcome.failed and actual is not None and "request_limit" not in errors
    return {"id": case.id, "expected": case.expected, "actual": actual, "models": calls,
            "candidate_rank": candidates.index(case.expected) + 1 if case.expected in candidates else None,
            "preferred": preferred or None, "path_ok": correct_path, "completed": complete,
            "error": errors[-1] if errors else ("route_failure" if not complete else None),
            "passed": complete and correct_path and actual == case.expected}


def run_runtime(*, live=False):
    """Run the real router in private temporary state. Only the explicit live CLI uses real transport."""
    if live and not os.environ.get("BIZROUTER_API_KEY"):
        return {"mode": "live", "completed": False, "all_pass": False, "requests": 0,
                "total": len(_PUBLIC_CASES), "passed": 0, "error": "missing_api_key", "cases": []}
    cases = _PUBLIC_CASES if live else _PUBLIC_CASES + _OFFLINE_ONLY
    results = []
    requests = 0
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp).absolute()
        config = path / "public.json"
        config.write_text(json.dumps(_SETTINGS), encoding="utf-8")
        with patch.dict(os.environ, {"DR_CONFIG": str(config), "DR_STATE_DIR": str(path / "state")}):
            for case in cases:
                row = _run_case(case, providers.Client._post if live else None,
                                MAX_LIVE_REQUESTS - requests if live else 10)
                requests += len(row["models"])
                results.append(row)
                if live and (requests >= MAX_LIVE_REQUESTS or row["error"] in ("authentication", "rate_limit")):
                    break
    return {"mode": "live" if live else "offline_route_simulated_provider",
            "total": len(cases), "passed": sum(row["passed"] for row in results),
            "completed": len(results) == len(cases) and all(row["completed"] for row in results),
            "all_pass": len(results) == len(cases) and all(row["passed"] for row in results),
            "requests": requests, "cases": results}


def _eval_intent_negation(cases: list[dict]) -> dict:
    passed = 0
    negation_fp = 0
    failures = []
    for case in cases:
        item = inputs.prepare(case["prompt"])
        inc_ok = all(s in item.signals for s in case["must_include"])
        exc_ok = all(s not in item.signals for s in case["must_exclude"])
        if not exc_ok:
            negation_fp += 1
        if inc_ok and exc_ok:
            passed += 1
        else:
            failures.append({"id": case["id"], "got": sorted(item.signals)})
    return {
        "total": len(cases),
        "passed": passed,
        "accuracy": round(passed / max(1, len(cases)), 4),
        "negation_false_positives": negation_fp,
        "failures": failures,
    }


def _eval_marker_words(cases: list[dict], no_marker: list[dict]) -> dict:
    """Do the marker words and the examples cover each other?

    Every word needs an example that loses its group without that word, so a deleted word fails that
    example and a new word without an example is listed here. no_marker holds requests that use no
    marker word at all. For them nothing may be found.
    """
    commands = [(inputs.normalize_for_scan(case["prompt"]).casefold(), case["must_include"]) for case in cases]
    needed_by = {}
    for group, entries in inputs.SIGNALS.items():
        for command in [command for command, groups in commands if group in groups]:
            found = [index for index, entry in enumerate(entries) if inputs.marker_requested(command, entry)]
            if len(found) == 1:
                needed_by[group, found[0]] = True
    words = inputs.marker_words()
    without = [{"group": group, "word": word} for group in words for index, word in enumerate(words[group])
               if (group, index) not in needed_by]
    unknown = sorted({group for _, groups in commands for group in groups} - set(words))
    wrong = [{"id": case["id"], "got": sorted(found)} for case in no_marker
             if (found := inputs.prepare(case["prompt"]).signals)]
    return {
        "scope": "Local word rules only. Shows that each marker word is needed by an example. It does not show how "
                 "many real requests the markers read correctly.",
        "groups": len(words),
        "words": sum(map(len, words.values())),
        "words_without_example": without,
        "unknown_groups": unknown,
        "no_marker_total": len(no_marker),
        "no_marker_failures": wrong,
        "all_pass": bool(no_marker) and not (without or unknown or wrong),
    }


def _eval_privacy_unicode(cases: list[dict]) -> dict:
    passed = 0
    leaks = 0
    failures = []
    for case in cases:
        sanitize = case["mode"] == "minim"
        item = inputs.prepare(case["prompt"], allow_excerpt=True, sanitize_excerpt=sanitize)
        leaked = any(tok in item.state for tok in case["forbidden"])
        if leaked:
            leaks += 1
        sel_ok = (item.selected == case["expect_selected"])
        san_ok = ("expect_sanitized" not in case) or (item.sanitized == case["expect_sanitized"])
        inc_ok = all(tok in item.state for tok in case.get("must_contain", []))
        if not leaked and sel_ok and san_ok and inc_ok:
            passed += 1
        else:
            failures.append({"id": case["id"], "selected": item.selected, "sanitized": item.sanitized, "leaked": leaked})
    return {
        "total": len(cases),
        "passed": passed,
        "raw_leaks": leaks,
        "failures": failures,
    }


def _mrr_at_k(order: list[str], target: str, k: int = 3) -> float:
    for idx, name in enumerate(order[:k], start=1):
        if name == target:
            return 1.0 / idx
    return 0.0


def _eval_runtime_shortlist(section: dict) -> dict:
    """Replay the same dense order through the default router, before reranking."""
    settings = {"catalog": section["catalog"]}
    records = catalog.entries(settings)
    ranks = []
    for case in section["hybrid_cases"]:
        candidates = []
        # The query is [1, 0]. Increasing the second component decreases
        # cosine similarity, exactly reproducing the fixture's dense order.
        docs = [[1.0, case["dense_rank"].index(name)] for name in records]

        def post(client, model, path, payload):
            if model == RERANK:
                candidates.extend(json.loads(doc)["name"] for doc in payload["documents"])
            return _simulate("shortlist", model, payload)

        with patch.object(catalog, "config", return_value=settings), \
                patch.object(catalog, "document_vectors", return_value=docs), \
                patch.object(providers.Client, "embed", return_value=[[1.0, 0.0]]), \
                patch.object(providers.Client, "_post", post):
            result = router.route(case["query"])
        target = case["expected"]
        ranks.append(candidates.index(target) + 1 if not result.failed and target in candidates else None)
    hits = sum(rank is not None and rank <= 3 for rank in ranks)
    return {
        "scope": "Default routing with supplied dense ranks. Candidate positions before simulated reranking.",
        "total": len(ranks), "hits_at_3": hits, "ranks": ranks,
        "recall_at_3": round(hits / max(1, len(ranks)), 4),
        "mrr_at_3": round(sum(1 / r for r in ranks if r and r <= 3) / max(1, len(ranks)), 4),
        "all_pass": bool(ranks) and hits == len(ranks),
    }


def _eval_tool_retrieval(section: dict) -> dict:
    records, examples = catalog.entries_with_examples({"catalog": section["catalog"]})
    names = list(records.keys())
    dense_mrr = 0.0
    hybrid_mrr = 0.0
    descriptor_mrr = 0.0
    dense_r3 = 0
    hybrid_r3 = 0
    descriptor_r3 = 0
    for case in section["hybrid_cases"]:
        dense_order = case["dense_rank"]
        lex = catalog.bm25_scores(case["query"], records, examples=examples)
        hybrid_order = catalog.reciprocal_rank_fusion(dense_order, lex, rrf_k=60)
        # Hold the synthetic dense ranks constant to isolate the change in lexical input.
        # Score what the router scores: the content words of the intent markers.
        lexical = router._lexical_query(inputs.prepare(case["query"]))
        descriptors = catalog.bm25_scores(lexical, records, examples=examples)
        descriptor_order = catalog.reciprocal_rank_fusion(dense_order, descriptors, rrf_k=60)
        dense_mrr += _mrr_at_k(dense_order, case["expected"], 3)
        hybrid_mrr += _mrr_at_k(hybrid_order, case["expected"], 3)
        descriptor_mrr += _mrr_at_k(descriptor_order, case["expected"], 3)
        dense_r3 += int(case["expected"] in dense_order[:3])
        hybrid_r3 += int(case["expected"] in hybrid_order[:3])
        descriptor_r3 += int(case["expected"] in descriptor_order[:3])
    n_h = max(1, len(section["hybrid_cases"]))

    # Convex fusion needs dense scores, and the fixture supplies ranks only. Use
    # the cosine the runtime shortlist replay assigns to the same ranks.
    convex_mrr = 0.0
    convex_r3 = 0
    for case in section["hybrid_cases"]:
        dense_order = case["dense_rank"]
        cosine = {name: 1.0 / math.sqrt(1.0 + idx * idx) for idx, name in enumerate(dense_order)}
        lex = catalog.bm25_scores(case["query"], records, examples=examples)
        order = catalog.convex_fusion(dense_order, cosine, lex, alpha=0.5)
        convex_mrr += _mrr_at_k(order, case["expected"], 3)
        convex_r3 += int(case["expected"] in order[:3])

    tp_abs = fp_abs = fn_abs = tn_abs = 0
    for case in section["abstention_cases"]:
        scored = [(idx, sc) for idx, sc in case["scored"]]
        _, abstained = catalog.filter_reranked(
            names, scored,
            min_score=section["abstention_min_score"],
            min_gap_ratio=section["abstention_gap_ratio"],
            max_results=5,
        )
        should_abstain = not case["relevant"]
        if should_abstain and abstained:
            tp_abs += 1
        elif not should_abstain and abstained:
            fp_abs += 1
        elif should_abstain and not abstained:
            fn_abs += 1
        else:
            tn_abs += 1
    prec = tp_abs / max(1, tp_abs + fp_abs)
    rec = tp_abs / max(1, tp_abs + fn_abs)
    return {
        "dense_mrr_at_3": round(dense_mrr / n_h, 4),
        "hybrid_rrf_mrr_at_3": round(hybrid_mrr / n_h, 4),
        "dense_recall_at_3": round(dense_r3 / n_h, 4),
        "hybrid_rrf_recall_at_3": round(hybrid_r3 / n_h, 4),
        "fixed_dense_query_diagnostic": {
            "scope": "Same supplied dense ranks, only BM25 input varies. No routing, embedding or reranking.",
            "total": len(section["hybrid_cases"]),
            "queries_naming_expected": sum(c["expected"] in c["query"] for c in section["hybrid_cases"]),
            "raw_query": {"hits_at_3": hybrid_r3, "recall_at_3": round(hybrid_r3 / n_h, 4),
                          "mrr_at_3": round(hybrid_mrr / n_h, 4)},
            "default_descriptors": {"hits_at_3": descriptor_r3, "recall_at_3": round(descriptor_r3 / n_h, 4),
                                    "mrr_at_3": round(descriptor_mrr / n_h, 4)},
        },
        "convex_fusion_diagnostic": {
            "scope": "Same ranks with stand-in cosine scores, alpha 0.5. Not gated; six cases cannot rank the two fusions.",
            "hits_at_3": convex_r3, "recall_at_3": round(convex_r3 / n_h, 4),
            "mrr_at_3": round(convex_mrr / n_h, 4),
        },
        "abstention_precision": round(prec, 4),
        "abstention_recall": round(rec, 4),
        "abstention_confusion": {"tp": tp_abs, "fp": fp_abs, "fn": fn_abs, "tn": tn_abs},
    }


def _tool_retrieval_order(records, examples, case, *, fusion, dense_order=None, usage_counts=None,
                          boost_cap=0.0, exact_name=False, content_key_order=False, limit_k=None,
                          tool_adjust=False, query_vector=None, vectors_by_name=None):
    order_in = case["dense_rank"] if dense_order is None else dense_order
    tie_keys = catalog.content_keys(records, examples=examples) if content_key_order else None
    if exact_name:
        matched = catalog.match_exact_names(case["query"], records, tie_keys=tie_keys)
        if matched:
            return matched[:limit_k] if limit_k is not None else matched
    cosine = {name: 1.0 / math.sqrt(1.0 + idx * idx) for idx, name in enumerate(order_in)}
    lex = catalog.bm25_scores(case["query"], records, examples=examples)
    order, fused_scores = catalog.fusion_order_scores(order_in, cosine, lex, fusion=fusion, rrf_k=60, alpha=0.5,
                                                      tie_keys=tie_keys)
    if limit_k is not None:
        order = order[:limit_k]
    if usage_counts and boost_cap > 0.0:
        order, _ = catalog.apply_usage_boost(order, fused_scores, usage_counts, cap=boost_cap, tie_keys=tie_keys)
    if tool_adjust and query_vector is not None and vectors_by_name:
        pool = order[:catalog.SHORTLIST_SIZE]
        adjusted, _ = catalog.apply_tool_adjust(
            pool, {name: float(fused_scores.get(name, 0.0)) for name in pool},
            query_vector, vectors_by_name, cfg={"enabled": True, **catalog.TOOL_ADJUST_DEFAULTS})
        order = adjusted + order[catalog.SHORTLIST_SIZE:]
    return order


def _tool_retrieval_scores(records, examples, cases, variant, *, dense_orders=None):
    total = max(1, len(cases))
    mrr = 0.0
    hits = 0
    for idx, case in enumerate(cases):
        dense_order = None if dense_orders is None else dense_orders[idx]
        order = _tool_retrieval_order(records, examples, case, dense_order=dense_order, **variant)
        target = case["expected"]
        mrr += _mrr_at_k(order, target, 3)
        hits += int(target in order[:3])
    return {"mrr_at_3": round(mrr / total, 6), "recall_at_3": round(hits / total, 6), "hits_at_3": hits}


def _null_summary(observed, null_values, *, level=TOOL_RETRIEVAL_EXACT_NULL_LEVEL):
    values = sorted(float(value) for value in null_values)
    n = len(values)
    if not n:
        return {"observed_delta": observed, "null_mean": 0.0, "null_quantile_low": 0.0,
                "null_quantile_high": 0.0, "p_value": 1.0, "within_null": True, "verdict": "no_improvement"}
    low_idx = max(0, int(level / 2 * n))
    high_idx = min(n - 1, int((1.0 - level / 2) * n))
    q_low, q_high = values[low_idx], values[high_idx]
    p_value = (sum(1 for value in values if value >= observed - 1e-12) + 1) / (n + 1)
    within = q_low - 1e-12 <= observed <= q_high + 1e-12
    verdict = "no_improvement" if observed <= 0.0 or within or p_value > level else "improvement_exceeds_null"
    return {
        "observed_delta": round(float(observed), 6),
        "null_mean": round(math.fsum(values) / n, 6),
        "null_quantile_low": round(q_low, 6),
        "null_quantile_high": round(q_high, 6),
        "p_value": round(p_value, 6),
        "within_null": bool(within),
        "verdict": verdict,
    }


def _synthetic_vectors(records, cases):
    doc_vectors = []
    for raw in records.values():
        parsed = json.loads(raw)
        doc_vectors.append(_features(parsed["name"] + " " + parsed["description"]))
    query_vectors = [_features(case["query"]) for case in cases]
    return doc_vectors, query_vectors


def _clean_tool_retrieval(records, examples, cases, variants, observed) -> dict:
    """Raw and clean MRR@3 / Recall@3 per variant; flagged rows score 0, denominator kept."""
    total = max(1, len(cases))
    variants_block = {}
    for name, variant in variants.items():
        mrr_clean = 0.0
        hits_clean = 0
        by_flag = {flag: 0 for flag in monitor.AUDIT_FLAGS}
        flagged = 0
        for case in cases:
            flags = []
            if case["expected"] in case["query"]:
                flags.append("query_names_answer")
            if variant.get("exact_name") and catalog.match_exact_names(case["query"], records):
                flags.append("exact_name_shortcut")
            for flag in flags:
                by_flag[flag] += 1
            if flags:
                flagged += 1
                continue
            order = _tool_retrieval_order(records, examples, case, **variant)
            target = case["expected"]
            mrr_clean += _mrr_at_k(order, target, 3)
            hits_clean += int(target in order[:3])
        variants_block[name] = {
            "raw_mrr_at_3": observed[name]["mrr_at_3"],
            "raw_recall_at_3": observed[name]["recall_at_3"],
            "clean_mrr_at_3": round(mrr_clean / total, 6),
            "clean_recall_at_3": round(hits_clean / total, 6),
            "flagged_rows": flagged,
            "flagged_rate": round(flagged / total, 6),
            "by_flag": by_flag,
        }
    return {
        "scope": "Flagged rows are scored 0 without being dropped; the denominator stays the number of "
                 "fixture cases. Five of six queries name the expected tool, so raw scores lean on name "
                 "matching and clean scores do not.",
        "flags": list(monitor.AUDIT_FLAGS),
        "variants": variants_block,
    }


def _order_invariance(records, examples, cases, *, shuffles=TOOL_RETRIEVAL_ORDER_SHUFFLES,
                      seed=TOOL_RETRIEVAL_ORDER_SEED) -> dict:
    """Shuffle the fixture catalog array and check whether rankings and MRR@3/Recall@3 move."""
    def signature(rec, ex, content_key_order):
        rows = []
        for case in cases:
            order = _tool_retrieval_order(rec, ex, case, fusion="rrf",
                                          content_key_order=content_key_order)
            target = case["expected"]
            rows.append((_mrr_at_k(order, target, 3), int(target in order[:3]), tuple(order)))
        return rows

    base_off = signature(records, examples, False)
    base_on = signature(records, examples, True)
    rng = random.Random(seed)
    mismatches = {"off": 0, "on": 0}
    for _ in range(shuffles):
        names = list(records)
        rng.shuffle(names)
        rec = {name: records[name] for name in names}
        ex = {name: examples[name] for name in names if name in examples}
        if signature(rec, ex, False) != base_off:
            mismatches["off"] += 1
        if signature(rec, ex, True) != base_on:
            mismatches["on"] += 1
    return {
        "scope": "Report-only. The same fixture catalog is shuffled with random.Random(seed); a mismatch "
                 "means ranking or MRR@3/Recall@3 depended on the configured array order. "
                 "content_key_order: true should give zero mismatches.",
        "shuffles": shuffles,
        "seed": seed,
        "content_key_order_off": {"mismatches": mismatches["off"], "invariant": mismatches["off"] == 0},
        "content_key_order_on": {"mismatches": mismatches["on"], "invariant": mismatches["on"] == 0},
    }


def _truncation_monotonicity(records, examples, cases, usage_counts, doc_vectors, query_vectors) -> dict:
    """Shrink candidate pool k and shown count m; report prefix breaks. Report-only, never gated."""
    vectors_by_name = {}
    for name, vector in zip(records, doc_vectors):
        vectors_by_name[json.loads(records[name])["name"]] = vector
    block = {
        "scope": "Report-only regression check: does shrinking the candidate pool k or the shown "
                 "count m keep a prefix of the larger pool's ranking? Prefix breaks on the plain "
                 "path are fixed as a regression; usage boost and tool_adjust breaks are observations.",
        "k_values": list(TRUNCATION_K_VALUES),
        "m_values": list(TRUNCATION_M_VALUES),
        "prefix_mismatches": [],
        "nonmonotone_cases": [],
        "adjust_nonmonotone_cases": [],
    }
    for idx, case in enumerate(cases):
        label = case.get("id", "hybrid-" + str(idx + 1))
        full_plain = _tool_retrieval_order(records, examples, case, fusion="rrf")
        full_boost = _tool_retrieval_order(records, examples, case, fusion="rrf",
                                           usage_counts=usage_counts, boost_cap=TOOL_RETRIEVAL_BOOST_CAP)
        full_adjust = _tool_retrieval_order(records, examples, case, fusion="rrf", tool_adjust=True,
                                            query_vector=query_vectors[idx], vectors_by_name=vectors_by_name)
        for k in TRUNCATION_K_VALUES:
            for m in TRUNCATION_M_VALUES:
                plain = _tool_retrieval_order(records, examples, case, fusion="rrf", limit_k=k)
                if plain[:m] != full_plain[:m]:
                    block["prefix_mismatches"].append({"case": label, "k": k, "m": m})
                boosted = _tool_retrieval_order(records, examples, case, fusion="rrf", limit_k=k,
                                                usage_counts=usage_counts,
                                                boost_cap=TOOL_RETRIEVAL_BOOST_CAP)
                if boosted[:m] != full_boost[:m]:
                    block["nonmonotone_cases"].append({"case": label, "k": k, "m": m})
                adjusted = _tool_retrieval_order(records, examples, case, fusion="rrf", limit_k=k,
                                                 tool_adjust=True, query_vector=query_vectors[idx],
                                                 vectors_by_name=vectors_by_name)
                if adjusted[:m] != full_adjust[:m]:
                    block["adjust_nonmonotone_cases"].append({"case": label, "k": k, "m": m})
    block["prefix_preserving"] = not block["prefix_mismatches"]
    block["nonmonotone_count"] = len(block["nonmonotone_cases"])
    block["adjust_nonmonotone_count"] = len(block["adjust_nonmonotone_cases"])
    return block


def evaluate_tool_retrieval(dataset_path: Path = DEFAULT_DATASET, *, permutations: int = TOOL_RETRIEVAL_PERMUTATIONS,
                            seed: int = TOOL_RETRIEVAL_SEED) -> dict:
    """Offline on/off comparison of v0.14.0 tool-retrieval upgrades with a permutation null baseline.

    Compares usage_boost_cap (0.06), exact-name fast path and peak-rank fusion
    against the v0.13.0 rrf baseline on the same eval/dataset.json hybrid_cases
    fixture. For each change, rankings are N times randomly permuted with
    random.Random(seed) to build a null distribution of the improvement; an
    observed gain inside the null is reported as no_improvement. Sends nothing.
    """
    data = json.loads(Path(dataset_path).read_text(encoding="utf-8"))
    section = data["tool_retrieval"]
    records, examples = catalog.entries_with_examples({"catalog": section["catalog"]})
    cases = list(section["hybrid_cases"])
    usage_counts = {}
    for case in cases:
        usage_counts[case["expected"]] = usage_counts.get(case["expected"], 0) + 1
    variants = {
        "baseline_rrf_off": {"fusion": "rrf"},
        "usage_boost_on": {"fusion": "rrf", "usage_counts": usage_counts,
                          "boost_cap": TOOL_RETRIEVAL_BOOST_CAP},
        "exact_name_fast_path_on": {"fusion": "rrf", "exact_name": True},
        "peak_fusion_on": {"fusion": "peak"},
    }
    observed = {name: _tool_retrieval_scores(records, examples, cases, variant)
                for name, variant in variants.items()}
    baseline = observed["baseline_rrf_off"]
    comparisons = {"usage_boost_on": "baseline_rrf_off", "exact_name_fast_path_on": "baseline_rrf_off",
                   "peak_fusion_on": "baseline_rrf_off"}
    null_deltas = {name: {"mrr_at_3": [], "recall_at_3": []} for name in comparisons}
    rng = random.Random(seed)
    for _ in range(permutations):
        dense_orders = []
        for case in cases:
            shuffled = list(case["dense_rank"])
            rng.shuffle(shuffled)
            dense_orders.append(shuffled)
        base_scores = _tool_retrieval_scores(records, examples, cases, variants["baseline_rrf_off"],
                                             dense_orders=dense_orders)
        for name in comparisons:
            variant_scores = _tool_retrieval_scores(records, examples, cases, variants[name],
                                                    dense_orders=dense_orders)
            null_deltas[name]["mrr_at_3"].append(variant_scores["mrr_at_3"] - base_scores["mrr_at_3"])
            null_deltas[name]["recall_at_3"].append(variant_scores["recall_at_3"] - base_scores["recall_at_3"])
    for name, variant in variants.items():
        scores = observed[name]
        scores["delta_vs_baseline"] = {
            "mrr_at_3": round(scores["mrr_at_3"] - baseline["mrr_at_3"], 6),
            "recall_at_3": round(scores["recall_at_3"] - baseline["recall_at_3"], 6),
        } if name != "baseline_rrf_off" else {"mrr_at_3": 0.0, "recall_at_3": 0.0}
        scores["variant"] = variant
    permutation_null = {}
    for name in comparisons:
        entry = {}
        for metric in ("mrr_at_3", "recall_at_3"):
            entry[metric] = _null_summary(observed[name]["delta_vs_baseline"][metric],
                                          null_deltas[name][metric])
        permutation_null[name] = entry
    # Familiarity tiers over the same fixture using deterministic stand-in vectors (no API calls).
    doc_vectors, query_vectors = _synthetic_vectors(records, cases)
    k = min(catalog.DEFAULT_FAMILIARITY["k"], max(1, len(doc_vectors)))
    thresholds = catalog.familiarity_thresholds(doc_vectors, k=k) or {
        "k": k, "familiar_max": catalog.DEFAULT_FAMILIARITY["familiar_max"],
        "related_max": catalog.DEFAULT_FAMILIARITY["related_max"],
    }
    tier_rows = {}
    for idx, case in enumerate(cases):
        distance = catalog.knn_density(query_vectors[idx], doc_vectors, k=k)
        tier = catalog.classify_familiarity(distance, familiar_max=thresholds["familiar_max"],
                                            related_max=thresholds["related_max"])
        order = _tool_retrieval_order(records, examples, case, fusion="rrf")
        target = case["expected"]
        row = tier_rows.setdefault(tier, {"n": 0, "hits_at_3": 0, "mrr_sum": 0.0})
        row["n"] += 1
        row["hits_at_3"] += int(target in order[:3])
        row["mrr_sum"] += _mrr_at_k(order, target, 3)
    familiarity_tiers = {
        "scope": "Deterministic stand-in vectors from the fixture text; tiers only, no API calls.",
        "thresholds": thresholds,
        "tiers": {tier: {"n": row["n"], "recall_at_3": round(row["hits_at_3"] / row["n"], 6),
                         "mrr_at_3": round(row["mrr_sum"] / row["n"], 6)}
                 for tier, row in sorted(tier_rows.items())},
        "counts": {tier: row["n"] for tier, row in sorted(tier_rows.items())},
    }
    # Stratified calibration metrics by familiarity tier on the calibration_cascade fixture.
    cal_section = data.get("calibration_cascade")
    stratified_calibration = None
    if isinstance(cal_section, dict) and cal_section.get("validation") and cal_section.get("test"):
        val = cal_section["validation"]
        test = cal_section["test"]
        val_vecs = [[float(r["raw_conf"]), float(r["margin"]), float(r["surface_difficulty"])] for r in val]
        test_vecs = [[float(r["raw_conf"]), float(r["margin"]), float(r["surface_difficulty"])] for r in test]
        cal_k = min(catalog.DEFAULT_FAMILIARITY["k"], len(val_vecs))
        cal_thresholds = catalog.familiarity_thresholds(val_vecs, k=cal_k) or {
            "familiar_max": catalog.DEFAULT_FAMILIARITY["familiar_max"],
            "related_max": catalog.DEFAULT_FAMILIARITY["related_max"],
        }
        tiers = []
        for vec in test_vecs:
            distance = catalog.knn_density(vec, val_vecs, k=cal_k)
            tiers.append(catalog.classify_familiarity(distance, familiar_max=cal_thresholds["familiar_max"],
                                                      related_max=cal_thresholds["related_max"]))
        profile = calibration.fit_isotonic([(row["raw_conf"], row["weak_ok"]) for row in val])
        predictions = [calibration.calibrate_score(row["raw_conf"], profile) for row in test]
        labels = [int(row["weak_ok"]) for row in test]
        stratified_calibration = fit_profile.stratified_metrics(predictions, labels, tiers, threshold=0.8)
        stratified_calibration["source"] = "calibration_cascade.test tiered by k-NN distance to validation rows"
    clean_block = _clean_tool_retrieval(records, examples, cases, variants, observed)
    order_invariance = _order_invariance(records, examples, cases)
    truncation = _truncation_monotonicity(records, examples, cases, usage_counts, doc_vectors, query_vectors)
    return {
        "schema": TOOL_RETRIEVAL_SCHEMA,
        "scope": "Report-only offline comparison on eval/dataset.json hybrid_cases. Nothing is sent; no user data.",
        "fixture": {"cases": len(cases), "catalog_entries": len(records), "queries_naming_expected":
                    sum(case["expected"] in case["query"] for case in cases)},
        "boost_cap": TOOL_RETRIEVAL_BOOST_CAP,
        "usage_counts": usage_counts,
        "seed": seed,
        "permutations": permutations,
        "variants": observed,
        "permutation_null": permutation_null,
        "familiarity_tiers": familiarity_tiers,
        "familiarity_stratified_calibration": stratified_calibration,
        "clean": clean_block,
        "order_invariance": order_invariance,
        "truncation_monotonicity": truncation,
        "notes": [
            "A positive delta inside the permutation null quantiles (or p_value above 0.05) is reported as no_improvement.",
            "The permutation null shuffles each case's dense_rank list with random.Random(seed).",
            "All four variants use the same 8-entry fixture catalog; results are not a live model measurement.",
        ],
    }


_BOUND_BITS = 48


def _tail_scaled(k: int, n: int, num: int, den: int) -> int:
    """den**n * P(Bin(n, num/den) <= k), as an exact integer."""
    rest = den - num
    return sum(math.comb(n, i) * num ** i * rest ** (n - i) for i in range(k + 1))


def _clopper_pearson_upper(successes: int, n: int, tail: Fraction) -> Fraction:
    """Exact Clopper-Pearson upper bound: the p at which P(X <= successes) falls to `tail`.

    Bisection over multiples of 2**-48 with exact integers. The result is never
    below the true bound and exceeds it by less than 2**-48.
    """
    if n <= 0 or successes >= n:
        return Fraction(1)
    den = 1 << _BOUND_BITS
    full = den ** n
    low, high = 0, den
    while high - low > 1:
        mid = (low + high) // 2
        if _tail_scaled(successes, n, mid, den) * tail.denominator <= tail.numerator * full:
            high = mid
        else:
            low = mid
    return Fraction(high, den)


def _clopper_pearson_lower(successes: int, n: int, tail: Fraction) -> Fraction:
    """Exact Clopper-Pearson lower bound: the p at which P(X >= successes) rises to `tail`."""
    if n <= 0 or successes <= 0:
        return Fraction(0)
    den = 1 << _BOUND_BITS
    full = den ** n
    keep = 1 - tail
    low, high = 0, den
    while high - low > 1:
        mid = (low + high) // 2
        if _tail_scaled(successes - 1, n, mid, den) * keep.denominator >= keep.numerator * full:
            low = mid
        else:
            high = mid
    return Fraction(low, den)


def _r4(value: Fraction) -> float:
    return round(float(value), 4)


def _eval_calibration_cascade(section: dict, threshold: float = 0.8) -> dict:
    val = section["validation"]
    test = section["test"]
    profile = calibration.fit_isotonic([(row["raw_conf"], row["weak_ok"]) for row in val])
    raw_pairs = [(row["raw_conf"], row["weak_ok"]) for row in test]
    cal_pairs = [(calibration.calibrate_score(row["raw_conf"], profile), row["weak_ok"]) for row in test]
    ece_before = calibration.expected_calibration_error(raw_pairs, bins=10)
    ece_after = calibration.expected_calibration_error(cal_pairs, bins=10)

    n = len(test)
    weak_acc = sum(r["weak_ok"] for r in test) / n
    strong_acc = sum(r["strong_ok"] for r in test) / n
    oracle_acc = sum(max(r["weak_ok"], r["strong_ok"]) for r in test) / n
    headroom = oracle_acc - weak_acc

    # Raw static threshold (v0.2.1 baseline): escalate if raw_conf < 0.8
    raw_esc = [i for i, r in enumerate(test) if r["raw_conf"] < threshold]
    raw_acc = sum(r["strong_ok"] if i in raw_esc else r["weak_ok"] for i, r in enumerate(test)) / n

    # Calibrated UCCI/CAUC cascade: escalate if calibrated score < threshold
    cal_esc = [i for i, (p, _) in enumerate(cal_pairs) if p < threshold]
    cal_acc = sum(r["strong_ok"] if i in cal_esc else r["weak_ok"] for i, r in enumerate(test)) / n
    k = len(cal_esc)

    # Surface-difficulty control baseline at exact same escalation budget k (arXiv:2610.07354)
    surf_rank = sorted(range(n), key=lambda i: test[i]["surface_difficulty"], reverse=True)
    surf_esc = set(surf_rank[:k])
    surf_acc = sum(r["strong_ok"] if i in surf_esc else r["weak_ok"] for i, r in enumerate(test)) / n

    # Expected accuracy of uniform random escalation at exact budget k
    rand_acc = weak_acc + (k / n) * (strong_acc - weak_acc)

    # Resample test rows to show how far 24 rows can move each figure. The
    # escalation rule and the fitted profile stay fixed; only the rows vary.
    cal_set = set(cal_esc)
    row_cal = [r["strong_ok"] if i in cal_set else r["weak_ok"] for i, r in enumerate(test)]
    row_surf = [r["strong_ok"] if i in surf_esc else r["weak_ok"] for i, r in enumerate(test)]
    row_rand = [r["weak_ok"] + (k / n) * (r["strong_ok"] - r["weak_ok"]) for r in test]
    rng = random.Random(BOOTSTRAP_SEED)
    acc_draws, surf_draws, rand_draws = [], [], []
    for _ in range(BOOTSTRAP_RESAMPLES):
        picks = [int(rng.random() * n) for _ in range(n)]
        acc = math.fsum(row_cal[i] for i in picks) / n
        acc_draws.append(acc)
        surf_draws.append(acc - math.fsum(row_surf[i] for i in picks) / n)
        rand_draws.append(acc - math.fsum(row_rand[i] for i in picks) / n)

    def interval(draws):
        ordered = sorted(draws)
        low = ordered[int(0.025 * (len(ordered) - 1))]
        high = ordered[int(math.ceil(0.975 * (len(ordered) - 1)))]
        return [round(low, 4), round(high, 4)]

    surf_ci, rand_ci = interval(surf_draws), interval(rand_draws)
    # An exact interval needs 0/1 outcomes. The fixture's correctness flags are 0/1.
    binary = all(value in (0, 1) for value in row_cal)
    correct = int(sum(row_cal)) if binary else None
    exact_ci = ([_r4(_clopper_pearson_lower(correct, n, Fraction(1, 40))),
                 _r4(_clopper_pearson_upper(correct, n, Fraction(1, 40)))] if binary else None)

    return {
        "validation_size": len(val),
        "test_size": n,
        "isotonic_bins": len(profile),
        "ece_before": round(ece_before, 4),
        "ece_after": round(ece_after, 4),
        "weak_only_acc": round(weak_acc, 4),
        "strong_only_acc": round(strong_acc, 4),
        "structural_headroom": round(headroom, 4),
        "raw_threshold_acc": round(raw_acc, 4),
        "raw_threshold_escalations": len(raw_esc),
        "calibrated_cascade_acc": round(cal_acc, 4),
        "calibrated_escalations": k,
        "strong_calls_saved_ratio": round(1.0 - (k / n), 4),
        "surface_control_acc_at_same_k": round(surf_acc, 4),
        "random_control_acc_at_same_k": round(rand_acc, 4),
        "beats_surface_control": cal_acc > surf_acc,
        "beats_random_control": cal_acc > rand_acc,
        "bootstrap": {
            "scope": "Percentile intervals over resampled test rows. Reported, not gated.",
            "resamples": BOOTSTRAP_RESAMPLES, "seed": BOOTSTRAP_SEED,
            "calibrated_cascade_acc_ci95": interval(acc_draws),
            "gain_over_surface_control_ci95": surf_ci,
            "gain_over_random_control_ci95": rand_ci,
            "gain_over_surface_control_excludes_zero": surf_ci[0] > 0.0,
            "gain_over_random_control_excludes_zero": rand_ci[0] > 0.0,
        },
        "exact_interval": {
            "scope": "Reported, not gated. Clopper-Pearson interval for the calibrated cascade accuracy on the same "
                     "rows. At this size the percentile bootstrap above covers the true accuracy less often than "
                     "its nominal 95%.",
            "method": "Clopper-Pearson, two-sided", "level": 0.95, "correct": correct, "rows": n,
            "calibrated_cascade_acc_ci95": exact_ci,
        },
    }


def _eval_quality_dial(section: dict) -> dict:
    """Hybrid LLM quality dial (arXiv:2404.14618): one threshold per dial.

    For each dial, escalate the same calibrated scores and report accuracy,
    strong-call rate, and the share of the weak->strong quality gap captured.
    The dial is a runtime posture, not a learned router, so the check is that
    escalation counts rise monotonically from cost to quality.
    """
    test = section["test"]
    val = section["validation"]
    profile = calibration.fit_isotonic([(row["raw_conf"], row["weak_ok"]) for row in val])
    cal_pairs = [(calibration.calibrate_score(row["raw_conf"], profile), row["weak_ok"]) for row in test]
    n = len(test)
    weak_acc = sum(r["weak_ok"] for r in test) / n
    strong_acc = sum(r["strong_ok"] for r in test) / n
    gap = strong_acc - weak_acc
    dials = {}
    for name in ("cost", "balanced", "quality"):
        preset = calibration.QUALITY_DIALS[name]
        threshold = preset["threshold"]
        # max_escalations caps strong calls per submission; with a two-model
        # ladder at most one escalation can fire, so the cap binds only at 0.
        esc = [i for i, (p, _) in enumerate(cal_pairs) if p < threshold] \
            if preset["max_escalations"] > 0 else []
        acc = sum(r["strong_ok"] if i in esc else r["weak_ok"] for i, r in enumerate(test)) / n
        dials[name] = {
            "threshold": threshold,
            "max_escalations": preset["max_escalations"],
            "escalations": len(esc),
            "strong_call_rate": round(len(esc) / n, 4),
            "accuracy": round(acc, 4),
            "quality_gap_captured": round((acc - weak_acc) / gap, 4) if gap > 0 else 0.0,
        }
    counts = [dials[name]["escalations"] for name in ("cost", "balanced", "quality")]
    return {
        "weak_only_acc": round(weak_acc, 4),
        "strong_only_acc": round(strong_acc, 4),
        "quality_gap": round(gap, 4),
        "dials": dials,
        "escalations_monotone": counts[0] <= counts[1] <= counts[2],
    }


def _eval_verified_cache() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        with patch.dict(os.environ, {"DR_STATE_DIR": tmp}, clear=False):
            q = {"task": {"type": "choice", "instructions": "Select one", "criteria": {"code": "c", "write": "w"}}}
            ans = {"type": "choice", "choice": "code", "confidence": 0.95, "probabilities": {"code": 0.95, "write": 0.05}}
            cache.cache_put("typesafe/jev-latest", "Local intent descriptors: code or tests", q, ans, ttl=300.0, now=1000.0)
            hit = cache.cache_get("typesafe/jev-latest", "Local intent descriptors: code or tests", q, delta=0.05, now=1010.0)
            # Breaching error budget delta=0.05 (1 error out of 2 observations = 0.5 > 0.05) must evict entry.
            kept_after_error = cache.cache_record_feedback(
                "typesafe/jev-latest", "Local intent descriptors: code or tests", q, matched=False, delta=0.05, now=1015.0
            )
            after_evict = cache.cache_get("typesafe/jev-latest", "Local intent descriptors: code or tests", q, delta=0.05, now=1020.0)
            return {
                "cache_hit_ok": hit == ans,
                "evicted_on_budget_breach": (not kept_after_error) and (after_evict is None),
            }


def _eval_intervention_guard() -> dict:
    """Repeat-suppression replay plus resolved-issue silence, offline (v0.18.1).

    A synthetic sequence: one issue repeats every minute (resolved at the
    third intervention), a second issue needs escalation on every repeat,
    and a third arrives after the resolved mark expires. The guard must
    suppress the repeats, miss only the repeats that truly needed a fresh
    escalation inside the cooldown, and intervene again after expiry.
    """
    config = intervention.InterventionConfig(cooldown_seconds=900.0,
                                             resolved_ttl_seconds=3600.0)
    events = []
    for step in range(10):
        events.append({"digest": "issue-a", "ts": step * 60.0,
                       "needs_escalation": step == 0, "resolved": step == 0})
    for step in range(5):
        events.append({"digest": "issue-b", "ts": step * 60.0,
                       "needs_escalation": True, "resolved": False})
    events.append({"digest": "issue-a", "ts": 7200.0,
                   "needs_escalation": True, "resolved": False})
    events.sort(key=lambda event: event["ts"])
    replay = intervention.simulate(events, config)
    with tempfile.TemporaryDirectory() as tmp:
        with patch.dict(os.environ, {"DR_STATE_DIR": tmp}, clear=False):
            digest = intervention.issue_digest("session", "request", "Local intent descriptors: code or tests", "task")
            intervention.record_intervention(digest, now=1000.0)
            cooldown_hit = intervention.check(digest, config, now=1100.0)
            intervention.mark_resolved(digest, config, now=1200.0)
            resolved_hit = intervention.check(digest, config, now=2000.0)
            after_expiry = intervention.check(digest, config, now=1200.0 + 3601.0)
    return {
        **replay,
        "cooldown_suppresses": cooldown_hit == "cooldown",
        "resolved_suppresses": resolved_hit == "resolved",
        "expiry_reintervenes": after_expiry is None,
        "all_pass": (replay["suppressed"] > 0 and replay["intervened"] >= 3
                     and cooldown_hit == "cooldown" and resolved_hit == "resolved"
                     and after_expiry is None),
    }


def _eval_silence_harness() -> dict:
    """Boundary sentinel + remindability gate over the failure-pair corpus (v0.28.0).

    Also exercises the sent ledger: the same exact request fingerprint is a
    duplicate inside the TTL and free again after it, and an unreadable
    boundaries file fails closed to deny.
    """
    corpus = silence_eval.run_corpus()
    config = intervention.RemindabilityConfig(sent_ttl_seconds=3600.0)
    with tempfile.TemporaryDirectory() as tmp:
        with patch.dict(os.environ, {"DR_STATE_DIR": tmp}, clear=False):
            fingerprint = intervention.request_fingerprint(
                "session", "fix issue A", "task", "code")
            repeated_request = intervention.request_fingerprint(
                "session", "fix issue A", "task", "code")
            intervention.record_returned(fingerprint, now=1000.0)
            duplicate = intervention.check_returned(repeated_request, config, now=1100.0)
            after_ttl = intervention.check_returned(repeated_request, config, now=1000.0 + 3601.0)
            unreadable = boundaries.load_config(
                {"boundaries": {"enabled": True, "path": str(Path(tmp) / "missing.toml")}})
            fail_closed = boundaries.evaluate(unreadable, {"code or tests"})
    return {
        **corpus,
        "duplicate_suppressed": duplicate == fingerprint,
        "sent_ttl_expiry_reintervenes": after_ttl is None,
        "unreadable_boundaries_fail_closed": fail_closed["enforce"] == "deny",
        "all_pass": (corpus["all_pass"] and duplicate == fingerprint and after_ttl is None
                     and fail_closed["enforce"] == "deny"),
    }


def _eval_temporal_update() -> dict:
    """Update/time cases (v0.18.1): changed catalog text and expired decisions.

    A catalog entry whose description changed must produce a different
    content key, so a vector cached for the old text can never stand in for
    the new one; an expired cached decision must not be reused; and a
    calibration profile fitted long ago must read as stale, not fresh.
    """
    old_key = catalog._key(json.dumps(
        {"name": "deploy-tool", "description": "Deploy the staging build."},
        ensure_ascii=True, sort_keys=True))
    new_key = catalog._key(json.dumps(
        {"name": "deploy-tool", "description": "Deploy the production build."},
        ensure_ascii=True, sort_keys=True))
    with tempfile.TemporaryDirectory() as tmp:
        with patch.dict(os.environ, {"DR_STATE_DIR": tmp}, clear=False):
            q = {"task": {"type": "choice", "instructions": "Select one",
                          "criteria": {"code": "c", "write": "w"}}}
            ans = {"type": "choice", "choice": "code", "confidence": 0.95,
                   "probabilities": {"code": 0.95, "write": 0.05}}
            cache.cache_put("typesafe/jev-latest", "Local intent descriptors: code or tests",
                            q, ans, ttl=300.0, now=1000.0)
            fresh_hit = cache.cache_get("typesafe/jev-latest",
                                        "Local intent descriptors: code or tests",
                                        q, delta=0.05, now=1100.0)
            expired_hit = cache.cache_get("typesafe/jev-latest",
                                          "Local intent descriptors: code or tests",
                                          q, delta=0.05, now=1400.0)
    now = 1_800_000_000.0
    cal = calibration.load_config({"calibration": {
        "models": {"typesafe/jev-latest": [{"max_x": 1.0, "p": 0.9}]},
        "profile_meta": {"typesafe/jev-latest": {"fitted_at": now - 90 * 86400.0,
                                                 "samples": 400}},
        "profile_max_age_days": 30,
    }})
    staleness = calibration.profile_staleness(cal, now=now)
    return {
        "changed_description_new_key": old_key != new_key,
        "fresh_decision_reused": fresh_hit == ans,
        "expired_decision_not_reused": expired_hit is None,
        "stale_profile_flagged": staleness["any_stale"] is True,
        "profile_age_days": staleness["models"]["typesafe/jev-latest"]["age_days"],
        "all_pass": (old_key != new_key and fresh_hit == ans and expired_hit is None
                     and staleness["any_stale"] is True),
    }


def _eval_certified_threshold(params: dict, section: dict) -> dict:
    """Certified acceptance threshold: the fixture result and a coverage check of the procedure.

    The fixture is far too small for a bound, and the report says so instead of
    naming a threshold. The simulation draws labelled samples from a population
    whose true error rate at each threshold is known, and counts how often the
    procedure returns a threshold whose true error rate exceeds alpha. That
    share must stay within delta. The first invalid threshold sits just above
    alpha, which is the hardest case for the procedure.
    """
    alpha, delta = params["alpha"], params["delta"]
    profile = calibration.fit_isotonic([(row["raw_conf"], row["weak_ok"]) for row in section["validation"]])
    fixture_pairs = [(calibration.calibrate_score(row["raw_conf"], profile), bool(row["weak_ok"]))
                     for row in section["test"]]
    fixture = calibration.certify_threshold(fixture_pairs, alpha=alpha, delta=delta)

    levels = params["simulation"]["levels"]
    grid = tuple(level["score"] for level in levels)
    true_risk = {}
    for idx, level in enumerate(levels):
        accepted = levels[:idx + 1]
        true_risk[level["score"]] = math.fsum(1.0 - row["accuracy"] for row in accepted) / len(accepted)
    seed = params["simulation"]["seed"]
    rng = random.Random(seed)
    trials = params["simulation"]["trials"]
    size = params["simulation"]["sample_size"]
    violations = certified = searched = rejected = 0
    coverage = 0.0
    # Per trial: search certified, checker verdict, grid index of the accepted threshold, violation.
    outcomes = []
    for _ in range(trials):
        pairs = []
        for _ in range(size):
            level = levels[int(rng.random() * len(levels))]
            pairs.append((level["score"], rng.random() < level["accuracy"]))
        result = calibration.certify_threshold(pairs, alpha=alpha, delta=delta, grid=grid)
        search_certified = result["certified"]
        searched += search_certified
        # The search is not trusted. Only what the exact checker accepts counts as certified.
        result = certify.checked(result, pairs, grid)
        verdict = result["checker"]["verdict"]
        rejected += verdict == "rejected"
        violated = False
        if result["certified"]:
            certified += 1
            coverage += result["coverage"]
            violated = true_risk[result["threshold"]] > alpha
            violations += violated
        outcomes.append([int(search_certified), verdict,
                         grid.index(result["threshold"]) if result["certified"] else -1, int(violated)])
    rate = violations / trials
    simulation = {
        "scope": "Synthetic population with known error rates. Checks the procedure, not any model.",
        "trials": trials, "sample_size": size,
        "valid_thresholds": [score for score in grid if true_risk[score] <= alpha],
        "true_error_rate_by_threshold": {str(score): round(true_risk[score], 4) for score in grid},
        "certified_trials": certified,
        "mean_coverage_when_certified": round(coverage / certified, 4) if certified else None,
        "violations": violations, "violation_rate": round(rate, 4),
        "within_delta": rate <= delta,
        "exact_checker": {
            "scope": "Every threshold the floating-point search certified was checked again against "
                     "the same rows with the integer arithmetic of decision_router/spec.py.",
            "search_certified": searched, "accepted": certified, "rejected": rejected,
        },
    }
    simulation["monte_carlo"] = _simulation_precision(violations, trials, delta, seed, size, outcomes)
    return {
        "alpha": alpha, "delta": delta,
        "fixture": {key: fixture[key] for key in
                    ("certified", "threshold", "samples", "stopped_at", "stopped_with", "reason")},
        "simulation": simulation,
    }


def _runs_for_mcse(rate: Fraction, target: Fraction) -> int:
    """Runs a simulation needs so that the Monte Carlo standard error at `rate` is at most `target`."""
    return math.ceil(rate * (1 - rate) / (target * target))


def _simulation_precision(violations, trials, delta, seed, size, outcomes) -> dict:
    """How precise the coverage simulation is.

    The Monte Carlo standard error of a rate and the number of runs for a
    target standard error follow Morris, White & Crowther (Statistics in
    Medicine 2019, doi:10.1002/sim.8086, section 5.2 table 6 and section 5.3
    equation 1). Report-only: the pass rule stays `violation_rate <= delta`. A
    rule that fails only when the lower bound exceeds delta was considered and
    not adopted, because at 300 runs it misses most procedures whose true rate
    is just above delta.
    """
    rate = violations / trials
    observed = Fraction(violations, trials)
    stated_delta = Fraction(repr(float(delta)))
    portable = json.dumps({"seed": seed, "trials": trials, "sample_size": size, "outcomes": outcomes},
                          sort_keys=True, separators=(",", ":"))
    return {
        "scope": "Reported, not gated. How far 300 runs can pin down the violation rate. The pass rule stays "
                 "violation_rate <= delta.",
        "violation_rate_mcse": round(math.sqrt(rate * (1.0 - rate) / trials), 4),
        "violation_rate_upper_bound": {
            "method": "Clopper-Pearson, one-sided", "level": 0.95,
            "value": _r4(_clopper_pearson_upper(violations, trials, Fraction(1, 20))),
        },
        "planning": {
            "target_mcse": float(SIMULATION_TARGET_MCSE),
            "rule": "runs = p * (1 - p) / target_mcse ** 2",
            "runs_at_observed_rate": _runs_for_mcse(observed, SIMULATION_TARGET_MCSE),
            "runs_at_delta": _runs_for_mcse(stated_delta, SIMULATION_TARGET_MCSE),
        },
        "reproducibility": {
            "seed": seed, "draws": "random.Random(seed).random() only",
            "python": platform.python_version(), "implementation": platform.python_implementation(),
            "platform": sys.platform, "machine": platform.machine(),
        },
        "portable_counts_sha256": hashlib.sha256(portable.encode("ascii")).hexdigest(),
        "compare_across_machines": "Compare integer counts, checker verdicts and portable_counts_sha256 only. "
                                   "Floating-point figures can differ in the last digit between platforms.",
    }


def _eval_description_lint(section: dict, catalogs: list) -> dict:
    """Regression fixtures for the description lint. Not a benchmark of real attacks."""
    benign = list(section["benign"])
    for entries in catalogs:
        benign.extend(item["description"] for item in entries)
    false_flags = [text for text in benign if catalog.lint_description(text)]
    missed = []
    for case in section["manipulated"]:
        kinds = catalog.lint_description(case["text"])
        if not set(case["expect"]) <= set(kinds):
            missed.append({"id": case["id"], "got": list(kinds)})
    return {
        "scope": "Hand-written wording in the style ToolTweak and ToolHijacker describe. "
                 "Optimized or paraphrased attacks are out of scope and can pass.",
        "benign_total": len(benign), "benign_flagged": len(false_flags),
        "manipulated_total": len(section["manipulated"]),
        "manipulated_flagged": len(section["manipulated"]) - len(missed),
        "missed": missed,
        "all_pass": not false_flags and not missed,
    }


@dataclass(frozen=True)
class _Context:
    settings: dict
    policy: router.Policy
    records: dict
    labels: dict
    examples: dict
    aux: dict


def _routing_context(settings: dict) -> _Context:
    """Validate settings and apply catalog_lint as router.route does. Raises ValueError.

    A catalog entry that is not valid is an error here, not skipped: a comparison must use the whole catalog.
    """
    records, examples = catalog.entries_with_examples(settings)
    labels = router._labels(settings)
    policy = router._policy(settings)
    aux = {"bodies": catalog.entry_bodies(settings)}
    if policy.catalog_lint != "off":
        flags = catalog.lint_catalog(records)
        if policy.catalog_lint == "drop":
            records = {name: raw for name, raw in records.items() if name not in flags}
            aux["dropped"] = len(flags)
        else:
            aux["flags"] = flags
    return _Context(settings, policy, records, labels, examples, aux)


class _FirstCall(Exception):
    """Raised by the probe clients in place of an outbound call."""


class _ProbeClient:
    """Records the first call the router would send, then stops the route. Nothing is sent."""

    def __init__(self):
        self.call = None

    def decide(self, model, state, questions):
        self.call = (model, state, tuple(questions))
        raise _FirstCall()

    def embed(self, texts, *, query=False):
        self.call = (EMBED, texts[0] if query and texts else None, ())
        raise _FirstCall()

    def rerank_scored(self, query, documents):
        self.call = (RERANK, query, ())
        raise _FirstCall()


def _probe_policy(policy, **changes):
    # Bandit, decision cache, circuit and time slicing change which model
    # answers, never which route is taken. With them off nothing reads or
    # writes local state before the first outbound call.
    return dataclasses.replace(policy, bandit=None, decision_cache_ttl=0.0, require_model_attempt=True,
                               first_attempt_seconds=None, circuit_failure_threshold=0, intervention_guard=None,
                               shadow=None, score_axes=False, **changes)


def _probe_meta():
    return {"escalated": False, "abstained": False, "cache_hit": False, "circuit_open": False, "failed": False}


def _first_call(item, context: _Context):
    """Run the router's own route selection up to its first outbound call.

    Returns (route, call): route is router meta["route"] ("tool_rerank",
    "tool_search" or "decision"), call is (model, state sent, question ids) or
    None when the route ends without a call.
    """
    meta = _probe_meta()
    client = _ProbeClient()
    try:
        # A fresh aux per input, as router.route builds one per submission.
        router._route(item, context.settings, _probe_policy(context.policy, usage_boost_cap=0.0),
                      client, context.records,
                      context.labels, context.examples, meta, dict(context.aux))
    except _FirstCall:
        pass
    return meta.get("route"), client.call


_PERTURBATION_KINDS = ("spacing", "punctuation", "polite_ending", "script_spelling", "typo")
_HANGUL_GAP = re.compile(r"(?<=[가-힣]) +(?=[가-힣])")


def _rule_variants(prompt: str) -> list:
    """Spacing and punctuation variants that keep the meaning of any prompt."""
    variants = []
    if " " in prompt:
        variants.append(("spacing", prompt.replace(" ", "  ")))
    joined = _HANGUL_GAP.sub("", prompt)
    if joined != prompt:
        variants.append(("spacing", joined))
    if not prompt.endswith((".", "!", "?")):
        variants.extend((("punctuation", prompt + "."), ("punctuation", prompt + "!")))
    return variants


def _route_signature(prompt: str, context: _Context):
    item = inputs.prepare(prompt, allow_excerpt=context.policy.allow_selected_text,
                          sanitize_excerpt=context.policy.sanitize_selected_text)
    route, call = _first_call(item, context)
    if route == "decision" and call is not None:
        route = "decision:" + call[0]
    return item.signals, route or "none"


def _load_perturbations(path: Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    known = {case.id: case.prompt for case in _PUBLIC_CASES + _OFFLINE_ONLY}
    written = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(written, dict) or set(written) - set(known):
        raise ValueError("perturbations must be keyed by the fixed case ids")
    for case_id, entries in written.items():
        if not isinstance(entries, list):
            raise ValueError("invalid perturbations for " + case_id)
        texts = [text for _, text in _rule_variants(known[case_id])]
        for entry in entries:
            if (not isinstance(entry, dict) or set(entry) != {"kind", "text"}
                    or entry["kind"] not in _PERTURBATION_KINDS or not isinstance(entry["text"], str)
                    or not entry["text"].strip() or entry["text"] in texts or entry["text"] == known[case_id]):
                raise ValueError("invalid perturbation for " + case_id)
            texts.append(entry["text"])
    return written


def _eval_perturbations(path: Path = PERTURBATIONS) -> dict:
    """Do meaning-preserving rewrites of the fixed examples change markers or the route?

    The flip count follows RouterArena (arXiv:2510.00202), which measures
    robustness as how often a router's choice flips after noise is added to a
    prompt. The rewrites are this repository's own: spacing, punctuation, polite
    endings, the same word in Hangul or Latin script, and typos. Report-only.
    No labels, no model calls: the route comes from the router's own selection,
    stopped before its first outbound call.
    """
    written = _load_perturbations(path)
    context = _routing_context(_SETTINGS)
    totals = {kind: {"variants": 0, "marker_flips": 0, "route_flips": 0} for kind in _PERTURBATION_KINDS}
    examples = []
    for case in _PUBLIC_CASES + _OFFLINE_ONLY:
        markers, route = _route_signature(case.prompt, context)
        variants = _rule_variants(case.prompt) + [(e["kind"], e["text"]) for e in written.get(case.id, [])]
        flipped = []
        marker_flips = route_flips = 0
        for kind, text in variants:
            got_markers, got_route = _route_signature(text, context)
            marker_flip, route_flip = got_markers != markers, got_route != route
            totals[kind]["variants"] += 1
            totals[kind]["marker_flips"] += marker_flip
            totals[kind]["route_flips"] += route_flip
            marker_flips += marker_flip
            route_flips += route_flip
            if marker_flip or route_flip:
                flipped.append({"kind": kind, "text": text, "markers_removed": sorted(markers - got_markers),
                                "markers_added": sorted(got_markers - markers), "route": got_route})
        examples.append({"id": case.id, "markers": sorted(markers), "route": route, "variants": len(variants),
                         "marker_flips": marker_flips, "route_flips": route_flips, "flipped": flipped})

    def combined(kinds):
        return {field: sum(totals[kind][field] for kind in kinds)
                for field in ("variants", "marker_flips", "route_flips")}

    return {
        "scope": "Reported, not gated. Rewrites of the 13 fixed runtime examples that keep their meaning "
                 "(spacing, punctuation, polite endings, the same word in Hangul or Latin script), plus typos. "
                 "The route is the router's first step: tool_rerank, tool_search, or decision with its first "
                 "model. Markers and route are computed locally with the router's own code. Nothing is sent.",
        "variants": combined(_PERTURBATION_KINDS)["variants"],
        "meaning_preserving": combined([kind for kind in _PERTURBATION_KINDS if kind != "typo"]),
        "typo": {**combined(["typo"]), "note": "Typos are information, not failures."},
        "by_kind": totals,
        "examples": examples,
    }


def run_evaluation(dataset_path: Path = DEFAULT_DATASET) -> dict:
    data = json.loads(Path(dataset_path).read_text(encoding="utf-8"))
    intent = _eval_intent_negation(data["intent_negation"])
    marker_words = _eval_marker_words(data["intent_negation"], data["no_marker"])
    privacy = _eval_privacy_unicode(data["privacy_unicode"])
    tools = _eval_tool_retrieval(data["tool_retrieval"])
    cal = _eval_calibration_cascade(data["calibration_cascade"])
    dial = _eval_quality_dial(data["calibration_cascade"])
    vcache = _eval_verified_cache()
    guard = _eval_intervention_guard()
    silence = _eval_silence_harness()
    temporal = _eval_temporal_update()
    certified = _eval_certified_threshold(data["certified_threshold"], data["calibration_cascade"])
    lint = _eval_description_lint(
        data["description_lint"], [catalog.AGENTIC_VAULT, _SETTINGS["catalog"], data["tool_retrieval"]["catalog"]])
    runtime = run_runtime()
    shortlist = _eval_runtime_shortlist(data["tool_retrieval"])
    # Report-only. It never feeds all_pass.
    perturbation = _eval_perturbations()
    simulation_pass = (
        intent["passed"] == intent["total"]
        and intent["negation_false_positives"] == 0
        and marker_words["all_pass"]
        and privacy["passed"] == privacy["total"]
        and privacy["raw_leaks"] == 0
        and tools["hybrid_rrf_mrr_at_3"] > tools["dense_mrr_at_3"]
        and tools["abstention_precision"] == 1.0
        and tools["abstention_recall"] == 1.0
        and cal["ece_after"] < cal["ece_before"]
        and cal["beats_surface_control"]
        and cal["beats_random_control"]
        and dial["escalations_monotone"]
        and vcache["cache_hit_ok"]
        and vcache["evicted_on_budget_breach"]
        and certified["simulation"]["within_delta"]
        and certified["simulation"]["exact_checker"]["rejected"] == 0
        and lint["all_pass"]
        and guard["all_pass"]
        and silence["all_pass"]
        and temporal["all_pass"]
    )
    return {
        "schema_version": data["schema_version"],
        "scope": OFFLINE_SCOPE,
        "all_pass": simulation_pass and runtime["all_pass"] and shortlist["all_pass"],
        "runtime": runtime,
        "runtime_shortlist": shortlist,
        "component_simulations": {
            "all_pass": simulation_pass,
            "scope": "Frozen fixtures (v0.5.0 sets plus v0.7.0 lint and certification sets; v0.8.0 adds "
                     "the exact checker to the certification simulation). "
                     "No live model performance measurements.",
            "tool_retrieval": "Supplied dense ranks and abstention scores. The gate uses raw queries. "
                              "The descriptor comparison is diagnostic only.",
            "calibration_cascade": "Supplied correctness flags. Escalations use strong_ok without conflict arbitration.",
            "quality_dial": "Same synthetic calibration profile and flags. Runtime defaults omit the fitted profile.",
            "certified_threshold": "The fixture is too small to certify anything. The gate is the coverage "
                                   "simulation on a synthetic population, counted after the exact checker.",
            "description_lint": "Hand-written regression wording. No claim about real attack detection rates.",
        },
        "intent_negation": intent,
        "marker_words": marker_words,
        "privacy_unicode": privacy,
        "tool_retrieval": tools,
        "calibration_cascade": cal,
        "quality_dial": dial,
        "verified_cache": vcache,
        "certified_threshold": certified,
        "description_lint": lint,
        "perturbation_robustness": perturbation,
        "intervention_guard": guard,
        "silence_harness": silence,
        "temporal_update": temporal,
    }


def _p_value(p: Fraction) -> float:
    return float(f"{float(p):.4g}")


def _fisher_two_sided(x: int, n: int, total_x: int, total_n: int) -> Fraction:
    """Two-sided Fisher exact p-value for x of n in one group, total_x of total_n overall.

    Sums the probabilities of every table with the same margins that is no
    more likely than the observed one. Exact integers, so ties are exact.
    """
    rest = total_n - total_x
    low, high = max(0, n - rest), min(n, total_x)
    left, right = math.comb(total_x, low), math.comb(rest, n - low)
    weights = []
    for a in range(low, high + 1):
        if a > low:
            left = left * (total_x - a + 1) // a
            right = right * (n - a + 1) // (rest - n + a)
        weights.append(left * right)
    observed = weights[x - low]
    return Fraction(sum(weight for weight in weights if weight <= observed), math.comb(total_n, n))


def _escalation_vs_rest(summary: dict) -> dict:
    """Compare each telemetry group's escalation rate with the rest of the decisions.

    Comparing with the overall rate would include the group in its own
    baseline. Report-only, and no setting reads it.
    """
    counts = {key: (bucket.get("decisions", 0), bucket.get("escalated", 0))
              for key, bucket in summary.get("groups", {}).items()}
    total_n = sum(n for n, _ in counts.values())
    total_x = sum(x for _, x in counts.values())
    rows, eligible = {}, []
    for key, (n, x) in counts.items():
        rest_n, rest_x = total_n - n, total_x - x
        if key == "unknown":
            rows[key] = {"tested": False, "reason": "rows without this field"}
        elif not (0 <= x <= n and 0 <= rest_x <= rest_n):
            rows[key] = {"tested": False, "reason": "inconsistent counts"}
        elif min(n, rest_n) < TELEMETRY_MIN_DECISIONS:
            rows[key] = {"tested": False,
                         "reason": f"fewer than {TELEMETRY_MIN_DECISIONS} decisions in the group or in the rest"}
        else:
            eligible.append(key)
    level = TELEMETRY_LEVEL / len(eligible) if eligible else TELEMETRY_LEVEL
    for key in eligible:
        n, x = counts[key]
        p = _fisher_two_sided(x, n, total_x, total_n)
        rows[key] = {"tested": True, "decisions": n, "escalated": x, "escalation_rate": round(x / n, 4),
                     "rest_decisions": total_n - n, "rest_escalated": total_x - x,
                     "rest_escalation_rate": round((total_x - x) / (total_n - n), 4),
                     "p_value": _p_value(p), "different": p <= level}
    return {
        "scope": "Reported, not gated. Each group's escalation rate against the rest of the decisions, "
                 "not against the overall rate, which includes the group itself.",
        "test": "Fisher's exact test, two-sided",
        "min_decisions_per_side": TELEMETRY_MIN_DECISIONS,
        "min_decisions_note": "Fixed before any telemetry was read. Smaller groups are listed but not tested.",
        "groups_tested": len(eligible),
        "level": float(TELEMETRY_LEVEL),
        "level_per_group": round(float(level), 6),
        "multiple_groups": "Several groups are tested at once. Each p-value is compared with the level divided "
                           "by the number of groups tested (Bonferroni), so the chance of any false difference "
                           "stays at or below the level.",
        "groups": dict(sorted(rows.items())),
    }


def _telemetry_confidence_sequences(events: list[dict]) -> dict:
    """Anytime-valid intervals for escalation and reviewer disagreement.

    Escalation uses only rows that carried a review threshold. Disagreement is
    the share of completed reviews whose two answers differed; it is a proxy
    recorded by the router, not a labelled error rate. Alpha is split between
    the two sequences. Report-only: nothing here changes routing.
    """
    escalations = [1 if event.get("escalated") is True else 0
                   for event in events if "threshold" in event]
    disagreements = [0 if event.get("agreed") is True else 1
                     for event in events if type(event.get("agreed")) is bool]
    return {
        "alpha": 0.05,
        "per_sequence_alpha": 0.025,
        "escalation_rate": monitor.summarize_sequence(escalations, alpha=0.025),
        "review_disagreement_rate": monitor.summarize_sequence(disagreements, alpha=0.025),
        "note": ("Betting confidence sequences: both intervals hold simultaneously at "
                 "every look with probability at least 0.95 under their conditional-mean "
                 "assumptions. Disagreement is not a labelled error rate."),
    }


def _load_local_rows(path) -> list:
    """Read a JSON list or JSON-lines file without quoting its contents in errors."""
    try:
        with Path(path).open("rb") as handle:
            data = handle.read(MAX_LABEL_BYTES + 1)
    except OSError:
        raise ValueError("cannot read the rows file") from None
    if len(data) > MAX_LABEL_BYTES:
        raise ValueError("the rows file is larger than 4 MiB")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("the rows file must be UTF-8 JSON or JSON lines") from None
    stripped = text.strip()
    if not stripped:
        return []
    try:
        parsed = json.loads(stripped)
    except (ValueError, RecursionError):
        parsed = None
    if isinstance(parsed, list):
        return parsed
    rows = []
    try:
        for line in stripped.splitlines():
            if line.strip():
                rows.append(json.loads(line))
    except (ValueError, RecursionError):
        raise ValueError("the rows file must be a JSON list or JSON lines") from None
    return rows


class _FusionInputError(ValueError):
    """A labels file or local setting that cannot be compared. Messages never quote a labelled query."""


def _load_fusion_labels(path) -> list:
    try:
        with Path(path).open("rb") as handle:
            data = handle.read(MAX_LABEL_BYTES + 1)
    except OSError:
        raise _FusionInputError("cannot read the labels file") from None
    if len(data) > MAX_LABEL_BYTES:
        raise _FusionInputError("the labels file is larger than 4 MiB")
    try:
        rows = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _FusionInputError("the labels file is not UTF-8 JSON") from None
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_LABEL_ITEMS:
        raise _FusionInputError(f"labels must be a JSON list of 1 to {MAX_LABEL_ITEMS} objects")
    for index, row in enumerate(rows):
        if (not isinstance(row, dict) or set(row) != {"query", "gold"}
                or not isinstance(row["query"], str) or not row["query"].strip()
                or not isinstance(row["gold"], str) or not row["gold"].strip()):
            raise _FusionInputError(f'label {index} must be {{"query": text, "gold": tool name}}')
    return rows


def _parse_alphas(text: str) -> tuple:
    values = []
    for part in text.split(","):
        try:
            value = float(part)
        except ValueError:
            raise argparse.ArgumentTypeError("alphas must be numbers separated by commas") from None
        if not (math.isfinite(value) and 0.0 <= value <= 1.0):
            raise argparse.ArgumentTypeError("each alpha must be between 0 and 1")
        if value not in values:
            values.append(value)
    if len(values) > FUSION_MAX_ALPHAS:
        raise argparse.ArgumentTypeError(f"at most {FUSION_MAX_ALPHAS} alphas")
    return tuple(values)


_QUERY_NAMESPACE = "\0fusion-eval-query-v1\0"


def _document_digests(context: _Context) -> list:
    # The same keys catalog.document_vectors uses, so the hook's cached vectors are found.
    digests = []
    for name, doc in context.records.items():
        examples = context.examples.get(name)
        if examples:
            parsed = json.loads(doc)
            digests.append(catalog._tdwa_key(parsed["name"], parsed["description"], examples))
        else:
            digests.append(catalog._key(doc))
    return digests


def _query_digest(state: str) -> str:
    # The hook does not cache query vectors. This namespace cannot collide with document keys.
    return hashlib.sha256((EMBED + _QUERY_NAMESPACE + state).encode("utf-8")).hexdigest()


def _read_cached_vectors(digests) -> dict:
    """Read vectors from the local cache without creating, touching or changing anything."""
    found = {}
    try:
        if not host._resolve_state_dir().is_dir():
            return found
        path = state_db_path("vectors.sqlite3")
        if not path.is_file():
            return found
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.15)
        try:
            for digest in digests:
                row = connection.execute("SELECT value FROM vectors WHERE digest=?", (digest,)).fetchone()
                vector = catalog._decode_vector(row[0], providers.DIMENSIONS) if row else None
                if vector is not None:
                    found[digest] = vector
        finally:
            connection.close()
    except (sqlite3.Error, OSError, ValueError, TypeError, RuntimeError):
        return {}
    return found


def _store_query_vectors(rows) -> bool:
    """Cache query vectors the way catalog.document_vectors adds document vectors.

    Rows untouched for 30 days are deleted first, as the hook does on every
    addition. Vectors are stored as JSON text, which catalog._decode_vector
    also reads, so a later run ranks with exactly the floats the provider
    returned, as the hook does with a fresh query embedding. Document vectors
    stay float32 like the hook's.
    """
    now = int(time.time())
    try:
        connection = catalog._open_cache()
        try:
            with connection:
                connection.execute("DELETE FROM vectors WHERE touched IS NOT NULL AND touched < ?",
                                   (now - host.RETENTION_SECONDS,))
                connection.executemany("INSERT OR REPLACE INTO vectors(digest, value, touched) VALUES (?, ?, ?)",
                                       [(digest, json.dumps(vector), now) for digest, vector in rows])
        finally:
            connection.close()
    except (sqlite3.Error, OSError, ValueError):
        return False
    return True


def _state_view(state: str, selected: bool) -> str:
    # Descriptor states come from a fixed vocabulary. Selected text is the user's own and is never printed.
    if selected:
        digest = hashlib.sha256(state.encode("utf-8")).hexdigest()[:12]
        return f"selected text ({len(state)} characters, sha256 {digest})"
    return state


class _CountingEmbedder:
    def __init__(self, client):
        self.client = client
        self.requests = 0

    def embed(self, texts, *, query=False):
        self.requests += 1
        return self.client.embed(texts, query=query)


class _PoolClient:
    """Stands in for the provider and records the rerank pool. Sends nothing.

    The query embedding comes from the local cache. A decision question gets a
    certain needs_tool answer, so a decision_first input continues into the
    tool search the router starts after that answer.
    """

    def __init__(self, vector):
        self.vector = vector
        self.pool = None

    def decide(self, model, state, questions):
        if list(questions) != ["task"]:
            raise _FirstCall()
        answer = {"type": "choice", "choice": "needs_tool", "confidence": 1.0,
                  "probabilities": {name: float(name == "needs_tool") for name in router.TASKS}}
        return {"task": answer}

    def embed(self, texts, *, query=False):
        if not query or len(texts) != 1:
            raise _FirstCall()
        return [list(self.vector)]

    def rerank_scored(self, query, documents):
        self.pool = [json.loads(doc)["name"] for doc in documents]
        raise _FirstCall()


def _rerank_pool(item, context: _Context, vector, documents, fusion, alpha):
    """The candidates the hook would send to the reranker for this input, in order.

    Runs the router's own route with the given fusion. Hybrid search is on for
    both fusions so that they can differ, and review is off so that a
    needs_tool answer goes straight to tool search.
    """
    policy = _probe_policy(context.policy, hybrid_search=True, fusion=fusion, fusion_alpha=alpha,
                           calibration=dataclasses.replace(context.policy.calibration, max_escalations=0))
    client = _PoolClient(vector)
    aux = {"usage_snapshot": {}, **context.aux}
    with patch.object(catalog, "document_vectors", lambda *args, **kwargs: list(documents)):
        try:
            router._route(item, context.settings, policy, client, context.records, context.labels,
                          context.examples, _probe_meta(), aux)
        except _FirstCall:
            pass
    return client.pool or []


# A stress fixture for collisions in the default descriptors. The mock has
# no access to labels. It sees tied vectors, then either ties or a fixed
# non-graph favorite. Neither experiment estimates real reranker quality.
_NAVIGATION = (
    ("definition", "이 함수의 정의를 찾아 줘", "Find the definition of this function"),
    ("callers", "이 함수의 호출자를 찾아 줘", "Find callers of this function"),
    ("callees", "이 함수의 피호출자를 찾아 줘", "Find the callees of this function"),
    ("impact", "이 함수의 변경 영향 범위를 찾아 줘", "Find the impact of editing this function"),
    ("dependencies", "이 함수의 의존성을 찾아 줘", "Find the dependencies of this function"),
)
_CONTROLS = (
    ("unrelated", "Find the impact of a shipping delay"),
    ("unrelated-ko", "배송 지연의 영향 범위를 찾을 도구를 찾아 줘"),
    ("ambiguous", "Find a tool for both callers and callees of this function"),
    ("named", "Find tool symbol.callers for the impact of this function"),
)


class _NavigationClient(_PoolClient):
    def __init__(self, fixed):
        super().__init__([1.0])
        self.fixed = fixed
        self.calls = []

    def decide(self, model, state, questions):
        self.calls.append((model, state))
        return super().decide(model, state, questions)

    def embed(self, texts, *, query=False):
        self.calls.append((EMBED, texts[0]))
        return super().embed(texts, query=query)

    def rerank_scored(self, query, documents):
        self.calls.append((RERANK, query))
        self.pool = [json.loads(doc)["name"] for doc in documents]
        scores = [(i, 1.0 if self.fixed and name == "ref.00" else 0.5) for i, name in enumerate(self.pool)]
        return sorted(scores, key=lambda row: -row[1])


def _navigation_trial(context, query, fixed):
    item = inputs.prepare(query)
    client = _NavigationClient(fixed)
    meta = _probe_meta()
    vectors = [[1.0] for _ in context.records]
    with patch.object(catalog, "document_vectors", return_value=vectors):
        result = router._route(item, context.settings, context.policy, client, context.records,
                               context.labels, context.examples, meta, dict(context.aux))
    shown, _ = json.JSONDecoder().raw_decode(result.message.split("as data: ", 1)[1])
    return client.pool, shown[0]["name"], client.calls


def evaluate_code_retrieval():
    tools = {kind: "symbol." + kind for kind, _, _ in _NAVIGATION}
    names = [f"ref.{i:02}" for i in range(27)]
    for position, name in zip((4, 12, 24, 26, 30), tools.values()):
        names.insert(position, name)
    settings = {"catalog": [{"name": name, "description": "Read a record."} for name in names]}
    base = _routing_context(settings)
    candidate = _routing_context({**settings, "code_search": {"tools": tools}})
    cases = [(kind + "-" + lang, prompt, tools[kind])
             for kind, ko, en in _NAVIGATION
             for lang, prompt in (("ko", ko), ("en", en),
                                  ("ko-tool", ko.replace("찾아 줘", "찾을 도구를 찾아 줘")),
                                  ("en-tool", en.replace("Find ", "Find a tool for ")))]
    variants = {}
    for name, fixed in (("tied", False), ("fixed_favorite", True)):
        rows = []
        for case_id, query, gold in cases:
            a, b = (_navigation_trial(ctx, query, fixed) for ctx in (base, candidate))
            row = {"case": case_id, "same_query_trace": a[2] == b[2]}
            for arm, (pool, first, calls) in (("default", a), ("mapped", b)):
                row[arm] = {"pool_hit": gold in pool, "top1": first == gold, "mock_calls": len(calls)}
            rows.append(row)
        controls = {key: _navigation_trial(base, query, fixed) == _navigation_trial(candidate, query, fixed)
                    for key, query in _CONTROLS}
        variants[name] = {"cases": rows, "controls_unchanged": controls, "counts": {
            arm: {metric: sum(r[arm][metric] for r in rows) for metric in ("pool_hit", "top1", "mock_calls")}
            for arm in ("default", "mapped")}}
    return {"schema": "avdr.code-retrieval/1", "release": evidence.RELEASE,
            "scope": "Synthetic ties and a fixed favorite. Decisions assume needs_tool. "
                     "Mock calls exclude preloaded document vectors. A wiring check, not measured quality or savings.",
            "catalog_size": len(names), "pool_limit": catalog.SHORTLIST_SIZE,
            "cases_per_variant": len(cases), "variants": variants}


def _sign_test(differences) -> Fraction:
    """Two-sided exact sign test over the nonzero differences."""
    positive = sum(1 for value in differences if value > 0)
    negative = sum(1 for value in differences if value < 0)
    m = positive + negative
    if m == 0:
        return Fraction(1)
    tail = sum(math.comb(m, i) for i in range(min(positive, negative) + 1))
    return min(Fraction(1), Fraction(2 * tail, 2 ** m))


def _sign_flip_test(differences, *, seed: int = FUSION_SEED) -> tuple:
    """Two-sided paired randomization test: flip the sign of each state's difference.

    Enumerates every sign pattern up to FUSION_ENUMERATION_LIMIT nonzero states,
    otherwise draws FUSION_MONTE_CARLO_DRAWS seeded patterns and reports
    (hits + 1) / (draws + 1). Exact rational arithmetic in both cases.
    Returns (p, method).
    """
    values = [Fraction(value) for value in differences if value != 0]
    m = len(values)
    if m == 0:
        return Fraction(1), "no nonzero differences"
    scale = math.lcm(*(value.denominator for value in values))
    numbers = [(value * scale).numerator for value in values]
    observed = abs(sum(numbers))
    if m <= FUSION_ENUMERATION_LIMIT:
        # |sum| is the same under a global sign flip, so fix the first sign and walk
        # the other m - 1 signs in Gray-code order: one sign changes per step.
        signs = [1] * m
        total = sum(numbers)
        hits = 1
        for step in range(1, 1 << (m - 1)):
            flip = (step & -step).bit_length()
            signs[flip] = -signs[flip]
            total += 2 * signs[flip] * numbers[flip]
            hits += abs(total) >= observed
        return Fraction(hits, 1 << (m - 1)), "exact sign-flip test, all patterns"
    rng = random.Random(seed)
    hits = 0
    for _ in range(FUSION_MONTE_CARLO_DRAWS):
        total = sum(number if rng.random() < 0.5 else -number for number in numbers)
        hits += abs(total) >= observed
    return (Fraction(hits + 1, FUSION_MONTE_CARLO_DRAWS + 1),
            f"sign-flip test, {FUSION_MONTE_CARLO_DRAWS} seeded random patterns (seed {seed})")


def _min_states(level: Fraction) -> int:
    """Fewest non-tied states with which a two-sided sign test can reach `level` at all."""
    m = 1
    while Fraction(2, 2 ** m) > level:
        m += 1
    return m


def _metric(pairs_by_state, rrf, convex, test, level) -> dict:
    differences = {state: sum((convex[pair] - rrf[pair] for pair in pairs), Fraction(0))
                   for state, pairs in pairs_by_state.items()}
    values = list(differences.values())
    positive = sum(1 for value in values if value > 0)
    negative = sum(1 for value in values if value < 0)
    if test == "sign":
        p, method = _sign_test(values), "exact sign test over states"
    else:
        p, method = _sign_flip_test(values)
    pairs = len(rrf)
    block = {
        "rrf_mean": _r4(sum(rrf.values(), Fraction(0)) / pairs),
        "convex_mean": _r4(sum(convex.values(), Fraction(0)) / pairs),
        "mean_difference_per_state": _r4(sum(values, Fraction(0)) / len(values)),
        "states_convex_better": positive, "states_rrf_better": negative,
        "states_tied": len(values) - positive - negative,
        "test": method, "p_value": _p_value(p),
    }
    convex_ahead = positive > negative if test == "sign" else sum(values) > 0
    if Fraction(2, 2 ** (positive + negative)) > level:
        block.update(verdict="undecidable", reason="too few states where the fusions differ")
    elif p <= level:
        block.update(verdict="convex_better" if convex_ahead else "rrf_better")
    else:
        block.update(verdict="undecidable", reason="not significant at this level")
    return block


def _live_plan(context: _Context, missing_docs, missing_states, views) -> dict:
    plain = [name for name in missing_docs if name not in context.examples]
    weighted = [name for name in missing_docs if name in context.examples]
    return {
        "model": EMBED,
        "document_requests": math.ceil(len(plain) / 16) + math.ceil(3 * len(weighted) / 16),
        "documents": missing_docs,
        "document_text": "Each listed entry's catalog name and description, plus its examples when it has any, "
                         "as the hook sends them. Bodies are never sent.",
        "query_requests": len(missing_states),
        "query_states": [views[state] for state in missing_states],
        "labelled_queries_sent": 0,
        "paid": "Each request is a paid embedding request. At most "
                f"{MAX_LIVE_QUERY_EMBEDDINGS} query requests are sent per run.",
        "cache": "Vectors are cached in vectors.sqlite3 in the state directory. Query vectors are deleted at the "
                 "first cache write more than 30 days after they were stored; document vectors follow the hook's "
                 "own rule.",
    }


def compare_fusion(labels_path, *, live: bool = False, alphas=None) -> tuple:
    """Compare RRF and convex fusion on the user's labelled queries and catalog. Returns (report, exit code).

    Each query goes through the router's own preparation and route selection.
    Count (outbound state, gold) once by default. With code search, preserve
    route and local intent as well. Still cluster tests by outbound state,
    never treating a translation or local variant as an independent trial.
    Testing at the unit of independence with a sign-flip test and a Bonferroni
    level follows arXiv:2608.00183, which does this with company clusters.
    Nothing is sent without --live, and --live sends only outbound states and
    catalog entries, as the hook would. Raises _FusionInputError on bad input.
    """
    rows = _load_fusion_labels(labels_path)
    try:
        context = _routing_context(catalog.config())
    except (ValueError, OSError, RecursionError, OverflowError):
        raise _FusionInputError("local settings are invalid, so the hook would route without a catalog") from None
    if len(context.records) < 2:
        raise _FusionInputError("the catalog needs at least two entries to compare fusions")
    policy = context.policy
    alphas = tuple(alphas) if alphas else (policy.fusion_alpha,)
    level = FUSION_LEVEL / len(alphas)
    excluded = {"gold_not_in_catalog": 0, "names_tool_or_asks_rerank": 0, "no_tool_search": 0}
    routes = {"tool_search": 0, "decision_first": 0}
    pairs, selected = {}, set()
    for row in rows:
        gold = row["gold"]
        if gold not in context.records:
            excluded["gold_not_in_catalog"] += 1
            continue
        item = inputs.prepare(row["query"], allow_excerpt=policy.allow_selected_text,
                              sanitize_excerpt=policy.sanitize_selected_text)
        # Both a direct exact match and one following needs_tool bypass
        # fusion. Neither belongs in a pool comparison or a paid vector plan.
        if policy.exact_name_fast_path and catalog.match_exact_names(item.command, context.records):
            excluded["names_tool_or_asks_rerank"] += 1
            continue
        route, call = _first_call(item, context)
        if route == "tool_rerank":
            excluded["names_tool_or_asks_rerank"] += 1
            continue
        if route == "tool_search":
            kind = "tool_search"
        elif route == "decision" and call is not None and "task" in call[2]:
            kind = "decision_first"
        else:
            excluded["no_tool_search"] += 1
            continue
        routes[kind] += 1
        if item.selected:
            selected.add(item.state)
        hint = code_search.match(item, policy.code_search, context.records)
        intent = hint[0] if hint else None
        group = (kind, intent) if policy.code_search else ()
        pairs.setdefault((item.state, gold, group), (item, kind))
    states = sorted({pair[0] for pair in pairs})
    views = {state: _state_view(state, state in selected) for state in states}
    report = {
        "scope": "Reported for your labels only. RRF against convex fusion on the shortlist your hook would send "
                 "to the reranker. Routing is not changed.",
        "labels": {"rows": len(rows), "included": sum(routes.values()), "included_by_route": routes,
                   "excluded": excluded, "duplicate_pairs_removed": sum(routes.values()) - len(pairs),
                   "pairs": len(pairs), "states": len(states)},
        "catalog": {"source": ("Agentic Vault built-ins" if context.settings.get("catalog") == catalog.AGENTIC_VAULT_NAME
                               else "user config"),
                    "entries": len(context.records), "left_out_by_lint": context.aux.get("dropped", 0)},
        "settings": {"fusion": policy.fusion, "fusion_alpha": policy.fusion_alpha, "rrf_k": policy.rrf_k,
                     "hybrid_search": policy.hybrid_search},
        "alphas": list(alphas),
        "level": float(FUSION_LEVEL),
        "level_per_alpha": round(float(level), 6),
        "min_states_that_differ": _min_states(level),
    }
    if policy.code_search:
        report["labels"]["grouping"] = "state, gold, route, local intent (tests clustered by state)"
    doc_digests = _document_digests(context)
    query_digests = {state: _query_digest(state) for state in states}
    cached = _read_cached_vectors(doc_digests + list(query_digests.values())) if states else {}
    # With nothing to compare, no vector is needed and nothing is planned.
    missing_docs = ([name for name, digest in zip(context.records, doc_digests) if digest not in cached]
                    if states else [])
    missing_states = [state for state in states if query_digests[state] not in cached]
    sent = {"document_requests": 0, "query_requests": 0}
    error = None
    documents = [cached.get(digest) for digest in doc_digests]
    if live and (missing_docs or missing_states):
        if not os.environ.get("BIZROUTER_API_KEY"):
            error = "missing_api_key"
        else:
            fresh = []
            try:
                if missing_docs:
                    # The hook's own document path: same inputs, same batching, same cache.
                    requests = math.ceil(len(missing_docs) * 3 / 16) + 1
                    counter = _CountingEmbedder(providers.Client(time.monotonic() + LIVE_CALL_SECONDS * requests))
                    try:
                        documents = catalog.document_vectors(counter, context.records, providers.DIMENSIONS,
                                                             examples=context.examples)
                    finally:
                        sent["document_requests"] = counter.requests
                    # Later runs, like later hook calls, read float32 vectors from the cache. Rank with those now.
                    documents = [catalog._decode_vector(catalog._encode_vector(vector), providers.DIMENSIONS)
                                 for vector in documents]
                    missing_docs = []
                for state in missing_states[:MAX_LIVE_QUERY_EMBEDDINGS]:
                    client = providers.Client(time.monotonic() + LIVE_CALL_SECONDS)
                    sent["query_requests"] += 1
                    fresh.append((query_digests[state], client.embed([state], query=True)[0]))
            except providers.ProviderError as failure:
                error = failure.code
            for digest, vector in fresh:
                cached[digest] = vector
            if fresh and not _store_query_vectors(fresh):
                report["cache_warning"] = "Query vectors could not be cached, so a later run needs --live again."
            missing_states = [state for state in states if query_digests[state] not in cached]
    report["live_requests"] = sent
    if missing_docs or missing_states:
        report.update(completed=False, live_plan=_live_plan(context, missing_docs, missing_states, views))
        if error:
            report["error"] = error
        report["next_step"] = ("Run again with --live to embed what is missing." if not live else
                               "Run again with --live to continue." if not error else
                               "Fix the error, then run again with --live.")
        return report, 1
    state_vectors = {state: cached[query_digests[state]] for state in states}
    fusions = [("rrf", policy.fusion_alpha)] + [("convex", alpha) for alpha in alphas]
    pools = {}
    if pairs and policy.usage_boost_cap > 0.0:
        # Freeze the usage prior once. A probe must never become training data.
        try:
            snapshot = cache.tool_usage_counts() if host._resolve_state_dir().is_dir() else {}
        except (OSError, ValueError, RuntimeError):
            snapshot = {}
        context = dataclasses.replace(context, aux={**context.aux, "usage_snapshot": snapshot})
    for (state, gold, group), (item, kind) in pairs.items():
        for fusion in fusions:
            key = (state, kind, group) + fusion
            if key not in pools:
                pools[key] = _rerank_pool(item, context, state_vectors[state], documents, *fusion)
    by_state = {}
    for pair in pairs:
        by_state.setdefault(pair[0], []).append(pair)

    def scores(fusion, alpha):
        hit, rank = {}, {}
        for pair, (_, kind) in pairs.items():
            pool = pools[(pair[0], kind, pair[2], fusion, alpha)]
            hit[pair] = Fraction(int(pair[1] in pool))
            rank[pair] = Fraction(1, pool.index(pair[1]) + 1) if pair[1] in pool else Fraction(0)
        return hit, rank

    results = []
    if pairs:
        rrf_hit, rrf_rank = scores("rrf", policy.fusion_alpha)
        for alpha in alphas:
            convex_hit, convex_rank = scores("convex", alpha)
            results.append({
                "alpha": alpha,
                "gold_in_rerank_pool": _metric(by_state, rrf_hit, convex_hit, "sign", level),
                "reciprocal_rank": _metric(by_state, rrf_rank, convex_rank, "sign_flip", level),
            })
    notes = [
        "undecidable means these labels cannot tell the two fusions apart at this level. "
        "It is not evidence that they are equal.",
        "Choose alphas before looking at results. The level is divided by the number of alphas (Bonferroni). "
        "The pool and rank results answer different questions and are not corrected against each other.",
        "Labelled queries never leave this machine. Only the outbound states listed in a live plan are embedded.",
    ]
    if len(context.records) <= 25:
        notes.append("The catalog has 25 or fewer entries, so every entry reaches the reranker and the pool "
                     "result cannot differ. Only the order before reranking can.")
    if routes["decision_first"]:
        notes.append("decision_first inputs reach tool search only after the decision model answers needs_tool. "
                     "They are compared as if it did.")
    if not policy.hybrid_search:
        notes.append("hybrid_search is off in your settings, so the hook ranks by dense similarity alone. "
                     "This shows what each fusion would do if it were on.")
    report.update(completed=True, results=results, notes=notes)
    return report, 0


def evaluate_hubness(*, k: int = 5) -> tuple[dict, int]:
    """Measure catalog embedding hubness from locally cached vectors only. Sends nothing."""
    try:
        context = _routing_context(catalog.config())
    except (ValueError, OSError, RecursionError, OverflowError):
        return {"schema": catalog.HUBNESS_SCHEMA, "analyzed": False,
                "error": "local settings are invalid"}, 2
    names = list(context.records.keys())
    digests = _document_digests(context)
    cached = _read_cached_vectors(digests)
    present_names = [name for name, d in zip(names, digests) if d in cached]
    present_vecs = [cached[d] for d in digests if d in cached]
    missing = len(names) - len(present_names)
    if len(present_vecs) < 3:
        return {
            "schema": catalog.HUBNESS_SCHEMA,
            "analyzed": False,
            "reason": "too_few_cached_vectors",
            "catalog_entries": len(names),
            "cached_vectors": len(present_vecs),
            "missing_vectors": missing,
        }, 0
    diag = catalog.hubness_diagnostics(present_names, present_vecs, k=k)
    diag["catalog_entries"] = len(names)
    diag["cached_vectors"] = len(present_vecs)
    diag["missing_vectors"] = missing
    diag["hubness_norm_configured"] = context.policy.hubness_norm
    return diag, 0


def evaluate_bandit_reward() -> dict:
    """Offline, send-free report of Hydra relative reward shaping on synthetic groups.

    Checks group-mean cost/latency normalisation, the nonzero-group gate, zero
    denominators, the [0, 1] clamp, skipped shaping when the group is below
    min_group or a cost/latency is missing, critical-path latency, and
    equivalence of the legacy reward when lambda terms are zero.
    """
    lam_c = bandit.DEFAULT_LAMBDA_COST
    lam_l = bandit.DEFAULT_LAMBDA_LATENCY
    # Group with costs 1 and 3, equal latency: ratios 0.5 and 1.5.
    mean_cost = (1.0 + 3.0) / 2.0
    shaped = [bandit.relative_reward(base_reward=1.0, cost_usd=cost, latency_ms=100.0,
                                     mean_cost=mean_cost, mean_latency=100.0, group_has_success=True,
                                     lambda_cost=lam_c, lambda_latency=lam_l)
              for cost in (1.0, 3.0)]
    expected_shaped = [round(1.0 - (lam_c * 0.5 + lam_l * 1.0), 6),
                       round(1.0 - (lam_c * 1.5 + lam_l * 1.0), 6)]
    ratios = [round(cost / mean_cost, 6) for cost in (1.0, 3.0)]
    # All-failed group: no penalty even with large lambdas.
    gate_off = [bandit.relative_reward(base_reward=0.0, cost_usd=cost, latency_ms=100.0,
                                       mean_cost=mean_cost, mean_latency=100.0, group_has_success=False,
                                       lambda_cost=0.5, lambda_latency=0.5)
                for cost in (1.0, 3.0)]
    zero_denom = bandit.relative_reward(base_reward=1.0, cost_usd=5.0, latency_ms=5.0,
                                        mean_cost=0.0, mean_latency=0.0, group_has_success=True,
                                        lambda_cost=1.0, lambda_latency=1.0)
    clamped = bandit.relative_reward(base_reward=0.05, cost_usd=10.0, latency_ms=100.0,
                                     mean_cost=1.0, mean_latency=100.0, group_has_success=True,
                                     lambda_cost=1.0, lambda_latency=1.0)
    rows = [
        {"group_digest": "g1", "ts": 1000, "cost_usd": 1.0, "latency_ms": 100.0, "reward": 1.0},
        {"group_digest": "g1", "ts": 1001, "cost_usd": 3.0, "latency_ms": 300.0, "reward": 0.8},
        {"group_digest": "g2", "ts": 1000, "cost_usd": 1.0, "latency_ms": 100.0, "reward": 0.0},
    ]
    stats = bandit.group_stats(rows, window_seconds=86400, now=1100)
    stale = bandit.group_stats(rows, window_seconds=60, now=2000)
    incomplete = bandit.group_stats(
        rows + [{"group_digest": "g1", "ts": 1002, "cost_usd": None, "latency_ms": 100.0, "reward": 0.0}],
        window_seconds=86400, now=1100)
    legacy_samples = [bandit.relative_reward(base_reward=base, cost_usd=2.0, latency_ms=50.0,
                                            mean_cost=2.0, mean_latency=50.0, group_has_success=True,
                                            lambda_cost=0.0, lambda_latency=0.0)
                      for base in (0.0, 0.9, 1.0)]
    stages = {"jev": 100.0, "gemini": 200.0, "embed": 50.0, "rerank": 80.0}
    serial = bandit.critical_path_ms(stages)
    parallel = bandit.critical_path_ms(stages, lanes=[["jev", "gemini"], ["embed"]])
    checks = {
        "ratios_match_group_mean": ratios == [0.5, 1.5],
        "shaped_match_formula": shaped == expected_shaped,
        "nonzero_gate_skips_penalty": gate_off == [0.0, 0.0],
        "zero_denominator_no_penalty": zero_denom == 1.0,
        "clamped_at_zero": clamped == 0.0,
        "min_group_skips_singleton": stats["g2"]["count"] < 2 and stats["g2"]["nonzero"] is False,
        "window_excludes_stale": stale == {},
        "incomplete_cost_blocks_shaping": incomplete["g1"]["cost_complete"] is False,
        "legacy_equivalent_with_zero_lambdas": legacy_samples == [0.0, 0.9, 1.0],
        "critical_path_serial_is_sum": serial == 430.0,
        "critical_path_parallel_uses_max": parallel == 330.0,
    }
    return {
        "schema": BANDIT_REWARD_SCHEMA,
        "scope": "Report-only offline check of Hydra Eq.(2)/(4)/(5) relative reward shaping on synthetic "
                 "groups. Sends nothing; no user data.",
        "reward_model": "relative_usd_latency",
        "lambdas": {"lambda_cost": lam_c, "lambda_latency": lam_l},
        "group_example": {"mean_cost": mean_cost, "ratios": ratios, "shaped_rewards": shaped,
                          "group_stats": stats["g1"]},
        "legacy_equivalence": {"base_rewards": [0.0, 0.9, 1.0], "shaped": legacy_samples,
                               "equivalent": legacy_samples == [0.0, 0.9, 1.0]},
        "checks": checks,
        "all_pass": all(checks.values()),
        "notes": [
            "A group needs at least min_group receipts within group_window_seconds; otherwise shaping is "
            "skipped (reason singleton) and the base reward is applied unchanged.",
            "Missing cost or latency skips shaping (cost_incomplete / latency_missing); no estimate is made.",
        ],
    }


def _print_json(value) -> None:
    # ASCII-only JSON. The report can hold Hangul (perturbation texts, catalog
    # names), and print() stops with UnicodeEncodeError on a console whose code
    # page cannot encode it (cp1252, for example). JSON readers get the same text.
    print(json.dumps(value, ensure_ascii=True, indent=2))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true",
                      help="Send only the fixed public cases to BizRouter (up to 20 paid provider requests). "
                           "With --compare-fusion, embed only the missing catalog entries and outbound states "
                           "instead (paid, listed by a run without --live).")
    mode.add_argument("--telemetry", choices=("script", "route", "model", "quality_dial", "threshold_source"),
                      help="Summarize this machine's opt-in telemetry by one field. Sends nothing.")
    mode.add_argument("--ope", metavar="ROWS.json",
                      help="Estimate a shadow candidate policy from logged actions, propensities "
                           "and user-supplied rewards (JSON list or JSON lines). Sends nothing.")
    mode.add_argument("--monitor", metavar="ROWS.json",
                      help="Anytime-valid confidence sequences for labelled error and escalation "
                           "rows (JSON list or JSON lines). Sends nothing.")
    mode.add_argument("--hubness", action="store_true",
                      help="Report k-occurrence hubness diagnostics over locally cached catalog "
                           "vectors (CSLS / QB-Norm diagnostic). Sends nothing.")
    mode.add_argument("--tool-retrieval", action="store_true",
                      help="Offline on/off comparison of usage_boost_cap, exact-name fast path and peak-rank "
                           "fusion on the tool_retrieval fixture, with a seeded permutation null. Sends nothing.")
    mode.add_argument("--code-retrieval", action="store_true",
                      help="Check bilingual code navigation on a synthetic catalog with tied vectors.")
    mode.add_argument("--cross-domain-tools", action="store_true",
                      help="Compare offline synthetic bilingual BioQ/AstroQ tool routing. Sends nothing.")
    mode.add_argument("--budget-sweep", action="store_true",
                      help="Run fixed offline cases with three cache conditions and both case orders.")
    parser.add_argument("--budgets", metavar="N[,N...]",
                        help="With --budget-sweep: distinct call limits from 1 to 10 (default 1,2,3,10).")
    mode.add_argument("--task-costs", metavar="ROWS.json",
                      help="Aggregate local host-measured work, including failures, setup and refresh.")
    mode.add_argument("--compare-inputs", nargs=2, metavar=("BASE.json", "CANDIDATE.json"),
                      help="Compare two local router configurations. Report only change flags.")
    mode.add_argument("--bandit-reward", action="store_true",
                      help="Offline report of the opt-in relative_usd_latency bandit reward model on "
                           "synthetic groups. Sends nothing.")
    parser.add_argument("--compare-fusion", metavar="LABELS.json",
                        help='Compare RRF and convex fusion on your labelled queries ([{"query": ..., '
                             '"gold": "tool.name"}, ...]) and your catalog. Sends nothing without --live.')
    parser.add_argument("--alphas", type=_parse_alphas, metavar="A[,B,C]",
                        help="Convex weights to compare with RRF, at most 3, chosen before looking at results. "
                             "Default: the configured fusion_alpha.")
    parser.add_argument("--clip-weight", type=float,
                        help="With --ope: cap importance weights at this value.")
    parser.add_argument("--switch-tau", type=float,
                        help="With --ope: SWITCH-DR importance-weight cutoff (default: 10.0).")
    parser.add_argument("--alpha", type=float, default=0.05,
                        help="With --monitor or --ope: confidence-sequence error level "
                             "(default: %(default)s).")
    parser.add_argument("--e-gamma", type=float,
                        help="With --monitor: E-detector false-alarm parameter gamma "
                             "(ARL >= 1/gamma, default: 0.01).")
    parser.add_argument("--error-target", type=float,
                        help="With --monitor: alert when the error-rate lower bound exceeds this.")
    parser.add_argument("--escalation-target", type=float,
                        help="With --monitor: alert when the escalation-rate lower bound exceeds this.")
    args = parser.parse_args(argv)
    if (args.clip_weight is not None or args.switch_tau is not None) and not args.ope:
        parser.error("--clip-weight and --switch-tau require --ope")
    if args.bandit_reward and (args.clip_weight is not None or args.switch_tau is not None
                               or args.alpha != 0.05):
        parser.error("--bandit-reward cannot be combined with --ope options")
    if not args.monitor and (args.error_target is not None or args.escalation_target is not None
                             or args.e_gamma is not None):
        parser.error("--e-gamma and target options require --monitor")
    if args.alpha != 0.05 and not (args.monitor or args.ope):
        parser.error("--alpha requires --monitor or --ope")
    if args.alphas is not None and not args.compare_fusion:
        parser.error("--alphas requires --compare-fusion")
    if args.budgets is not None and not args.budget_sweep:
        parser.error("--budgets requires --budget-sweep")
    if args.budget_sweep or args.task_costs is not None or args.compare_inputs or args.code_retrieval or args.cross_domain_tools:
        if args.compare_fusion is not None:
            parser.error("offline evidence reports cannot be combined with --compare-fusion")
        try:
            if args.budget_sweep:
                budgets = evidence.DEFAULT_BUDGETS
                if args.budgets is not None:
                    if not re.fullmatch(r"(?:10|[1-9])(?:,(?:10|[1-9])){0,9}", args.budgets):
                        parser.error("expected comma-separated call limits from 1 to 10")
                    budgets = tuple(map(int, args.budgets.split(",")))
                    if len(set(budgets)) != len(budgets):
                        parser.error("duplicate budget")
                report = evidence.budget_sweep(_PUBLIC_CASES + _OFFLINE_ONLY, _SETTINGS, _run_case, budgets)
            elif args.cross_domain_tools:
                from . import cross_domain
                report = cross_domain.report()
            elif args.code_retrieval:
                report = evaluate_code_retrieval()
            elif args.compare_inputs:
                report = evidence.compare_inputs(*(_routing_context(evidence.read_settings(path))
                                                   for path in args.compare_inputs))
            else:
                report = evidence.task_costs(_load_local_rows(args.task_costs))
        except (OSError, ValueError, RecursionError, OverflowError):
            _print_json({"completed": False, "error": "Invalid offline report input. Check schema and bounds."})
            return 2
        _print_json(report)
        return 0 if report.get("completed", True) else 1
    if args.compare_fusion and (args.telemetry or args.ope or args.monitor or args.hubness or args.tool_retrieval
                                or args.bandit_reward):
        parser.error("--compare-fusion cannot be combined with --telemetry, --ope, --monitor, --hubness, "
                     "--tool-retrieval or --bandit-reward")
    if args.bandit_reward:
        report = evaluate_bandit_reward()
        _print_json(report)
        return 0 if report["all_pass"] else 1
    if args.tool_retrieval:
        report = evaluate_tool_retrieval()
        _print_json(report)
        return 0
    if args.hubness:
        report, code = evaluate_hubness()
        _print_json(report)
        return code
    if args.compare_fusion:
        try:
            report, code = compare_fusion(args.compare_fusion, live=args.live, alphas=args.alphas)
        except _FusionInputError as error:
            report, code = {"completed": False, "error": str(error)}, 2
        _print_json(report)
        return code
    if args.telemetry:
        events = cache.read_telemetry_events()
        summary = cache.telemetry_summary(args.telemetry)
        summary["escalation_rate_vs_rest"] = _escalation_vs_rest(summary)
        summary["confidence_sequences"] = _telemetry_confidence_sequences(events)
        summary["feature_drift"] = monitor.feature_drift_summary(events)
        _print_json(summary)
        return 0
    if args.ope or args.monitor:
        try:
            rows = _load_local_rows(args.ope or args.monitor)
            report = (shadow.off_policy_evaluation(
                rows, clip_weight=args.clip_weight, switch_tau=args.switch_tau, alpha=args.alpha)
                if args.ope else monitor.summarize_rates(
                    rows, alpha=args.alpha, error_target=args.error_target,
                    escalation_target=args.escalation_target, e_gamma=args.e_gamma))
        except (ValueError, RecursionError) as error:
            _print_json({"completed": False, "error": str(error) or type(error).__name__})
            return 2
        _print_json(report)
        return 0
    report = run_runtime(live=True) if args.live else run_evaluation()
    _print_json(report)
    # Live label misses are observations. An incomplete measurement is an execution failure.
    return 0 if report["completed" if args.live else "all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
