"""No place that hands text to the service may hand over the request itself.

What may leave: names of marker groups, fixed questions, the labels and catalog entries the person wrote in
the settings, and text marked with <route-input> when allow_selected_text is on. Each case below drives
router.route() to one or more sending places with a client that only records. The request holds made-up words,
so a word that turns up in anything the client received came from the request. Every case also runs a second
time with other made-up words: what is sent must be the same to the letter, so a shortened, hashed or counted
form of the request fails as well. CoverageTests reads the source and fails when a sending place has no case.
"""

import ast
import contextlib
from dataclasses import dataclass, field
import os
from pathlib import Path
import sys
import tempfile
import time
import unicodedata
import unittest
from unittest.mock import patch

from decision_router import inputs, router
from decision_router.providers import EMBED, GEMINI, JEV, PPLX, RERANK, ProviderError


PACKAGE = Path(router.__file__).resolve().parent
SENDING = ("decide", "embed", "rerank", "rerank_scored")
# Two sets of (words that open the request, words that close it, marked words, session). One word is written
# full-width and one holds a zero-width space: the router compares a normalised copy of the request.
WORDS = (("Quorvexil zambrinto", "괴뤼묵돌 Ｆｌｕｍｗｏｃｋ pryd\u200bgelm", "Wexcombria tulverane 벼뤼쿵잔", "Hesk-Vundrosk"),
         ("Bexholmar", "쫘렙돈 Ｖｕｎｄｅｒｍｏｔ dra\u200bquilt snorvane jibbrel", "Ockwistle 뀨댐봇", "Trivandole"))
BODY = "glimmerbody"  # entry bodies are used for the local word search only
CATALOG = [
    {"name": "orders.lookup", "description": "Look up purchase orders.", "body": BODY},
    {"name": "calendar.list", "description": "List meetings by date.", "examples": ["meetings next week"]},
    {"name": "mail.send", "description": "Send a message."},
]
LABELS = {"finance": "money and invoices", "people": "staff and hiring"}
SAFE_TOPIC = set(inputs.SIGNALS) | {"unspecified user request"}


def forms(text):
    """The ways a piece of text may be written and still be that text."""
    plain = inputs.normalize_for_scan(text)
    found = {text.casefold(), unicodedata.normalize("NFKC", text).casefold(), plain.casefold(),
             unicodedata.normalize("NFD", plain).casefold(), ascii(plain.casefold())[1:-1], ascii(plain)[1:-1].casefold()}
    return found | {"".join(ch for ch in form if ch.isalnum()) for form in found}


def strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, (bytes, bytearray)):
        yield bytes(value).decode("utf-8", "replace")
    elif isinstance(value, dict):
        for key, inner in value.items():
            yield from strings(key)
            yield from strings(inner)
    elif isinstance(value, (list, tuple, set, frozenset)):
        for inner in value:
            yield from strings(inner)
    elif value is not None and type(value) not in (bool, int, float):
        raise AssertionError(f"the client received a {type(value).__name__}")


class Recorder:
    """A client that sends nothing. It keeps what it was given and the source line that gave it."""

    def __init__(self, case):
        self.case, self.calls = case, []
        self.deadline = time.monotonic() + 60.0
        self.sliced = False

    def _note(self, op, args, kwargs):
        frame = sys._getframe(2)
        self.calls.append({"op": op, "args": args, "kwargs": kwargs, "sliced": self.sliced,
                           "place": (Path(frame.f_code.co_filename).name, frame.f_lineno)})

    @contextlib.contextmanager
    def time_slice(self, seconds):
        self.sliced = True
        try:
            yield
        finally:
            self.sliced = False

    def decide(self, model, state, questions, *args, **kwargs):
        self._note("decide", (model, state, questions, *args), kwargs)
        plan = self.case.answers.get(model, 0.99)
        if isinstance(plan, str):
            raise ProviderError(plan, "after_send")
        pick, confidence = plan if isinstance(plan, tuple) else (0, plan)
        answers = {}
        for qid, question in questions.items():
            if question["type"] == "noul":
                answers[qid] = {"type": "noul", "noul": 0.02 if qid == "already_resolved" else 0.98}
            elif question["type"] == "score":
                answers[qid] = {"type": "score", "score": 2.0, "confidence": confidence}
            else:
                labels = list(question["criteria"])
                choice = pick if isinstance(pick, str) else labels[pick]
                rest = (1.0 - confidence) / (len(labels) - 1)
                answers[qid] = {"type": "choice", "choice": choice, "confidence": confidence,
                                "probabilities": {name: confidence if name == choice else rest for name in labels}}
        return answers

    def embed(self, texts, *args, **kwargs):
        self._note("embed", (list(texts), *args), kwargs)
        return [[1.0, len(text) % 7 / 10, len(text) % 3 / 10] for text in texts]

    def rerank_scored(self, query, documents, *args, **kwargs):
        self._note("rerank_scored", (query, list(documents), *args), kwargs)
        return [(index, 0.9 - index / 10) for index in range(len(documents))]


