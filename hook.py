"""Run a Claude Code, Codex, or Antigravity decision-routing hook."""

import json
import os
import sys

# Isolated mode excludes both PYTHONPATH and the script's directory. Add only
# the installed plugin root so imports cannot resolve from the caller's project.
if sys.flags.isolated:
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

MAX_SETTINGS_BYTES = 131072  # as catalog.MAX_CONFIG_BYTES


def started_by_program(prompt):
    """A turn that Claude Code began itself, such as the end of a background task."""
    return "<task-notification>" in prompt[:900] or prompt.lstrip().startswith("[SYSTEM NOTIFICATION")


def settings_file():
    """Path of the settings file, or "" when there is none. The places are those of catalog.config()."""
    for name in ("DR_CONFIG", "AVDR_CONFIG", "AVPR_CONFIG"):
        if os.environ.get(name):
            path = os.path.expanduser(os.environ[name])
            return path if os.path.lexists(path) else ""
    for folder in (".decision-router", ".agentic-vault-decision-router", ".agentic-vault-prompt-router"):
        path = os.path.join(os.path.expanduser("~"), folder, "config.json")
        if os.path.lexists(path):
            return path
    return ""


def only_marked_text(path):
    """Whether these settings ask for nothing in a submission without <route-input>.

    Settings that cannot be read give False, so that the full path can tell the person.
    """
    try:
        with open(path, "rb") as file:
            data = file.read(MAX_SETTINGS_BYTES + 1)
        settings = json.loads(data.decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return False
    return (len(data) <= MAX_SETTINGS_BYTES and isinstance(settings, dict)
            and (settings.get("boundaries") is None or settings["boundaries"] is False)
            and settings.get("ask_without_text", False) is False)


def nothing_to_do(host, payload):
    """Decide without importing the package, because most submissions end here."""
    if not isinstance(payload, dict):
        return False
    if host == "agy" and payload.get("hookEventName") == "Stop":
        return not settings_file()
    prompt = payload.get("lastUserInput" if host == "agy" else "prompt")
    if not isinstance(prompt, str):
        return False
    if host == "claude" and started_by_program(prompt):
        return True
    if "<route-input" in prompt.lower():
        return False
    path = settings_file()
    return not path or only_marked_text(path)


def trouble(host, text):
    """A notice for the person when the package cannot give one."""
    text = "Decision Router: " + text
    if host == "agy":
        return {"injectSteps": [{"systemMessage": {"systemMessage": "Briefly tell the user: " + text}}]}
    return {"systemMessage": text}


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("claude", "codex", "agy"):
        print("{}")
        return
    host = sys.argv[1]
    try:
        payload = json.loads(sys.stdin.buffer.read())
        if nothing_to_do(host, payload):
            print("{}")
            return
        from functools import partial
        from decision_router.host import handle
        from decision_router.router import route
        result = handle(host, payload, partial(route, only_allowed_text=True))
    except (ValueError, RecursionError):
        result = trouble(host, "the hook received an event that it cannot read.")
    except Exception:
        result = trouble(host, "the hook could not start. Install the plugin again.")
    # ASCII JSON escapes survive redirected streams on Windows legacy code pages.
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
