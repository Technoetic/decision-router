"""The hook asks a model only about text that the person marked and allowed to be sent."""

import contextlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from decision_router import cache, catalog, notices, providers, router
from decision_router.providers import EMBED, GEMINI, JEV, RERANK


ROOT = Path(__file__).resolve().parents[1]
HOOK = str(ROOT / "hook.py")
MARKED = "이 글을 봐 줘 <route-input>내일 오전 회의 일정을 정리할 글</route-input>"
PLAIN = ("네", "ok", "이어서", "고마워", "회의 안내문을 작성해 줘", "내일 회의 일정을 찾아 줘", "Fix the failing test",
         "find a tool to search orders", "도구를 추천해 줘")
TASK_DONE = "<task-notification>\n<task-id>b1</task-id>\n</task-notification>"
RULES = '[[rule]]\nname = "%s"\naction_class = "*"\nenforce = "%s"\n'


class _Reply:
    """One answer of the service. Each connection gives the next of `_Wire.answers`."""
    status, length, will_close = 200, None, True

    def __init__(self, body):
        if isinstance(body, int):
            self.status, body = body, {}
        self.left = json.dumps(body).encode("utf-8")

    def getheader(self, name, default=None):
        return "30" if name == "Retry-After" else default

    def read1(self, size):
        data, self.left = self.left[:size], self.left[size:]
        return data

    def close(self):
        pass