class OrderOnly(Recorder):
    """A client of the older kind: the reranker returns an order without scores."""

    def __getattribute__(self, name):
        if name == "rerank_scored":
            raise AttributeError(name)
        return super().__getattribute__(name)

    def rerank(self, query, documents, *args, **kwargs):
        self._note("rerank", (query, list(documents), *args), kwargs)
        return list(range(len(documents)))


@dataclass(frozen=True)
class Case:
    name: str
    text: str                # {0} and {1} are the made-up words
    steps: tuple             # what the client is asked for while nothing is marked
    settings: dict = field(default_factory=dict)
    answers: dict = field(default_factory=dict)  # model -> confidence, (choice, confidence) or error code
    client: type = Recorder


SEARCH = ("query", "documents", "rerank_scored")
CASES = (
    Case("first decision", "{0} hello there {1}", (JEV,)),
    Case("no marker at all", "{0} {1}", (JEV,)),
    Case("first decision with a time slice", "{0} hello there {1}", (JEV,), {"first_attempt_seconds": 2.0}),
    Case("second model after a failure", "{0} hello there {1}", (JEV, GEMINI), answers={JEV: "transport"}),
    Case("extra questions beside the decision", "{0} hello there {1}", (JEV,), {"remindability": {"enabled": True}}),
    Case("labels with a topic", "{0} classify the meetings {1}", (JEV,), {"labels": LABELS}),
    Case("labels without a topic", "{0} classify {1}", (JEV,), {"labels": LABELS}),
    Case("budget labels", "{0} budget tagging {1}", (router.WIZ,), {"labels": LABELS}),
    Case("labels, review and third model", "{0} classify the meetings {1}", (JEV, GEMINI, PPLX),
         {"labels": LABELS, "conflict_tiebreaker": True}, {JEV: (0, 0.51), GEMINI: (1, 0.51), PPLX: (1, 0.9)}),
    Case("review", "{0} hello there {1}", (JEV, GEMINI), answers={JEV: 0.51, GEMINI: 0.9}),
    Case("third model", "{0} hello there {1}", (JEV, GEMINI, PPLX), {"conflict_tiebreaker": True},
         {JEV: (0, 0.51), GEMINI: (1, 0.51), PPLX: (1, 0.9)}),
    Case("tool search", "{0} find a tool {1}", SEARCH),
    Case("tool search, order only", "{0} find a tool {1}", ("query", "documents", "rerank"), client=OrderOnly),
    Case("tool search with every local aid", "{0} find a tool {1}", SEARCH,
         {"hubness_norm": "csls", "tool_adjust": {"enabled": True}, "score_axes": True, "usage_boost_cap": 0.5,
          "familiarity": {"k": 2}, "content_key_order": True, "catalog_lint": "flag", "report_detail": True}),
    Case("rerank the whole catalog", "{0} rerank {1}", ("rerank_scored",)),
    Case("rerank the named entries", "{0} orders.lookup or calendar.list {1}", ("rerank_scored",)),
    Case("named entry, answered locally", "{0} orders.lookup {1}", (), {"exact_name_fast_path": True}),
    Case("tool search after the decision", "{0} hello there {1}", (JEV, *SEARCH), answers={JEV: ("needs_tool", 0.99)}),
)
# These places need marked text that may be sent; with sending off the same settings take the other way.
MARKED_CASES = (
    Case("one question per entry", "{0} find a tool {1}", ("query", "documents", JEV), {"tool_need_check": True}),
    Case("claim", "{0} yes/no {1}", (JEV,)),
    Case("rubric", "{0} score {1}", (JEV,)),
    Case("long marked text on the specialty route", "{0} hello {1}", (PPLX,), {"specialty_routing": True}),
)


