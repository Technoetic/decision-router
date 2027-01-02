"""v0.22.0: half of a surrogate pair in the settings file is read as U+FFFD, so the hook goes on working.

The real client runs in the routing tests. Only the network step is replaced: the failures came from encoding a
request, which a stand-in client would skip.
"""

import contextlib
import io
import json
import os
from pathlib import Path
import random
import re
import runpy
import unittest
from unittest.mock import patch

from decision_router import catalog, evaluate, evidence, providers, router
from tests.test_v0200_settings_keys import _every_setting
from tests.test_v0210_doctor_fixes import HALF, LocalCase, _tools


HOOK = Path(__file__).resolve().parents[1] / "hook.py"
FIND, WRITE = "find a tool to search orders", "write a greeting"
CLASSIFY = "classify <route-input>delivery question</route-input>"


def _repaired(value):
    """The same object with U+FFFD for every lone surrogate, worked out without the code under test."""
    if isinstance(value, str):
        return re.sub("[\ud800-\udfff]", "\ufffd", value)
    if isinstance(value, list):
        return [_repaired(item) for item in value]
    if isinstance(value, dict):
        return {_repaired(key): _repaired(item) for key, item in value.items()}
    return value


def _reply(payload):
    """A well-formed answer of the API to one request."""
    reply = {"model": payload["model"], "usage": {"prompt_tokens": 3, "total_tokens": 3}}
    if "input" in payload:
        rows = [{"index": n, "embedding": [1.0] * providers.DIMENSIONS} for n in range(len(payload["input"]))]
        return {**reply, "object": "list", "data": rows}
    if "documents" in payload:
        rows = [{"index": n, "relevance_score": 0.9 - n / 10} for n in range(len(payload["documents"]))]
        return {**reply, "object": "list", "data": rows}
    name, question = next(iter(payload["questions"].items()))
    first, *rest = question["criteria"]
    shares = {first: 0.95, **{key: 0.05 / len(rest) for key in rest}}
    return {**reply, "usage": {"input_tokens": 3, "output_tokens": 2},
            "answers": {name: {"type": "choice", "choice": first, "confidence": 0.95, "probabilities": shares}}}


