"""The hook asks a model only about text that the person marked and allowed to be sent."""

import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from decision_router import cache, catalog, providers, router
from decision_router.providers import GEMINI, JEV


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

    def test_settings_that_need_the_full_path(self):
        only_marked = runpy.run_path(HOOK)["only_marked_text"]
        path = self.home / "config.json"
        for text, fast in (("{}", True), ('\ufeff{"allow_selected_text": true}', True), ('{"ask_without_text": false}', True),
                           ('{"ask_without_text": true}', False), ('{"ask_without_text": "yes"}', False),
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
