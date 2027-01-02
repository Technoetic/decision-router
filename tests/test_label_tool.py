"""The label-many tool: what it sends, what it keeps back, and that a stopped run goes on."""

import contextlib
import csv
import errno
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import _thread
import unicodedata
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent / "plugins/decision-router/skills/label-many/scripts"

from decision_router import bulk, providers  # noqa: E402  (the root package finds both in the skill folder)

spec = importlib.util.spec_from_file_location("label_tool", SCRIPTS / "label.py")
label = importlib.util.module_from_spec(spec)
spec.loader.exec_module(label)

JOB = {"question": "What does this customer message ask for?",
       "labels": {"배송": "Where the parcel is", "반품": "Sending an item back", "기타": "Anything else"}}
KEY = "fixture" + "-key-" + "value"
A, B = "1234", "5678"  # Numbers that look personal are put together when the tests run.
PHONE = f"010-{A}-{B}"


def refused(code="http_error", **more):
    return providers.ProviderError(code, "after_send", **more)


class Service:
    """Stands in for the HTTPS exchange: remembers each body and answers by a rule."""

    def __init__(self, rule=None, cost=0.01):
        self.bodies, self.paths, self.rule, self.cost, self.lock = [], [], rule, cost, threading.Lock()

    def __call__(self, host, path, key, body, deadline):
        item = json.loads(body)
        with self.lock:
            self.bodies.append(body.decode("utf-8"))
            self.paths.append((host, path))
            number = len(self.bodies)
        text, names = item["state"], list(item["questions"]["q"]["criteria"])
        found = self.rule(text, number, item["model"]) if self.rule else None
        if isinstance(found, Exception):
            raise found
        name, p = found or ("배송" if "배송" in text else "반품" if "반품" in text else "기타", 0.95)
        rest = (1 - p) / (len(names) - 1)
        return {"model": item["model"], "usage": {"input_tokens": 100, "output_tokens": 1, "cost": self.cost},
                "answers": {"q": {"type": "choice", "choice": name, "confidence": p,
                                  "probabilities": {n: p if n == name else rest for n in names}}}}

    def texts(self):
        return [json.loads(body)["state"] for body in self.bodies]


