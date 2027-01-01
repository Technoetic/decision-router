"""Opt-in compound coverage and serialized-byte budget regressions."""
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

from decision_router import catalog, catalog_audit as audit


def tool(name, service="alpha", **extra):
    return {"name": name, "description": "A reviewed example", "service": service, **extra}


def guarded(doc, **kwargs):
    return audit.plan(doc, preserve_task_coverage=True, **kwargs)


class CompoundCoverageTests(unittest.TestCase):
    def test_regression_130_tools_and_two_needed_together(self):
        items = ([tool(f"a{i:03}") for i in range(126)] +
                 [tool("z_lookup"), tool("z_verify"), tool("a_extra"), tool("a_other")])
        doc = {"catalog": items, "tasks": [{"needs": ["z_lookup", "z_verify"],
                                               "ranked": ["z_lookup", "z_verify"]}]}
        ordinary, _ = audit.plan(doc, k=2)
        self.assertEqual((ordinary["coverage"]["complete_before"],
                          ordinary["coverage"]["complete_after"]), (1, 0))
        self.assertNotIn("coverage_guard", ordinary)
        result, fragment = guarded(doc, k=2)
        self.assertEqual(len(fragment["catalog"]), 128)
        self.assertEqual(result["coverage"]["complete_after"], 1)
        self.assertEqual(result["coverage"]["complete_at_k"], 1)
        self.assertTrue(result["coverage_guard"]["no_regression"])
        self.assertEqual(result["coverage_guard"]["baseline_complete_tasks"], 1)
        self.assertEqual(result["coverage_guard"]["mandatory_tools"], 2)

    def test_preserve_each_baseline_task_not_only_count(self):
        # Baseline has two complete tasks. Dropping a task for a different
        # one could leave its aggregate score equal but must not pass.
        items = ([tool(f"a{i:03}") for i in range(124)] +
                 [tool("z1"), tool("z2"), tool("z3"), tool("z4"),
                  tool("a_new1"), tool("a_new2")])
        tasks = [{"needs": ["z1", "z2"]}, {"needs": ["z3", "z4"]},
                 {"needs": ["a_new1", "a_new2"]}]
        report, fragment = guarded({"catalog": items, "tasks": tasks})
        selected = set(catalog.entries(fragment))
        self.assertTrue({"z1", "z2", "z3", "z4", "a_new1", "a_new2"} <= selected)
        self.assertEqual(report["coverage"]["complete_after"], 3)
        self.assertEqual(report["coverage_guard"]["new_complete_tasks"], 1)
        self.assertEqual(report["coverage_guard"]["lost_baseline_task_positions"], [])

    def test_reservations_incompatible_and_strictly_filtered(self):
        items = [tool(f"a{i:03}") for i in range(129)]
        result, fragment = guarded({"catalog": items, "required": ["a128"],
                                    "tasks": [{"needs": [item["name"] for item in items[:128]]}]})
        self.assertIsNone(fragment)
        self.assertEqual(result["blocked"], "mandatory_slot_limit")
        self.assertFalse(result["coverage_guard"]["no_regression"])
        self.assertTrue(result["coverage_guard"]["mandatory_over_limit"])
        self.assertEqual(result["coverage_guard"]["lost_baseline_task_positions"], [1])

        for fixture, specs in [
            ({"catalog": [tool("present"), tool("other")], "required": ["absent"]}, None),
            ({"catalog": [tool("ambiguous"), tool("ambiguous", "beta"), tool("other")],
              "tasks": [{"needs": ["ambiguous"]}]}, None),
            ({"catalog": [tool("blocked", method="GET", path="/blocked"),
                          tool("ok", method="GET", path="/ok")],
              "tasks": [{"needs": ["blocked"]}]},
             {"alpha": {"paths": {"/blocked": {"get": {"responses": {"401": {}}}},
                                    "/ok": {"get": {"responses": {"200": {}}}}}}}),
        ]:
            result, fragment = guarded(fixture, specs=specs)
            self.assertIsNone(fragment)
            self.assertEqual(result["blocked"], "mandatory_unavailable")
            self.assertEqual(result["coverage_guard"]["unavailable_mandatory_tools"], 1)

    def test_unavailable_new_bundle_does_not_import_tools(self):
        result, fragment = guarded({"catalog": [tool("present")],
                                    "tasks": [{"needs": ["present", "missing"]}]})
        self.assertTrue(result["exportable"])
        self.assertEqual(set(catalog.entries(fragment)), {"present"})
        self.assertEqual(result["coverage"]["complete_after"], 0)

    def test_complete_bundle_greedy_and_service_balance(self):
        items = ([tool(f"a{i:03}") for i in range(128)] +
                 [tool("z1", "beta"), tool("z2", "beta"), tool("z3", "beta")])
        # Reserve 126 baseline tools. Two seats remain, so select entire
        # two-item new bundle before the larger three-item bundle.
        data = {"catalog": items,
                "tasks": [{"needs": [r["name"] for r in items[:126]]},
                          {"needs": ["z1", "z2", "z3"]},
                          {"needs": ["z2", "z3"]}]}
        result, fragment = guarded(data)
        self.assertTrue({"z2", "z3"} <= set(catalog.entries(fragment)))
        self.assertNotIn("z1", catalog.entries(fragment))
        self.assertEqual(result["coverage_guard"]["new_complete_tasks"], 1)
        # No bundle obligations: reuse deterministic service balancing.
        balanced, _ = guarded({"catalog": [tool(f"{s}{i}", s) for s in ("alpha", "beta")
                                                         for i in range(100)]})
        self.assertEqual(balanced["services"]["alpha"]["after"], 64)
        self.assertEqual(balanced["services"]["beta"]["after"], 64)

    def test_reordering_same_baseline_and_dependencies_preserves_selection(self):
        items = ([tool(f"a{i:03}") for i in range(128)] +
                 [tool("z1", "beta"), tool("z2", "beta"), tool("z3", "beta")])
        tasks = [{"needs": ["a001", "a002"]}, {"needs": ["z1", "z3"]},
                 {"needs": ["z2", "z3"]}]
        report, original = guarded({"catalog": items, "required": ["a123"], "tasks": tasks})
        rng = random.Random(71)
        for _ in range(10):
            prefix, suffix = items[:128], items[128:]
            rng.shuffle(prefix)
            rng.shuffle(suffix)
            reordered = [{"needs": t["needs"][::-1]} for t in tasks[::-1]]
            current, fragment = guarded({"catalog": prefix + suffix, "required": ["a123"],
                                         "tasks": reordered})
            self.assertEqual(original, fragment)
            self.assertEqual(report["coverage"], current["coverage"])
        # Crossing the original loader cutoff may legitimately change the baseline.
        moved, _ = guarded({"catalog": items[::-1], "tasks": tasks})
        self.assertNotEqual(moved["coverage_guard"]["baseline_complete_tasks"],
                            report["coverage_guard"]["baseline_complete_tasks"])

    def test_utf8_capacity_skip_and_exact_boundary(self):
        # Mixed Hangul, emoji and JSON escaping must be counted as serialized
        # UTF-8 bytes including commas, quotes, delimiters and final newline.
        large = [tool(f"a{i:02}", body="가" * 1400 + '😀"\\\n') for i in range(32)]
        # Enough large entries to exceed the byte limit, but only one mandatory.
        result, fragment = guarded({"catalog": large, "required": ["a00"]})
        self.assertTrue(result["exportable"])
        self.assertLess(len(fragment["catalog"]), len(large))
        self.assertEqual(result["fragment_bytes"], len(audit._encode(fragment)))
        self.assertLessEqual(result["fragment_bytes"], catalog.MAX_CONFIG_BYTES)
        self.assertGreater(len(audit._encode({"catalog": fragment["catalog"] +
                                [audit._fragment_row(next(r for r in large
                                 if r["name"] not in catalog.entries(fragment)))]})),
                           catalog.MAX_CONFIG_BYTES)

        # Construct exact cap and cap+1 using ASCII body after Hangul entries.
        base = [tool(f"b{i:02}", body="가" * 1300) for i in range(32)]
        last = tool("final", body="a")
        # Add as many of the large bodies as possible, leaving <4000 bytes.
        whole = [audit._fragment_row(r) for r in base]
        while len(audit._encode({"catalog": whole + [audit._fragment_row(last)]})) > catalog.MAX_CONFIG_BYTES:
            whole.pop()
            base.pop()
        raw = len(audit._encode({"catalog": whole + [audit._fragment_row(last)]}))
        extra = catalog.MAX_CONFIG_BYTES - raw
        # Adjust the tail using multiple rows if needed.
        if extra >= 4000:
            extra_row = tool("adjust", body="a" * 250)
            base.append(extra_row)
            raw = len(audit._encode({"catalog": [audit._fragment_row(r) for r in base + [last]]}))
            extra = catalog.MAX_CONFIG_BYTES - raw
        self.assertLess(extra + 1, catalog.MAX_BODY_LEN)
        last["body"] += "x" * extra
        items = base + [last]
        doc = {"catalog": items, "required": [r["name"] for r in items]}
        result, fragment = guarded(doc)
        self.assertEqual(result["fragment_bytes"], catalog.MAX_CONFIG_BYTES)
        self.assertEqual(len(audit._encode(fragment)), catalog.MAX_CONFIG_BYTES)
        last["body"] += "x"
        result, fragment = guarded(doc)
        self.assertIsNone(fragment)
        self.assertEqual(result["blocked"], "config_byte_limit")
        self.assertEqual(result["coverage_guard"]["mandatory_fragment_bytes"],
                         catalog.MAX_CONFIG_BYTES + 1)

    def test_cli_no_export_when_unavailable_and_old_default_unchanged(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp, "inventory.json")
            output = Path(temp, "catalog.json")
            items = [tool("foo"), tool("bar", "beta")]
            doc = {"catalog": items, "tasks": [{"needs": ["foo", "bar"]}]}
            source.write_text(json.dumps(doc), encoding="utf-8")
            cmd = [sys.executable, "-m", "decision_router.catalog_audit", str(source)]
            old = subprocess.run(cmd, text=True, capture_output=True, check=True)
            self.assertNotIn("coverage_guard", json.loads(old.stdout))
            completed = subprocess.run(cmd + ["--preserve-task-coverage", "--write-catalog", str(output)],
                                       text=True, capture_output=True, check=True)
            self.assertEqual(output.stat().st_size, json.loads(completed.stdout)["fragment_bytes"])
            self.assertNotIn("A reviewed example", completed.stdout)
            self.assertEqual(set(catalog.entries(json.loads(output.read_bytes()))), {"foo", "bar"})
            output.unlink()
            doc["required"] = ["missing"]
            source.write_text(json.dumps(doc), encoding="utf-8")
            blocked = subprocess.run(cmd + ["--preserve-task-coverage", "--write-catalog", str(output)],
                                     text=True, capture_output=True)
            self.assertEqual(blocked.returncode, 1)
            self.assertFalse(output.exists())
            self.assertEqual(json.loads(blocked.stdout)["blocked"], "mandatory_unavailable")

    def test_false_guard_values_and_duplicate_task_names_rejected(self):
        with self.assertRaises(ValueError):
            audit.plan({"catalog": [tool("foo")]}, preserve_task_coverage="true")
        with self.assertRaises(ValueError):
            guarded({"catalog": [tool("foo")], "tasks": [{"needs": ["foo", "foo"]}]})
