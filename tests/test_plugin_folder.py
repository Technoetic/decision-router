"""The main plugin is installed as a folder of its own, so that folder has to be complete by itself."""

import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
NAME = "decision-router"
FOLDER = ROOT / "plugins" / NAME
SCRIPTS = Path("skills", "label-many", "scripts")
MAX_LINES = 12600  # two thirds of the 18,934 lines that v0.33.0 installed
IMPORT_ALL = """
import importlib, json, pkgutil, sys
sys.path.insert(0, sys.argv[1])
import decision_router
names = [m.name for m in pkgutil.iter_modules(decision_router.__path__)]
for name in names:
    importlib.import_module("decision_router." + name)
print(json.dumps({"modules": names, "path": list(decision_router.__path__),
                  "files": [m.__file__ for n, m in sys.modules.items() if n.split(".")[0] == "decision_router"]}))
"""


def files(folder):
    return [f for f in sorted(folder.rglob("*")) if f.is_file() and "__pycache__" not in f.parts]


def read(path):
    return path.read_text(encoding="utf-8")


class PluginFolder(unittest.TestCase):
    def run_python(self, *args):
        with tempfile.TemporaryDirectory() as elsewhere:
            done = subprocess.run([sys.executable, "-I", "-B", *map(str, args)], cwd=elsewhere, capture_output=True,
                                  text=True, encoding="utf-8", timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_a_copy_of_the_folder_alone_works(self):
        with tempfile.TemporaryDirectory(prefix="only this folder ") as temporary:
            copy = Path(temporary).resolve() / "plugin"
            shutil.copytree(FOLDER, copy, ignore=shutil.ignore_patterns("__pycache__"))
            found = json.loads(self.run_python("-c", IMPORT_ALL, copy / SCRIPTS))
            self.assertLessEqual({"inputs", "providers"}, set(found["modules"]))
            for path in found["path"] + found["files"]:
                self.assertTrue(Path(path).resolve().is_relative_to(copy), path)
            for script in sorted((copy / SCRIPTS).glob("*.py")):
                with self.subTest(script=script.name):
                    self.assertIn("usage", self.run_python(script, "--help").lower())

    def test_nothing_points_outside_the_folder(self):
        inside = FOLDER.resolve()
        for path in FOLDER.rglob("*"):
            self.assertFalse(path.is_symlink(), path)
            self.assertTrue(path.resolve().is_relative_to(inside), path)
        for path in files(FOLDER):
            with self.subTest(path=path.relative_to(FOLDER).as_posix()):
                if path.suffix == ".md":
                    for link in re.findall(r"\]\(([^)\s]+)\)", read(path)):
                        if not link.startswith(("https://", "#")):
                            target = (path.parent / link.split("#")[0]).resolve()
                            self.assertTrue(target.is_relative_to(inside) and target.exists(), link)
                if path.suffix == ".json":
                    self.assertNotIn("../", read(path))

    def test_it_registers_no_hook(self):
        self.assertFalse([f for f in files(FOLDER) if "hook" in f.name.lower() or "hooks" in f.relative_to(FOLDER).parts])
        manifests = list(FOLDER.glob(".*-plugin/plugin.json"))
        self.assertEqual(len(manifests), 3)
        for path in manifests:
            self.assertNotIn("hooks", json.loads(read(path)), path)

    def test_manifests_agree_and_name_the_skill_folder(self):
        manifests = {host: json.loads(read(FOLDER / f".{host}-plugin/plugin.json"))
                     for host in ("claude", "codex", "antigravity")}
        self.assertEqual({m["name"] for m in manifests.values()}, {NAME})
        for key in ("version", "description", "homepage", "repository", "license"):
            self.assertEqual(len({m[key] for m in manifests.values()}), 1, key)
        self.assertEqual((FOLDER / manifests["codex"]["skills"]).resolve(), (FOLDER / "skills").resolve())
        self.assertEqual([f.parent.name for f in FOLDER.glob("skills/*/SKILL.md")], ["label-many"])

    def test_notices_of_adapted_code_come_along(self):
        self.assertEqual(read(FOLDER / "LICENSE"), read(ROOT / "LICENSE"))
        self.assertIn("_GITLEAKS_RULES", read(FOLDER / SCRIPTS / "decision_router/inputs.py"))
        self.assertIn("Copyright (c) 2019 Zachary Rice", read(FOLDER / "THIRD_PARTY_NOTICES.md"))

    def test_the_code_is_at_most_two_thirds_of_what_was_installed(self):
        lines = sum(len(read(f).splitlines()) for f in files(FOLDER) if f.suffix == ".py")
        self.assertGreater(lines, 0)
        self.assertLessEqual(lines, MAX_LINES)


if __name__ == "__main__":
    unittest.main()