class Tool(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.at = Path(folder.name)
        (self.at / "job.json").write_text(json.dumps(JOB, ensure_ascii=False), encoding="utf-8")
        self.service = Service()
        for patcher in (mock.patch.object(providers, "_exchange", lambda *a: self.service(*a)),
                        mock.patch.dict(os.environ, {"BIZROUTER_API_KEY": KEY}),
                        mock.patch.object(bulk, "MAX_WAIT", 2)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def items(self, rows, name="items.csv", header=("id", "text")):
        with open(self.at / name, "w", encoding="utf-8", newline="") as file:
            csv.writer(file).writerows([header, *rows])
        return name

    def tool(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = label.main([str(self.at / a) if str(a).endswith((".csv", ".json", ".tsv", ".jsonl", ".txt", ".xlsx")) else str(a)
                               for a in args])
        return code, out.getvalue() + err.getvalue()

    def run_all(self, *more, items="items.csv", out="out.csv"):
        return self.tool("run", items, "--job", "job.json", "--out", out, "--send", *more)

    def sheet(self, name="out.csv"):
        with open(self.at / name, encoding="utf-8-sig", newline="") as file:
            return list(csv.DictReader(file))

    def write(self, name, text, encoding="utf-8"):
        (self.at / name).write_bytes(text.encode(encoding, "replace"))
        return name

    def copy_as_excel(self, name, change, encoding="cp949"):
        """Save the output file the way Excel does, after change(rows), under another name. Row 0 holds the column names."""
        rows = list(csv.reader(io.StringIO((self.at / "out.csv").read_text(encoding="utf-8-sig"), newline="")))
        change(rows)
        text = io.StringIO(newline="")
        csv.writer(text).writerows(rows)
        return self.write(name, text.getvalue(), encoding)


class Sending(Tool):
    def test_nothing_leaves_without_send(self):
        self.items([["1", "배송 언제 와요"], ["2", "반품할래요"]])
        with mock.patch("http.client.HTTPSConnection", side_effect=AssertionError("a connection was opened")):
            code, said = self.tool("check", "items.csv", "--job", "job.json")
            self.assertEqual(code, 0)
            self.assertIn("Nothing was sent now.", said)
            code, said = self.tool("run", "items.csv", "--job", "job.json", "--out", "out.csv")
        self.assertEqual(code, 2)
        self.assertIn("Add --send to send 2 texts", said)
        self.assertEqual(self.service.bodies, [])
        self.assertEqual(sorted(p.name for p in self.at.iterdir()), ["items.csv", "job.json"])

    def test_only_the_text_the_question_and_the_labels_are_sent(self):
        self.items([["cust-77", "배송 언제 와요", "secret-note-of-the-shop"]], header=("id", "text", "memo"))
        self.assertEqual(self.run_all()[0], 0)
        sent = json.loads(self.service.bodies[0])
        self.assertEqual(sent, {"model": bulk.MODEL, "state": "배송 언제 와요", "questions": {
            "q": {"type": "choice", "instructions": JOB["question"] + bulk.NOTE, "criteria": JOB["labels"]}}})
        self.assertEqual(self.service.paths, [("api.bizrouter.ai", "/v1/decisions")])

    def test_rows_columns_and_marks(self):
        self.service.rule = lambda text, n, model: ("반품", 0.6) if "바꿔" in text else None
        self.items([["a", "배송 언제 와요", "x"], ["b", "바꿔 주세요", "y"], ["c", "배송 언제 와요", "z"]],
                   header=("id", "text", "label"))
        code, said = self.run_all()
        self.assertEqual(code, 0)
        rows = self.sheet()
        self.assertEqual(list(rows[0]), ["id", "text", "label", "new_label", "sure", "probability", "second_label", "status"])
        self.assertEqual([(r["label"], r["new_label"], r["sure"]) for r in rows],
                         [("x", "배송", "yes"), ("y", "반품", "no"), ("z", "배송", "yes")])
        self.assertEqual(len(self.service.bodies), 2)  # The same text is asked and paid once.
        self.assertIn("sure (probability 0.9 or more): 2; unsure: 1", said)
        self.assertIn("0.02 won", said)
        self.assertTrue((self.at / "out.csv").read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_sure_can_be_changed_without_asking_again(self):
        self.service.rule = lambda text, n, model: ("기타", 0.85)
        self.items([["1", "안녕하세요"]])
        self.run_all()
        self.assertEqual(self.sheet()[0]["sure"], "no")
        self.assertEqual(self.run_all("--sure", "0.8")[0], 0)
        self.assertEqual((self.sheet()[0]["sure"], len(self.service.bodies)), ("yes", 1))

    def test_masking_can_be_turned_on_later(self):
        self.items([["1", "배송 언제 와요"], ["2", f"반품 문의는 {PHONE} 로"]])
        self.assertIn("1 answered, 1 held back", self.run_all()[1])
        code, said = self.run_all("--mask")
        self.assertEqual(code, 0, said)
        self.assertEqual(self.service.texts(), ["배송 언제 와요", "반품 문의는 <PHONE> 로"])
        code, said = self.run_all()
        self.assertEqual((code, len(self.service.bodies)), (1, 2))
        self.assertIn("Nothing was sent. out.csv belongs to a run with --mask. Add --mask again.", said)
        self.assertEqual(self.run_all("--mask")[0], 0)
        self.assertEqual(([r["status"] for r in self.sheet()], len(self.service.bodies)), (["ok", "ok"], 2))

    def test_what_was_masked_is_not_printed_either(self):
        self.service.rule = lambda text, n, model: ("배송", 0.6)
        self.items([[str(n), f"배송 전화 {PHONE} 로 {n}"] for n in range(40)])
        for more in (("--limit", "2"), ()):  # A first look shows its rows, a long run the least sure ones.
            said = self.run_all("--mask", *more)[1]
            self.assertIn("배송 전화 <PHONE> 로", said)
            self.assertNotIn(A, said)
        said = self.tool("unsure", "out.csv")[1]
        self.assertIn("배송 전화 <PHONE> 로", said)
        self.assertNotIn(A, said)

    def test_known_labels_are_compared_and_never_sent(self):
        self.items([["1", "배송 언제 와요", "배송"], ["2", "반품할래요", "기타"], ["3", "안녕하세요", ""]], header=("id", "text", "right"))
        said = self.run_all("--known", "right")[1]
        self.assertIn("against column right: 1 of 2 the same (50.0 %); of the 2 sure rows 1 (50.0 %)", said)
        self.assertIn("row 2: 기타 in the file, 반품 (0.950) here", said)
        self.assertNotIn("right", "".join(self.service.bodies))

    def test_labels_are_the_same_in_every_way_of_writing_them(self):
        def apart(text):
            return unicodedata.normalize("NFD", text)
        self.assertNotEqual(apart("배송"), "배송")
        self.items([["1", "배송 언제 와요", apart("배송")], ["2", "안녕하세요", ""]], header=("id", "text", "right"))
        self.assertIn("against column right: 1 of 1 the same", self.run_all("--known", "right")[1])
        self.assertEqual(self.tool("fix", "out.csv", "2=" + apart("반품"))[0], 0)
        self.items([["1", apart("기타")]], "fixes.csv", ("id", "label"))
        self.assertEqual(self.tool("fix", "out.csv", "--file", "fixes.csv")[0], 0)
        self.assertEqual([r["label"] for r in self.sheet()], ["기타", "반품"])

    def test_the_key_is_trimmed_and_never_shown(self):
        self.items([["1", "배송 언제 와요"]])
        seen = []
        rule = self.service
        with mock.patch.dict(os.environ, {"BIZROUTER_API_KEY": f" {KEY}\n"}), \
                mock.patch.object(providers, "_exchange", lambda host, path, key, body, end: seen.append(key) or rule(host, path, key, body, end)):
            code, said = self.run_all()
        self.assertEqual((code, seen), (0, [KEY]))
        self.assertNotIn(KEY, said + "".join(p.read_text(encoding="utf-8-sig") for p in self.at.iterdir()))

    def test_without_a_key_it_says_what_to_do_and_leaves_no_file(self):
        self.items([["1", "배송 언제 와요"]])
        for value, words in (("", "BIZROUTER_API_KEY is not set. Create a key"), ("a b", "holds characters that no key has")):
            with self.subTest(value), mock.patch.dict(os.environ, {"BIZROUTER_API_KEY": value}):
                code, said = self.run_all()
                self.assertEqual(code, 1)
                self.assertIn(words, said)
        self.assertEqual(sorted(p.name for p in self.at.iterdir()), ["items.csv", "job.json"])


class Stopping(Tool):
    def many(self, n=60):
        self.items([[str(i), f"배송 문의 {'가나다라마바사아자차'[i % 10]}{'하히후헤호'[i // 10 % 5]} {'x' * (i // 50 + 1)}"] for i in range(n)])
        return n

    def test_a_stopped_run_goes_on_and_pays_nothing_twice(self):
        n = self.many()
        self.service.rule = lambda text, number, model: providers.ProviderError("payment_required", "after_send") if number > 20 else None
        code, said = self.run_all("--workers", "4")
        self.assertEqual(code, 2)
        self.assertIn("no credit left", said)
        self.assertLessEqual(len(self.service.bodies), 20 + 4)
        rows = self.sheet()
        self.assertEqual((len(rows), sum(r["status"] == "ok" for r in rows), sum(r["status"] == "waiting" for r in rows)), (n, 20, n - 20))
        # A run that is cut off in the middle of a line leaves half a line.
        with open(self.at / "out.csv.answers.jsonl", "a", encoding="utf-8") as file:
            file.write('{"key": "abc", "lab')
        answered = set(self.service.texts()[:20])
        self.service = Service()
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual(len(self.service.bodies), n - 20)
        self.assertFalse(answered & set(self.service.texts()))
        self.assertEqual({r["status"] for r in self.sheet()}, {"ok"})

    def test_a_stop_by_hand_keeps_the_answers_on_their_way(self):
        for turn in range(4):
            with self.subTest(turn):
                self.many()

                def rule(text, number, model):
                    if number == 9:
                        _thread.interrupt_main()
                    time.sleep(0.3)
                self.service = Service(rule)
                code, said = self.run_all("--workers", "4", out=f"out{turn}.csv")
                self.assertEqual(code, 2)
                self.assertIn("stopped early: Stopped by hand.", said)
                self.assertLess(len(self.service.bodies), 20)
                self.assertEqual(sum(r["status"] == "ok" for r in self.sheet(f"out{turn}.csv")), len(self.service.bodies))

    def test_a_mistyped_option_ends_with_1_like_a_wrong_file(self):
        self.items([["1", "배송 언제 와요"]])
        for more in (("--sure", "90"), ("--sned",)):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as end:
                self.run_all(*more)
            self.assertEqual(end.exception.code, 1)
        self.assertEqual(self.service.bodies, [])

    def test_a_bad_key_stops_at_once(self):
        self.many()
        self.service.rule = lambda *a: providers.ProviderError("authentication", "after_send")
        code, said = self.run_all("--workers", "3")
        self.assertEqual(code, 2)
        self.assertLessEqual(len(self.service.bodies), 3)
        self.assertIn("did not accept the key", said)

    def test_a_short_wait_is_kept_and_a_long_one_ends_the_run(self):
        self.items([["1", "배송 언제 와요"]])
        self.service.rule = lambda text, n, model: providers.ProviderError("rate_limit", "after_send", retry_after=1) if n == 1 else None
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual(len(self.service.bodies), 2)
        self.service = Service(lambda *a: providers.ProviderError("rate_limit", "after_send", retry_after=3600))
        code, said = self.run_all(out="late.csv")
        self.assertEqual((code, len(self.service.bodies)), (2, 1))
        self.assertIn("asks to wait 3600 seconds", said)
        self.assertEqual(self.sheet("late.csv")[0]["status"], "waiting")

    def test_too_many_requests_cost_a_text_no_try(self):
        self.items([["1", "배송 언제 와요"]])
        at = []
        self.service.rule = lambda text, n, model: at.append(time.monotonic()) or (refused("rate_limit") if n <= 6 else None)
        with mock.patch.multiple(bulk, FIRST_WAIT=0.02, LAST_WAIT=0.08):
            code, said = self.run_all()
        self.assertEqual((code, len(at)), (0, 7), said)
        self.assertEqual({json.loads(body)["model"] for body in self.service.bodies}, {bulk.MODEL})
        for before, after, wait in zip(at, at[1:], (0.02, 0.04, 0.08, 0.08, 0.08, 0.08)):
            self.assertGreaterEqual(after - before, wait - 0.016)  # A clock of Windows may be one tick behind.

    def test_a_burst_of_too_many_requests_keeps_the_model(self):
        self.many(24)
        for name, wait in (("says-one-second", 1), ("says-nothing", None)):
            with self.subTest(name), mock.patch.object(bulk, "FIRST_WAIT", 0.05):
                together, start = threading.Barrier(12), time.monotonic()
                self.service = Service(
                    lambda text, n, model: (together.wait(20), refused("rate_limit", retry_after=wait))[1] if n <= 12 else None)
                code, said = self.run_all("--workers", "12", out=name + ".csv")
                self.assertEqual(code, 0, said)
                self.assertEqual({json.loads(body)["model"] for body in self.service.bodies}, {bulk.MODEL})
                self.assertEqual(len(self.service.bodies), 24 + 12)
                self.assertLess(time.monotonic() - start, 15)  # Twelve answers at once make one wait, not twelve doublings.

    def test_nothing_but_too_many_requests_ends_the_run(self):
        n = self.many()
        for name, wait in (("says-nothing", None), ("says-one-second", 1)):
            with self.subTest(name), mock.patch.multiple(bulk, FIRST_WAIT=0.01, LAST_WAIT=0.05, ONLY_429=0.5):
                self.service = Service(lambda *a: refused("rate_limit", retry_after=wait))
                code, said = self.run_all(out=name + ".csv")
                self.assertEqual(code, 2)
                self.assertIn("nothing but 429", said)
                self.assertIn(f"{n} rows: 0 answered, {n} not asked yet", said)
                self.assertLess(len(self.service.bodies), 12 * 20)

    def test_answers_in_between_keep_a_slow_run_going(self):
        self.many(10)
        self.service.rule = lambda text, n, model: refused("rate_limit") if n % 2 else None
        with mock.patch.multiple(bulk, FIRST_WAIT=0.04, LAST_WAIT=0.04, ONLY_429=0.2):  # The waits add up to 0.4 seconds.
            code, said = self.run_all("--workers", "1")
        self.assertEqual((code, len(self.service.bodies)), (0, 20), said)

    def test_a_model_that_never_answers_is_replaced(self):
        self.many(12)
        self.service.rule = lambda text, n, model: providers.ProviderError("http_error", "after_send") if model == bulk.MODEL else None
        with mock.patch.object(bulk, "PAUSE", 0):
            code, said = self.run_all("--workers", "2")
        self.assertEqual(code, 0, said)
        self.assertIn(f"{bulk.FALLBACK} 12", said)
        self.assertLess(sum(json.loads(b)["model"] == bulk.MODEL for b in self.service.bodies), 12)

    def test_calls_on_their_way_do_not_count_against_the_other_model(self):
        n = self.many(40)
        together = threading.Barrier(32)
        self.service.rule = lambda text, number, model: (
            (number <= 32 and together.wait(20), refused())[1] if model == bulk.MODEL else None)
        with mock.patch.object(bulk, "PAUSE", 0.2):  # Time enough for all 32 to come back before the first is asked again.
            code, said = self.run_all("--workers", "32")
        self.assertEqual(code, 0, said)
        self.assertIn(f"{bulk.FALLBACK} {n}", said)

    def test_answers_that_cannot_be_used_are_not_called_silence(self):
        self.many()
        self.service.rule = lambda *a: refused("malformed_response")
        with mock.patch.object(bulk, "PAUSE", 0):
            code, said = self.run_all("--workers", "4")
        self.assertEqual(code, 2)
        self.assertIn("gave no usable answer to 15 calls in a row (malformed_response)", said)
        self.assertRegex(said, r"\ncalls: \d+ in \d+ s\n")
        self.assertNotIn("did not answer", said)

    def test_without_a_connection_the_run_ends_soon(self):
        self.many()
        self.service.rule = lambda *a: providers.ProviderError("transport", "before_send")
        with mock.patch.object(bulk, "PAUSE", 0):
            code, said = self.run_all("--workers", "4")
        self.assertEqual(code, 2)
        both = bulk.GIVE_UP_AT_ONCE + bulk.SILENT_AT_ONCE  # The count starts again with the other model.
        self.assertTrue(both <= len(self.service.bodies) <= both + 4, len(self.service.bodies))
        self.assertIn("did not answer 15 calls in a row (transport). Check the connection", said)
        self.assertLessEqual({r["status"] for r in self.sheet()}, {"waiting", "failed: transport"})

    def test_a_row_that_fails_is_named_and_asked_again_next_time(self):
        self.items([["1", "배송 언제 와요"], ["2", "반품할래요"]])
        self.service.rule = lambda text, n, model: providers.ProviderError("malformed_response", "after_send") if "반품" in text else None
        with mock.patch.object(bulk, "PAUSE", 0):
            code, said = self.run_all()
        self.assertEqual(code, 2)
        self.assertEqual([r["status"] for r in self.sheet()], ["ok", "failed: malformed_response"])
        self.service = Service()
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual(self.service.texts(), ["반품할래요"])

    def test_the_cost_limit(self):
        self.many()
        self.service.cost = 1.0
        code, said = self.run_all("--max-cost", "10", "--workers", "4")
        self.assertEqual(code, 2)
        self.assertTrue(10 <= len(self.service.bodies) <= 13, len(self.service.bodies))
        self.assertIn("cost limit of 10 won", said)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            label.main(["run", "--help"])
        self.assertIn("stop when the service has charged this much in this run", " ".join(out.getvalue().split()))

    def test_a_cost_limit_that_cannot_be_kept_ends_the_run(self):
        self.many()
        self.service.cost = None
        code, said = self.run_all("--max-cost", "10", "--workers", "1")
        self.assertEqual((code, len(self.service.bodies)), (2, 1))
        self.assertIn("without its cost", said)
        self.assertEqual(self.run_all("--workers", "4")[0], 0)  # The answer that came is kept, and no limit needs no cost.
        self.assertEqual(len(self.service.bodies), 60)

    def test_limit_asks_the_first_rows_only(self):
        self.many()
        self.assertEqual(self.run_all("--limit", "7")[0], 0)  # It did what it was told.
        self.assertEqual(len(self.service.bodies), 7)
        self.assertEqual([r["status"] for r in self.sheet()][:8], ["ok"] * 7 + ["waiting"])
        self.service.rule = lambda *a: providers.ProviderError("payment_required", "after_send")
        self.assertEqual(self.run_all("--limit", "7")[0], 2)

    def test_a_first_try_is_shown_row_by_row_and_a_long_run_shows_the_least_sure(self):
        self.many()
        self.service.rule = lambda text, n, model: ("배송", 0.6) if "가하" in text else None
        said = self.run_all("--limit", "3")[1]
        self.assertIn("asked now:\n  0\t배송 0.600, else 반품\t배송 문의 가하 x\n  1\t배송 0.950", said)
        self.assertNotIn("  3\t", said)
        said = self.run_all()[1]
        self.assertIn("least sure (`unsure` shows more):\n  0\t배송 0.600", said)
        self.assertEqual(said.count("\t") // 2, 5)

    def test_a_fault_of_the_program_is_not_a_finished_run(self):
        self.many(5)
        self.service.rule = lambda *a: ZeroDivisionError("x")
        code, said = self.run_all()
        self.assertEqual(code, 2)
        self.assertIn("Internal error (ZeroDivisionError)", said)


class Files(Tool):
    def test_another_job_or_a_changed_or_foreign_file_is_left_alone(self):
        self.items([["1", "배송 언제 와요"]])
        self.run_all()
        before, calls = (self.at / "out.csv").read_bytes(), len(self.service.bodies)
        (self.at / "other.json").write_text(json.dumps({**JOB, "question": "Another question?"}), encoding="utf-8")
        for args, words in ((("run", "items.csv", "--job", "other.json", "--out", "out.csv", "--send"), "another question"),
                            (("run", "items.csv", "--job", "job.json", "--out", "items.csv", "--send"), "another file than ITEMS")):
            code, said = self.tool(*args)
            self.assertEqual(code, 1, said)
            self.assertIn(words, said)
        self.assertEqual((self.at / "out.csv").read_bytes(), before)
        (self.at / "out.csv").write_bytes(before + b"9,by hand,,,,,\r\n")
        for args in (("run", "items.csv", "--job", "job.json", "--out", "out.csv", "--send"), ("fix", "out.csv", "1=기타")):
            code, said = self.tool(*args)
            self.assertEqual(code, 1)
            self.assertIn("out.csv was changed after it was written, for example in Excel. Rename it and give the same `run` command", said)
            self.assertIn("`fix out.csv --file RENAMED.csv`", said)
        (self.at / "mine.csv").write_text("id,label\n1,x\n", encoding="utf-8")
        code, said = self.run_all(out="mine.csv")
        self.assertEqual(code, 1)
        self.assertIn("was not written by this program", said)
        self.assertEqual(len(self.service.bodies), calls)

    def test_unsure_and_fix(self):
        odds = {"하나": 0.55, "둘": 0.85, "셋": 0.99}
        self.service.rule = lambda text, n, model: ("기타", odds[text])
        self.items([["1", "셋"], ["2", "둘"], ["3", "하나"], ["4", "제 번호는 010-" + "1234-5678"]])
        self.run_all()
        said = self.tool("unsure", "out.csv")[1].splitlines()
        self.assertEqual([line.split("\t")[0].strip() for line in said], ["unsure: 2", "3", "2", "held back: 1", "4"])
        self.assertNotIn("1234", "".join(said))
        before = (self.at / "out.csv").read_bytes()
        for bad in ("9=기타", "3=없는 이름", "3"):
            self.assertEqual(self.tool("fix", "out.csv", "2=배송", bad)[0], 1)
            self.assertEqual((self.at / "out.csv").read_bytes(), before)
        self.assertEqual(self.tool("fix", "out.csv", "3=배송", "4=반품")[0], 0)
        self.assertEqual([(r["label"], r["sure"], r["status"]) for r in self.sheet()][2:],
                         [("배송", "yes", "corrected"), ("반품", "yes", "corrected")])
        self.assertEqual(self.run_all()[0], 0)  # Writing the file anew keeps what a person put in.
        self.assertEqual([r["label"] for r in self.sheet()], ["기타", "기타", "배송", "반품"])
        self.items([["2", "배송"]], "fixes.csv", ("id", "label"))
        self.assertEqual(self.tool("fix", "out.csv", "--file", "fixes.csv")[0], 0)
        self.assertEqual(self.sheet()[1]["label"], "배송")

    def test_a_file_that_cannot_be_written_is_named_and_the_answers_stay(self):
        self.items([["1", "배송 언제 와요"]])
        code, said = self.run_all(out="no-such-folder/out.csv")
        self.assertEqual((code, self.service.bodies), (1, []))
        self.assertIn("Nothing was sent. Cannot write", said)
        with mock.patch.object(bulk.os, "replace", side_effect=PermissionError(13, "in use")):
            code, said = self.run_all()
        self.assertEqual((code, len(self.service.bodies)), (2, 1))
        self.assertIn("Is it open in another program?", said)
        self.assertNotIn("Nothing was sent", said)
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual((len(self.service.bodies), self.sheet()[0]["label"]), (1, "배송"))

    def test_the_numbers_of_run_and_unsure_agree(self):
        self.service.rule = lambda text, n, model: ("기타", 0.6) if "음" in text else refused("malformed_response") if "x" in text else None
        self.items([[str(n), f"{text} {n}"] for n, text in enumerate(["음"] * 12 + ["배송"] * 5 + [PHONE] * 3 + ["x"])])
        with mock.patch.object(bulk, "PAUSE", 0):
            said = self.run_all()[1]
        self.assertIn("21 rows: 17 answered, 3 held back, 1 failed", said)
        self.assertIn("unsure: 12", said)
        listed = self.tool("unsure", "out.csv")[1].splitlines()
        self.assertEqual([line for line in listed if not line.startswith("  ")], ["unsure: 12 (10 shown)", "held back: 3", "failed: 1"])
        self.assertEqual(len(listed), 3 + 10 + 3 + 1)
        self.assertEqual(self.tool("fix", "out.csv", "17=기타")[0], 0)
        with mock.patch.object(bulk, "PAUSE", 0):
            said = self.run_all()[1]
        self.assertIn("17 answered, 1 corrected by hand, 2 held back, 1 failed", said)
        self.assertIn("held back: 2 (personal data: phone", said)
        self.assertIn("held back: 2", self.tool("unsure", "out.csv")[1])

    def test_the_answers_file_holds_no_text(self):
        self.items([["1", "배송 언제 와요"]])
        self.run_all()
        self.tool("fix", "out.csv", "1=기타")
        self.assertNotIn("언제", (self.at / "out.csv.answers.jsonl").read_text(encoding="utf-8"))

    def test_blank_rows_are_left_out_and_counted(self):
        self.write("a.csv", "번호,text\n101,배송 언제 와요\n,\n\n102,반품할래요\n ,  \n")
        self.write("b.txt", "배송 언제 와요\n\n반품할래요\r\n  \n\n")
        self.write("c.jsonl", '{"text": "배송 언제 와요"}\n\n{"text": "반품할래요"}\n{}\n{"text": null}\n')
        self.write("d.csv", "text\n배송 언제 와요\n")
        for name, count, names in (("a.csv", 3, ["101", "102"]), ("b.txt", 3, ["1", "2"]), ("c.jsonl", 3, ["1", "2"]), ("d.csv", 0, ["1"])):
            with self.subTest(name):
                for said in (self.tool("check", name, "--job", "job.json")[1], self.run_all(items=name, out="out-" + name[0] + ".csv")[1]):
                    self.assertEqual(f"{count} blank rows left out" in said, count > 0, said)
                    self.assertIn(f"{len(names)} rows", said)
                self.assertEqual([next(iter(r.values())) for r in self.sheet("out-" + name[0] + ".csv")], names)

    def test_a_name_column_that_names_no_row_is_mentioned(self):
        self.items([["1", "배송 언제 와요"], ["1", "반품할래요"]], "twice.csv")
        self.items([["1", "배송 언제 와요"], ["", "반품할래요"]], "empty.csv", ("row", "text"))
        self.items([["1", "배송 언제 와요"], ["2", "반품할래요"]], "good.csv")
        for name, words in (("twice.csv", "column id has empty or repeated values, so the rows are named by their number, in column row"),
                            ("empty.csv", "column row has empty or repeated values, so the rows are named by their number, in column new"),
                            ("good.csv", None)):
            for said in (self.tool("check", name, "--job", "job.json")[1], self.run_all(items=name, out="out-" + name)[1]):
                with self.subTest(name):
                    self.assertEqual("repeated values" in said, words is not None, said)
                    self.assertIn(words or "", said)

    def test_a_column_that_could_name_the_rows_is_mentioned(self):
        self.items([["3", "배송 언제 와요", "a"], ["1", "반품할래요", "a"]], header=("접수번호", "문의", "채널"))
        said = self.tool("check", "items.csv", "--job", "job.json")[1]
        self.assertIn("rows named by column row\nTo name the rows by column 접수번호 instead, add --id-column 접수번호\n", said)
        self.assertNotIn("To name", self.tool("check", "items.csv", "--job", "job.json", "--id-column", "접수번호")[1])
        self.items([["a", "배송 언제 와요"], ["a", "반품할래요"]], header=("채널", "문의"))
        self.assertNotIn("To name", self.tool("check", "items.csv", "--job", "job.json")[1])

    def test_an_empty_value_of_json_is_an_empty_text(self):
        self.write("a.jsonl", '{"id": 1, "text": null}\n{"id": 2, "text": "배송 언제 와요"}\n')
        self.assertEqual(self.run_all(items="a.jsonl")[0], 0)
        self.assertEqual(([r["status"] for r in self.sheet()], self.service.texts()), (["held: empty", "ok"], ["배송 언제 와요"]))

    def test_long_cells_and_names_with_blanks(self):
        self.items([[" 1", "가" * 200_000], ["2 ", "배송 언제 와요"]])
        self.assertEqual(self.run_all()[0], 0)
        self.assertIn("held: longer than", self.tool("unsure", "out.csv")[1])
        self.assertEqual(self.tool("fix", "out.csv", "1=기타", " 2=반품")[0], 0)
        self.assertEqual([(r["id"], r["label"]) for r in self.sheet()], [(" 1", "기타"), ("2 ", "반품")])
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual([r["label"] for r in self.sheet()], ["기타", "반품"])

    def test_a_column_that_comes_later_is_not_overwritten(self):
        self.items([["1", "배송 언제 와요"], ["2", "반품할래요"]])
        self.run_all()
        self.items([["1", "배송 언제 와요", "KEEP"], ["2", "반품할래요", "THIS"]], header=("id", "text", "label"))
        self.assertEqual(self.run_all()[0], 0)
        with open(self.at / "out.csv", encoding="utf-8-sig", newline="") as file:
            self.assertEqual(next(csv.reader(file)), ["id", "text", "label", "new_label", "sure", "probability", "second_label", "status"])
        self.assertEqual([(r["label"], r["new_label"]) for r in self.sheet()], [("KEEP", "배송"), ("THIS", "반품")])
        self.assertEqual(self.tool("fix", "out.csv", "2=기타")[0], 0)
        self.assertEqual([(r["label"], r["new_label"]) for r in self.sheet()], [("KEEP", "배송"), ("THIS", "기타")])
        self.items([["1", "배송 언제 와요"], ["2", "반품할래요"]])  # And away again.
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual([(r["label"], r["status"]) for r in self.sheet()], [("배송", "ok"), ("기타", "corrected")])
        self.assertEqual(len(self.service.bodies), 2)

    def test_a_file_that_does_not_fit_the_last_run_is_said_in_words(self):
        unfinished = "The run that writes out.csv has not finished. Give the same `run` command again; the answers so far are kept."
        self.items([["배송 언제 와요"], ["반품할래요"]], header=["text"])
        self.service.rule = lambda *a: ("기타", 0.6)
        self.run_all()
        self.items([["a", "배송 언제 와요"], ["b", "반품할래요"]])
        with mock.patch.object(bulk.Answers, "write", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_all()  # Killed before the output file was written anew.
        for args in (("unsure", "out.csv"), ("fix", "out.csv", "1=기타")):
            self.assertEqual(self.tool(*args), (1, unfinished + "\n"))
        self.assertEqual(self.run_all()[0], 0)
        self.assertIn("\n  a\t", self.tool("unsure", "out.csv")[1])
        (self.at / "out.csv").unlink()
        for args in (("unsure", "out.csv"), ("fix", "out.csv", "a=기타")):
            self.assertEqual(self.tool(*args), (1, unfinished + "\n"))
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual(self.tool("fix", "out.csv", "a=기타")[0], 0)
        self.assertEqual(self.tool("unsure", "none.csv"), (1, "none.csv was not written by `run`.\n"))
        self.assertEqual(self.tool("fix", "none.csv", "a=기타"), (1, "none.csv was not written by `run`.\n"))
        self.assertFalse((self.at / "none.csv.answers.jsonl").exists())

    def test_a_run_killed_while_it_replaces_the_file_goes_on(self):
        self.items([["1", "배송 언제 와요"]])
        self.run_all()
        replace = os.replace

        def killed_before(*names):
            raise KeyboardInterrupt

        def killed_after(*names):
            replace(*names)
            raise KeyboardInterrupt
        # Another limit for `sure` makes another file each time.
        for kill, sure in ((killed_after, 0.96), (killed_before, 0.9), (killed_before, 0.9), (killed_after, 0.9), (killed_before, 0.96)):
            with mock.patch.object(bulk.os, "replace", kill), self.assertRaises(KeyboardInterrupt):
                self.run_all("--sure", sure)
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual((self.sheet()[0]["sure"], len(self.service.bodies)), ("yes", 1))

    def test_a_file_that_others_keep_open_is_said_in_words(self):
        self.items([["1", "배송 언제 와요"]])
        self.run_all()
        with contextlib.ExitStack() as stack:
            if os.name == "nt":
                import msvcrt
                file = stack.enter_context(open(self.at / "out.csv", "r+b"))
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            elif os.geteuid() == 0:
                self.skipTest("nothing is closed to root")
            else:
                (self.at / "out.csv").chmod(0)
                stack.callback((self.at / "out.csv").chmod, 0o600)
            for args in (("run", "items.csv", "--job", "job.json", "--out", "out.csv", "--sure", "0.8"), ("fix", "out.csv", "1=기타"),
                         ("unsure", "out.csv")):
                with self.subTest(args[0]):
                    code, said = self.tool(*args)
                    self.assertEqual(code, 1)
                    self.assertRegex(said, r"Cannot (read|write) .*out\.csv")
        self.assertEqual(self.run_all("--sure", "0.8")[0], 0)

    def test_an_answers_file_that_cannot_be_written_stops_the_run_before_it_asks(self):
        self.items([["1", "배송 언제 와요"]])
        self.run_all()
        self.items([["1", "배송 언제 와요"], ["2", "반품할래요"]])
        kept = self.at / "out.csv.answers.jsonl"
        kept.chmod(0o444)
        self.addCleanup(kept.chmod, 0o644)
        if os.name != "nt" and os.geteuid() == 0:
            self.skipTest("nothing is read-only to root")
        code, said = self.run_all()
        self.assertEqual((code, len(self.service.bodies)), (1, 1))
        self.assertIn("Nothing was sent. Cannot write", said)

    def test_half_a_line_costs_nothing_but_itself(self):
        """A full disk or a power cut can leave half a line at the end of the answers file."""
        for n, rest in enumerate(('{"key": "abc", "lab'.encode(), '{"key": "abc", "label": "배'.encode()[:-1], b"\0\0\0\0")):
            with self.subTest(rest):
                out, self.service = f"out{n}.csv", Service()
                self.items([["1", "배송 언제 와요"], ["2", "반품할래요"], ["3", "안녕하세요"]])
                self.run_all("--limit", "1", out=out)
                with open(self.at / (out + ".answers.jsonl"), "ab") as file:
                    file.write(rest)
                self.assertEqual(self.run_all("--limit", "1", out=out)[0], 0)
                self.assertEqual(self.run_all(out=out)[0], 0)
                self.assertEqual(self.service.texts(), ["배송 언제 와요", "반품할래요", "안녕하세요"])
                with open(self.at / (out + ".answers.jsonl"), "ab") as file:
                    file.write(rest)
                self.assertEqual(self.tool("fix", out, "1=기타")[0], 0)
                code, said = self.run_all(out=out)
                self.assertEqual((code, len(self.service.bodies)), (0, 3), said)
                self.assertEqual([r["label"] for r in self.sheet(out)], ["기타", "반품", "기타"])

    def test_half_a_first_line_counts_as_an_empty_file(self):
        self.items([["1", "배송 언제 와요"]])
        for n, rest in enumerate((b"", b'{"j', b'{"job": "0123', b'{"job": "0123\n', b"\0\0\0\0")):
            with self.subTest(rest):
                (self.at / f"out{n}.csv.answers.jsonl").write_bytes(rest)
                code, said = self.run_all(out=f"out{n}.csv")
                self.assertEqual(code, 0, said)
                self.assertEqual(self.run_all(out=f"out{n}.csv")[0], 0)
                self.assertEqual(len(self.service.bodies), n + 1)
        for strange in (b"my notes\n", b'{"text": 1}\n', b"[1]"):
            with self.subTest(strange):
                (self.at / "mine.csv.answers.jsonl").write_bytes(strange)
                code, said = self.run_all(out="mine.csv")
                self.assertEqual((code, len(self.service.bodies)), (1, 5))
                self.assertIn("was not written by this program", said)
                self.assertEqual((self.at / "mine.csv.answers.jsonl").read_bytes(), strange)

    def test_a_late_failure_does_not_hide_an_answer(self):
        self.items([["1", "배송 언제 와요"]])
        self.run_all()
        kept = self.at / "out.csv.answers.jsonl"
        key = next(json.loads(line)["key"] for line in kept.read_text(encoding="utf-8").splitlines() if '"key"' in line)
        with open(kept, "a", encoding="utf-8") as file:
            file.write(json.dumps({"key": key, "error": "timeout"}) + "\n")
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual((self.sheet()[0]["status"], len(self.service.bodies)), ("ok", 1))

    def test_kinds_of_files(self):
        (self.at / "a.txt").write_text("배송 언제 와요\n\n반품할래요\n", encoding="utf-8")
        (self.at / "b.jsonl").write_text('{"번호": 7, "내용": "배송 언제 와요"}\n{"번호": 8, "내용": "반품할래요", "n": 1}\n', encoding="utf-8")
        (self.at / "c.tsv").write_bytes("번호\t내용\n7\t배송 언제 와요\n8\t반품할래요\n".encode("cp949"))
        (self.at / "d.csv").write_bytes('이름,리뷰\n"가,나","배송 언제\n와요"\n다,반품할래요\n'.encode("cp949"))
        (self.at / "e.jsonl").write_text('{"q": "배송 언제 와요"}\n{"q": "반품할래요"}\n', encoding="utf-8")
        for name, ids in (("a.txt", ["1", "2"]), ("b.jsonl", ["7", "8"]), ("c.tsv", ["7", "8"]), ("d.csv", ["1", "2"]), ("e.jsonl", ["1", "2"])):
            with self.subTest(name):
                code, said = self.run_all(items=name, out=name[0] + "-out.csv")
                self.assertEqual(code, 0, said)
                rows = self.sheet(name[0] + "-out.csv")
                self.assertEqual([r.get("번호") or r["row"] for r in rows], ids)
                self.assertEqual([r["label"] for r in rows], ["배송", "반품"])

    def test_what_cannot_be_read_is_said_in_words(self):
        (self.at / "a.xlsx").write_bytes(b"PK")
        (self.at / "b.csv").write_text("id,text\n1,a,b\n", encoding="utf-8")
        (self.at / "c.csv").write_text("id,id\n1,a\n", encoding="utf-8")
        (self.at / "d.csv").write_text("id,text\n", encoding="utf-8")
        (self.at / "e.csv").write_text("x,y\n1,a\n", encoding="utf-8")
        (self.at / "f.jsonl").write_text("[1]\n", encoding="utf-8")
        (self.at / "g.csv").write_text("배송 언제 와요\n반품할래요\n", encoding="utf-8")
        for name, words in (("a.xlsx", "Save the sheet as CSV"), ("b.csv", "row 2 has 3 cells"), ("c.csv", "a name of its own"),
                            ("d.csv", "no rows below"), ("e.csv", "Which column holds the text"), ("f.jsonl", "line 1 is not a JSON object"),
                            ("g.csv", "Add a first line `text`"),
                            ("none.csv", "Cannot read")):
            with self.subTest(name):
                code, said = self.tool("check", name, "--job", "job.json")
                self.assertEqual(code, 1)
                self.assertIn(words, said)

    def test_a_job_that_cannot_work_is_refused(self):
        self.items([["1", "배송 언제 와요"]])
        for raw, words in (("{", "not valid JSON"), (json.dumps({"question": "Which one?"}), "and nothing else"),
                           (json.dumps({"question": "Which one?", "labels": {"a": "one"}}), "2-40 names"),
                           (json.dumps({"question": "Which one?", "labels": {"a": "", "b": "two"}}), "needs a sentence"),
                           ('{"question": "Which one?", "labels": {"a": "one", "a": "two", "b": "three"}}', "stands twice"),
                           (json.dumps({"question": "password: " + "hunter" + "2", "labels": {"a": "one", "b": "two"}}), "password or key")):
            (self.at / "bad.json").write_text(raw, encoding="utf-8")
            with self.subTest(words):
                code, said = self.tool("run", "items.csv", "--job", "bad.json", "--out", "out.csv", "--send")
                self.assertEqual(code, 1)
                self.assertIn(words, said)
        self.assertEqual(self.service.bodies, [])


class Corrections(Tool):
    """A person's label stays with the text it was given to, whatever happens to the input file."""

    def change(self, before, pair, after, *more, out="out.csv"):
        """Run, correct a row, run again with another input. Returns the rows, what the last run said and what it asked."""
        code, said = self.run_all(items=before, out=out)
        self.assertEqual(code, 0, said)
        self.assertEqual(self.tool("fix", out, pair)[0], 0)
        asked = len(self.service.bodies)
        code, said = self.run_all(*more, items=after, out=out)
        self.assertEqual(code, 0, said)
        return [(r["text"], r["label"], r["status"]) for r in self.sheet(out)], said, self.service.texts()[asked:]

    def test_it_stays_with_its_text(self):
        parcel, back, hello, new = "배송 언제 와요", "반품할래요", "안녕하세요", "반품 새 글"
        fixed = (parcel, "기타", "corrected")
        for n, (why, before, row, after, want, lost) in enumerate((
                ("a row on top, no names", [[parcel], [back]], "1", [[new], [parcel], [back]],
                 [(new, "반품", "ok"), fixed, (back, "반품", "ok")], ""),
                ("names in another order", [["1", hello], ["2", back], ["3", parcel]], "3", [["3", parcel], ["1", hello], ["2", back]],
                 [fixed, (hello, "기타", "ok"), (back, "반품", "ok")], ""),
                ("the name has another text now", [["1", back], ["2", parcel]], "2", [["1", back], ["2", new]],
                 [(back, "반품", "ok"), (new, "반품", "ok")], "2"),
                ("the text has another name now", [["1", back], ["2", parcel]], "2", [["1", back], ["2", new], ["9", parcel]],
                 [(back, "반품", "ok"), (new, "반품", "ok"), fixed], ""),
                ("a name that comes twice", [["3", back], ["2", hello], ["1", parcel]], "1",
                 [["3", back], ["2", hello], ["1", parcel], ["1", new]],
                 [(back, "반품", "ok"), (hello, "기타", "ok"), fixed, (new, "반품", "ok")], ""),
                ("names that come later", [[back], [parcel]], "2", [["2", back], ["1", parcel]], [(back, "반품", "ok"), fixed], ""),
                ("names that go", [["7", back], ["1", parcel]], "1", [[back], [parcel]], [(back, "반품", "ok"), fixed], ""),
                ("a blank row at the end", [["101", back], ["102", parcel]], "102", [["101", back], ["102", parcel], ["", ""]],
                 [(back, "반품", "ok"), fixed], ""),
                ("one of two equal texts, no names", [[parcel], [back], [parcel]], "3", [[new], [parcel], [back], [parcel]],
                 [(new, "반품", "ok"), (parcel, "배송", "ok"), (back, "반품", "ok"), fixed], ""),
                ("one of two equal texts, with names", [["1", parcel], ["2", back], ["3", parcel]], "3",
                 [["3", parcel], ["2", back], ["1", parcel]], [fixed, (back, "반품", "ok"), (parcel, "배송", "ok")], ""),
                ("the text is gone", [[parcel], [back]], "1", [[back]], [(back, "반품", "ok")], "1"))):
            with self.subTest(why):
                names = [self.items(rows, f"{n}-{step}.csv", ("id", "text") if len(rows[0]) == 2 else ("text",))
                         for step, rows in (("before", before), ("after", after))]
                seen = set(self.service.texts())
                rows, said, asked = self.change(names[0], row + "=기타", names[1], out=f"{n}-out.csv")
                self.assertEqual(rows, want)
                self.assertEqual(f"corrections that no longer fit any row: 1, made for rows {lost}" in said, bool(lost), said)
                self.assertEqual(set(asked) - seen, {new} - seen if any(new in cells for cells in after) else set())

    def test_it_does_not_take_the_place_of_another_correction(self):
        """Two equal texts were both corrected, and the one that was corrected last has left the file."""
        parcel, back = "배송 언제 와요", "반품할래요"
        self.items([["a", parcel], ["b", parcel], ["c", back]], "before.csv")
        self.items([["b", parcel], ["c", back]], "after.csv")
        self.assertEqual(self.run_all(items="before.csv")[0], 0)
        for pair in ("b=반품", "a=기타"):
            self.assertEqual(self.tool("fix", "out.csv", pair)[0], 0)
        said = self.run_all(items="after.csv")[1]
        self.assertEqual([(r["id"], r["label"], r["status"]) for r in self.sheet()], [("b", "반품", "corrected"), ("c", "반품", "ok")])
        self.assertIn("corrections that no longer fit any row: 1, made for rows a.", said)

    def test_it_stays_with_its_text_in_a_text_file(self):
        self.write("before.txt", "배송 언제 와요\n반품할래요\n")
        self.write("after.txt", "반품 새 글\n배송 언제 와요\n반품할래요\n")
        rows, _, asked = self.change("before.txt", "1=기타", "after.txt")
        self.assertEqual(rows, [("반품 새 글", "반품", "ok"), ("배송 언제 와요", "기타", "corrected"), ("반품할래요", "반품", "ok")])
        self.assertEqual(asked, ["반품 새 글"])

    def test_it_stays_with_a_text_that_is_held_back(self):
        held = f"전화는 {PHONE} 입니다"
        self.items([[held], ["반품할래요"]], "before.csv", ["text"])
        self.items([["배송 언제 와요"], [held], ["반품할래요"]], "after.csv", ["text"])
        rows, said, asked = self.change("before.csv", "1=기타", "after.csv", "--mask")
        self.assertEqual(rows, [("배송 언제 와요", "배송", "ok"), (held, "기타", "corrected"), ("반품할래요", "반품", "ok")])
        self.assertEqual(asked, ["배송 언제 와요"])
        self.assertNotIn(A, said)

    def test_blanks_and_ways_of_writing_do_not_part_them(self):
        self.items([["배송  언제\n와요"], ["반품할래요"]], "before.csv", ["text"])
        self.items([["새 글"], [unicodedata.normalize("NFD", "배송 언제 와요 ")], ["반품할래요"]], "after.csv", ["text"])
        rows = self.change("before.csv", "1=기타", "after.csv")[0]
        self.assertEqual([row[1:] for row in rows], [("기타", "ok"), ("기타", "corrected"), ("반품", "ok")])

    def test_the_last_word_about_a_row_counts(self):
        rows = [["a", "배송 언제 와요"], ["b", "반품할래요"]]
        self.items(rows, "named.csv")
        self.items([row[1:] for row in rows], "plain.csv", ["text"])
        self.change("named.csv", "a=기타", "plain.csv")
        rows, said, _ = self.change("plain.csv", "1=반품", "named.csv")
        self.assertEqual(rows[0], ("배송 언제 와요", "반품", "corrected"))
        self.assertNotIn("no longer fit", said)


class EditedCopy(Tool):
    """Labels a person typed into the output file in Excel, or into a small file with the columns id and label."""

    def start(self, rows, header=("id", "text")):
        self.items(rows, header=header)
        self.assertEqual(self.run_all()[0], 0)

    def labels(self):
        return [(r["label"], r["status"]) for r in self.sheet()]

    def test_the_whole_way_back_from_excel(self):
        self.start([["001", "배송 언제 와요 👍"], ["002", "반품할래요"], ["003", "안녕하세요"], ["004", f"전화는 {PHONE}"]])

        def change(rows):
            for row in rows[1:]:
                row[0] = row[0].lstrip("0")  # Excel takes 001 for the number 1.
            rows[3][2], rows[4][2] = "반품", "배송"
            rows.append([""] * len(rows[0]))
        self.copy_as_excel("out.csv", change)
        code, said = self.run_all()
        self.assertEqual(code, 1)
        self.assertIn("was changed after it was written", said)
        (self.at / "out.csv").rename(self.at / "mine.csv")
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual(len(self.service.bodies), 3)
        code, said = self.tool("fix", "out.csv", "--file", "mine.csv")
        self.assertEqual(code, 0, said)
        self.assertRegex(said, r"^2 rows corrected in .*out\.csv, 2 already had their label\n"
                               r"  003\t기타 -> 반품\t안녕하세요\n  004\t\(none\) -> 배송\t전화는 <PHONE>\n$")
        want = [("배송", "ok"), ("반품", "ok"), ("반품", "corrected"), ("배송", "corrected")]
        self.assertEqual(self.labels(), want)
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual((self.labels(), len(self.service.bodies)), (want, 3))
        code, said = self.tool("fix", "out.csv", "--file", "mine.csv")
        self.assertIn("0 rows corrected", said)

    def test_a_file_that_was_edited_while_the_run_went_on_is_not_lost(self):
        self.start([["1", "배송 언제 와요"]])
        self.items([["1", "배송 언제 와요"], ["2", "반품할래요"]])
        mine = "my own notes".encode()
        self.service.rule = lambda *a: (self.at / "out.csv").write_bytes(mine) and None
        code, said = self.run_all()
        self.assertEqual((code, (self.at / "out.csv").read_bytes()), (2, mine))
        self.assertIn("was changed after it was written", said)
        (self.at / "out.csv").rename(self.at / "mine.csv")
        self.assertEqual((self.run_all()[0], len(self.service.bodies)), (0, 2))

    def test_the_labels_find_their_texts_when_the_rows_have_moved(self):
        texts = ["좋아요!", "좋아요", "배송 언제 와요 🚚", "반품할래요", "🚚🚚"]
        for encoding in ("utf-8-sig", "cp949"):
            for twins in (True, False):
                with self.subTest(encoding, twins=twins):
                    for path in self.at.glob("out.csv*"):
                        path.unlink()
                    rows = [[text] for text in texts + texts[2:3] * twins]
                    typed = {1: "반품", 5: "반품", 6 if twins else 3: "기타"}
                    self.start(rows, ["text"])

                    def change(rows):
                        for n, label in typed.items():
                            rows[n][2] = label
                        if not twins:
                            rows[1:] = rows[:0:-1]  # Sorted another way.
                    self.copy_as_excel("mine.csv", change, encoding)
                    self.items([["새 글"], *rows], header=["text"])
                    self.assertEqual(self.run_all()[0], 0)
                    code, said = self.tool("fix", "out.csv", "--file", "mine.csv")
                    self.assertEqual(code, 0, said)
                    self.assertEqual({int(r["row"]) - 1: r["label"] for r in self.sheet() if r["status"] == "corrected"}, typed)

    def test_a_row_that_cannot_be_told_apart_is_not_guessed(self):
        """Excel has changed the names, CP949 has no signs for the thumbs, and the rows stand in another order."""
        self.start([["01", "좋아요 👍"], ["02", "좋아요 👎"], ["03", "좋아요"], ["04", "배송 언제 와요"], ["A5", "배송 언제 와요"]])

        def change(rows):
            rows[1:] = [[row[0].lstrip("0"), *row[1:]] for row in reversed(rows[1:])]
            rows[1][2], rows[2][2], rows[4][2] = "반품", "기타", "반품"
        code, said = self.tool("fix", "out.csv", "--file", self.copy_as_excel("mine.csv", change))
        self.assertEqual(code, 1)
        self.assertIn("Line 5 of mine.csv: There is no row 2 in out.csv. Nothing was changed.", said)
        code, said = self.tool("fix", "out.csv", "--file", self.copy_as_excel("mine.csv", change, "utf-8-sig"))
        self.assertEqual(code, 0, said)
        self.assertEqual([label for label, _ in self.labels()], ["기타", "반품", "기타", "기타", "반품"])

    def test_a_copy_that_lost_its_emoji_gives_no_label_to_another_row(self):
        """Without a column of names the rows have numbers only, and a new row on top has moved them. CP949 writes ? for every emoji."""
        def change(rows):
            at = rows[0].index("label")
            rows[1][at], rows[2][at] = "반품", "기타"
        signs = ["\u2764\ufe0f", "\U0001f525", "배송 언제 와요"]
        self.start([[text] for text in signs], ["text"])
        self.copy_as_excel("mine.csv", change)
        self.items([["\U0001f44d"], *([text] for text in signs)], header=["text"])
        self.assertEqual(self.run_all()[0], 0)
        before = (self.at / "out.csv").read_bytes()
        code, said = self.tool("fix", "out.csv", "--file", "mine.csv")
        self.assertEqual((code, (self.at / "out.csv").read_bytes()), (1, before), said)
        self.assertIn("Nothing was changed.", said)
        for path in self.at.glob("out.csv*"):
            path.unlink()
        self.start([["a", signs[0]], ["b", signs[1]], ["c", signs[2]]])  # With names every row is known.
        self.copy_as_excel("mine.csv", change)
        self.items([["n", "\U0001f44d"], ["b", signs[1]], ["a", signs[0]], ["c", signs[2]]])
        self.assertEqual(self.run_all()[0], 0)
        code, said = self.tool("fix", "out.csv", "--file", "mine.csv")
        self.assertEqual(code, 0, said)
        self.assertEqual({r["id"]: r["label"] for r in self.sheet() if r["id"] in "ab"}, {"a": "반품", "b": "기타"})

    def test_two_emoji_rows_that_changed_places_are_not_taken_for_each_other(self):
        """In a CP949 copy both are ?. What was noted at every writing tells whether the numbers still hold."""
        up, fire, words, more = "\U0001f44d", "\U0001f525", "배송 언제 와요", "안녕하세요"
        new = {up: "반품"}
        for name, before, after, typed, want in (
            ("changed places", [up, fire, words], [fire, up, words], 1, None),
            ("changed places, with words", ["좋아요 " + up, "좋아요 " + fire], ["좋아요 " + fire, "좋아요 " + up], 1, None),
            ("another one in its place", [up, words], [fire, words], 1, None),
            ("another one in its place, with words", ["좋아요 " + up, words], ["좋아요 " + fire, words], 1, None),
            ("the only one has moved", [words, up], [more, up, words], 2, new),
            ("nothing moved", [up, fire, words], None, 1, new),
            ("run again unchanged", [up, fire, words], [up, fire, words], 1, new),
            ("a row on top, words that stand once", [words + " " + up, more], ["반품할래요", words + " " + up, more], 1, {words + " " + up: "반품"}),
            ("a row at the end, the sign keeps its label", [up, words], [up, words, more], 2, {words: "반품"}),
            ("a sign and a typed ? changed places", ["좋아요" + up, "좋아요?"], ["좋아요?", "좋아요" + up], 1, None),
            ("a sign in place of a typed ?", ["왔나요?", words], ["왔나요" + up, words], 1, None),
            ("a typed ? in place of a sign", ["왔나요" + up, words], ["왔나요?", words], 1, None),
            ("two ? in place of one", ["왜요?", words], ["왜요??", words], 1, None),
            ("questions that have moved", ["왜요?", "왜요??", words], [words, "왜요??", "왜요?"], 1, {"왜요?": "반품"}),
        ):
            with self.subTest(name):
                for path in self.at.glob("out.csv*"):
                    path.unlink()
                self.start([[text] for text in before], ["text"])
                self.copy_as_excel("mine.csv", lambda rows, n=typed: rows[n].__setitem__(rows[0].index("label"), "반품"))
                if after:
                    self.items([[text] for text in after], header=["text"])
                    self.assertEqual(self.run_all()[0], 0)
                old = (self.at / "out.csv").read_bytes()
                code, said = self.tool("fix", "out.csv", "--file", "mine.csv")
                if want is None:
                    self.assertEqual((code, (self.at / "out.csv").read_bytes()), (1, old), said)
                else:
                    self.assertEqual(({r["text"]: r["label"] for r in self.sheet() if r["status"] == "corrected"}, code), (want, 0), said)

    def test_a_typed_question_mark_is_not_taken_for_a_lost_sign(self):
        """왔나요? stands in a CP949 copy for itself and for 왔나요 with an emoji. Excel also writes cafe for café and a backslash for ₩."""
        sign = "왔나요\U0001f44d"
        for name, header, rows, as_excel, want in (
            ("by its number", ["text"], [["왔나요?"], [sign]], {}, {sign: "반품"}),
            ("its name was changed", ["id", "text"], [["01", "왔나요?"], ["02", sign]], {"id": "2"}, None),
            ("é became e", ["text"], [["cafe 예약"], ["caf\u00e9 예약"]], {"text": "cafe 예약"}, {"caf\u00e9 예약": "반품"}),
            ("é became e, its name was changed", ["id", "text"], [["01", "cafe 예약"], ["02", "caf\u00e9 예약"]], {"id": "2", "text": "cafe 예약"}, None),
            ("₩ became a backslash", ["text"], [["\\5000 환불"], ["₩5000 환불"]], {"text": "\\5000 환불"}, {"₩5000 환불": "반품"}),
            ("a no-break space became ?", ["text"], [["네\U0001f44d감사"], ["네\u00a0감사"]], {}, {"네\u00a0감사": "반품"}),
        ):
            with self.subTest(name):
                for path in self.at.glob("out.csv*"):
                    path.unlink()

                def only_the_second(sheet, new={"label": "반품", **as_excel}):
                    sheet.pop(1)
                    for column, value in new.items():
                        sheet[1][sheet[0].index(column)] = value
                self.start(rows, header)
                code, said = self.tool("fix", "out.csv", "--file", self.copy_as_excel("mine.csv", only_the_second))
                found = {r["text"]: r["label"] for r in self.sheet() if r["status"] == "corrected"}
                self.assertEqual((code, found), (0, want) if want else (1, {}), said)

    def test_a_copy_of_the_present_rows_is_taken_after_an_earlier_change(self):
        up, fire = "\U0001f44d", "\U0001f525"
        self.start([[up], [fire], ["배송 언제 와요"]], ["text"])
        self.items([["배송 언제 와요"], [up], [fire]], header=["text"])
        self.assertEqual(self.run_all()[0], 0)
        self.copy_as_excel("mine.csv", lambda rows: rows[2].__setitem__(rows[0].index("label"), "반품"))
        self.assertEqual(self.tool("fix", "out.csv", "--file", "mine.csv")[0], 0)
        self.assertEqual([(r["text"], r["label"]) for r in self.sheet() if r["status"] == "corrected"], [(up, "반품")])
        kept = self.at / "out.csv.answers.jsonl"  # v0.34.0 noted no order. Then a row that lost its signs is not known again.
        lines = [json.loads(line) for line in kept.read_text(encoding="utf-8").splitlines()]
        kept.write_text("".join(json.dumps({k: v for k, v in item.items() if k not in ("rows", "signs")}) + "\n" for item in lines), encoding="utf-8")
        self.copy_as_excel("mine.csv", lambda rows: rows[3].__setitem__(rows[0].index("label"), "반품"))
        code, said = self.tool("fix", "out.csv", "--file", "mine.csv")
        self.assertEqual(code, 1, said)

    def test_a_small_file_with_id_and_label(self):
        self.start([["7", "배송 언제 와요"], ["8", "반품할래요"], ["9", "안녕하세요"]], ("번호", "text"))
        for n, text in enumerate(("id,label\n7,기타\n8,반품\n9,\n,\n\n", "번호;label\n 7 ; 기타 \n8;반품\n", "id\tlabel\r\n7\t기타\r\n8\t반품")):
            with self.subTest(text):
                self.write("fixes.csv", text, ("cp949", "utf-8-sig", "utf-16")[n])
                code, said = self.tool("fix", "out.csv", "--file", "fixes.csv")
                self.assertEqual(code, 0, said)
                self.assertIn(f"{int(not n)} rows corrected", said)
                self.assertEqual(self.labels(), [("기타", "corrected"), ("반품", "ok"), ("기타", "ok")])

    def test_what_cannot_be_used_is_named_by_its_line_and_changes_nothing(self):
        self.start([["1", "배송 언제 와요"], ["2", "반품할래요"]])
        before = (self.at / "out.csv").read_bytes(), (self.at / "out.csv.answers.jsonl").read_bytes()
        (self.at / "mine.xlsx").write_bytes(b"PK")
        self.write("row.csv", "id,label\n1,기타\n\n5,기타\n")
        self.write("label.csv", "id,label\n1,기타\n2,없는 이름\n")
        self.write("names.csv", "name,label\n1,기타\n")
        self.write("empty.csv", "id,label\n")
        self.copy_as_excel("text.csv", lambda rows: rows[2].__setitem__(slice(1, 3), ["다른 글", "기타"]))
        for name, words in (("row.csv", "Line 4 of row.csv: There is no row 5 in out.csv. Nothing was changed."),
                            ("label.csv", "Line 3 of label.csv: Row 2: 없는 이름 is not one of the labels (배송, 반품, 기타). Nothing was changed."),
                            ("text.csv", "Line 3 of text.csv: There is no row 2 with this text in out.csv. Nothing was changed."),
                            ("names.csv", "names.csv needs the columns id and label"), ("empty.csv", "no rows below"),
                            ("mine.xlsx", "Save the sheet as CSV"), ("none.csv", "Cannot read")):
            with self.subTest(name):
                code, said = self.tool("fix", "out.csv", "--file", name)
                self.assertEqual(code, 1)
                self.assertIn(words, said)
                self.assertEqual(((self.at / "out.csv").read_bytes(), (self.at / "out.csv.answers.jsonl").read_bytes()), before)

    def test_an_id_column_that_names_no_row_is_not_taken_for_the_names(self):
        self.start([["1", "배송 언제 와요"], ["2", "반품할래요"], ["2", "안녕하세요"]])
        self.write("fixes.csv", "id,label\n2,기타\n")
        code, said = self.tool("fix", "out.csv", "--file", "fixes.csv")
        self.assertEqual(code, 1)
        self.assertIn("needs the columns row and label", said)
        self.write("fixes.csv", "row,label\n2,기타\n")
        self.assertEqual(self.tool("fix", "out.csv", "--file", "fixes.csv")[0], 0)
        self.assertEqual(self.labels()[1], ("기타", "corrected"))


CHILD = """import http.client, sys
port, scripts = int(sys.argv.pop(1)), sys.argv.pop(1)
http.client.HTTPSConnection = lambda host, timeout: http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
sys.path.insert(0, scripts)
import label
label.bulk.CALL_SECONDS = 60  # The service waits for the other process, which may start slowly.
sys.exit(label.main())
"""


class Local(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # The connection stays open, as with the real service.

    def do_POST(self):
        reply = json.dumps(self.server.answer(self.rfile.read(int(self.headers["Content-Length"])))).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *args):
        pass


class Together(Tool):
    """Real processes that write the same output file, and a service on this machine that answers when the test says so."""

    def setUp(self):
        super().setUp()
        self.go_on = threading.Event()
        self.service.rule = lambda *a: self.go_on.wait(60) and None
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Local)  # HTTPServer would look up the name of this machine.
        server.daemon_threads = True
        server.answer = lambda body: self.service("", "", "", body, None)
        server.handle_error = lambda *a: None  # A process that is killed hangs up.
        self.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for step in (server.server_close, server.shutdown, self.go_on.set):  # The last one is done first.
            self.addCleanup(step)
        self.texts = [f"배송 {n}" for n in range(8)]
        self.items([[str(n), text] for n, text in enumerate(self.texts)])

    def start(self):
        process = subprocess.Popen([sys.executable, "-I", "-B", "-c", CHILD, str(self.port), str(SCRIPTS), "run", "items.csv", "--job",
                                    "job.json", "--out", "out.csv", "--send", "--workers", "2"], cwd=self.at, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8")
        self.addCleanup(process.stdout.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return process

    def until(self, ready):
        end = time.monotonic() + 30
        while not ready():
            self.assertLess(time.monotonic(), end, "it did not happen in time")
            time.sleep(0.02)

    def test_of_two_runs_at_the_same_moment_one_goes_on(self):
        both = [self.start(), self.start()]
        self.until(lambda: any(process.poll() is not None for process in both))
        both.sort(key=lambda process: process.poll() is None)
        said = both[0].communicate(timeout=30)[0]
        self.assertEqual(both[0].returncode, 1, said)
        busy = "Another run is still writing out.csv. Wait until it has ended, then give the same command again.\n"
        self.assertEqual(said, "Nothing was sent. " + busy)
        self.assertEqual(self.tool("fix", "out.csv", "1=기타"), (1, busy))
        self.assertEqual(self.run_all(), (1, "Nothing was sent. " + busy))
        self.go_on.set()
        said = both[1].communicate(timeout=30)[0]
        self.assertEqual(both[1].returncode, 0, said)
        self.assertEqual(sorted(self.service.texts()), self.texts)
        self.assertEqual({r["status"] for r in self.sheet()}, {"ok"})
        self.assertEqual(self.tool("fix", "out.csv", "1=기타")[0], 0)

    def test_a_run_that_was_killed_keeps_nobody_out(self):
        process = self.start()
        self.until(lambda: self.service.bodies)
        self.assertEqual(self.run_all()[0], 1)
        process.kill()
        process.wait(30)
        self.go_on.set()
        self.until(lambda: self.run_all()[0] == 0)
        self.assertEqual({r["status"] for r in self.sheet()}, {"ok"})

    def test_a_file_system_without_locks_does_not_stop_the_run(self):
        self.go_on.set()
        system, name = (bulk.fcntl, "flock") if bulk.fcntl else (bulk.msvcrt, "locking")
        with mock.patch.object(system, name, side_effect=OSError(errno.EINVAL, "no locks here")) as lock:
            self.assertEqual(self.run_all()[0], 0)
            self.assertEqual(self.tool("fix", "out.csv", "1=기타")[0], 0)
        self.assertEqual(lock.call_count, 2)


class Screening(Tool):
    SECRET = ("비밀번호는 Abc" + "123! 입니다", "암호: 무지개", "PW: qwer", "인증번호: 48" + "2913", "my password is hunter" + "2",
              "키는 sk-" + "a1B2c3D4" * 3, "ghp_" + "a1B2c3D4" * 4, "AKIA" + "ABCDEFGH12345678", "-----BEGIN " + "PRIVATE KEY-----",
              "900101-" + "1234567", "카드 4111 1111 " + "1111 1111", "postgres://me:" + "pw12@db.example/x",
              "토큰 " + "a1b2c3d4e5" * 4, "glpat-" + "a1B2c3D4e5" * 2)
    PERSONAL = ("전화 주세요 010-" + "1234-5678", "0101234" + "5678로 연락 주세요", "+82 10 1234 " + "5678", "메일은 someone@" + "example.com",
                "강남구 테헤란로 " + "152로 보내 주세요", "101동 " + "1203호 앞에 놔 주세요", "https://shop.example/order?" + "id=77", "C:\\Users\\" + "someone\\a.txt",
                "call (212) 555-" + "0187", "12 Long Acre Street is my address")
    # What is found by its form, in the ways people write it.
    NUMBERS = {
        "phone": (f"Tel.02-123-{A}", f"HP.{PHONE}", f"T.{PHONE}", f"M.010{A}{B}", f"연락처-{PHONE}", f"-{PHONE} 로 연락", f"문의 {PHONE}-홍길동",
                  f"{PHONE}- 부재시 문자", f"010 - {A} - {B}", f"연락처 010- {A}- {B}", f"010_{A}_{B}", f"A.{PHONE} B.010-{B}-{A}", f"Tel. {PHONE}",
                  f"HP:{PHONE}", f"전화는 {PHONE}.", f"010–{A}–{B}", f"010ㅡ{A}ㅡ{B}", f"010·{A}·{B}", f"(010) {A} - {B}", f"02) 123 - {A}",
                  f"031 - 123 - {A}", f"010{A}{B}-홍길동", f"+82 (0)10 - {A} - {B}", f"Tel.+82-10-{A}-{B}", f"0082-10-{A}-{B}",
                  f"T.+1 212 555 {A}", f"Tel.212-555-{A}", f"(212) 555 - {A}"),
        "bank account": (f"급여 계좌 110-123-{A}56 (신한)로 바꿔 주세요", f"계좌번호는 국민은행 123456-78-{A}01 입니다", f"110-123-{A}56 신한은행 홍길동",
                         f"110123{A}56로 입금해 주세요", f"통장 사본: 1002-123-{A}56", f"3333-01-{A}567로 송금 부탁", f"my account 110-123-{A}56 please",
                         f"입금계좌:\n신한 110-123-{A}56", f"Account No. {A}567890", f"입금은 110-123-{A}56 또는 220-123-{A}56 또는 330-123-{A}56",
                         f"계좌번호 : 110 - 123 - {A}56", f"110–123–{A}56 계좌로", f"농협 302-{A}-{B}-11 홍길동", f"2034-12-{A}56 통장",
                         f"계좌번호는 {A} {B} {A} 56입니다", f"계좌 신한은행 110 234 {A}90 으로"),
        "passport number": (f"여권번호 M{A}{B} 입니다", f"M123A{A} 이 제 여권번호예요", f"passport no. M{A}{B}", f"여권: m{A}{B}", f"여권번호 M {A}{B}"),
        "driving licence number": (f"운전면허 11-12-{A}56-01", f"11-12-{A}56-01 면허증", f"면허 11–12–{A}56–01"),
        "address": ("서울 테헤란로 " + "152 로 보내 주세요", "부산 중앙대로 " + "1001로", "경기 성남 정자일로 " + "95", "경기도 판교역로 " + "166",
                    "서울 역삼동 " + "123-4로 보내 주세요", "강남구 테헤란로 " + "152인데 배송되나요",
                    "종로구 종로 1가 " + "120", "인천 남동구 남동대로 " + "774번길 21", "부산시 해운대구 우동 " + "1408", "서울 강남구 역삼동 " + "123-4로 보내 주세요", "경북 의성군 의성읍 후죽리 " + "123입니다",
                    "수원시 팔달구 인계동 " + "1122 3층", "제주시 애월읍 고내리 " + "123번지", "화성시 봉담읍 상리 산 " + "123-3", "강남구 역삼동" + "123-4",
                    "중구 을지로3가 " + "302-1", "종로구 종로1가 " + "120", "강남구 역삼동 " + "123 개나리아파트", "강남구 역삼동 " + "123-4, 2층"),
    }
    FREE = ("비밀번호를 바꾸고 싶어요", "주소 변경 가능한가요?", "연락처를 잘못 적었어요", "password reset does not work", "2위로 3계단 상승", "2026-12-31까지 되나요",
            "주문번호 20261231001", "1,234,567원이 나갔어요", "결과로 3개 선택", "3 people on the road", "버전 3.10.12에서 오류", "https://example.com/help 봤어요",
            "skateboarding-lessons-for-beginners", "==================================", "❤️ 좋아요 👨‍👩‍👧", "암호화폐 2배 급등", "1588-1588로 전화했어요",
            # Close to a phone number.
            f"주문번호 2027-{PHONE}", f"운송장 {PHONE}-9012", f"버전 3.010.{A}.{B}", "2027.01.02 - 1230 - 1330", "가격은 0.02 - 1000 - 2000원",
            f"코드 010-{A}", "회차 010 - 12 - 3456", f"좌석 02-{A}", "300 - 500 - 1000원 중에 골라 주세요", "300 500 1000원", "가로 300 - 세로 500",
            "2026-12-31 - 2027-01-02", "1,010 - 1,200원", "모델 T.100-200", f"Ver.2.10-{A}", "오전 10 - 11시", "No.2026-1231-77", "점수는 3 - 2 - 1",
            "12:30 - 13:30 사이에 와 주세요", "v1.0.2-3456",
            # Close to an account, passport or licence number.
            "계좌 이체가 안 돼요", f"주문번호 110-123-{A}56", "통장 사본이 필요한가요", "입금했는데 주문번호 20261231001 확인해 주세요", "주문번호: 20261231001 입금 완료",
            "은행 점검 시간이 언제예요", "2026-12-31 15:30에 입금했어요", "입금액 1500000000원 맞나요", "account settings do not open", "계좌번호를 바꾸고 싶어요",
            "입금 기간 2026-12-31 ~ 2027-01-15", "입금 기간 2026-12-31 - 2027-01-15", "입금 2026-12-31 - 15시", "농협 1588-1588로 전화",
            "송금 수수료 500원", f"제품 번호 {A}567890이 안 보여요", "12월 31일에 150,000원 입금했어요", "은행에서 2026-12-31에 송금",
            "여권 사진도 되나요", f"제품코드 M{A}{B}", "passport photo size 35x45", "여권 유효기간 2027-12-31", "운전면허 갱신은 어디서 하나요", f"부품 번호 11-12-{A}-01",
            f"M123A{A} 규격이 맞나요",
            # Close to an address.
            "역삼동 2호점", "강남구 역삼동 2호점이 어디예요", "강남구 역삼동 2 호점", "강남구 역삼동 3층 사무실", "강남구 역삼동 3번 출구 앞", "강남구 역삼동 7 번 출구",
            "강남구 역삼동 2개 매장", "서초구 방배동 5명 모집", "강남구 역삼동 24시간 카페", "강남구 역삼동 10분 거리", "강남구 역삼동 10:30 모임", "강남구 역삼동 3.5km",
            "강남구 역삼동 100% 당첨", "강남구 역삼동 1,000원 빵집", "강남구 역삼동 3~4명", "강남구 역삼동 2단지", "서울시 공동 1위", "수원시 영통동 2026년 행사",
            "해운대구 우동 맛집", "친구 우동 2000원", "친구 활동 3회", "다시 작동 1초 뒤에 꺼져요", "다시 정리 2건", "혹시 이동 3일 걸리나요", "버튼을 누르면 다시 화면 1로 돌아가요",
            "누르면 화면 2 표시", "역시 우리 1등", "주문하면 바로 3일 안에 와요", "구매하면 추가로 10% 할인되나요", "비교하면 별로 1점 주고 싶어요",
            "화면 가로 1920 세로 1080", "친구 추천으로 2개 샀어요", "대전시 올해로 3번째 축제", "서울시 도보로 5분", "결제하면 카드로 3 개월 할부",
            "열면 바로 2,000원 할인 쿠폰", "서울 지하철로 20분 걸려요", "경기 도로 4중 추돌", "서울 출근길 30분 지연", "서울 배송 되나요",
            "서울 종로 3가 5번 출구", "서울 을지로 3가 맛집", "출시 최저가로 9900", "다시 사면 세트로 3 살게요",
            "서울 둘레길 3코스 추천", "제주 올레길 10코스는 예뻐요", "서울 강남대로 3중 추돌 사고", "강남구 개포동 1순위 청약", "서울 상계동 2구역 재개발",
            "서울 출근길 3도 쌀쌀", "서울 명동 100만 인파",
            # Two dates are no card number.
            "2026-12-01 - 2026-12-03", "기간 2026-12-01 2026-12-03", "20261201 - 20261203 행사")

    def test_secrets_are_never_sent_and_personal_data_only_masked(self):
        rows = [*self.SECRET, *self.PERSONAL]
        self.items([[str(i), text] for i, text in enumerate(rows)])
        self.assertEqual(self.run_all()[0], 0)
        self.assertEqual(self.service.bodies, [])
        self.assertTrue(all(r["status"].startswith("held: ") and not r["label"] for r in self.sheet()))
        self.assertEqual(self.run_all("--mask", out="masked.csv")[0], 0)
        sent = self.service.texts()
        self.assertEqual(len(sent), len(self.PERSONAL))
        for text in sent:
            self.assertRegex(text, "<(PHONE|EMAIL|ADDRESS|URL|PATH)>")
        for part in ("5678", "someone", "152", "1203", "id=77", "0187", "Acre"):
            self.assertNotIn(part, "".join(sent))

    def test_the_most_private_numbers_are_never_sent_with_any_sign_between(self):
        card, birth = ("41" + "11", *["1" * 4] * 3), ("9001" + "01", "1234" + "567")
        for sign in ("-", " ", "", " - ", "\u2013", "\u2014", "\u3161", "  ", ".", "\u00b7"):
            for text in (f"주민번호 {sign.join(birth)}", f"카드 {sign.join(card)} 로 결제"):
                with self.subTest(text):
                    self.assertEqual(bulk.screen(text, mask=True), ("", "password, key or personal number"))

    def test_a_card_is_found_beside_its_expiry_date_or_another_number(self):
        cards = ("41" + "11 1111 1111 1111", "41" + "11-1111-1111-1111", "41" + "11111111111111", "41" + "11.1111.1111.1111", "41" + "11 - 1111 - 1111 - 1111",
                 "37" + "82 822463 10005", "37" + "82-822463-10005")
        for card in cards:
            for form in ("{} 12/28", "{} (12/28)", "{}/1228", "{} 12월", "{} 123", "1 {}", "주문 2026 {}", "2026.12.01 {}", "2026/12/01 {}", "26-12-01 {}",
                         "2026-12-01 10:20 {}", "2026-12-01 {}"):
                with self.subTest(form.format(card)):
                    self.assertEqual(bulk.screen(form.format(card), mask=True), ("", "password, key or personal number"))
        for text in ("운송장 1234 5678 9012 3456 조회", "시리얼 " + "41" + "11 1111 1111 1112 12/28"):
            self.assertEqual(bulk.screen(text), (text, ""))

    def test_numbers_are_found_in_all_the_ways_people_write_them(self):
        for kind, texts in self.NUMBERS.items():
            for text in texts:
                with self.subTest(text):
                    sent, held = bulk.screen(text)
                    self.assertEqual(sent, "")
                    self.assertRegex(held, f"^personal data: .*{kind}")
                    sent, held = bulk.screen(text, mask=True)
                    self.assertEqual(held, "")
                    self.assertRegex(sent, "<(PHONE|ACCOUNT|PASSPORT|LICENCE|ADDRESS)>")
                    self.assertNotRegex(sent, r"\d{3}")

    def test_a_word_that_begins_like_a_unit_hides_no_number(self):
        for text, kind in (("212-555-" + "0187 개인 번호예요", "phone"), ("212-555-" + "0187 명의자 확인", "phone"), ("계좌 110-123-" + "123456 원래 쓰던 거예요", "bank account"),
                           ("입금 110-123-" + "123456 원인 확인", "bank account"), ("강남구 역삼동 123-4 층간소음이 심해요", "address"),
                           ("강남구 테헤란로 152 시간당 주차비가 얼마예요", "address"), ("212-555-" + "0187 명의 변경해 주세요", "phone")):
            self.assertEqual(bulk.screen(text), ("", f"personal data: {kind}"), text)
        for text in ("합계 212 555 " + "0187개 나왔어요", "입금액 123456789" + "012원 확인", "서울 테헤란로 3층 식당", "강남구 학동로 2 시간",
                     "입금 123456" + "7890원을 확인해 주세요", "계좌 잔액 1000000" + "0000원이 맞나요", "합계 212 555 " + "0187개입니다", "강남구 학동로 2 시간이 걸려요",
                     "서울 강남대로 2 시간에 한 번 버스가 와요", "강남구 학동로 2 시간입니다", "입금 123456" + "7890원만"):
            self.assertEqual(bulk.screen(text), (text, ""), text)

    def test_an_address_is_found_whatever_ending_stands_behind_it(self):
        ends = ("", ".", "에서", "에는", "로", "으로", "이", "이에요", "입니다", "예요", "인데", "인가요", "은", "는", "을", "를", "의", "까지", "부터", "도", "와", "과",
                "랑", "이랑", "하고", "쪽으로", "앞", "옆", "뒤", " 근처", "빌딩", "아파트", "번지", "요", "네요", "가 맞나요", "라고 적었어요", "나 154", "보다", "맞은편",
                "라서", "라는데", "거든요", "던데요", "였어요", "래요", "지요", "맞나요", "한테 보냈어요", "밖에 없어요", "말고", "도 되나요", "ㅠㅠ", "처럼", "대신", "배송", "주차장",
                "원룸", "장미빌라", "사는데", "자이", "국밥집", "(302호)", " 302호")
        for place in ("강남구 역삼동 " + "123-4", "강남구 역삼동 " + "123", "강남구 테헤란로 " + "152", "강남구, 테헤란로 " + "152-3", "서울 역삼동 " + "123-4",
                      "서울 테헤란로 " + "152", "경기 성남 분당 판교역로 " + "235", "중구 세종대로 지하 " + "189"):
            for end in ends:
                with self.subTest(place + end):
                    self.assertEqual(bulk.screen(place + end), ("", "personal data: address"))
                    self.assertNotRegex(bulk.screen(place + end, mask=True)[0].replace("154", "").replace("302", ""), r"\d{3}")

    def test_what_counts_something_is_no_address(self):
        for front in ("강남구 역삼동 ", "서울 매매가로 ", "역시 기대대로 ", "경기 후반부로 ", "다시 이동 "):
            for count in ("3개", "3명", "5분", "3일", "2점", "3번", "2년", "3월", "2주", "2배", "300원", "2시", "10초", "2호점", "2호선", "3단지", "5장", "10평", "3인분",
                          "3만 원", "3억", "3개월", "3번째", "2번 출구", "3가지", "12가구", "3마리", "3-4명", "10-20분", "2-3일", "3-4시간", "3-4만 원", "3-4번", "2-3주",
                          "20-30%", "3-4골", "3~4명", "3.5km", "30%", "1,000원", "10:30", "3나노", "3라운드", "3호기", "3연패", "2루타", "3쿼터", "3사 협의",
                          "3자 대결", "12-15열", "300석", "3박 4일", "3학기", "10문제", "5리터", "300그램", "30프로", "100달러", "3동", "20만 명", "20만명", "20여 곳", "3화",
                          "5성급", "3입"):
                with self.subTest(front + count):
                    self.assertEqual(bulk.screen(front + count), (front + count, ""))

    def test_the_guide_names_what_is_found_and_what_is_missed(self):
        guide = (Path(__file__).resolve().parents[1] / "docs" / "label-many.md").read_text(encoding="utf-8")
        row = next(line for line in guide.splitlines() if line.startswith("| `held: personal data: "))
        found = [text for text in re.findall("`([^`]+)`", row) if re.search(r"\d", text)]
        listed = guide.split("다음 모양도 찾지 못하고 그대로 보냅니다.\n\n", 1)[1].split("\n\n", 1)[0]
        missed = [text for text in re.findall("`([^`]+)`", listed) if re.search(r"\d", text)]
        self.assertEqual((len(found), len(missed)), (4, 5))
        for text in found:
            self.assertEqual(bulk.screen(text), ("", "personal data: address"))
        for text in missed:
            self.assertEqual(bulk.screen(text), (text, ""))

    def test_an_address_is_found_with_a_flat_behind_it(self):
        for end in (", 302호로 보내 주세요", ",302호", ",101동 1203호", ", 5층", " 3층", "(302호)"):
            for road in ("강남구 테헤란로 " + "152", "서울 세종대로 " + "110"):
                self.assertEqual(bulk.screen(road + end), ("", "personal data: address"), road + end)
                self.assertTrue(bulk.screen(road + end, mask=True)[0].startswith("<ADDRESS>"), road + end)

    def test_everyday_texts_are_not_held(self):
        for text in self.FREE:
            with self.subTest(text):
                sent, held = bulk.screen(text)
                self.assertEqual(held, "")
                self.assertTrue(sent)

    def test_hidden_characters_are_taken_out(self):
        self.assertEqual(bulk.screen("배\u200b송 \u202e언제\U000e0041"), ("배송 언제", ""))
        self.assertEqual(bulk.screen("비밀\u200b번호: " + "무지개")[1], "password, key or personal number")
        self.assertEqual(bulk.screen("전화 ０１０-１２３４-" + "５６７８")[1], "personal data: phone")
        self.assertEqual(bulk.screen(" \u200b ")[1], "empty")
        self.assertIn("longer than", bulk.screen("가" * (bulk.MAX_TEXT + 1))[1])

    def test_a_list_of_numbers_is_replaced_to_its_end(self):
        for n in (1, 2, 30):
            listed = "입금 계좌: " + ", ".join(f"110-{100 + i}-{A}56" for i in range(n))
            self.assertEqual(bulk.screen(listed, mask=True), ("입금 계좌: " + ", ".join(["<ACCOUNT>"] * n), ""))
        self.assertEqual(bulk.screen("강남구 가읍 가리 1" * 300, mask=True), ("", "personal data: address"))

    def test_screening_stays_quick_on_odd_input(self):
        start = time.process_time()
        for junk in ("1" * 4000, "1 " * 2000, "a@" * 2000, "가로 1" * 1000, "http://" * 570, "비밀번호는 " * 600, "A b " * 1000, "1-" * 2000,
                     "가시 가" * 800, "계좌 " * 1300, f"입금{A}567890" * 280, "은행 1-2-3-4-5-6-7-8-9-" * 190, "여권 A" * 900, "강남구 역삼동 " * 480,
                     "가시 " * 1300, "010-" * 1000, "82 " * 1300, "+1 2" * 1000, "구 " + " " * 3990, "가구" + " " * 3990 + "가동",
                     "강남구 가읍 가리 1" * 300, "._-" * 1300, "0" + "-" * 3900, "서울 " * 1300, "서울 가나 가로 1" * 400, "가시 가로 1가 1" * 400,
                     "으로" * 2000, "가시 으로 1" * 500, "1 - " * 1000, "1  " * 1300, "계좌 " + "1 " * 1900):
            bulk.screen(junk)
            bulk.screen(junk, mask=True)
        self.assertLess(time.process_time() - start, 10)


class Program(unittest.TestCase):
    def test_it_starts_alone_and_ignores_files_in_the_current_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            at = Path(folder)
            (at / "decision_router").mkdir()
            for name in ("json.py", "csv.py", "decision_router/__init__.py"):
                (at / name).write_text("raise SystemExit('a planted file was loaded')\n", encoding="utf-8")
            (at / "items.txt").write_text("배송 언제 와요\n", encoding="utf-8")
            (at / "job.json").write_text(json.dumps(JOB), encoding="utf-8")
            env = {k: v for k, v in os.environ.items() if k != "BIZROUTER_API_KEY"}
            done = subprocess.run([sys.executable, "-I", "-B", str(SCRIPTS / "label.py"), "check", "items.txt", "--job", "job.json"],
                                  cwd=at, env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("1 rows, text in column text", done.stdout)


if __name__ == "__main__":
    unittest.main()
