"""Install both plugins into the real programs in disposable homes.

decision-router must show its skill and register no hook. For decision-router-hook the registered
hook is checked and given synthetic submissions.
Usage: python -B scripts/verify_hosts.py [--host codex] [--agy PATH]
Requires installed CLI binaries. No chat, model requests or trust approvals.
"""
import argparse
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading


ROOT = Path(__file__).resolve().parents[1]
NAME = "decision-router"  # the main plugin and both marketplaces
HOOK_NAME = "decision-router-hook"  # the optional plugin at the repository root
SKILL = "label-many"
MAIN_FOLDER = Path("plugins", NAME)
FOLDERS = {NAME: MAIN_FOLDER, HOOK_NAME: Path(".")}
HOSTS = ("claude", "codex", "agy")
MANIFESTS = {
    "claude": (".claude-plugin/plugin.json", ".claude-plugin/hooks.json"),
    "codex": (".codex-plugin/plugin.json", ".codex-plugin/hooks.json"),
    "agy": (".antigravity-plugin/plugin.json", "hooks.json"),
}


class CheckError(Exception):
    """Only constant, non-sensitive descriptions reach the public report."""


def require(condition, description):
    if not condition:
        raise CheckError(description)


def isolated_env(home):
    # Whitelist only process-launch variables. CLI-specific credentials, plugin
    # settings, profiles and proxy/SDK environment overrides stay outside.
    keep = ("SystemRoot", "SystemDrive", "WINDIR", "COMSPEC", "ProgramFiles", "PATHEXT")
    env = {key: os.environ[key] for key in keep if key in os.environ}
    folders = {"HOME": home, "USERPROFILE": home, "TEMP": home / "tmp", "TMP": home / "tmp",
               "APPDATA": home / "roaming", "LOCALAPPDATA": home / "local",
               "CLAUDE_CONFIG_DIR": home / "claude", "CODEX_HOME": home / "cx"}
    for key, folder in folders.items():
        folder.mkdir(parents=True, exist_ok=True)
        env[key] = str(folder)
    if os.name == "nt":
        env.update(HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):])
    env.update(PATH=str(Path(sys.executable).parent) + os.pathsep + os.environ.get("PATH", ""),
               DR_STATE_DIR=str(home / "state"), DR_CONFIG=str(home / "missing.json"),
               GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", DISABLE_AUTOUPDATER="1",
               CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_TELEMETRY="1",
               PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def plugin_id(plugin):
    return f"{plugin}@{NAME}"


def main_files(package):
    """Every file of the main plugin, relative to the repository root."""
    return [f.relative_to(package) for f in sorted((package / MAIN_FOLDER).rglob("*"))
            if f.is_file() and "__pycache__" not in f.parts]


def runtime_files(package):
    """Files the hook needs. It takes two modules from the folder of the main plugin."""
    return [Path("hook.py"), *(f.relative_to(package) for f in (package / "decision_router").glob("*.py")),
            *(f for f in main_files(package) if f.suffix == ".py")]


def copy_package(destination):
    paths = [*runtime_files(ROOT), ".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json",
             *(f for f in main_files(ROOT) if f.suffix != ".py")]
    for manifests in MANIFESTS.values():
        paths.extend(manifests)
    for rel in paths:
        target = destination / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, target)


def verify_copy(package, installed, home, host, plugin=HOOK_NAME):
    require(installed.resolve().is_relative_to(home.resolve()), "installed outside temporary home")
    if plugin == NAME:
        files = [f.relative_to(MAIN_FOLDER) for f in main_files(package)]
        require(not any((installed / name).exists() for name in ("hook.py", "hooks.json", "hooks")),
                "main plugin has a hook file")
    else:
        files = [*runtime_files(package), *MANIFESTS[host]]
    for rel in files:
        require((installed / rel).read_bytes() == (package / FOLDERS[plugin] / rel).read_bytes(),
                "installed file mismatch")


def run(command, cwd, env, data=b""):
    proc = subprocess.run(command, cwd=cwd, env=env, input=data, capture_output=True, timeout=60)
    require(proc.returncode == 0, "command failed: " + " ".join(command[1:3]))
    return proc.stdout.decode("utf-8", errors="replace")


