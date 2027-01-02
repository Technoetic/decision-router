import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PLUGINS = {"decision-router": "plugins/decision-router/", "decision-router-hook": ""}  # name: folder


def manifest(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


class PackagesTest(unittest.TestCase):
    def test_three_hosts_ship_the_same_release_of_both_plugins(self):
        versions = set()
        for name, folder in PLUGINS.items():
            for host in ("claude", "codex", "antigravity"):
                path = f"{folder}.{host}-plugin/plugin.json"
                with self.subTest(path=path):
                    self.assertTrue((ROOT / path).is_file())
                    plugin = manifest(path)
                    self.assertEqual(plugin["name"], name)
                    self.assertRegex(plugin["version"], r"^[0-9]+\.[0-9]+\.[0-9]+$")
                    versions.add(plugin["version"])
        self.assertEqual(len(versions), 1)

    def test_marketplaces_list_the_main_plugin_first_and_the_hook_second(self):
        for host, path in (
            ("claude", ".claude-plugin/marketplace.json"),
            ("codex", ".agents/plugins/marketplace.json"),
        ):
            with self.subTest(host=host):
                self.assertTrue((ROOT / path).is_file())
                market = manifest(path)
                self.assertEqual(market["name"], "decision-router")
                self.assertEqual([entry["name"] for entry in market["plugins"]], list(PLUGINS))
                for entry in market["plugins"]:
                    source = entry["source"]
                    if host == "codex":
                        self.assertEqual(source["source"], "local")
                        source = source["path"]
                    self.assertTrue(source.startswith("./"))
                    self.assertEqual((ROOT / source).resolve(), (ROOT / PLUGINS[entry["name"]]).resolve())
                    self.assertEqual(manifest(f"{source}/.{host}-plugin/plugin.json")["name"], entry["name"])

    def test_registered_commands_pass_host_and_intact_stdin_from_paths_with_spaces(self):
        # Stand in for hook.py to observe the *command* consumed by a host.
        # Routing, host-specific input and response schemas are tested separately.
        payload = json.dumps({"prompt": 'A & B | C; echo $HOME "nested"'}).encode()
        with tempfile.TemporaryDirectory(prefix="decision router package ") as temporary:
            package = Path(temporary) / "cached plugin"
            workspace = Path(temporary) / "user workspace"
            package.mkdir()
            workspace.mkdir()
            (package / "hook.py").write_text(
                "import json,sys\n"
                "print(json.dumps([sys.argv[1:], sys.stdin.buffer.read().hex(), sys.flags.isolated]))\n",
                encoding="utf-8",
            )
            for host in ("claude", "codex", "agy"):
                with self.subTest(host=host):
                    if host == "agy":
                        self.assertTrue((ROOT / "hooks.json").is_file())
                        events, = manifest("hooks.json").values()
                        handler, = events["PreInvocation"]
                        self.assertEqual(events["Stop"], [handler])
                        cwd = package
                    else:
                        config = manifest(f".{host}-plugin/plugin.json")["hooks"]
                        self.assertTrue((ROOT / config).is_file())
                        group, = manifest(config)["hooks"]["UserPromptSubmit"]
                        handler, = group["hooks"]
                        cwd = workspace
                    self.assertEqual(handler["type"], "command")
                    self.assertGreater(handler["timeout"], 12)
                    command = handler["command"]
                    if host == "codex" and os.name == "nt":
                        command = handler.get("commandWindows", command)
                    args = handler.get("args")

                    def fill(text):
                        return re.sub(r"\$\{(CLAUDE_)?PLUGIN_ROOT\}", lambda _: str(package), text)

                    if args is None:
                        command = fill(command)
                    else:  # Claude Code starts the program itself, without a shell.
                        self.assertEqual((host, command), ("claude", "python"))
                        command = [sys.executable, *map(fill, args)]
                    env = dict(os.environ)
                    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env["PATH"]
                    result = subprocess.run(
                        command, cwd=cwd, env=env, input=payload, shell=args is None,
                        capture_output=True, check=True, timeout=10,
                    )
                    self.assertEqual(json.loads(result.stdout), [[host], payload.hex(), 1])


if __name__ == "__main__":
    unittest.main()