class HookCase(unittest.TestCase):
    """Run hook.py as a program would, with a home folder of its own and no network."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        self.state = self.home / ".decision-router" / "state"
        clean = {name: value for name, value in os.environ.items()
                 if not name.startswith(("DR_", "AVDR_", "AVPR_", "BIZROUTER"))}
        env = patch.dict(os.environ, {**clean, "HOME": str(self.home), "USERPROFILE": str(self.home),
                                      "BIZROUTER_API_KEY": "unit-only-credential"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.answers, self.sent, self.opened, self.turn = [], [], 0, 0
        case = self

        class Connection:
            def __init__(self, host, timeout=None):
                case.opened += 1
                self.sock = None

            def connect(self):
                pass

            def request(self, method, path, body=None, headers=None):
                case.sent.append(json.loads(body))

            def getresponse(self):
                answer = case.answers.pop(0)
                return _Reply(answer(case.sent[-1]) if callable(answer) else answer)

            def close(self):
                pass

        wire = patch.object(providers.http.client, "HTTPSConnection", Connection)
        wire.start()
        self.addCleanup(wire.stop)

    def settings(self, **values):
        folder = self.home / ".decision-router"
        folder.mkdir(exist_ok=True)
        (folder / "config.json").write_text(json.dumps(values), encoding="utf-8")

    def payload(self, host, prompt, session="s1"):
        self.turn += 1
        if host == "agy":
            return {"hookEventName": "PreInvocation", "conversationId": session, "invocationNum": 0,
                    "initialNumSteps": self.turn, "submissionId": str(self.turn), "lastUserInput": prompt}
        return {"hook_event_name": "UserPromptSubmit", "session_id": session, "prompt": prompt,
                "prompt_id" if host == "claude" else "turn_id": str(self.turn)}

    def hook(self, prompt, *, host="claude", session="s1", payload=None):
        event = json.dumps(payload or self.payload(host, prompt, session)).encode("utf-8")
        stdin, out = io.TextIOWrapper(io.BytesIO(event)), io.StringIO()
        with patch("sys.stdin", stdin), contextlib.redirect_stdout(out), patch("sys.argv", [HOOK, host]):
            runpy.run_path(HOOK, run_name="__main__")
        return json.loads(out.getvalue())


def choice(name, confidence=0.95, model=JEV, cost=0.0123):
    """A valid reply to a question with fixed labels."""
    def reply(request):
        (qid, question), = request["questions"].items()
        labels = question["criteria"]
        rest = (1 - confidence) / (len(labels) - 1)
        return {"model": model, "usage": {"input_tokens": 9, "output_tokens": 1,
                                          **({} if cost is None else {"cost": cost})},
                "answers": {qid: {"type": "choice", "choice": name, "confidence": confidence,
                                  "probabilities": {key: confidence if key == name else rest for key in labels}}}}
    return reply


class NothingIsSent(HookCase):
    def assert_quiet(self, result):
        self.assertEqual(result, {})
        self.assertEqual((self.opened, self.sent), (0, []))

    def test_default_settings_never_open_a_connection(self):
        for host in ("claude", "codex", "agy"):
            for prompt in PLAIN:
                with self.subTest(host=host, prompt=prompt):
                    self.assert_quiet(self.hook(prompt, host=host))
        self.assertFalse(self.state.exists(), "no record either")
        self.settings(allow_selected_text=True, rerank_max_results=3)
        for prompt in PLAIN:
            self.assert_quiet(self.hook(prompt))
        self.assertFalse(self.state.exists())

    def test_the_engine_itself_is_quiet_without_marked_text(self):
        # The same through route(), which the fast end of hook.py does not reach.
        for settings in ({}, {"allow_selected_text": True}, {"ask_without_text": False}):
            self.settings(**settings)
            for prompt in PLAIN:
                self.assertEqual(router.route(prompt, only_allowed_text=True), router.Outcome("", silent=True))
        self.assertEqual(self.opened, 0)

    def test_a_turn_that_a_program_started(self):
        self.settings(allow_selected_text=True, ask_without_text=True)
        for prompt in (TASK_DONE, "x" * 850 + TASK_DONE, "[SYSTEM NOTIFICATION - NOT USER INPUT]\n" + MARKED,
                       TASK_DONE + MARKED, "\n[SYSTEM NOTIFICATION] code"):
            self.assert_quiet(self.hook(prompt))
        self.answers = [choice("write")]
        self.assertTrue(self.hook("x" * 950 + TASK_DONE + MARKED))  # talking about one is no notification
        self.assertEqual(self.opened, 1)

    def test_marked_text_with_sending_off_or_held(self):
        secret = "pass" + "word is hunter2!"
        for settings, prompt in (({}, MARKED), ({"allow_selected_text": False}, MARKED),
                                 ({"allow_selected_text": False, "ask_without_text": True}, "코드 " + MARKED),
                                 ({"allow_selected_text": True}, f"<route-input>my {secret}</route-input>"),
                                 ({"allow_selected_text": True, "ask_without_text": True},
                                  f"코드 <route-input>my {secret}</route-input>"),
                                 ({"allow_selected_text": True}, f"<route-input>{'a b ' * 401}</route-input>"),
                                 ({"allow_selected_text": True}, MARKED + MARKED),
                                 ({"allow_selected_text": True}, "<ROUTE-INPUT>열린 채로")):
            for host in ("claude", "codex", "agy"):
                with self.subTest(settings=settings, prompt=prompt[:40], host=host):
                    self.settings(**settings)
                    result = self.hook(prompt, host=host, session=str(self.turn))
                    self.assertEqual(list(result), ["injectSteps" if host == "agy" else "systemMessage"])
                    self.assertNotIn(secret, json.dumps(result))
        self.assertEqual(self.opened, 0)

    def test_ask_without_text_needs_a_marker(self):
        self.settings(ask_without_text=True)
        for prompt in ("네", "ok", "이어서"):
            self.assert_quiet(self.hook(prompt))

    def test_settings_that_cannot_be_applied(self):
        for settings in ({"daily_call_limit": 5}, {"allow_selected_text": "yes"}, {"daily_call_cap": 0},
                         {"daily_cost_cap_usd": 1}, {"boundaries": {"enabled": "yes"}}):
            with self.subTest(settings=settings):
                self.settings(**{"allow_selected_text": True, **settings})
                result = self.hook(MARKED, session=str(self.turn))
                self.assertEqual(list(result), ["systemMessage"])
                self.assertIn("고칠 때까지 아무것도 보내지 않습니다.", result["systemMessage"])
                self.assertLess(len(result["systemMessage"]), 260)
        self.assertEqual(self.opened, 0)


class MarkedTextIsAskedAbout(HookCase):
    def test_the_text_and_nothing_else_is_sent(self):
        self.settings(allow_selected_text=True)
        self.answers = [choice("write")]
        result = self.hook(MARKED)
        self.assertEqual([request["state"] for request in self.sent], ["내일 오전 회의 일정을 정리할 글"])
        self.assertEqual(result["hookSpecificOutput"]["additionalContext"],
                         router.ADVICE + JEV + " | task: write")
        self.assertIn(f"{JEV}에 보내 물었습니다. 답: write 95%. 요금 0.012원.", result["systemMessage"])

    def test_the_notice_names_both_models_that_got_the_text(self):
        self.settings(allow_selected_text=True)
        self.answers = [choice("write", 0.6), choice("write", 0.9, GEMINI)]
        notice = self.hook(MARKED)["systemMessage"]
        self.assertEqual([request["model"] for request in self.sent], [JEV, GEMINI])
        self.assertIn(f"{JEV}, {GEMINI}에 보내 물었습니다. 답: write ", notice)

    def test_a_wrong_setting_is_left_out_and_the_others_apply(self):
        self.settings(allow_selected_text=True, rrf_k="many", fusion=3)
        self.answers = [choice("write"), choice("write")]
        result = self.hook(MARKED)
        self.assertEqual(self.opened, 1)
        for name in ("rrf_k", "fusion"):
            self.assertIn(f"{name} 값을 쓸 수 없습니다", result["systemMessage"])
        self.assertIn("이 값은 빼고 진행합니다.", result["systemMessage"])
        self.assertIn("task: write", result["hookSpecificOutput"]["additionalContext"])

    def test_clarify_is_never_passed_on(self):
        self.settings(allow_selected_text=True, ask_without_text=True)
        self.answers = [choice("clarify")]
        result = self.hook(MARKED)
        self.assertEqual(list(result), ["systemMessage"])
        self.assertIn("답: 알릴 것이 없음.", result["systemMessage"])
        self.answers = [choice("clarify")]
        self.assertEqual(self.hook(MARKED, host="agy"), {})
        self.answers = [choice("clarify")]
        self.assertEqual(self.hook("코드를 고쳐 줘"), {})
        self.assertEqual(self.opened, 3)

    def test_one_clarify_of_two_answers_leaves_the_other(self):
        self.settings(allow_selected_text=True)
        self.answers = [choice("clarify", 0.5), choice("code", 0.95, GEMINI)]
        result = self.hook(MARKED)
        advice = result["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(advice, router.ADVICE + GEMINI + " | task: code")
        self.assertIn(f"{GEMINI}에 보내", result["systemMessage"])
        self.assertIn("요금 0.025원", result["systemMessage"])
        self.answers = [choice("code", 0.5), choice("clarify", 0.95, GEMINI)]
        self.assertEqual(list(self.hook(MARKED)), ["systemMessage"])

    def test_ask_without_text_sends_the_marker_names_only(self):
        self.settings(ask_without_text=True)
        self.answers = [choice("write")]
        result = self.hook("회의 안내문을 작성해 줘")
        self.assertIn("task: write", result["hookSpecificOutput"]["additionalContext"])
        self.assertNotIn("systemMessage", result)
        self.assertTrue(self.sent[0]["state"].startswith("Local intent descriptors: "))
        self.assertNotIn("회의", json.dumps(self.sent, ensure_ascii=False))

    def test_a_failed_review_keeps_the_first_answer(self):
        self.settings(allow_selected_text=True)
        self.answers = [choice("write", 0.5), 500]
        result = self.hook(MARKED)
        self.assertIn("task: write", result["hookSpecificOutput"]["additionalContext"])
        self.assertIn("답: write 50%", result["systemMessage"])


class Boundaries(HookCase):
    def rule(self, enforce, **settings):
        path = self.home / "rules.toml"
        path.write_text(RULES % ("mine", enforce), encoding="utf-8")
        self.settings(boundaries={"enabled": True, "path": str(path)}, **settings)

    def test_rules_work_without_marked_text_and_send_nothing(self):
        self.rule("ask")
        for prompt in PLAIN:
            result = self.hook(prompt)
            self.assertEqual(result["hookSpecificOutput"]["additionalContext"],
                             "[boundary: ask (mine) — approval required before acting]")
            self.assertNotIn("systemMessage", result)
        for enforce in ("deny", "allow"):
            self.rule(enforce)
            self.assertEqual(self.hook(PLAIN[4]), {})
        self.rule("deny", allow_selected_text=True)
        self.assertEqual(self.hook(MARKED), {})
        self.assertEqual(self.opened, 0)

    def test_the_note_stays_beside_an_answer(self):
        self.rule("ask", allow_selected_text=True)
        self.answers = [choice("write"), choice("clarify")]
        self.assertTrue(self.hook(MARKED)["hookSpecificOutput"]["additionalContext"].endswith(
            "task: write | [boundary: ask (mine) — approval required before acting]"))
        self.assertEqual(self.hook(MARKED)["hookSpecificOutput"]["additionalContext"],
                         "[boundary: ask (mine) — approval required before acting]")

    def test_the_note_stays_when_no_model_answers(self):
        note = "[boundary: ask (mine) — approval required before acting]"
        circuit = {"require_model_attempt": False, "circuit_failure_threshold": 1, "circuit_allowed_fails": 0}
        for turns, answers, settings in ((1, [500, 500], {}), (1, [401], {}), (2, [choice("write")], {"daily_call_cap": 1}),
                                         (2, [500, 500], circuit)):
            for host in ("claude", "codex", "agy"):
                with self.subTest(settings=settings, answers=len(answers), host=host):
                    self.rule("ask", allow_selected_text=True, **settings)
                    shutil.rmtree(self.state, ignore_errors=True)
                    self.answers = list(answers)
                    for _ in range(turns):
                        result = self.hook(MARKED, host=host)
                    self.assertEqual(self.answers, [])
                    if host == "agy":
                        self.assertTrue(result["injectSteps"][0]["systemMessage"]["systemMessage"].endswith(note))
                    else:
                        self.assertEqual(result["hookSpecificOutput"]["additionalContext"], note)

    def test_an_unreadable_rules_file_is_named_once(self):
        self.settings(boundaries={"enabled": True, "path": str(self.home / "gone.toml")})
        self.assertIn("boundaries.path", self.hook("네")["systemMessage"])
        self.assertEqual(self.hook("네"), {})


class FastEnd(HookCase):
    """hook.py ends before it imports the package when there is nothing to do."""

    def run_hook(self, payload, host="claude"):
        code = ("import runpy, sys; sys.argv = [sys.argv[1], sys.argv[2]]; runpy.run_path(sys.argv[0], run_name='__main__');"
                "print([name for name in sys.modules if name.startswith('decision_router')])")
        done = subprocess.run([sys.executable, "-B", "-c", code, HOOK, host], cwd=self.home,
                              input=json.dumps(payload).encode("utf-8"), capture_output=True, check=True, timeout=120)
        return done.stdout.decode("utf-8").split()

    def test_nothing_of_the_package_is_imported(self):
        self.assertEqual(self.run_hook(self.payload("claude", "코드를 고쳐 줘")), ["{}", "[]"])
        self.assertEqual(self.run_hook(self.payload("codex", "코드를 고쳐 줘"), "codex"), ["{}", "[]"])
        self.assertEqual(self.run_hook(self.payload("agy", "코드를 고쳐 줘"), "agy"), ["{}", "[]"])
        stop = {"hookEventName": "Stop", "conversationId": "s", "fullyIdle": True}
        self.assertEqual(self.run_hook(stop, "agy"), ["{}", "[]"])
        self.settings(allow_selected_text=True, ask_without_text=False)
        self.assertEqual(self.run_hook(self.payload("claude", "코드를 고쳐 줘")), ["{}", "[]"])
        self.settings(ask_without_text=True)
        self.assertEqual(self.run_hook(self.payload("claude", TASK_DONE)), ["{}", "[]"])
        self.assertNotEqual(self.run_hook(self.payload("claude", "네"))[1:], ["[]"])

    def test_the_places_of_the_settings_file_are_those_of_the_package(self):
        find = runpy.run_path(HOOK)["settings_file"]
        self.assertEqual(find(), "")
        for folder in (".agentic-vault-prompt-router", ".agentic-vault-decision-router", ".decision-router"):
            path = self.home / folder / "config.json"
            path.parent.mkdir()
            self.assertEqual(find(), "" if folder.endswith("prompt-router") else str(catalog._resolve_config_path()))
            path.write_text("{}", encoding="utf-8")
            self.assertEqual((find(), catalog._resolve_config_path()), (str(path), path))
        for name in ("AVPR_CONFIG", "AVDR_CONFIG", "DR_CONFIG"):
            path = self.home / (name + ".json")
            with patch.dict(os.environ, {name: str(path)}):
                self.assertEqual(find(), "")
                path.write_text("{}", encoding="utf-8")
                self.assertEqual((find(), catalog._resolve_config_path()), (str(path), path))

    def test_the_guide_lists_the_places_in_their_order(self):
        find = runpy.run_path(HOOK)["settings_file"]
        guide = (ROOT / "docs" / "hook-details.md").read_text(encoding="utf-8")
        listed = re.findall(r"^\d\. .+", guide.split("\n## 설정 파일 찾기\n")[1].split("\n## ")[0], re.M)
        places = [place for line in listed for place in re.findall(r"`([^`]+)`", line)]
        self.assertEqual(len(places), 6)
        paths = {}
        for place in places:
            paths[place] = (self.home / (place + ".json") if place.endswith("_CONFIG")
                            else self.home / place.removesuffix("/config.json") / "config.json")
            paths[place].parent.mkdir(exist_ok=True)
            paths[place].write_text("{}", encoding="utf-8")
        with patch.dict(os.environ, {place: str(path) for place, path in paths.items() if place.endswith("_CONFIG")}):
            for place, path in paths.items():
                self.assertEqual((find(), catalog._resolve_config_path()), (str(path), path), place)
                if place in os.environ:
                    del os.environ[place]
                else:
                    shutil.rmtree(path.parent)
            self.assertEqual(find(), "")

    def test_settings_that_need_the_full_path(self):
        only_marked = runpy.run_path(HOOK)["only_marked_text"]
        path = self.home / "config.json"
        for text, fast in (("{}", True), ('\ufeff{"allow_selected_text": true}', True), ('{"ask_without_text": false}', True),
                           ('{"ask_without_text": true}', False), ('{"ask_without_text": "yes"}', False),
                           ('{"boundaries": null}', True), ('{"boundaries": false}', True), ('{"boundaries": 0}', False),
                           ('{"boundaries": {}}', False), ("{", False), ("[]", False), ("", False),
                           ("{" + " " * 131072 + "}", False)):
            path.write_text(text, encoding="utf-8")
            self.assertIs(only_marked(str(path)), fast, text[:40])
        self.assertFalse(only_marked(str(self.home)))

    def test_broken_settings_are_told_once_without_marked_text(self):
        folder = self.home / ".decision-router"
        folder.mkdir()
        (folder / "config.json").write_text('{"allow_selected_text": tru', encoding="utf-8")
        self.assertIn("설정 파일을 읽을 수 없습니다", self.hook("네")["systemMessage"])
        self.assertEqual(self.hook("네"), {})
        self.assertIn("cannot be read", self.hook("ok", session="other")["systemMessage"])


def service(rerank=200, task="needs_tool"):
    """Answer each request by its model. `rerank` is how the reranker ends: 200, another status or an exception."""
    def reply(request):
        listed = {"object": "list", "model": request["model"], "usage": {"prompt_tokens": 9, "total_tokens": 9}}
        if request["model"] == EMBED:
            # The last tool of the catalog is nearest to the question, so this step turns the catalog round.
            query = request["input_type"] == "query"
            return {**listed, "data": [{"object": "embedding", "index": index,
                                        "embedding": [float(not query), index + 1.0] + [0.0] * (providers.DIMENSIONS - 2)}
                                       for index in range(len(request["input"]))]}
        if request["model"] == RERANK:
            if isinstance(rerank, Exception):
                raise rerank
            return rerank if rerank != 200 else {**listed, "data": [
                {"index": index, "relevance_score": 0.6 + index / 100} for index in range(len(request["documents"]))]}
        return choice(task, model=request["model"])(request)
    return reply


class ToolSearch(HookCase):
    """What the earlier steps of a tool search found is used, also when a later step gives no answer."""
    TOOLS = [{"name": "orders.find", "description": "Search the orders of a customer by number"},
             {"name": "calendar.list", "description": "List the events of a calendar week"},
             {"name": "mail.send", "description": "Send a message to a customer"}]
    CATALOG = [tool["name"] for tool in TOOLS]
    SPAN = " <route-input>지난주 주문이 어디까지 왔는지 보고 싶다</route-input>"
    # Every way a tool search starts, with the order of the tools before the reranker.
    STARTS = (("도구 찾아 줘", CATALOG[::-1]), ("좋은 글이니 find a tool", CATALOG[::-1]), ("calendar.list", ["calendar.list"]),
              ("도구를 재정렬해 줘", CATALOG), ("이 글을 봐 줘", CATALOG[::-1]))

    def ask(self, prompt, host, **options):
        """The advice and the notice. On Antigravity both are one text."""
        result = self.hook(prompt + self.SPAN, host=host, session=host, **options)
        if host == "agy":
            self.assertEqual(list(result), ["injectSteps"])
            return (result["injectSteps"][0]["systemMessage"]["systemMessage"],) * 2
        return result["hookSpecificOutput"]["additionalContext"], result.get("systemMessage", "")

    def search(self, **settings):
        self.settings(allow_selected_text=True, catalog=self.TOOLS, hybrid_search=False, **settings)
        shutil.rmtree(self.state, ignore_errors=True)
        self.sent.clear()

    def assert_tools(self, advice, names):
        self.assertEqual(re.findall(r'"name": "([\w.]+)"', advice), names)

    def test_the_reranker_orders_the_tools(self):
        for start, before in self.STARTS:
            for host in ("claude", "codex", "agy"):
                with self.subTest(start=start, host=host):
                    self.search()
                    self.answers = [service()] * 4
                    advice, notice = self.ask(start, host)
                    self.assert_tools(advice, before[::-1])
                    self.assertNotIn("http_error", notice)
                    if host != "agy":
                        self.assertIn(f"{JEV if start == '이 글을 봐 줘' else RERANK}에 보내 물었습니다. 답: 도구 {before[-1]}.",
                                      notice)

    def test_without_the_reranker_the_tools_keep_the_order_of_the_step_before(self):
        for failure, code in ((500, "http_error"), (TimeoutError("late"), "timeout")):
            failed = notices.text("no_answer", "가", code=code)
            for start, before in self.STARTS:
                for host in ("claude", "codex", "agy"):
                    with self.subTest(start=start, host=host, code=code):
                        self.search()
                        self.answers = [service(failure)] * 4
                        advice, notice = self.ask(start, host)
                        self.assert_tools(advice, before)
                        self.assertIn(f"Failed: {RERANK}", advice)
                        self.assertEqual(notice.count(failed), 1)
                        self.answers = [service(failure)] * 3
                        advice, notice = self.ask(start, host)
                        self.assert_tools(advice, before)
                        self.assertNotIn(failed, notice)  # told once in a session

    def test_a_failed_step_is_not_named_as_the_one_that_answered(self):
        for start, model, answer in (("도구 찾아 줘", EMBED, "도구 mail.send"), ("이 글을 봐 줘", JEV, "needs_tool 95%"),
                                     ("calendar.list", None, "")):
            self.search()
            self.answers = [service(500)] * 4
            _, notice = self.ask(start, "claude")
            self.assertEqual(f"{model}에 보내 물었습니다. 답: {answer}." in notice, model is not None)
            self.assertNotIn(RERANK, notice)

    def test_a_limit_in_the_middle_leaves_what_was_paid_for(self):
        prices = dict.fromkeys((JEV, GEMINI, EMBED, RERANK, "bizrouter/wiz"), {"input": 1000, "output": 1000})
        for start, calls, settings in (
                ("도구 찾아 줘", 2, {"daily_call_cap": 2}), ("도구 찾아 줘", 2, {"daily_bucket_caps": {"retrieval": 2}}),
                ("도구 찾아 줘", 2, {"daily_cost_cap_usd": 0.01, "cost_prices": prices}),
                ("이 글을 봐 줘", 3, {"daily_call_cap": 3}), ("이 글을 봐 줘", 3, {"daily_bucket_caps": {"retrieval": 2}})):
            limit = notices.text("daily_cap", "가", key=next(iter(settings)))
            for host in ("claude", "codex", "agy"):
                with self.subTest(start=start, settings=settings, host=host):
                    self.search(**settings)
                    self.answers = [service()] * 4
                    advice, notice = self.ask(start, host)
                    self.assertEqual(len(self.sent), calls)
                    self.assert_tools(advice, self.CATALOG[::-1])
                    self.assertIn("Rerank skipped (local daily cap).", advice)
                    self.assertEqual(notice.count(limit), 1)
                    self.assertNotIn(RERANK, advice + notice)
                    self.assertNotIn("알릴 것이 없음", notice)

    def test_a_limit_before_the_search_leaves_the_answer_before_it(self):
        self.search(daily_call_cap=1)
        self.answers = [service()]
        advice, notice = self.ask("이 글을 봐 줘", "claude")
        self.assertIn("task: needs_tool", advice)
        self.assertIn(notices.text("daily_cap", "가", key="daily_call_cap"), notice)
        self.assertNotIn(RERANK, advice + notice)
        # Nothing was sent for the next one, so there is no answer to pass on.
        self.assertEqual(self.hook("도구 찾아 줘" + self.SPAN, session="next"),
                         {"systemMessage": notices.text("daily_cap", "가", key="daily_call_cap")})
        self.assertEqual(len(self.sent), 1)


class SentLine(HookCase):
    """report_egress tells what was sent, also when there is no answer to pass on."""
    LINE = "Sent this submission: route-input 18 chars; requests: decision %d; question: fixed task list."

    def advice(self, *answers, prompt=MARKED, **options):
        self.answers = list(answers)
        return self.hook(prompt, **options).get("hookSpecificOutput", {}).get("additionalContext")

    def test_an_answer_that_is_not_passed_on(self):
        self.settings(allow_selected_text=True, report_egress=True)
        self.assertEqual(self.advice(choice("write")), router.ADVICE + JEV + " | task: write | " + self.LINE % 1)
        self.assertEqual(self.advice(choice("clarify")), self.LINE % 1)
        self.assertEqual(self.advice(choice("code", 0.5), choice("clarify", 0.95, GEMINI)), self.LINE % 2)
        self.answers = [choice("clarify")]
        self.assertEqual(self.hook(MARKED, host="agy"),
                         {"injectSteps": [{"systemMessage": {"systemMessage": self.LINE % 1}}]})

    def test_the_second_model_alone(self):
        self.settings(allow_selected_text=True, report_egress=True)
        self.assertEqual(self.advice(choice("clarify", 0.5), choice("code", 0.95, GEMINI)),
                         router.ADVICE + GEMINI + " | task: code | " + self.LINE % 2)

    def test_no_answer_at_all(self):
        self.settings(allow_selected_text=True, report_egress=True)
        self.assertEqual(self.advice(500, 500), self.LINE % 2)
        self.assertEqual(self.advice(401), self.LINE % 1)
        # The limit is reached before any tool is found.
        self.settings(allow_selected_text=True, report_egress=True, catalog=ToolSearch.TOOLS, hybrid_search=False, daily_call_cap=4)
        self.assertRegex(self.advice(service(), prompt="도구 찾아 줘" + ToolSearch.SPAN),
                         r"^Sent this submission: route-input 22 chars; requests: (query|catalog) embedding 1")

    def test_no_tool_fits(self):
        self.settings(allow_selected_text=True, report_egress=True, catalog=ToolSearch.TOOLS, rerank_min_score=0.99)
        self.assertEqual(self.advice(*[service()] * 3, prompt="도구 찾아 줘" + ToolSearch.SPAN),
                         "Sent this submission: route-input 22 chars; requests: query embedding 1, catalog embedding 1, rerank 1; "
                         "catalog names and descriptions: 3 entries (embedded 3, reranked 3).")

    def test_beside_a_rule(self):
        path = self.home / "rules.toml"
        path.write_text(RULES % ("mine", "ask"), encoding="utf-8")
        self.settings(allow_selected_text=True, report_egress=True, boundaries={"enabled": True, "path": str(path)})
        rule = "[boundary: ask (mine) — approval required before acting]"
        self.assertEqual(self.advice(choice("clarify")), f"{rule} | {self.LINE % 1}")
        self.assertEqual(self.advice(401), f"{rule} | {self.LINE % 1}")
        self.assertEqual(self.advice(choice("clarify", 0.5), choice("code", 0.95, GEMINI)),
                         f"{router.ADVICE}{GEMINI} | task: code | {rule} | {self.LINE % 2}")

    def test_nothing_when_nothing_was_sent(self):
        self.settings(allow_selected_text=True, report_egress=True, intervention_guard={"enabled": True})
        self.assertIsNotNone(self.advice(choice("write")))
        self.assertEqual(self.hook(MARKED), {})  # the same request again
        self.settings(ask_without_text=True, report_egress=True, require_model_attempt=False, decision_cache_ttl=600)
        self.assertIn("Sent this submission: intent markers:", self.advice(choice("clarify"), prompt="코드를 고쳐 줘"))
        self.assertEqual(self.hook("코드를 고쳐 줘"), {})  # from the cache
        self.settings(allow_selected_text=True, report_egress=True)
        with patch.dict(os.environ, {"BIZROUTER_API_KEY": ""}):
            self.assertIsNone(self.advice(prompt=MARKED))
        self.assertEqual(self.opened, 2)


class NoRecordWithoutMarkedText(HookCase):
    STOP = {"hookEventName": "Stop", "conversationId": "s1", "fullyIdle": True}

    def test_settings_that_allow_only_marked_text(self):
        guide = (ROOT / "docs" / "hook.md").read_text(encoding="utf-8")
        every = next(block for block in map(json.loads, re.findall(r"```json\n(.*?)```", guide, re.S)) if "boundaries" in block
                     and block["boundaries"] is None)
        self.assertEqual(len(every), 53)
        for settings in ({"allow_selected_text": True}, every, {**every, "allow_selected_text": True},
                         {"allow_selected_text": True, "boundaries": False}):
            self.settings(**settings)
            for host in ("claude", "codex", "agy"):
                for prompt in PLAIN:
                    self.assertEqual(self.hook(prompt, host=host), {})
            for idle in (True, False):
                self.assertEqual(self.hook("", host="agy", payload={**self.STOP, "fullyIdle": idle}), {})
            self.assertFalse(self.state.exists(), settings)
        self.assertEqual(self.opened, 0)

    def test_a_stop_ends_the_submission_with_marked_text(self):
        self.settings(allow_selected_text=True)
        self.answers = [choice("write"), choice("write")]
        first = {**self.payload("agy", MARKED), "initialNumSteps": 5}
        del first["submissionId"]
        self.assertTrue(self.hook("", host="agy", payload=first))
        again = {**first, "initialNumSteps": 3}
        self.assertEqual(self.hook("", host="agy", payload=again), {})  # still the same submission
        self.assertEqual(self.hook("", host="agy", payload=self.STOP), {})
        self.assertTrue(self.hook("", host="agy", payload=again))
        self.assertEqual(self.opened, 2)


class CircuitOfAModelThatWasNotAsked(HookCase):
    def test_only_the_model_that_was_asked_counts_a_failure(self):
        self.settings(allow_selected_text=True, circuit_failure_threshold=1, first_attempt_seconds=None)

        def late(request):
            clock[0] += 7.0  # the first model uses up all six seconds
            return choice("write")(request)

        clock = [1000.0]
        self.answers = [late]
        with patch.object(router.time, "monotonic", side_effect=lambda: clock[0]):
            self.hook(MARKED)
        self.assertEqual(len(self.sent), 1)
        self.assertTrue(cache.circuit_is_open(JEV))
        self.assertFalse(cache.circuit_is_open(GEMINI))


if __name__ == "__main__":
    unittest.main()