def smoke(host, installed, env):
    # Check the actual registered command, then pass arguments directly without a shell.
    hooks = json.loads((installed / MANIFESTS[host][1]).read_bytes())
    if host == "agy":
        events, = hooks.values()
        handler, = events["PreInvocation"]
        require(events["Stop"] == [handler], "Stop hook differs")
        script, cwd = "./hook.py", installed
    else:
        group, = hooks["hooks"]["UserPromptSubmit"]
        handler, = group["hooks"]
        script = "${CLAUDE_PLUGIN_ROOT}/hook.py" if host == "claude" else "${PLUGIN_ROOT}/hook.py"
        cwd = installed.parent
    if host == "claude":  # started without a shell
        registered = [handler["command"], *handler["args"]]
    else:
        registered = handler["command"].replace('"', "").split(" ")
    require(handler["type"] == "command" and registered == ["python", "-I", "-B", script, host],
            "unexpected hook command")
    command = [sys.executable, "-I", "-B", script if host == "agy" else str(installed / "hook.py"), host]

    def event(session, text):
        if host == "agy":
            return {"hookEventName": "PreInvocation", "conversationId": session, "invocationNum": 0,
                    "initialNumSteps": 1, "lastUserInput": text}
        return {"hook_event_name": "UserPromptSubmit", "session_id": session,
                "prompt_id" if host == "claude" else "turn_id": "first", "prompt": text}

    def submit(payload, env=env):
        return json.loads(run(command, cwd, env, json.dumps(payload).encode()))

    marked = "Synthetic prompt <route-input>find a calendar tool</route-input>"
    settings = Path(env["HOME"]) / "allowed.json"
    settings.write_text('{"allow_selected_text": true}', encoding="utf-8")
    require(submit(event("plain", "Synthetic prompt")) == {}, "unmarked text was not left alone")
    # Sending is off by default, and with it on there is no key: both end before anything is sent.
    for session, sending, expected in (("off", env, "allow_selected_text"),
                                       ("on", dict(env, DR_CONFIG=str(settings)), "BIZROUTER_API_KEY")):
        first = event(session, marked)
        result = submit(first, sending)
        if host == "agy":
            notice = result["injectSteps"][0]["systemMessage"]["systemMessage"]
            require(not result.get("terminationBehavior"), "hook stopped work")
        else:
            notice = result["systemMessage"]
            require(result.get("continue", True) and "decision" not in result, "hook stopped work")
            require("hookSpecificOutput" not in result, "a failure reached the model")
        require(expected in notice, "expected notice is missing")
        require(submit(first, sending) == {}, "duplicate delivery routed")
        if host == "agy":
            require(submit(dict(first, invocationNum=1), sending) == {}, "follow-up routed")
            require(submit({"hookEventName": "Stop", "conversationId": session, "fullyIdle": True}, sending) == {},
                    "unexpected stop output")


def codex_discovery(cli, workspace, env):
    """Hooks and skills as the host itself lists them. Never create a thread or submit a turn."""
    with subprocess.Popen([cli, "app-server", "--stdio"], cwd=workspace, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          text=True, encoding="utf-8") as proc:
        lines = queue.Queue()

        def read():
            for line in proc.stdout:
                lines.put(line)
            lines.put(None)

        def rpc(method, params, number=None):
            request = {"method": method, "params": params}
            if number is not None:
                request["id"] = number
            proc.stdin.write(json.dumps(request) + "\n")
            proc.stdin.flush()
            if number is not None:
                while True:
                    line = lines.get(timeout=20)
                    require(line, "Codex discovery stopped")
                    answer = json.loads(line)
                    if answer.get("id") == number:
                        return answer["result"]

        threading.Thread(target=read, daemon=True).start()
        try:
            info = rpc("initialize", {"clientInfo": {"name": "router-review", "version": "1.0"},
                                      "capabilities": {"experimentalApi": True}}, 1)
            require(Path(info["codexHome"]).resolve() == Path(env["CODEX_HOME"]).resolve(),
                    "unexpected Codex home")
            rpc("initialized", {})
            found = []
            for number, kind in enumerate(("hooks", "skills"), 2):
                groups = rpc(kind + "/list", {"cwds": [str(workspace)]}, number)["data"]
                require(not any(g.get("errors") for g in groups), "Codex discovery errors")
                found.append([entry for g in groups for entry in g[kind]])
            return found
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def check_claude(plugin_command, plugin):
    """What `claude plugin details` lists for the plugin."""
    details = plugin_command("details", plugin_id(plugin))
    counts = dict(re.findall(r"^\s*(Skills|Hooks) \((\d+)\)", details, re.M))
    if plugin == NAME:
        require(counts == {"Skills": "1", "Hooks": "0"} and re.search(rf"Skills \(1\)\s+{SKILL}\b", details),
                "unexpected Claude components")
    else:
        require(counts == {"Skills": "0", "Hooks": "1"} and "UserPromptSubmit" in details, "missing Claude hook")


def check_codex(hooks, skills, plugin):
    """What Codex discovers. Returns whether it trusts the hook."""
    hooks = [h for h in hooks if h.get("pluginId") == plugin_id(plugin)]
    skills = [s for s in skills if s["name"].split(":")[0] == plugin]
    if plugin == NAME:
        skill, = skills
        require(skill["name"] == f"{NAME}:{SKILL}" and skill["enabled"] and not hooks, "unexpected Codex components")
        return None
    hook, = hooks
    require(hook["enabled"] and hook["eventName"] == "userPromptSubmit" and hook["handlerType"] == "command"
            and 'hook.py" codex' in hook["command"] and not skills, "unexpected Codex hook")
    return hook["trustStatus"]


