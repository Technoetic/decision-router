"""Count again how often the label-many tool was right, or ask the models again.

  python eval/label-many/measure.py count          count the saved answers of 2027-01-02; no key, no cost
  python eval/label-many/measure.py ask heads      ask again about one set (needs BIZROUTER_API_KEY) and count

Sets: heads (1,000 Korean news headlines, 7 sections), movies (1,000 Korean film reviews) and the made-up sets
shop, bugs, safety and feedback (100 texts each). The two public sets are downloaded into a temporary folder and
are not part of this repository: KLUE-YNAT v1.1 dev (CC BY-SA 4.0) and the test part of NSMC (CC0). Which rows
were drawn follows from the hash of their ids, see draw().
"""

import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request

HERE = Path(__file__).resolve().parent
TOOL = HERE.parent.parent / "plugins/decision-router/skills/label-many/scripts/label.py"
HEADS = ("https://raw.githubusercontent.com/KLUE-benchmark/KLUE/main/klue_benchmark/ynat-v1.1/ynat-v1.1_dev.json",
         "608c7cab523aea7c3bab25c5dd4adba2458d4cae77322c523617ed3c4712433b")
MOVIES = ("https://raw.githubusercontent.com/e9t/nsmc/master/ratings_test.txt",
          "8ac9f64052f11dbf6ae0acb5e038f03d90a76f0eda7820cfb3a92d02edfcebda")
MADE_UP = ("shop", "bugs", "safety", "feedback")
SETS = ("heads", "movies", *MADE_UP)


def fetch(source):
    url, want = source
    with urllib.request.urlopen(url, timeout=60) as reply:
        data = reply.read()
    if hashlib.sha256(data).hexdigest() != want:
        raise SystemExit(f"{url} is not the file that was measured.")
    return data.decode("utf-8")


def draw(rows):
    """The first 400 rows in this order were used while building, rows 1001-2000 for the measurement."""
    return sorted(rows, key=lambda r: hashlib.sha256(("dr-v034|" + r["id"]).encode()).hexdigest())[1000:2000]


def rows_of(name):
    if name == "heads":
        return draw([{"id": r["guid"], "text": r["title"], "label": r["label"],
                      "agree": len(set(r["annotations"]["annotations"]["first-scope"])) == 1} for r in json.loads(fetch(HEADS))])
    if name == "movies":
        cells = [line.split("\t") for line in fetch(MOVIES).split("\n")[1:]]
        return draw([{"id": c[0], "text": c[1].strip(), "label": "positive" if c[2] == "1" else "negative"}
                     for c in cells if len(c) == 3 and len(c[1].strip()) >= 8])
    return [json.loads(line) for line in (HERE / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()]


def read(path):
    with open(path, encoding="utf-8-sig", newline="") as file:
        return {row["id"]: row for row in csv.DictReader(file)}


def count(name, rows, answers):
    right = {r["id"] for r in rows if answers[r["id"]]["label"] == r["label"]}
    sure = {i for i, a in answers.items() if a["sure"] == "yes"}
    line = f"{name}: {len(right)} of {len(rows)} right; {len(sure)} sure, {len(sure & right)} of them right"
    agree = {r["id"] for r in rows if r.get("agree")}
    return line + (f"; where all three people agreed {len(agree & right)} of {len(agree)}" if agree else "")


def ask(name, rows):
    with tempfile.TemporaryDirectory() as folder:
        with open(Path(folder) / "items.csv", "w", encoding="utf-8", newline="") as file:
            csv.writer(file).writerows([["id", "text"], *([r["id"], r["text"]] for r in rows)])
        done = subprocess.run([sys.executable, "-I", "-B", str(TOOL), "run", "items.csv", "--job", str(HERE / f"{name}-job.json"),
                               "--out", "out.csv", "--send"], cwd=folder)
        if done.returncode:
            raise SystemExit("The run did not finish.")
        return read(Path(folder) / "out.csv")


def main(args):
    if args == ["count"]:
        for name in SETS:
            print(count(name, rows_of(name), read(HERE / f"{name}-answers.csv")))
    elif len(args) == 2 and args[0] == "ask" and args[1] in SETS:
        rows = rows_of(args[1])
        print(count(args[1], rows, ask(args[1], rows)))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
