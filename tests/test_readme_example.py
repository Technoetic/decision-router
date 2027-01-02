"""The example in the README is the one in examples/label-many, and a newcomer can look at it without a key."""

import csv
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples/label-many"
TOOL = ROOT / "plugins/decision-router/skills/label-many/scripts/label.py"


class ReadmeExampleTests(unittest.TestCase):
    def test_the_readme_shows_the_files_of_the_example(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        shown = list(csv.DictReader(io.StringIO(re.search(r"```text\n(id,text,.*?)\n```", readme, re.S).group(1))))
        with open(EXAMPLE / "messages.csv", encoding="utf-8", newline="") as file:
            messages = list(csv.DictReader(file))
        self.assertEqual([(row["id"], row["text"]) for row in shown], [(row["id"], row["text"]) for row in messages])
        job = json.loads((EXAMPLE / "job.json").read_text(encoding="utf-8"))
        self.assertIn(job, [json.loads(block) for block in re.findall(r"```json\n(.*?)\n```", readme, re.S)])

    def test_check_works_on_it_without_a_key(self):
        env = {k: v for k, v in os.environ.items() if k.upper() != "BIZROUTER_API_KEY"}
        done = subprocess.run([sys.executable, "-I", "-B", str(TOOL), "check", str(EXAMPLE / "messages.csv"), "--job", str(EXAMPLE / "job.json")],
                              capture_output=True, encoding="utf-8", env=env, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("7 rows", done.stdout)
        self.assertIn("5 different texts", done.stdout)
        self.assertRegex(done.stdout, r"personal data: phone.*rows 4\n")
        self.assertRegex(done.stdout, r"password, key or personal number\), rows 5\n")
        self.assertIn("Nothing was sent now.", done.stdout)


if __name__ == "__main__":
    unittest.main()