def steps_of(calls):
    """What the client was asked for, in order. Entries with and without examples are embedded in two requests."""
    names = []
    for call in calls:
        if call["op"] == "decide":
            names.append(call["args"][0])
        elif call["op"] == "embed":
            name = "query" if call["kwargs"].get("query") else "documents"
            if name == "query" or names[-1:] != [name]:
                names.append(name)
        else:
            names.append(call["op"])
    return tuple(names)


def run(case, words, *, marked=None, **settings):
    """One submission in an empty state folder. Returns the recorded calls and the texts given to _tools."""
    opening, closing, _, session = words
    prompt = case.text.format(opening, closing)
    if marked is not None:
        prompt = prompt.replace(opening, f"{opening} <route-input>{marked}</route-input>", 1)
    client, handed, real = case.client(case), [], router._tools

    def tools(client_given, state, *args, **kwargs):
        handed.append(state)
        return real(client_given, state, *args, **kwargs)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        environment = {"DR_STATE_DIR": tmp, "DR_CONFIG": str(Path(tmp, "none.json")), "HOME": tmp, "USERPROFILE": tmp,
                       "BIZROUTER_API_KEY": "unit-only-credential"}
        with (patch.dict(os.environ, environment), patch.object(router, "Client", lambda *a, **k: client),
              patch.object(router, "_tools", tools),
              patch.object(router.catalog, "config",
                           return_value={"catalog": CATALOG, "rerank_min_score": 0.2, **case.settings, **settings})):
            outcome = router.route(prompt, session)
    return outcome, client.calls, handed


