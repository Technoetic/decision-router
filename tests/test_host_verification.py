"""Offline checks for the opt-in native CLI release gate."""

import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from scripts import verify_hosts


class HostVerification(unittest.TestCase):
    def test_temporary_environment_excludes_credentials_and_host_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            overrides = {"BIZROUTER_API_KEY": "unused", "GEMINI_API_KEY": "unused",
                         "OPENAI_API_KEY": "unused", "ANTHROPIC_API_KEY": "unused",
                         "AGY_CONFIG_DIR": "unused", "DR_CONFIG": "unused",
                         "AVDR_CONFIG": "unused", "AVPR_CONFIG": "unused",
                         "CODEX_HOME": "unused", "CLAUDE_CONFIG_DIR": "unused",
                         "DR_STATE_DIR": "unused", "AVDR_STATE_DIR": "unused",
                         "AVPR_STATE_DIR": "unused", "PYTHONPATH": "unused"}
            with patch.dict(os.environ, overrides):
                env = verify_hosts.isolated_env(home)
            self.assertNotIn("unused", env.values())
            for var in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "CODEX_HOME",
                        "CLAUDE_CONFIG_DIR", "DR_STATE_DIR", "DR_CONFIG", "TMP", "TEMP"):
                self.assertTrue(Path(env[var]).is_relative_to(home))

    def test_installed_entrypoint_scenarios_without_keys_or_cli_downloads(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            package = root / "local package"
            verify_hosts.copy_package(package)
            self.assertFalse((package / ".git").exists())
            self.assertFalse((package / "tests").exists())
            for host in ("claude", "codex", "agy"):
                with self.subTest(host=host):
                    env = verify_hosts.isolated_env(root / host)
                    verify_hosts.smoke(host, package, env)
                    self.assertTrue((Path(env["DR_STATE_DIR"]) / "submissions.sqlite3").is_file())

    def test_installed_tree_must_be_in_temporary_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            package = root / "package"
            verify_hosts.copy_package(package)
            with self.assertRaises(verify_hosts.CheckError):
                verify_hosts.verify_copy(package, package, root / "profile", "claude")
            copied = root / "profile" / "copied"
            verify_hosts.copy_package(copied)
            (copied / "hook.py").write_text("changed", encoding="utf8")
            with self.assertRaises(verify_hosts.CheckError):
                verify_hosts.verify_copy(package, copied, root / "profile", "claude")

    def test_main_plugin_copy_has_every_file_and_no_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            package, home = root / "package", root / "home"
            verify_hosts.copy_package(package)
            installed = home / "main"
            shutil.copytree(package / verify_hosts.MAIN_FOLDER, installed)
            verify_hosts.verify_copy(package, installed, home, "claude", verify_hosts.NAME)
            (installed / "hooks.json").write_text("{}", encoding="utf-8")
            with self.assertRaises(verify_hosts.CheckError):
                verify_hosts.verify_copy(package, installed, home, "claude", verify_hosts.NAME)

    def test_components_the_programs_list(self):
        main, hook = verify_hosts.NAME, verify_hosts.HOOK_NAME
        details = "  Skills ({})  {}\n  Agents (0)\n  Hooks ({})  {}\n"
        good = {main: details.format(1, "label-many", 0, ""), hook: details.format(0, "", 1, "UserPromptSubmit")}
        for plugin, text in good.items():
            verify_hosts.check_claude(lambda *_: text, plugin)
            other, = set(good) - {plugin}
            with self.assertRaises(verify_hosts.CheckError):
                verify_hosts.check_claude(lambda *_: text, other)
        skill = {"name": f"{main}:label-many", "enabled": True}
        event = {"pluginId": verify_hosts.plugin_id(hook), "enabled": True, "eventName": "userPromptSubmit",
                 "handlerType": "command", "command": 'python "x/hook.py" codex', "trustStatus": "untrusted"}
        self.assertIsNone(verify_hosts.check_codex([event], [skill], main))
        self.assertEqual(verify_hosts.check_codex([event], [skill], hook), "untrusted")
        with self.assertRaises(verify_hosts.CheckError):
            verify_hosts.check_codex([dict(event, pluginId=verify_hosts.plugin_id(main))], [skill], main)
