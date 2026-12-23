"""Backward-compatibility tests for DR_* primary and AVDR_* / AVPR_* / legacy home fallback."""

import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from decision_router import catalog, host


class RenameCompatibilityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _clean_env(self, **extra):
        env = {k: v for k, v in os.environ.items()
               if k not in ("DR_CONFIG", "AVDR_CONFIG", "AVPR_CONFIG",
                            "DR_STATE_DIR", "AVDR_STATE_DIR", "AVPR_STATE_DIR")}
        env.update(extra)
        return patch.dict(os.environ, env, clear=True)

    def test_config_env_precedence_dr_over_avdr_over_avpr(self):
        dr = self.home / "dr.json"
        avdr = self.home / "avdr.json"
        avpr = self.home / "avpr.json"
        dr.write_text(json.dumps({"low_cost_tagging": True}), encoding="utf-8")
        avdr.write_text(json.dumps({"low_cost_tagging": False, "telemetry": True}), encoding="utf-8")
        avpr.write_text(json.dumps({"telemetry": False}), encoding="utf-8")
        with self._clean_env(DR_CONFIG=str(dr), AVDR_CONFIG=str(avdr), AVPR_CONFIG=str(avpr)):
            self.assertEqual(catalog.config(), {"low_cost_tagging": True})
        with self._clean_env(AVDR_CONFIG=str(avdr), AVPR_CONFIG=str(avpr)):
            self.assertEqual(catalog.config(), {"low_cost_tagging": False, "telemetry": True})
        with self._clean_env(AVPR_CONFIG=str(avpr)):
            self.assertEqual(catalog.config(), {"telemetry": False})

    def test_config_explicit_higher_env_missing_does_not_fallback(self):
        missing = self.home / "missing.json"
        avdr = self.home / "avdr.json"
        avpr = self.home / "avpr.json"
        avdr.write_text(json.dumps({"low_cost_tagging": True}), encoding="utf-8")
        avpr.write_text(json.dumps({"low_cost_tagging": True}), encoding="utf-8")
        for dirname in (".decision-router", ".agentic-vault-decision-router", ".agentic-vault-prompt-router"):
            d = self.home / dirname
            d.mkdir()
            (d / "config.json").write_text(json.dumps({"telemetry": True}), encoding="utf-8")
        with self._clean_env(DR_CONFIG=str(missing), AVDR_CONFIG=str(avdr), AVPR_CONFIG=str(avpr)), \
             patch("decision_router.catalog.Path.home", return_value=self.home):
            self.assertEqual(catalog.config(), {})
        with self._clean_env(AVDR_CONFIG=str(missing), AVPR_CONFIG=str(avpr)), \
             patch("decision_router.catalog.Path.home", return_value=self.home):
            self.assertEqual(catalog.config(), {})

    def test_config_three_tier_home_fallback_and_primary_precedence(self):
        avpr_dir = self.home / ".agentic-vault-prompt-router"
        avpr_dir.mkdir()
        (avpr_dir / "config.json").write_text(json.dumps({"telemetry": True}), encoding="utf-8")
        with self._clean_env(), patch("decision_router.catalog.Path.home", return_value=self.home):
            self.assertEqual(catalog.config(), {"telemetry": True})
            avdr_dir = self.home / ".agentic-vault-decision-router"
            avdr_dir.mkdir()
            (avdr_dir / "config.json").write_text(json.dumps({"low_cost_tagging": True}), encoding="utf-8")
            self.assertEqual(catalog.config(), {"low_cost_tagging": True})
            dr_dir = self.home / ".decision-router"
            dr_dir.mkdir()
            (dr_dir / "config.json").write_text(json.dumps({"telemetry": False}), encoding="utf-8")
            self.assertEqual(catalog.config(), {"telemetry": False})

    def assert_not_read(self):
        # What is not read may set a daily limit, so it is an error and not "no settings".
        with self.assertRaises(catalog.SettingError) as caught:
            catalog.config()
        self.assertEqual(caught.exception.key, "configuration")

    def test_config_unsafe_primary_or_tier2_parent_does_not_fallback_or_follow_link(self):
        avpr_dir = self.home / ".agentic-vault-prompt-router"
        avpr_dir.mkdir()
        (avpr_dir / "config.json").write_text(json.dumps({"allow_selected_text": True}), encoding="utf-8")

        # Regular file at Tier-2 (~/.agentic-vault-decision-router) must NOT downgrade to Tier-3.
        (self.home / ".agentic-vault-decision-router").write_text("regular file", encoding="utf-8")
        with self._clean_env(), patch("decision_router.catalog.Path.home", return_value=self.home):
            self.assert_not_read()

        # Real Tier-2 dir + regular file at Tier-1 (~/.decision-router) must NOT fallback.
        (self.home / ".agentic-vault-decision-router").unlink()
        avdr_dir = self.home / ".agentic-vault-decision-router"
        avdr_dir.mkdir()
        (avdr_dir / "config.json").write_text(json.dumps({"telemetry": True}), encoding="utf-8")
        (self.home / ".decision-router").write_text("regular file", encoding="utf-8")
        with self._clean_env(), patch("decision_router.catalog.Path.home", return_value=self.home):
            self.assert_not_read()

        # Symlink/reparse-point Tier-1 parent containing config.json must NOT read through link or fallback.
        (self.home / ".decision-router").unlink()
        dr_dir = self.home / ".decision-router"
        dr_dir.mkdir()
        (dr_dir / "config.json").write_text(json.dumps({"low_cost_tagging": True}), encoding="utf-8")
        real_lstat = Path.lstat
        for fake_info in (
            SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0),
            SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_file_attributes=0x400),
        ):
            def fake_lstat(path_self, *args, _info=fake_info, **kwargs):
                if path_self == dr_dir:
                    return _info
                return real_lstat(path_self, *args, **kwargs)

            with self._clean_env(), \
                 patch("decision_router.catalog.Path.home", return_value=self.home), \
                 patch.object(Path, "lstat", fake_lstat):
                self.assert_not_read()

        # Symlink/reparse-point Tier-2 parent (when Tier-1 absent) must NOT read through link or downgrade to Tier-3.
        (dr_dir / "config.json").unlink()
        dr_dir.rmdir()
        for fake_info in (
            SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0),
            SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_file_attributes=0x400),
        ):
            def fake_lstat_t2(path_self, *args, _info=fake_info, **kwargs):
                if path_self == avdr_dir:
                    return _info
                return real_lstat(path_self, *args, **kwargs)

            with self._clean_env(), \
                 patch("decision_router.catalog.Path.home", return_value=self.home), \
                 patch.object(Path, "lstat", fake_lstat_t2):
                self.assert_not_read()

        # Symlink/reparse-point Tier-3 parent (when Tier-1 & Tier-2 absent) must NOT read through link.
        (avdr_dir / "config.json").unlink()
        avdr_dir.rmdir()
        fake_reparse = SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_file_attributes=0x400)

        def fake_lstat_t3(path_self, *args, **kwargs):
            if path_self == avpr_dir:
                return fake_reparse
            return real_lstat(path_self, *args, **kwargs)

        with self._clean_env(), \
             patch("decision_router.catalog.Path.home", return_value=self.home), \
             patch.object(Path, "lstat", fake_lstat_t3):
            self.assert_not_read()

    def test_config_dangling_primary_entry_does_not_fallback_to_legacy(self):
        dr_dir = self.home / ".decision-router"
        dr_dir.mkdir()
        avdr_dir = self.home / ".agentic-vault-decision-router"
        avdr_dir.mkdir()
        (avdr_dir / "config.json").write_text(json.dumps({"telemetry": True}), encoding="utf-8")
        primary_cfg = dr_dir / "config.json"
        real_lstat = Path.lstat

        def fake_lstat(path_self, *args, **kwargs):
            if path_self == primary_cfg:
                return SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0)
            return real_lstat(path_self, *args, **kwargs)

        with self._clean_env(), \
             patch("decision_router.catalog.Path.home", return_value=self.home), \
             patch.object(Path, "lstat", fake_lstat):
            self.assert_not_read()

    def test_state_dir_env_precedence_dr_over_avdr_over_avpr(self):
        dr_state = self.home / "dr-state"
        avdr_state = self.home / "avdr-state"
        avpr_state = self.home / "avpr-state"
        with self._clean_env(DR_STATE_DIR=str(dr_state), AVDR_STATE_DIR=str(avdr_state),
                             AVPR_STATE_DIR=str(avpr_state)):
            self.assertEqual(host.state_db_path("test.sqlite3"), dr_state / "test.sqlite3")
        with self._clean_env(AVDR_STATE_DIR=str(avdr_state), AVPR_STATE_DIR=str(avpr_state)):
            self.assertEqual(host.state_db_path("test.sqlite3"), avdr_state / "test.sqlite3")
        with self._clean_env(AVPR_STATE_DIR=str(avpr_state)):
            self.assertEqual(host.state_db_path("test.sqlite3"), avpr_state / "test.sqlite3")

    def test_state_dir_three_tier_home_fallback_and_primary_precedence(self):
        avpr_state = self.home / ".agentic-vault-prompt-router" / "state"
        avpr_state.mkdir(parents=True, mode=0o700)
        avpr_state.chmod(0o700)
        with self._clean_env(), patch("decision_router.host.Path.home", return_value=self.home):
            self.assertEqual(host.state_db_path("test.sqlite3"), avpr_state / "test.sqlite3")
            avdr_state = self.home / ".agentic-vault-decision-router" / "state"
            avdr_state.mkdir(parents=True, mode=0o700)
            avdr_state.chmod(0o700)
            self.assertEqual(host.state_db_path("test.sqlite3"), avdr_state / "test.sqlite3")
            dr_state = self.home / ".decision-router" / "state"
            dr_state.mkdir(parents=True, mode=0o700)
            dr_state.chmod(0o700)
            self.assertEqual(host.state_db_path("test.sqlite3"), dr_state / "test.sqlite3")

    def test_state_dir_fresh_default_uses_decision_router_home(self):
        with self._clean_env(), patch("decision_router.host.Path.home", return_value=self.home):
            db = host.state_db_path("test.sqlite3")
            self.assertEqual(db, self.home / ".decision-router" / "state" / "test.sqlite3")
            self.assertTrue(db.parent.is_dir())

    def test_state_dir_not_a_directory_on_final_legacy_probe_allows_fresh_primary(self):
        (self.home / ".agentic-vault-prompt-router").write_text("regular file", encoding="utf-8")
        with self._clean_env(), patch("decision_router.host.Path.home", return_value=self.home):
            db = host.state_db_path("test.sqlite3")
            self.assertEqual(db, self.home / ".decision-router" / "state" / "test.sqlite3")

        # Also simulate POSIX ENOTDIR explicitly when running on Windows.
        real_lstat = Path.lstat
        fresh_home = self.home / "posix-sim"
        fresh_home.mkdir()
        sim_avpr_dir = fresh_home / ".agentic-vault-prompt-router"
        sim_avpr_dir.mkdir()
        sim_avpr_state = sim_avpr_dir / "state"
        triggered = False

        def fake_lstat(path_self, *args, **kwargs):
            nonlocal triggered
            if path_self == sim_avpr_state:
                triggered = True
                raise NotADirectoryError("Not a directory")
            return real_lstat(path_self, *args, **kwargs)

        with self._clean_env(), \
             patch("decision_router.host.Path.home", return_value=fresh_home), \
             patch.object(Path, "lstat", fake_lstat):
            db = host.state_db_path("test.sqlite3")
            self.assertEqual(db, fresh_home / ".decision-router" / "state" / "test.sqlite3")
        self.assertTrue(triggered)

    def test_state_dir_unsafe_tiers_fail_closed_without_legacy_downgrade(self):
        avpr_state = self.home / ".agentic-vault-prompt-router" / "state"
        avpr_state.mkdir(parents=True, mode=0o700)
        avpr_state.chmod(0o700)
        avdr_dir = self.home / ".agentic-vault-decision-router"

        # Regular file at Tier-2 parent (~/.agentic-vault-decision-router) must fail closed, NOT downgrade to Tier-3.
        avdr_dir.write_text("file", encoding="utf-8")
        with self._clean_env(), patch("decision_router.host.Path.home", return_value=self.home):
            with self.assertRaises(OSError):
                host.state_db_path("test.sqlite3")

        # Symlink/reparse-point at Tier-2 parent must fail closed, NOT downgrade to Tier-3.
        avdr_dir.unlink()
        avdr_dir.mkdir()
        real_lstat = Path.lstat
        for fake_info in (
            SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0),
            SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_file_attributes=0x400),
        ):
            def fake_lstat_t2(path_self, *args, _info=fake_info, **kwargs):
                if path_self == avdr_dir:
                    return _info
                return real_lstat(path_self, *args, **kwargs)

            with self._clean_env(), \
                 patch("decision_router.host.Path.home", return_value=self.home), \
                 patch.object(Path, "lstat", fake_lstat_t2):
                with self.assertRaises(OSError):
                    host.state_db_path("test.sqlite3")

        # Regular file at Tier-2 state when Tier-3 state exists must fail closed, NOT downgrade to Tier-3.
        (avdr_dir / "state").write_text("file", encoding="utf-8")
        with self._clean_env(), patch("decision_router.host.Path.home", return_value=self.home):
            with self.assertRaises(OSError):
                host.state_db_path("test.sqlite3")

        # Regular file at Tier-1 parent (~/.decision-router) must fail closed.
        (avdr_dir / "state").unlink()
        (avdr_dir / "state").mkdir(mode=0o700)
        (self.home / ".decision-router").write_text("file", encoding="utf-8")
        with self._clean_env(), patch("decision_router.host.Path.home", return_value=self.home):
            with self.assertRaises(OSError):
                host.state_db_path("test.sqlite3")

        # Regular file at Tier-1 state itself must fail closed.
        (self.home / ".decision-router").unlink()
        (self.home / ".decision-router").mkdir()
        (self.home / ".decision-router" / "state").write_text("file", encoding="utf-8")
        with self._clean_env(), patch("decision_router.host.Path.home", return_value=self.home):
            with self.assertRaises(OSError):
                host.state_db_path("test.sqlite3")

        # Symlink/reparse-point at Tier-1 parent must fail closed.
        (self.home / ".decision-router" / "state").unlink()
        dr_dir = self.home / ".decision-router"

        def fake_lstat_t1(path_self, *args, **kwargs):
            if path_self == dr_dir:
                return SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0)
            return real_lstat(path_self, *args, **kwargs)

        with self._clean_env(), \
             patch("decision_router.host.Path.home", return_value=self.home), \
             patch.object(Path, "lstat", fake_lstat_t1):
            with self.assertRaises(OSError):
                host.state_db_path("test.sqlite3")

        # Dangling symlink at Tier-1 state must fail closed without falling back to Tier-2.
        primary_state = dr_dir / "state"

        def fake_lstat_dangling(path_self, *args, **kwargs):
            if path_self == primary_state:
                return SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_file_attributes=0)
            return real_lstat(path_self, *args, **kwargs)

        with self._clean_env(), \
             patch("decision_router.host.Path.home", return_value=self.home), \
             patch.object(Path, "lstat", fake_lstat_dangling):
            with self.assertRaises(OSError):
                host.state_db_path("test.sqlite3")

        # Regular file at Tier-3 state (when Tier-1 & Tier-2 absent) must fail closed.
        dr_dir.rmdir()
        (avdr_dir / "state").rmdir()
        avdr_dir.rmdir()
        avpr_state.rmdir()
        avpr_state.write_text("file", encoding="utf-8")
        with self._clean_env(), patch("decision_router.host.Path.home", return_value=self.home):
            with self.assertRaises(OSError):
                host.state_db_path("test.sqlite3")

        # Symlink/reparse-point at Tier-3 parent (when Tier-1 & Tier-2 absent) must fail closed.
        avpr_state.unlink()
        avpr_dir = self.home / ".agentic-vault-prompt-router"

        def fake_lstat_t3(path_self, *args, **kwargs):
            if path_self == avpr_dir:
                return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_file_attributes=0x400)
            return real_lstat(path_self, *args, **kwargs)

        with self._clean_env(), \
             patch("decision_router.host.Path.home", return_value=self.home), \
             patch.object(Path, "lstat", fake_lstat_t3):
            with self.assertRaises(OSError):
                host.state_db_path("test.sqlite3")

    def test_relative_env_vars_fail_closed_without_fallback(self):
        valid_cfg = self.home / "valid.json"
        valid_cfg.write_text(json.dumps({"low_cost_tagging": True}), encoding="utf-8")
        valid_state = self.home / "valid-state"
        with self._clean_env(DR_CONFIG="relative.json", AVDR_CONFIG=str(valid_cfg), AVPR_CONFIG=str(valid_cfg)):
            with self.assertRaises(ValueError) as ctx:
                catalog.config()
            self.assertIn("DR_CONFIG", str(ctx.exception))
        with self._clean_env(AVDR_CONFIG="relative.json", AVPR_CONFIG=str(valid_cfg)):
            with self.assertRaises(ValueError) as ctx:
                catalog.config()
            self.assertIn("AVDR_CONFIG", str(ctx.exception))
        with self._clean_env(AVPR_CONFIG="relative.json"):
            with self.assertRaises(ValueError) as ctx:
                catalog.config()
            self.assertIn("AVPR_CONFIG", str(ctx.exception))
        with self._clean_env(DR_STATE_DIR="relative-state", AVDR_STATE_DIR=str(valid_state)):
            with self.assertRaises(ValueError):
                host.state_db_path("test.sqlite3")
        with self._clean_env(AVDR_STATE_DIR="relative-state", AVPR_STATE_DIR=str(valid_state)):
            with self.assertRaises(ValueError):
                host.state_db_path("test.sqlite3")
        with self._clean_env(AVPR_STATE_DIR="relative-state"):
            with self.assertRaises(ValueError):
                host.state_db_path("test.sqlite3")


if __name__ == "__main__":
    unittest.main()
