import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from decision_router.host import handle


ROOT = Path(__file__).resolve().parents[1]


def submit(host, turn="one"):
    payload = {
        "hook_event_name": "UserPromptSubmit", "session_id": "../../private-session",
        "prompt": "작성해 줘 PRIVATE-PROMPT", "transcript_path": "/must/not/read/KEY-FIXTURE",
    }
    payload["prompt_id" if host == "claude" else "turn_id"] = turn
    return payload


def invocation(number, steps):
    return {
        "hookEventName": "PreInvocation", "conversationId": "../../private-session",
        "invocationNum": number, "initialNumSteps": steps,
        "lastUserInput": "작성해 줘 PRIVATE-PROMPT", "transcriptPath": "/must/not/read/KEY-FIXTURE",
    }


def stop(idle):
    return {"hookEventName": "Stop", "conversationId": "../../private-session", "fullyIdle": idle}


class HostHooks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.state = Path(self.temp.name) / "state"
        env = patch.dict(os.environ, {"DR_STATE_DIR": str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        self.calls = []

    def route(self, prompt, session=""):
        self.calls.append(prompt)
        return SimpleNamespace(message="RESULT-PRIVATE", failed=False)

    def test_native_submission_ids_distinguish_replay_from_identical_new_prompt(self):
        for host in ("claude", "codex"):
            self.calls.clear()
            first = handle(host, submit(host), self.route)
            self.assertEqual(first["hookSpecificOutput"], {
                "hookEventName": "UserPromptSubmit", "additionalContext": "RESULT-PRIVATE",
            })
            self.assertEqual(handle(host, submit(host), self.route), {})
            handle(host, submit(host, "two"), self.route)
            self.assertEqual(self.calls, ["작성해 줘 PRIVATE-PROMPT"] * 2)
        self.assert_private_state()

    def assert_private_state(self):
        files = [p for p in Path(self.temp.name).rglob("*") if p.is_file()]
        self.assertTrue(files)
        for path in files:
            self.assertTrue(path.is_relative_to(self.state))
            data = path.read_bytes()
            for private in (b"PRIVATE-PROMPT", b"RESULT-PRIVATE", b"private-session", b"KEY-FIXTURE"):
                self.assertNotIn(private, data)
                self.assertNotIn(private.decode(), path.name)

    def test_legacy_claude_receives_separate_submit_events_without_prompt_id(self):
        payload = submit("claude")
        del payload["prompt_id"]
        for _ in range(2):
            handle("claude", payload, self.route)
        self.assertEqual(len(self.calls), 2)

    def test_agy_duplicate_invocations_and_identical_submissions(self):
        first = invocation(0, 1)
        self.assertEqual(handle("agy", first, self.route), {
            "injectSteps": [{"systemMessage": {"systemMessage": "RESULT-PRIVATE"}}],
        })
        for payload in (first, invocation(1, 4), stop(False), invocation(2, 8)):
            handle("agy", payload, self.route)
        self.assertEqual(len(self.calls), 1)
        self.assertNotEqual(handle("agy", stop(True), self.route).get("decision"), "continue")
        handle("agy", invocation(0, 12), self.route)
        handle("agy", invocation(1, 16), self.route)
        self.assertEqual(len(self.calls), 2)
        self.assert_private_state()

    def test_duplicate_delivery_from_concurrent_workers_has_one_reservation(self):
        payload = submit("codex")
        with ThreadPoolExecutor(8) as pool:
            outputs = list(pool.map(lambda _: handle("codex", payload, self.route), range(16)))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(sum("hookSpecificOutput" in item for item in outputs), 1)

    def test_agy_new_initial_invocation_recovers_after_missing_stop(self):
        for number, steps in ((0, 1), (1, 4), (0, 8), (0, 8), (1, 11)):
            handle("agy", invocation(number, steps), self.route)
        self.assertEqual(len(self.calls), 2)

    def test_agy_after_idle_compaction_can_begin_inside_previous_step_range(self):
        for event in (invocation(0, 2), invocation(1, 5), invocation(2, 10), stop(True),
                      invocation(0, 2), invocation(0, 8)):
            handle("agy", event, self.route)
        self.assertEqual(len(self.calls), 2)

    def test_agy_delayed_old_first_invocation_is_not_a_new_submission(self):
        for event in (invocation(0, 1), stop(True), invocation(0, 5), stop(True),
                      invocation(0, 1), invocation(1, 8)):
            handle("agy", event, self.route)
        self.assertEqual(len(self.calls), 2)

    def test_agy_reused_steps_after_idle_route_new_text_and_ignore_delayed_duplicates(self):
        first = invocation(0, 1)
        second = dict(first, lastUserInput="Other PRIVATE-PROMPT")
        for event in (first, stop(False), second, stop(True), second, second, stop(True),
                      first, second, invocation(1, 4)):
            handle("agy", event, self.route)
        self.assertEqual(self.calls, [first["lastUserInput"], second["lastUserInput"]])
        self.assert_private_state()

    def test_agy_new_adapter_id_after_missed_stop_survives_reused_steps(self):
        for index, steps in enumerate((3, 3, 2, 4)):
            event = dict(invocation(0, steps), submissionId=f"private-session-{index}")
            self.assertTrue(handle("agy", event, self.route))
            self.assertEqual(handle("agy", event, self.route), {})
        self.assertEqual(len(self.calls), 4)
        self.assert_private_state()

    def test_agy_stable_adapter_id_identifies_an_identical_new_submission(self):
        first = dict(invocation(0, 1), submissionId="private-session-first")
        second = dict(first, submissionId="private-session-second")
        for event in (first, second):
            self.assertTrue(handle("agy", event, self.route))
            handle("agy", stop(True), self.route)
        for replay in (dict(first, initialNumSteps=8), dict(second, lastUserInput="edited redelivery")):
            self.assertEqual(handle("agy", replay, self.route), {})
        self.assertEqual(self.calls, [first["lastUserInput"]] * 2)
        self.assert_private_state()

    def test_agy_identical_no_id_idle_event_is_indistinguishable_from_redelivery(self):
        event = invocation(0, 1)
        handle("agy", event, self.route)
        handle("agy", stop(True), self.route)
        self.assertEqual(handle("agy", event, self.route), {})
        self.assertEqual(len(self.calls), 1)

    def test_unrelated_events_ignore_tool_arguments(self):
        for host in ("claude", "codex", "agy"):
            payload = {"hook_event_name": "PostToolUse", "hookEventName": "PostToolUse",
                       "prompt": "private", "lastUserInput": "private"}
            self.assertEqual(handle(host, payload, self.route), {})
        self.assertEqual(self.calls, [])

    def test_visible_failures_preserve_original_host_turn(self):
        def failed(_prompt, session=""):
            return SimpleNamespace(message="Provider request timed out", failed=True)
        for host in ("claude", "codex", "agy"):
            with self.subTest(host=host):
                payload = invocation(0, 1) if host == "agy" else submit(host)
                result = handle(host, payload, failed)
                if host == "agy":
                    notice = result["injectSteps"][0]["systemMessage"]["systemMessage"]
                    self.assertIn("user", notice.lower())
                    self.assertNotIn("terminationBehavior", result)
                    self.assertNotIn("errorMessage", result["injectSteps"][0])
                else:
                    notice = result["systemMessage"]
                    self.assertNotIn("hookSpecificOutput", result)  # a failure is not for the model
                    self.assertNotIn("decision", result)
                    self.assertNotEqual(result.get("continue"), False)
                self.assertIn("timed out", notice)

    def test_unexpected_error_does_not_echo_exception_details(self):
        def unexpected(_prompt, session=""):
            raise RuntimeError("KEY-FIXTURE")
        result = handle("codex", submit("codex"), unexpected)
        self.assertTrue(result["systemMessage"])
        self.assertNotIn("KEY-FIXTURE", repr(result))

    def test_recovered_router_notice_is_visible_and_keeps_the_successful_result(self):
        def recovered(_prompt, session=""):
            return SimpleNamespace(message="Recovered decision", failed=False, notice="Fallback used")
        for host in ("claude", "codex", "agy"):
            payload = invocation(0, 1) if host == "agy" else submit(host)
            result = handle(host, payload, recovered)
            if host == "agy":
                text = result["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("Fallback used", text)
                self.assertIn("Recovered decision", text)
            else:
                self.assertIn("Fallback used", result["systemMessage"])
                self.assertEqual(result["hookSpecificOutput"]["additionalContext"], "Recovered decision")

    def test_broken_state_still_attempts_submission_with_visible_warning(self):
        self.state.write_text("untouched", encoding="utf-8")
        for host in ("claude", "codex"):
            result = handle(host, submit(host), self.route)
            self.assertTrue(result["systemMessage"])
            self.assertIn("RESULT-PRIVATE", result["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.state.read_text(encoding="utf-8"), "untouched")

    def test_missing_identity_still_routes_one_submit_or_first_agy_call(self):
        for host in ("codex", "claude"):
            payload = submit(host)
            del payload["session_id"]
            result = handle(host, payload, self.route)
            self.assertEqual(result["hookSpecificOutput"]["additionalContext"], "RESULT-PRIVATE")
            self.assertNotIn("systemMessage", result)  # nothing for the person to do about it
        first = invocation(0, 2)
        del first["conversationId"]
        notice = handle("agy", first, self.route)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("RESULT-PRIVATE", notice)
        first["invocationNum"] = 1
        self.assertEqual(handle("agy", first, self.route), {})
        self.assertEqual(len(self.calls), 3)

    def test_database_link_cannot_write_an_unrelated_file(self):
        self.state.mkdir(mode=0o700)
        target = Path(self.temp.name) / "target"
        target.write_bytes(b"untouched")
        try:
            os.link(target, self.state / "submissions.sqlite3")
        except OSError as error:
            self.skipTest(f"Hard links unavailable on this filesystem: {error}")
        output = handle("codex", submit("codex"), self.route)
        self.assertTrue(output["systemMessage"])
        self.assertEqual(target.read_bytes(), b"untouched")

    def test_direct_isolated_entrypoint_accepts_utf8_event_and_ignores_pythonpath(self):
        hostile = Path(self.temp.name) / "hostile"
        hostile.mkdir()
        (hostile / "sitecustomize.py").write_text("print('PYTHONPATH-INJECTION')", encoding="ascii")
        env = dict(os.environ, TYPESAFE_API_KEY="", BIZROUTER_API_KEY="", PYTHONPATH=str(hostile),
                   DR_CONFIG=str(Path(self.temp.name) / "config.json"))
        Path(env["DR_CONFIG"]).write_text('{"allow_selected_text": true}', encoding="utf-8")
        for host in ("claude", "codex", "agy"):
            payload = invocation(0, 1) if host == "agy" else submit(host)
            payload["lastUserInput" if host == "agy" else "prompt"] += " <route-input>요약할 글</route-input>"
            proc = subprocess.run([sys.executable, "-I", str(ROOT / "hook.py"), host],
                                  input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                  cwd=hostile, capture_output=True, env=env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            result = json.loads(proc.stdout)
            self.assertNotIn(b"PYTHONPATH-INJECTION", proc.stdout + proc.stderr)
            notice = (result["injectSteps"][0]["systemMessage"]["systemMessage"] if host == "agy"
                      else result["systemMessage"])
            self.assertIn("BIZROUTER_API_KEY", notice)
            self.assertNotIn("PRIVATE", notice)

    def test_cli_malformed_json_is_nonblocking_and_valid_json(self):
        for host in ("claude", "codex", "agy"):
            proc = subprocess.run([sys.executable, str(ROOT / "hook.py"), host],
                                  input=b"PRIVATE-broken", capture_output=True, cwd=self.temp.name)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            output = json.loads(proc.stdout)
            self.assertTrue(output)
            self.assertNotIn(b"PRIVATE-broken", proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