class WholeTextTests(unittest.TestCase):
    def test_only_a_half_without_its_partner_is_replaced(self):
        cases = {
            r"\ud83d": "\ufffd", r"\ude00": "\ufffd", r"\uD83D": "\ufffd", r"\uDe0F": "\ufffd",
            r"\ud83d\ude00": "\U0001F600", r"\uD83D\uDe00": "\U0001F600",
            r"\ud83d\ud83d\ude00": "\ufffd\U0001F600", r"\ud83d\ude00\ude00": "\U0001F600\ufffd",
            r"\ude00\ud83d": "\ufffd\ufffd", r"\ud83dx\ude00": "\ufffdx\ufffd", r"\ud83d\n\ude00": "\ufffd\n\ufffd",
            # An escaped backslash starts no escape of its own.
            r"\\ud83d": r"\ud83d", r"\\\ud83d": "\\\ufffd", r"\\\\ud83d": r"\\ud83d", r"\ud83d\\ude00": "\ufffd" + r"\ude00",
            r"\u005cud83d": r"\ud83d", r"\"\ud83d": '"\ufffd',
            # The first and the last code point of each half, then the ones next to the range, and U+FFFD itself.
            r"\ud800\udbff\udc00\udfff": "\ufffd\U0010FC00\ufffd", r"\ud800\udc00\udbff\udfff": "\U00010000\U0010FFFF",
            r"\ud7ff\ue000\ufffd": "\ud7ff\ue000\ufffd", "주문 \U0001F600": "주문 \U0001F600", "": "",
        }
        for written, wanted in cases.items():
            with self.subTest(written=written):
                self.assertEqual(json.loads(catalog.whole_text(f'"{written}"')), wanted)
                self.assertEqual(json.loads(catalog.whole_text(f'{{"{written}": ["{written}"]}}')), {wanted: [wanted]})

    def test_it_equals_a_replacement_in_the_parsed_object(self):
        pieces = [r"\ud83d", r"\ude00", r"\uDBFF", r"\uDC00", r"\ud800", r"\udfff", r"\uDFFF", r"\ud83d\ude00", r"\\", r"\\u", r"\"", r"\/", r"\n", r"\u005c",
                  "ud83d", "d83d", r"\ufffd", r"\u00e9", r"\ud7ff", r"\ue000", "a", "8", "주", "\U0001F600", " "]
        rng = random.Random(220)
        broken = 0
        for _ in range(4000):
            words = ["".join(rng.choices(pieces, k=rng.randrange(9))) for _ in range(4)]
            text = '{"%s": ["%s", {"k": "%s"}], "z": "%s"}' % tuple(words)
            wanted = _repaired(json.loads(text))
            whole = json.loads(catalog.whole_text(text))
            self.assertEqual(whole, wanted, text)
            json.dumps(whole, ensure_ascii=False).encode("utf-8")
            broken += wanted != json.loads(text)
            if wanted == json.loads(text):
                self.assertEqual(catalog.whole_text(text), text)
        self.assertGreater(broken, 1000)
        self.assertLess(broken, 4000)

    def test_a_long_text_takes_no_time_worth_noticing(self):
        # Every pattern has a fixed length, so the time grows with the size of the file only.
        size = catalog.MAX_CONFIG_BYTES
        for piece in ("\\\\", "\\", r"\ud83d", r"\ud83", r"\ud83d\ud83d", "a"):
            with self.subTest(piece=piece):
                text = piece * (size // len(piece))
                started = providers.time.perf_counter()
                catalog.whole_text(text)
                self.assertLess(providers.time.perf_counter() - started, 1.0)


class ReadingTests(LocalCase):
    def test_both_readers_of_the_settings_file_repair_the_text(self):
        settings = {"catalog": _tools(description=HALF, schema={HALF: [HALF]}), "labels": {"orders": HALF, "other": "Else"}}
        self.write(settings)
        self.assertEqual(catalog.config(as_written=True), settings)
        self.assertEqual(catalog.config(), _repaired(settings))
        self.assertEqual(evidence.read_settings(self.config), _repaired(settings))

    def test_a_file_without_broken_text_reads_as_before(self):
        settings = {**_every_setting(), "note": "주문 \U0001F600 \\ud83d \ufffd"}
        for ascii_only in (True, False):
            for start in (b"", b"\xef\xbb\xbf"):
                with self.subTest(ascii_only=ascii_only, start=start):
                    self.config.write_bytes(start + json.dumps(settings, ensure_ascii=ascii_only).encode("utf-8"))
                    self.assertEqual(catalog.config(), settings)
                    self.assertEqual(catalog.config(as_written=True), settings)

    def test_a_file_that_was_invalid_stays_invalid(self):
        for data in (b'{"a": "\\ud83"}', b'{"a": "\\ud83d}', b'["\\ud83d"]', b'{"a": \\ud83d}', b'{"a": "\xed\xa0\xbd"}'):
            with self.subTest(data=data):
                self.config.write_bytes(data)
                for as_written in (True, False):
                    with self.assertRaises(ValueError) as caught:
                        catalog.config(as_written=as_written)
                    self.assertEqual(caught.exception.key, "configuration")

    def test_the_size_limit_looks_at_the_file(self):
        text = '{"_comment": "%s"}'
        text %= r"\ud83d" * ((catalog.MAX_CONFIG_BYTES - len(text) + 2) // 6)
        text += " " * (catalog.MAX_CONFIG_BYTES - len(text))
        self.config.write_bytes(text.encode("ascii"))
        self.assertEqual(set(catalog.config()["_comment"]), {"\ufffd"})
        self.config.write_bytes(text.encode("ascii") + b" ")
        with self.assertRaises(ValueError):
            catalog.config()


class RoutingTests(LocalCase):
    """Every request here goes through the real client."""

    def setUp(self):
        super().setUp()
        self.sent = []
        exchange = patch.object(providers, "_exchange", side_effect=self.exchange)
        exchange.start()
        self.addCleanup(exchange.stop)

    def exchange(self, origin, path, key, body, deadline):
        payload = json.loads(body.decode("utf-8"))
        self.sent.append(payload)
        return _reply(payload)

    def submit(self, prompt, settings, folder):
        """Route one prompt with a state folder of its own. Returns the outcome and the requests it sent."""
        self.write(settings)
        self.sent.clear()
        with patch.dict(os.environ, {"DR_STATE_DIR": str(self.root / folder)}):
            return router.route(prompt), list(self.sent)

    def test_the_answer_is_the_one_for_the_same_text_with_the_replacement_character(self):
        named = "which tool is orders.find for orders"
        other = [_tools()[0], {"name": "calendar.list", "description": "List events \ud83d"}]
        cases = {
            "description": ({"catalog": _tools(description=HALF)}, FIND), "examples": ({"catalog": _tools(examples=[HALF])}, FIND),
            "another tool": ({"catalog": other}, FIND), "named": ({"catalog": _tools(description=HALF)}, named),
            "second half": ({"catalog": _tools(description="\ude00 Find an order")}, FIND),
            "body": ({"catalog": _tools(body=HALF), "content_key_order": True}, FIND),
            "hybrid": ({"catalog": _tools(description=HALF, body=HALF), "hybrid_search": True}, FIND),
            "labels": ({"labels": {"orders": HALF, "other": "Else"}}, CLASSIFY),
        }
        for name, (settings, prompt) in cases.items():
            with self.subTest(case=name):
                outcome, sent = self.submit(prompt, settings, name + " broken")
                self.assertFalse(outcome.failed, outcome.message)
                self.assertTrue(sent)
                self.assertEqual((outcome, sent), self.submit(prompt, _repaired(settings), name + " repaired"))
                if name != "body":  # a body never leaves this machine
                    self.assertIn("\ufffd", json.dumps(sent, ensure_ascii=False))

    def test_the_vectors_of_repaired_text_are_kept(self):
        settings = {"catalog": _tools(description=HALF)}
        with patch.dict(os.environ, {"DR_STATE_DIR": str(self.state)}):
            self.assertEqual(self.doctor(settings)[2]["vector_index"], ("degraded", "missing_2_of_2_vectors"))
            self.assertFalse(router.route(FIND).failed)
            texts = [payload["input"] for payload in self.sent if "input" in payload]
            self.assertEqual(sum(len(batch) for batch in texts), 3)  # two tools and the prompt
            self.sent.clear()
            self.assertFalse(router.route("look for a tool to search orders").failed)
            self.assertEqual([len(payload["input"]) for payload in self.sent if "input" in payload], [1])
            _, report, checks, _ = self.doctor(settings)
            self.assertEqual(checks["vector_index"][0], "ok")
            self.assertEqual(checks["settings"], ("degraded", "broken_text=catalog"))

    def test_the_daily_cap_holds_with_the_digest_on(self):
        # Until v0.21.0 broken text in a field of the digest dropped every setting, so nothing stopped these requests.
        cases = {key: {key: {"title": HALF}} for key in catalog.SCHEMA_KEYS}
        cases["description"] = {"description": HALF}
        for name, changes in cases.items():
            with self.subTest(field=name):
                settings = {"catalog": _tools(**changes), "catalog_digest": True, "daily_call_cap": 1}
                sent = 0
                for prompt in (FIND, "look for a tool to search orders", "find a tool for events"):
                    outcome, calls = self.submit(prompt, settings, "cap " + name)
                    self.assertNotIn("Invalid local settings", outcome.message)
                    sent += len(calls)
                self.assertEqual(sent, 1)

    def test_the_digest_reports_changes_of_repaired_text_only(self):
        tail = "Catalog digest changed since last run."
        steps = [(HALF, False), (HALF, False), ("Find an order \ufffd", False), ("Find an order", True), (HALF, True)]
        for number, (description, warned) in enumerate(steps):
            with self.subTest(step=number):
                settings = {"catalog": _tools(description=description), "catalog_digest": True}
                outcome, _ = self.submit(WRITE, settings, "digest")
                self.assertFalse(outcome.failed, outcome.message)
                self.assertEqual(tail in outcome.message, warned)

    def test_other_errors_still_drop_every_setting(self):
        for wrong in ({"daily_call_cap": 0}, {"labels": {"one": HALF}}, {"catalog": "orders \ud83d"}):
            with self.subTest(wrong=wrong):
                outcome, _ = self.submit(WRITE, {"catalog": _tools(description=HALF), "catalog_digest": True, **wrong}, "wrong")
                self.assertTrue(outcome.message.startswith("Invalid local settings"), outcome.message)

    def test_doctor_names_the_same_setting_as_the_hook(self):
        # Both read the labels before the other settings, so with two wrong settings both name the labels.
        wrong = {"labels": 5, "rrf_k": 0}
        self.assertEqual(self.doctor(wrong)[2]["settings"], ("failed", "invalid:labels"))
        self.assertTrue(self.submit(WRITE, wrong, "two wrong")[0].message.startswith("Invalid local settings (labels: "))

    def test_a_digest_that_fails_for_another_reason_still_counts(self):
        # The hook computes the digest while it loads the settings, and drops all of them when that fails.
        settings = {"catalog": _tools(), "catalog_digest": True}
        with patch.object(catalog, "catalog_digest", side_effect=RecursionError):
            code, _, checks, _ = self.doctor(settings)
            self.assertEqual((code, checks["settings"]), (1, ("failed", "invalid:configuration")))
            self.assertTrue(self.submit(WRITE, settings, "digest fails")[0].message.startswith("Invalid local settings"))
            self.assertEqual(self.doctor({"catalog": _tools()})[2]["settings"], ("ok", "valid"))

    def test_two_settings_files_are_compared_by_the_repaired_text(self):
        def context(description):
            self.write({"catalog": _tools(description=description), "catalog_digest": True})
            return evaluate._routing_context(evidence.read_settings(self.config))

        same = evidence.compare_inputs(context(HALF), context("Find an order \ufffd"))["changed"]
        self.assertFalse(any(same.values()), same)
        self.assertTrue(evidence.compare_inputs(context(HALF), context("Find an order"))["changed"]["catalog_digest"])

    def test_a_real_run_of_the_hook_file_answers(self):
        settings = {"catalog": _tools(description=HALF), "catalog_digest": True, "ask_without_text": True}
        self.write(settings)
        event = {"hook_event_name": "UserPromptSubmit", "prompt": FIND, "session_id": "s", "cwd": str(self.root)}
        stdin, out = io.TextIOWrapper(io.BytesIO(json.dumps(event).encode("utf-8"))), io.TextIOWrapper(io.BytesIO())
        with patch("sys.stdin", stdin), contextlib.redirect_stdout(out), patch("sys.argv", [str(HOOK), "claude"]):
            runpy.run_path(str(HOOK), run_name="__main__")
        out.flush()
        text = out.buffer.getvalue().decode("utf-8")
        self.assertNotIn("internal error", text)
        self.assertIn("orders.find", text)


if __name__ == "__main__":
    unittest.main()