class NothingLeaks(unittest.TestCase):
    def assert_absent(self, words, sent, where):
        for text in strings(sent):
            written = forms(text)
            for word in " ".join(words).split():
                for needle in forms(word):
                    self.assertFalse(any(needle in form for form in written), f"{where}: {word!r} in {text[:200]!r}")

    def check(self, case, steps, *, marked=(None, None), may_send=False, **settings):
        """Run with both word sets; nothing from outside the mark may leave, nor the marked text unless it may."""
        sent = []
        for words, text in zip(WORDS, marked):
            outcome, calls, handed = run(case, words, marked=text, **settings)
            self.assertFalse(outcome.failed, outcome.message)
            if steps is not None:
                self.assertEqual(steps_of(calls), steps)
            # The query given to the tool step counts too, where the step answers without asking.
            given = [(call["op"], call["args"], call["kwargs"]) for call in calls] + [("tools", handed)]
            forbidden = [words[0], words[1], words[3], BODY]
            if text is not None and not may_send:
                forbidden.append(text)
            self.assert_absent(forbidden, given, case.name)
            if not may_send:
                self.assert_topics_only(calls, handed)
            sent.append(given)
        self.assertEqual(sent[0], sent[1], "what is sent depends on the words of the request")
        return calls

    def assert_topics_only(self, calls, handed):
        states = list(handed)
        for call in calls:
            if call["op"] == "decide":
                states.append(call["args"][1])
            elif call["op"] != "embed":
                states.append(call["args"][0])
            elif call["kwargs"].get("query"):
                states.extend(call["args"][0])
        for state in states:
            topics = state.removeprefix("Local intent descriptors: ").removeprefix("The request concerns ").rstrip(".")
            self.assertLessEqual(set(topics.split(", ")), SAFE_TOPIC, state)

    def test_a_request_without_marked_text(self):
        for case in CASES:
            with self.subTest(case.name):
                self.check(case, case.steps)

    def test_marked_text_while_sending_is_off(self):
        for case in CASES:
            with self.subTest(case.name):
                self.check(case, case.steps, marked=(WORDS[0][2], WORDS[1][2]), allow_selected_text=False)

    def test_marked_text_while_sending_is_off_where_a_mark_is_needed(self):
        for case, steps in zip(MARKED_CASES, (SEARCH, (JEV,), (JEV,), (JEV,))):
            with self.subTest(case.name):
                long = "x" * router.LONG_STATE_CHARS if "long" in case.name else ""
                self.check(case, steps, marked=(WORDS[0][2] + long, WORDS[1][2] + long), allow_selected_text=False)

    def test_only_the_marked_text_leaves_when_sending_is_on(self):
        text = "kestrel ledger totals"
        for case in CASES + MARKED_CASES:
            with self.subTest(case.name):
                long = " and more" * 100 if "long" in case.name else ""
                calls = self.check(case, case.steps, marked=(text + long,) * 2, may_send=True, allow_selected_text=True)
                for call in calls:
                    state = call["args"][1] if call["op"] == "decide" else call["args"][0]
                    if call["op"] != "embed" or call["kwargs"].get("query"):
                        self.assertEqual(state, [text + long] if call["op"] == "embed" else text + long)

    def test_marked_text_that_is_held_back_stays_here(self):
        # Two marks, or an address in the text: the router falls back to marker names.
        for spoiled in ("{} </route-input> <route-input> {}", "{} wren@example.com {}"):
            marked = [spoiled.format(words[2], "grunthold") for words in WORDS]
            for case in CASES:
                with self.subTest(case.name, spoiled=spoiled):
                    self.check(case, case.steps, marked=marked, allow_selected_text=True)

    def test_a_cleaned_mark_leaves_without_what_was_removed(self):
        marked = ["kestrel ledger of " + name + "@example.com today" for name in ("wrenfold", "jostabel")]
        for case in CASES + MARKED_CASES[:3]:
            with self.subTest(case.name):
                calls = self.check(case, case.steps, marked=marked, may_send=True, allow_selected_text=True,
                                   sanitize_selected_text=True)
                self.assert_absent(["wrenfold jostabel"], [(call["args"], call["kwargs"]) for call in calls], case.name)
                self.assertTrue(all("kestrel ledger of <EMAIL> today" in list(strings(call["args"])) for call in calls
                                    if steps_of([call]) != ("documents",)))


class CoverageTests(unittest.TestCase):
    """Every source line that hands something to the client is reached by a case above."""

    def places(self):
        found = {}
        for path in sorted(PACKAGE.glob("*.py")):
            if path.name == "evaluate.py":  # the offline evaluation; the router never loads it
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in SENDING
                        and not (isinstance(node.func.value, ast.Name) and node.func.value.id.endswith("_module"))):
                    found[path.name, node.lineno] = (node.func.attr, node.end_lineno)
        return found

    def test_every_sending_line_has_a_case(self):
        places, reached = self.places(), set()
        self.assertGreaterEqual(len(places), 9)
        runs = [(case, {}) for case in CASES]
        runs += [(case, {"marked": "kestrel ledger totals", "allow_selected_text": True}) for case in MARKED_CASES]
        for case, more in runs:
            for call in run(case, WORDS[0], **more)[1]:
                name, line = call["place"]
                reached |= {(file, first) for (file, first), (op, last) in places.items()
                            if file == name and first <= line <= last and op == call["op"]}
        missing = sorted(f"{file}:{line} {places[file, line][0]}" for file, line in set(places) - reached)
        self.assertEqual(missing, [], "add a case that reaches these places")

    def test_the_recorder_finds_a_word_in_any_spelling(self):
        check = NothingLeaks().assert_absent
        for leak in ("x QUORVEXIL y", "quorvexil", "Ｑｕｏｒｖｅｘｉｌ", "quor\u200bvexil", "quor-vexil", "괴뤼묵돌",
                     unicodedata.normalize("NFD", "괴뤼묵돌"), ascii("괴뤼묵돌")):
            with self.subTest(leak), self.assertRaises(AssertionError):
                check(["Quorvexil 괴뤼묵돌"], [{"state": (leak,)}], "here")
        check(["Quorvexil"], [{"state": "calendar or meetings"}, None, 1, True], "here")


if __name__ == "__main__":
    unittest.main()
