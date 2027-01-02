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
import subprocess
import sys
import tempfile
import threading
import time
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

    def test_known_labels_are_compared_and_never_sent(self):
        self.items([["1", "배송 언제 와요", "배송"], ["2", "반품할래요", "기타"], ["3", "안녕하세요", ""]], header=("id", "text", "right"))
        said = self.run_all("--known", "right")[1]
        self.assertIn("against column right: 1 of 2 the same (50 %); of the 2 sure rows 1 (50 %)", said)
        self.assertIn("row 2: 기타 in the file, 반품 (0.950) here", said)
        self.assertNotIn("right", "".join(self.service.bodies))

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
        together = threading.Barrier(12)
        self.service.rule = lambda text, n, model: (together.wait(20), refused("rate_limit", retry_after=1))[1] if n <= 12 else None
        code, said = self.run_all("--workers", "12")
        self.assertEqual(code, 0, said)
        self.assertEqual({json.loads(body)["model"] for body in self.service.bodies}, {bulk.MODEL})
        self.assertEqual(len(self.service.bodies), 24 + 12)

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
        self.assertLessEqual(len(self.service.bodies), bulk.GIVE_UP_AT_ONCE + bulk.SILENT_AT_ONCE + 4)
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
                            (("run", "items.csv", "--job", "job.json", "--out", "items.csv", "--send"), "another file than ITEMS"),
                            (("run", "items.csv", "--job", "job.json", "--out", "out.csv", "--send", "--mask"), "another question")):
            code, said = self.tool(*args)
            self.assertEqual(code, 1, said)
            self.assertIn(words, said)
        self.assertEqual((self.at / "out.csv").read_bytes(), before)
        (self.at / "out.csv").write_bytes(before + b"9,by hand,,,,,\r\n")
        for args in (("run", "items.csv", "--job", "job.json", "--out", "out.csv", "--send"), ("fix", "out.csv", "1=기타")):
            code, said = self.tool(*args)
            self.assertEqual(code, 1)
            self.assertIn("was changed after it was written", said)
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
        self.assertEqual([line.split("\t")[0].strip() for line in said], ["3 rows are not sure:", "3", "2", "4"])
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

    def test_the_answers_file_holds_no_text(self):
        self.items([["1", "배송 언제 와요"]])
        self.run_all()
        self.assertNotIn("언제", (self.at / "out.csv.answers.jsonl").read_text(encoding="utf-8"))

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
                         f"계좌번호 : 110 - 123 - {A}56", f"110–123–{A}56 계좌로", f"농협 302-{A}-{B}-11 홍길동", f"2034-12-{A}56 통장"),
        "passport number": (f"여권번호 M{A}{B} 입니다", f"M123A{A} 이 제 여권번호예요", f"passport no. M{A}{B}", f"여권: m{A}{B}", f"여권번호 M {A}{B}"),
        "driving licence number": (f"운전면허 11-12-{A}56-01", f"11-12-{A}56-01 면허증", f"면허 11–12–{A}56–01"),
        "address": ("부산시 해운대구 우동 " + "1408", "서울 강남구 역삼동 " + "123-4로 보내 주세요", "경북 의성군 의성읍 후죽리 " + "123입니다",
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
            "누르면 화면 2 표시", "역시 우리 1등")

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

    def test_screening_stays_quick_on_odd_input(self):
        start = time.perf_counter()
        for junk in ("1" * 4000, "1 " * 2000, "a@" * 2000, "가로 1" * 1000, "http://" * 570, "비밀번호는 " * 600, "A b " * 1000, "1-" * 2000,
                     "가시 가" * 800, "계좌 " * 1300, f"입금{A}567890" * 280, "은행 1-2-3-4-5-6-7-8-9-" * 190, "여권 A" * 900, "강남구 역삼동 " * 480,
                     "가시 " * 1300, "010-" * 1000, "82 " * 1300, "+1 2" * 1000, "구 " + " " * 3990, "가구" + " " * 3990 + "가동",
                     "강남구 가읍 가리 1" * 300, "._-" * 1300, "0" + "-" * 3900):
            bulk.screen(junk)
            bulk.screen(junk, mask=True)
        self.assertLess(time.perf_counter() - start, 5)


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