def verify(host, executable):
    cli = shutil.which(executable)
    require(cli, "CLI not found")
    cli = str(Path(cli).absolute())
    with tempfile.TemporaryDirectory(prefix="dr-") as tmp:
        root = Path(tmp).resolve()
        home, package, workspace = root / "home", root / "local package", root / "workspace"
        workspace.mkdir()
        env = isolated_env(home)
        copy_package(package)
        versions, entries, report = {}, {}, {}
        for plugin, folder in FOLDERS.items():
            manifest = json.loads((package / folder / MANIFESTS[host][0]).read_bytes())
            require(manifest["name"] == plugin, "wrong plugin name")
            versions[plugin] = manifest["version"]
        require(len(set(versions.values())) == 1, "the two plugins differ in version")

        def plugin_command(*args, cwd=workspace):
            return run([cli, "plugin", *args], cwd, env)

        # Both plugins in one home, as a person who wants both has them.
        if host == "claude":
            for folder in FOLDERS.values():
                plugin_command("validate", ".", cwd=package / folder)
            plugin_command("marketplace", "add", str(package), "--json")
            for plugin in FOLDERS:
                plugin_command("install", plugin_id(plugin))
                check_claude(plugin_command, plugin)
            listed = {x["id"]: x for x in json.loads(plugin_command("list", "--json"))}
            entries = {p: (listed[plugin_id(p)], Path(listed[plugin_id(p)]["installPath"])) for p in FOLDERS}
        elif host == "codex":
            plugin_command("marketplace", "add", str(package))
            paths = {p: Path(json.loads(plugin_command("add", plugin_id(p), "--json"))["installedPath"])
                     for p in FOLDERS}
            rows = json.loads(plugin_command("list", "--marketplace", NAME, "--json"))["installed"]
            listed = {x["pluginId"]: x for x in rows if x["installed"]}
            entries = {p: (listed[plugin_id(p)], paths[p]) for p in FOLDERS}
            hooks, skills = codex_discovery(cli, workspace, env)
            for plugin in FOLDERS:
                trust = check_codex(hooks, skills, plugin)
                if trust:
                    report["hook_trust"] = trust
        else:
            for plugin, folder in FOLDERS.items():
                checked = json.loads(plugin_command("validate", "--strict", "--json", ".", cwd=package / folder))
                parts = checked["components"]
                require((parts["skills"], parts["hooks"]) == ((1, 0) if plugin == NAME else (0, 1)),
                        "unexpected Antigravity components")
                plugin_command("install", ".", cwd=package / folder)
            listed = {x["name"]: x for x in json.loads(plugin_command("list", "--json"))}
            hook_names = list(json.loads((package / MANIFESTS[host][1]).read_bytes()))
            for plugin in FOLDERS:
                entry = listed[plugin]
                expected = ([SKILL], []) if plugin == NAME else ([], hook_names)
                require(entry["source"] == "antigravity"
                        and (entry.get("skills") or [], entry.get("hooks") or []) == expected,
                        "unexpected Antigravity plugin")
                entries[plugin] = entry, Path(entry["path"])
        for plugin, (entry, installed) in entries.items():
            require(entry["enabled"] and entry["version"] == versions[plugin], "wrong version or disabled")
            verify_copy(package, installed, home, host, plugin)
        smoke(host, entries[HOOK_NAME][1], env)
        for plugin in FOLDERS:
            plugin_command("remove" if host == "codex" else "uninstall",
                           plugin if host == "agy" else plugin_id(plugin))
        return dict(report, version=versions[NAME], plugins={
            NAME: {"installed": True, "skills": [SKILL], "hooks": 0, "uninstall_exit": 0},
            HOOK_NAME: {"installed": True, "hooks": 1, "synthetic_events": "passed", "uninstall_exit": 0}})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=HOSTS, action="append", help="repeatable; defaults to all")
    for host in HOSTS:
        parser.add_argument("--" + host, default=host, help="path to the installed CLI executable")
    args = parser.parse_args()
    reports = {}
    for name in dict.fromkeys(args.host or HOSTS):
        try:
            reports[name] = verify(name, getattr(args, name))
        except CheckError as exc:
            reports[name] = {"failure": str(exc)}
        except (OSError, ValueError, TypeError, KeyError, IndexError, queue.Empty, subprocess.SubprocessError) as exc:
            reports[name] = {"failure": type(exc).__name__}
    passed = (not any("failure" in r for r in reports.values())
              and len({r["version"] for r in reports.values()}) == 1)
    print(json.dumps({"passed": passed, "hosts": reports}, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
