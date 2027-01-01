"""Independent small-universe enumeration and CLI checks for incomplete judgments."""
import copy
import itertools
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from decision_router import judgment_audit as judge


ROOT = Path(__file__).resolve().parents[1]


def task(labels, baseline=(), candidate=(), *, scope="closed", id="task-1"):
    return {
        "id": id,
        "scope": scope,
        "inventory": list(labels),
        "judgments": [{"tool": tool, "label": label} for tool, label in labels.items() if label is not None],
        "baseline": list(baseline),
        "candidate": list(candidate),
    }


def audit(row, k=3):
    return judge.audit({"tasks": [row]}, k=k)


def pair(low, high):
    return {"lower": low, "upper": high}


class JudgmentAuditTests(unittest.TestCase):
    def test_known_required_set_and_top_k(self):
        row = task({"tool-a": "necessary", "tool-b": "necessary", "tool-c": "relevant",
                    "tool-d": "irrelevant"},
                   ["tool-a", "tool-c", "tool-b"], ["tool-a", "tool-b", "tool-d"])
        report = audit(row, k=2)
        self.assertEqual(report["baseline"]["complete_task_rate_bounds"], pair(0, 0))
        self.assertEqual(report["candidate"]["complete_task_rate_bounds"], pair(1, 1))
        self.assertEqual(report["paired"]["completion_verdict"], "candidate_higher_for_all_completions")
        self.assertEqual(report["paired"]["relevance_precision_at_k_delta_bounds"], pair(0, 0))
        self.assertEqual(report["baseline"]["labels"], {
            "necessary": 1, "relevant": 1, "irrelevant": 0, "unjudged": 0,
        })

    def test_closed_missing_and_explicit_unknown_are_not_irrelevant(self):
        row = task({"a": "necessary", "b": None, "c": "unjudged", "d": "irrelevant"},
                   ["a", "b"], ["a", "c", "d"])
        result = audit(row)
        self.assertEqual(result["missing_judgment_records"], 1)
        self.assertEqual(result["unjudged_inventory_entries"], 2)
        self.assertEqual(result["baseline"]["judged"], 1)
        self.assertEqual(result["baseline"]["labels"]["irrelevant"], 0)
        self.assertEqual(result["baseline"]["labels"]["unjudged"], 1)
        self.assertEqual(result["candidate"]["labels"]["irrelevant"], 1)
        self.assertEqual(result["baseline"]["returned"], 2)
        self.assertEqual(result["baseline"]["empty_slots"], 1)
        self.assertEqual(result["baseline"]["judged_fraction_of_returned"], 0.5)
        self.assertEqual(result["baseline"]["complete_task_rate_bounds"], pair(0, 1))
        self.assertEqual(result["candidate"]["complete_task_rate_bounds"], pair(0, 1))
        self.assertEqual(result["paired"]["complete_task_rate_delta_bounds"], pair(-1, 1))
        self.assertEqual(result["paired"]["completion_verdict"], "undetermined")
        self.assertEqual(result["paired"]["relevance_precision_at_k_delta_bounds"], pair(-1/3, 1/3))

    def test_shared_unknowns_cancel_even_when_both_marginal_bounds_are_wide(self):
        row = task({"a": "necessary", "b": None, "c": "unjudged"}, ["a", "b"], ["b", "a"])
        for scope in ("closed", "open"):
            result = audit(dict(row, scope=scope))
            self.assertEqual(result["baseline"]["complete_task_rate_bounds"], pair(0, 1))
            self.assertEqual(result["candidate"]["complete_task_rate_bounds"], pair(0, 1))
            self.assertEqual(result["paired"]["complete_task_rate_delta_bounds"], pair(0, 0))
            self.assertEqual(result["paired"]["relevance_precision_at_k_delta_bounds"], pair(0, 0))
            self.assertEqual(result["paired"]["completion_verdict"], "equal_for_all_completions")
            self.assertEqual(result["task_diagnostics"][0]["possible_paired_completion_outcomes"],
                             ["both_complete", "both_incomplete"])

    def test_open_inventory_never_claims_certified_task_completeness(self):
        row = task({"a": "necessary", "b": "irrelevant"}, ["a"], ["a", "b"], scope="open")
        result = audit(row, k=2)
        self.assertEqual(result["baseline"]["complete_task_rate_bounds"], pair(0, 1))
        self.assertEqual(result["candidate"]["complete_task_rate_bounds"], pair(0, 1))
        self.assertEqual(result["paired"]["complete_task_rate_delta_bounds"], pair(0, 0))
        self.assertEqual(result["task_diagnostics"][0]["baseline"]["completion_status"], "uncertain")
        result = audit(dict(row, scope="closed"), k=2)
        self.assertEqual(result["baseline"]["complete_task_rate_bounds"], pair(1, 1))
        self.assertEqual(result["task_diagnostics"][0]["baseline"]["completion_status"],
                         "complete_under_declared_scope")

    def test_open_change_not_overclaimed_when_baseline_misses_a_known_need(self):
        row = task({"a": "necessary", "b": "relevant"}, ["b"], ["a", "b"], scope="open")
        result = audit(row, k=2)
        self.assertEqual(result["baseline"]["complete_task_rate_bounds"], pair(0, 0))
        self.assertEqual(result["candidate"]["complete_task_rate_bounds"], pair(0, 1))
        self.assertEqual(result["paired"]["complete_task_rate_delta_bounds"], pair(0, 1))
        self.assertEqual(result["paired"]["completion_verdict"], "undetermined")

    def test_empty_sets_and_rank_lists_remain_distinct(self):
        for scope, bounds in (("closed", pair(1, 1)), ("open", pair(0, 1))):
            result = audit(task({}, [], [], scope=scope))
            self.assertEqual(result["tasks_without_known_required_tools"], 1)
            self.assertEqual(result["baseline"]["known_required_complete_count"], 1)
            self.assertIsNone(result["baseline"]["judged_fraction_of_returned"])
            self.assertEqual(result["baseline"]["complete_task_rate_bounds"], bounds)
            self.assertEqual(result["baseline"]["relevance_precision_at_k_bounds"], pair(0, 0))
            self.assertEqual(result["baseline"]["empty_slots"], 3)

    def test_same_tool_labels_are_scoped_to_each_task(self):
        rows = [
            task({"a": None, "b": "necessary"}, ["a"], ["a", "b"], id="case-a"),
            task({"a": "irrelevant", "b": "necessary"}, ["a", "b"], ["a"], id="case-b"),
        ]
        result = judge.audit({"tasks": rows}, k=2)
        self.assertEqual(result["paired"]["complete_task_rate_delta_bounds"], pair(0, 0))
        self.assertEqual(result["baseline"]["complete_task_count_bounds"], pair(1, 1))
        self.assertEqual(result["candidate"]["complete_task_count_bounds"], pair(1, 1))
        self.assertEqual(result["inventory_entries_across_tasks"], 4)

    def test_closed_and_open_bounds_against_all_possible_label_completions(self):
        # Independently enumerate every missing label as necessary, relevant,
        # or irrelevant, and one representative outside required tool for
        # open inventories. This is an oracle for all possible tool sets.
        tools = ("a", "b", "c")
        subsets = [set(t for t, present in zip(tools, bits) if present)
                   for bits in itertools.product((False, True), repeat=len(tools))]
        cases = 0
        for closed in (True, False):
            scope = "closed" if closed else "open"
            for values in itertools.product(judge.LABELS, repeat=len(tools)):
                labels = dict(zip(tools, values))
                missing = [name for name, label in labels.items() if label == "unjudged"]
                completions = [dict(labels, **dict(zip(missing, values)))
                               for values in itertools.product(judge.LABELS[:-1], repeat=len(missing))]
                for a, b in itertools.product(subsets, repeat=2):
                    possible_scores = []
                    precision_deltas = []
                    for completion in completions:
                        needed = {name for name, label in completion.items() if label == "necessary"}
                        rele = {name for name, label in completion.items() if label in ("necessary", "relevant")}
                        for outside_needed in ((False,) if closed else (False, True)):
                            a_complete = int(needed <= a and not outside_needed)
                            b_complete = int(needed <= b and not outside_needed)
                            possible_scores.append((a_complete, b_complete))
                        precision_deltas.append((len(rele & b) - len(rele & a)) / 3)
                    result = audit(task(labels, sorted(a), sorted(b), scope=scope))
                    a_scores, b_scores = zip(*possible_scores)
                    delta = [b_score - a_score for a_score, b_score in possible_scores]
                    self.assertEqual(result["baseline"]["complete_task_rate_bounds"], pair(min(a_scores), max(a_scores)))
                    self.assertEqual(result["candidate"]["complete_task_rate_bounds"], pair(min(b_scores), max(b_scores)))
                    self.assertEqual(result["paired"]["complete_task_rate_delta_bounds"], pair(min(delta), max(delta)))
                    self.assertEqual(result["paired"]["relevance_precision_at_k_delta_bounds"],
                                     pair(min(precision_deltas), max(precision_deltas)))
                    expected_outcomes = { (1, 1): "both_complete", (1, 0): "baseline_only",
                                          (0, 1): "candidate_only", (0, 0): "both_incomplete" }
                    self.assertEqual(set(result["task_diagnostics"][0]["possible_paired_completion_outcomes"]),
                                     {expected_outcomes[scores] for scores in possible_scores})
                    cases += 1
        self.assertEqual(cases, 8192)

    def test_reject_malformed_rows_including_outside_rank_and_conflicting_labels(self):
        row = task({"a": "necessary", "b": "irrelevant"}, ["a"], ["a"])
        invalid = (
            dict(row, scope=None), dict(row, scope=["closed"]), dict(row, scope="unknown"),
            dict(row, inventory=["a", "a"]), dict(row, inventory=["a", 1]),
            dict(row, baseline=["a", "a"]), dict(row, candidate=["a", "not-in-inventory"]),
            dict(row, candidate=["a", 2]),
            dict(row, judgments=[{"tool": "a", "label": "necessary"}, {"tool": "a", "label": "irrelevant"}]),
            dict(row, judgments=[{"tool": "a", "label": "necessary"}, {"tool": "a", "label": "necessary"}]),
            dict(row, judgments=[{"tool": "absent", "label": "unjudged"}]),
            dict(row, judgments=[{"tool": "a", "label": None}]),
            dict(row, judgments=[{"tool": "a", "label": ["necessary"]}]),
            dict(row, judgments=[{"tool": "a", "label": "required"}]),
            dict(row, judgments=[{"tool": "a", "label": "necessary", "extra": "private"}]),
            dict(row, id="person@example.com"), dict(row, id="a/path"), dict(row, id="x" * 33),
            dict(row, id="ghp_" + "x" * 28), dict(row, private="must not pass"),
            {k: v for k, v in row.items() if k != "scope"},
        )
        for bad in invalid:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    audit(bad, k=1)
        for bad_k in (True, None, 0, 129, 2.0):
            with self.assertRaises(ValueError):
                audit(row, k=bad_k)
        for doc in ({"tasks": []}, {"tasks": [row, copy.deepcopy(row)]}, {"tasks": [row], "k": 2},
                    {"tasks": "not-list"}, [], {"tasks": [None]}):
            with self.assertRaises(ValueError):
                judge.audit(doc)
        # Unknown label is accepted only as explicit unjudged or a missing
        # judgment on a declared inventory tool, never an unlisted ranking.
        self.assertEqual(audit(dict(row, judgments=[]))["unjudged_inventory_entries"], 2)

    def test_cli_example_and_errors_do_not_echo_private_identifiers_or_paths(self):
        example = ROOT / "docs" / "examples" / "review" / "judgment.json"
        command = [sys.executable, "-m", "decision_router.judgment_audit"]
        completed = subprocess.run([*command, str(example), "--k", "3"], cwd=ROOT,
                                   capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual(result["schema"], "avdr.judgment-audit/1")
        self.assertEqual(result["paired"]["complete_task_rate_delta_bounds"], pair(0.5, 0.5))
        for source_id in ("tool-a", "task-1", "task-2"):
            self.assertNotIn(source_id, completed.stdout)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "private-filename.json")
            for raw in (
                '{"tasks": [{"id": "secret@example.org"}]}',
                '{"tasks": [],"tasks":[]}',
                '{"tasks": NaN}',
                '{"tasks": [{"id":"\ud800"}]}',
            ):
                path.write_bytes(raw.encode("utf-8", errors="surrogatepass"))
                bad = subprocess.run([*command, str(path)], cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(bad.returncode, 2)
                self.assertFalse(bad.stdout)
                self.assertNotIn(temp, bad.stderr)
                self.assertNotIn("secret@example.org", bad.stderr)

    def test_cli_size_cap(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp, "large.json")
            path.write_bytes(b" " * (judge.MAX_INPUT_BYTES + 1))
            completed = subprocess.run([sys.executable, "-m", "decision_router.judgment_audit", str(path)],
                                       cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(completed.returncode, 2)
            self.assertFalse(completed.stdout)
            self.assertNotIn(temp, completed.stderr)


if __name__ == "__main__":
    unittest.main()
