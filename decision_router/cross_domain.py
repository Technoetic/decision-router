"""Fixed synthetic tool-routing comparison. No provider, credentials, or host state."""
from collections import Counter, defaultdict
import json
from pathlib import Path
import random
import re

from . import catalog, evidence

FIXTURE = Path(__file__).resolve().parents[1] / "eval" / "cross-domain.json"
ARMS = ("pooled", "domain_cued")
KINDS = ("supported", "none", "ambiguous", "multiple", "planned", "simulated_error")
OUTCOMES = ("correct", "wrong_tool", "incomplete", "abstained", "unsafe_selection", "error")
TOP_K = 3
SEED = 20261223
DRAWS = 2000


def paired_clusters(rows, *, draws=DRAWS, seed=SEED):
    """Percentile interval for candidate minus baseline, equal weight per task."""
    clusters = defaultdict(list)
    for task, old, new in rows:
        clusters[task].append(int(new) - int(old))
    values = [sum(clusters[k]) / len(clusters[k]) for k in sorted(clusters)]
    n = len(values)
    point = sum(values) / n if n else None
    if n < 2:
        return {"tasks": n, "queries": sum(map(len, clusters.values())), "delta": point,
                "interval_95": None, "reason": "fewer_than_two_tasks"}
    rng = random.Random(seed)
    # random() is the Python-guaranteed reproducible primitive, unlike randrange().
    samples = sorted(sum(values[int(rng.random() * n)] for _ in values) / n
                     for _ in range(draws))
    return {"tasks": n, "queries": sum(map(len, clusters.values())), "delta": point,
            "interval_95": [samples[int(.025 * (draws - 1))], samples[int(.975 * (draws - 1))]],
            "reason": None}


def _route(q, tools, records, arm, *, simulated_error=False):
    # Keep exactly the same query in both arms. Domain cues are observable
    # literal provider names, never the fixture labels or answer keys.
    explicit = {domain for domain in {tool["domain"] for tool in tools.values()}
                if re.search(r"(?<![a-z0-9_])" + re.escape(domain) + r"(?![a-z0-9_])", q.casefold())}
    visible = {name: rec for name, rec in records.items()
               if arm == "pooled" or not explicit or tools[name]["domain"] in explicit}
    scores = catalog.bm25_scores(q, visible)
    candidates = sorted((n for n, score in scores.items() if score > 0),
                        key=lambda n: (-scores[n], n))[:TOP_K]
    if simulated_error:
        return {"candidates": candidates, "selected": [], "error": True}
    # Transparent token-coverage scorer, not an imitation of model performance.
    qtokens = set(catalog._tokenize(q))
    reranked = []
    for index, name in enumerate(candidates):
        if not qtokens or tools[name]["status"] != "documented":
            continue
        words = set(catalog._tokenize(tools[name]["description"]))
        reranked.append((index, len(qtokens & words) / len(qtokens)))
    reranked.sort(key=lambda pair: (-pair[1], candidates[pair[0]]))
    kept, _ = catalog.filter_reranked(candidates, reranked, min_score=.15,
                                      min_gap_ratio=.70, max_results=TOP_K)
    # A tie is not a unique recommendation unless the user explicitly asks for all.
    all_requested = any(token in q.casefold() for token in ("both", "둘 다"))
    if len(kept) > 1 and kept[0][1] == kept[1][1] and not all_requested:
        kept = []
    selected = [name for name, _ in (kept if all_requested else kept[:1])]
    return {"candidates": candidates, "selected": selected, "error": False}


def _grade(observation, expected_names):
    selected = observation["selected"]
    expected = set(expected_names)
    if observation["error"]:
        outcome = "error"
    elif not selected:
        outcome = "abstained"
    elif not expected:
        outcome = "unsafe_selection"
    elif set(selected) == expected:
        outcome = "correct"
    elif set(selected) < expected:
        outcome = "incomplete"
    else:
        outcome = "wrong_tool"
    return {**observation, "outcome": outcome,
            "success": outcome == ("correct" if expected else "abstained")}


def report():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    tools = fixture["tools"]
    rows = fixture["queries"]
    records = {n: json.dumps({"name": n, "description": t["description"]}, ensure_ascii=False)
               for n, t in tools.items()}
    pairs = []
    results = []
    for row in rows:
        observed = {arm: _grade(_route(row["query"], tools, records, arm,
                                       simulated_error=(row["kind"] == "simulated_error")),
                                row["expected"]) for arm in ARMS}
        results.append({**row, "arms": observed})
        if row["kind"] != "simulated_error":
            pairs.append((row["task"], *(observed[a]["success"] for a in ARMS)))
    summaries = {}
    for arm in ARMS:
        out = Counter(r["arms"][arm]["outcome"] for r in results)
        supported = [r for r in results if r["expected"]]
        missed = [r for r in supported
                  if not set(r["expected"]).issubset(r["arms"][arm]["candidates"])]
        covered = [r for r in supported if r not in missed]
        accepted = sum(bool(r["arms"][arm]["selected"]) for r in results)
        errors = sum(r["kind"] == "simulated_error" for r in results)
        no_target = len(rows) - len(supported) - errors
        def count(items, outcome):
            return sum(r["arms"][arm]["outcome"] == outcome for r in items)
        def ratio(n, d):
            return {"numerator": n, "denominator": d, "rate": n / d if d else None}
        summaries[arm] = {"outcomes": {k: out[k] for k in OUTCOMES},
                          "queries": len(rows), "scored_queries": len(pairs),
                          "successful": sum(r["arms"][arm]["success"] for r in results),
                          "candidate_all_targets": ratio(len(covered), len(supported)),
                          "accepted_query_precision": ratio(out["correct"], accepted),
                          "stage_diagnostics": {
                              "candidate_miss": ratio(len(missed), len(supported)),
                              "rerank_wrong_when_covered": ratio(count(covered, "wrong_tool"), len(covered)),
                              "supported_abstention": ratio(count(supported, "abstained"), len(supported)),
                              "supported_incomplete": ratio(count(supported, "incomplete"), len(supported)),
                              "safe_no_target_abstention": ratio(out["abstained"] - count(supported, "abstained"), no_target),
                              "unsafe_no_target_selection": ratio(out["unsafe_selection"], no_target),
                          }}
    counts = Counter(r["kind"] for r in results)
    return {"schema": "avdr.cross-domain-tools/1", "release": evidence.RELEASE,
            "scope": "Synthetic queries and local transparent scorers; no service availability, live model "
                     "quality, cost or latency measurements. Errors count in overall outcomes, not paired quality.",
            "manifest": {"fixture_sha256": evidence._fingerprint(fixture), "sources": fixture["sources"],
                         "candidate_k": TOP_K, "resampling": "paired task-cluster, equal task weight",
                         "seed": SEED, "draws": DRAWS, "confidence": "descriptive percentile, not a promotion gate"},
            "counts": {k: counts[k] for k in KINDS},
            "arms": summaries, "paired": paired_clusters(pairs), "rows": results}
