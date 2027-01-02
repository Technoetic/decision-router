"""Label many short texts with a cheap decision model, and see which rows it is not sure about.

  label.py check  ITEMS --job JOB.json                         look at the file; sends nothing
  label.py run    ITEMS --job JOB.json --out OUT.csv --send    ask about every row; run it again to go on
  label.py unsure OUT.csv                                      show the rows the model was least sure about
  label.py fix    OUT.csv ID=LABEL ...                         put a person's labels into the output file
  label.py fix    OUT.csv --file COPY.csv                      take them from a copy of it that was edited in Excel

ITEMS is a .csv, .tsv, .jsonl or .txt file. JOB.json is {"question": "...", "labels": {"name": "sentence", ...}}.
"""

import argparse
from collections import Counter
import contextlib
import os
import sys

# Isolated mode leaves out the script's own folder. Add only that, never the folder the program is started in.
if sys.flags.isolated:
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))

from decision_router import bulk, providers  # noqa: E402


DONE, WRONG, UNFINISHED = 0, 1, 2
HOST = "BizRouter (api.bizrouter.ai)"
SHOW = 30  # A first try of at most this many texts is shown row by row.


def _won(value):
    return f"{value:.2g}" if value < 10 else f"{value:,.0f}"


def _load(args):
    job = bulk.load_job(args.job, model=args.model, mask=args.mask)
    table = bulk.load_rows(args.items, text_column=args.text_column, id_column=args.id_column, mask=args.mask)
    if len(table.rows) > args.max_items:
        raise bulk.JobError(f"{len(table.rows):,} rows are more than --max-items {args.max_items:,}. Raise it if that is what you want.")
    return job, table


def _names(table):
    """Name a column that could name the rows, when none was found: the person may mean its numbers."""
    for column in () if table.named or table.unfit else table.columns:
        values = [row.cells[column].strip() for row in table.rows]
        if column not in (table.text_column, table.id_column) and all(values) and len(set(values)) == len(values) > 1:
            return print(f"To name the rows by column {column} instead, add --id-column {column}")


def _notes(table):
    if table.blank:
        print(f"{table.blank:,} blank rows left out")
    if table.unfit:
        print(f"column {table.unfit} has empty or repeated values, so the rows are named by their number, in column {table.id_column}")


def _held(table):
    held = [row for row in table.rows if row.held and not row.fixed]
    for reason, count in Counter(row.held for row in held).most_common():
        ids = [row.id for row in held if row.held == reason][:5]
        hint = "; --mask sends them with that part replaced" if reason.startswith("personal data") else ""
        print(f"held back: {count} ({reason}{hint}), rows {', '.join(ids)}{' ...' if count > 5 else ''}")


def _open(table, answers):
    """The texts still to be asked, each once: [(key, text)]."""
    texts = {}
    for row in table.rows:
        if row.key and not row.fixed and not answers.done(row.key):
            texts.setdefault(row.key, row.send)
    return list(texts.items())


def check(args):
    job, table = _load(args)
    print(f"{len(table.rows):,} rows, text in column {table.text_column}, rows named by column {table.id_column}")
    _names(table)
    _notes(table)
    _held(table)
    texts = {row.key: row.send for row in table.rows if row.key}
    print(f"{len(job.labels)} labels: {', '.join(job.labels)}")
    print(f"to ask: {len(texts):,} different texts, one call each, model {job.model}, "
          f"roughly {_won(bulk.rough_won(job, texts.values()))} won")
    print(f"`run ... --send` sends these texts, the question and the label sentences to {HOST}. Nothing was sent now.")
    if not os.environ.get("BIZROUTER_API_KEY"):
        print("BIZROUTER_API_KEY is not set. `run --send` needs it: create a key at https://bizrouter.ai.")
    return DONE


def _known(table, answers, column, sure):
    """Compare with the rows whose right label the file already holds."""
    if column not in table.columns:
        raise bulk.JobError(f"There is no column {column}. Columns: {', '.join(table.columns)}.")
    both, other, certain = 0, [], []
    for row in table.rows:
        want, mine = row.cells[column].strip(), answers.result(row, sure)
        if want and mine["status"] == "ok":
            both += 1
            same = bulk.nfc(want) == bulk.nfc(mine["label"])
            if not same:
                other.append(f"  row {row.id}: {want} in the file, {mine['label']} ({mine['probability']}) here")
            if mine["sure"] == "yes":
                certain.append(same)
    if not both:
        return print(f"column {column}: no row with a known label was answered")
    print(f"against column {column}: {both - len(other)} of {both} the same ({100 * (both - len(other)) / both:.1f} %)"
          + (f"; of the {len(certain)} sure rows {sum(certain)} ({100 * sum(certain) / len(certain):.1f} %)" if certain else ""))
    for line in other[:10]:
        print(line)


def _line(row_id, mine, text):
    what = f"{mine['label']} {mine['probability']}, else {mine['second_label']}" if mine["probability"] else mine["status"]
    print(f"  {row_id}\t{what}\t{' '.join(text.split())[:160]}")


def run(args):
    job, table = _load(args)
    if os.path.realpath(args.out) == os.path.realpath(args.items):
        raise bulk.JobError("--out must be another file than ITEMS.")
    if not args.out.lower().endswith(".csv"):
        raise bulk.JobError("--out must be a .csv file.")
    if args.known and args.known not in table.columns:
        raise bulk.JobError(f"There is no column {args.known}. Columns: {', '.join(table.columns)}.")
    _notes(table)
    with contextlib.closing(bulk.Answers(args.out)) as answers:
        answers.load(hold=True)
        answers.check(job)
        lost = answers.settle(table)
        now = _open(table, answers)[:args.limit]
        if now and not args.send:
            print(f"Nothing was sent. Add --send to send {len(now):,} texts, the question and the label sentences to {HOST}, "
                  f"model {job.model}, roughly {_won(bulk.rough_won(job, [text for _, text in now]))} won.")
            return UNFINISHED
        if now and bulk.key_problem():
            raise bulk.JobError(bulk.key_problem())
        answers.start(job, table)
        report = None
        if now:
            args.asked = True
            report = bulk.ask_all(job, now, answers, workers=args.workers, max_won=args.max_cost,
                                  progress=lambda done: print(f"  {done:,} of {len(now):,}", file=sys.stderr, flush=True))
        answers.write(table, args.sure)
    results = [answers.result(row, args.sure) for row in table.rows]
    state = Counter(r["status"].split(":")[0] for r in results)
    print(f"{len(results):,} rows: " + ", ".join(f"{state[name]:,} {word}" for name, word in (
        ("ok", "answered"), ("corrected", "corrected by hand"), ("held", "held back"), ("failed", "failed"), ("waiting", "not asked yet"))
        if state[name] or name == "ok"))
    sure = sum(r["sure"] == "yes" and r["status"] == "ok" for r in results)
    print(f"sure (probability {args.sure:g} or more): {sure:,}; unsure: {state['ok'] - sure:,}")
    named = Counter(r["label"] for r in results if r["label"])
    print("labels: " + ", ".join(f"{label} {named[label]:,}" for label in job.labels))
    _held(table)
    if lost:
        print(f"corrections that no longer fit any row: {len(lost):,}, made for rows {', '.join(lost[:SHOW])}"
              f"{' ...' if len(lost) > SHOW else ''}. Their texts have left the file or changed.")
    both = [(row, mine) for row, mine in zip(table.rows, results) if mine["status"] == "ok"]
    if now and len(now) <= SHOW:
        asked = {key for key, _ in now}
        print("asked now:")
        for row, mine in both:
            if row.key in asked:
                _line(row.id, mine, row.send)
    elif state["ok"] > sure:
        print("least sure (`unsure` shows more):")
        for row, mine in sorted(both, key=lambda item: float(item[1]["probability"]))[:5]:
            _line(row.id, mine, row.send)
    if args.known:
        _known(table, answers, args.known, args.sure)
    if report:
        cost = f", {_won(report.won)} won by the service's own count" if report.priced else ""
        print(", ".join([f"calls: {report.calls:,} in {report.seconds:.0f} s{cost}",
                         *(f"{model} {count:,}" for model, count in report.models.most_common())]))
        if report.failures:
            print("failed calls: " + ", ".join(f"{code} {count}" for code, count in report.failures.most_common())
                  + ". Run the same command again to ask about these rows again.")
        if report.stopped:
            print("stopped early: " + report.stopped)
    print(f"written: {args.out}")
    # Rows left out on purpose by --limit are no reason for a failure code.
    planned = args.limit and not (report and (report.stopped or report.failures))
    return DONE if planned or not (state["waiting"] or state["failed"]) else UNFINISHED


def unsure(args):
    with contextlib.closing(bulk.Answers(args.out)) as answers:
        answers.load()
        found = answers.unsure()
    for kind, rows in found.items():
        if rows or kind == "unsure":
            print(f"{kind}: {len(rows):,}" + (f" ({args.limit} shown)" if len(rows) > args.limit else ""))
            for row in rows[:args.limit]:
                _line(*row)
    return DONE


def fix(args):
    labels = {}
    for pair in args.labels:
        row_id, mark, label = pair.partition("=")
        if not mark or not row_id.strip() or not label.strip():
            raise bulk.JobError(f"Write ID=LABEL, not {pair}.")
        labels[row_id.strip()] = label.strip()
    if not labels and not args.file:
        raise bulk.JobError("Name at least one row: ID=LABEL, or --file with the columns id and label.")
    with contextlib.closing(bulk.Answers(args.out)) as answers:
        answers.load(hold=True)
        done, same = answers.fix(labels, args.file)
    print(f"{len(done):,} rows corrected in {args.out}" + (f", {same:,} already had their label" if args.file else ""))
    for row_id, old, new, text in done[:SHOW]:
        print(f"  {row_id}\t{old or '(none)'} -> {new}\t{' '.join(text.split())[:160]}")
    return DONE


def _share(value):
    number = float(value)
    if not 0.5 <= number <= 1:
        raise argparse.ArgumentTypeError("a number from 0.5 to 1")
    return number


def _count(low, high):
    def number(value):
        if not low <= int(value) <= high:
            raise argparse.ArgumentTypeError(f"a whole number from {low} to {high}")
        return int(value)
    return number


def _cost(value):
    number = float(value)
    if not 0 < number < 1e9:
        raise argparse.ArgumentTypeError("a number above 0")
    return number


class _Parser(argparse.ArgumentParser):
    """A mistyped option ends with 1, like every other fault that kept the program from starting."""

    def error(self, message):
        self.print_usage(sys.stderr)
        self.exit(WRONG, f"{self.prog}: {message}\n")


def parser():
    top = _Parser(prog="label.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = top.add_subparsers(dest="command", required=True, metavar="check | run | unsure | fix")
    for name, what in (("check", "look at the file; sends nothing"), ("run", "ask about every row")):
        p = sub.add_parser(name, help=what)
        p.add_argument("items", help=".csv, .tsv, .jsonl or .txt file")
        p.add_argument("--job", required=True, help="JSON file with the question and the labels")
        p.add_argument("--text-column", help="column that holds the text (found by its name when left out)")
        p.add_argument("--id-column", help="column that names the rows (found by its name, else the row number)")
        p.add_argument("--mask", action="store_true", help="replace contacts, addresses and personal links, and send the rest")
        p.add_argument("--model", default=bulk.MODEL, choices=providers.DECISION_MODELS, help=f"default {bulk.MODEL}")
        p.add_argument("--max-items", type=_count(1, 1_000_000), default=20_000, help="stop when the file has more rows (20000)")
        if name == "run":
            p.add_argument("--out", required=True,
                           help="CSV file to write: your columns and label, sure, probability, second_label, status")
            p.add_argument("--send", action="store_true", help=f"really send the texts to {HOST}")
            p.add_argument("--limit", type=_count(1, 1_000_000), help="ask about this many texts only, for a first look")
            p.add_argument("--sure", type=_share, default=bulk.SURE, help=f"probability that counts as sure ({bulk.SURE})")
            p.add_argument("--known", metavar="COLUMN", help="compare with the right labels in this column of your file")
            p.add_argument("--max-cost", type=_cost, metavar="WON", help="stop when the service has charged this much in this run")
            p.add_argument("--workers", type=_count(1, bulk.MAX_WORKERS), default=bulk.WORKERS, help=f"calls at a time ({bulk.WORKERS})")
    p = sub.add_parser("unsure", help="show the rows the model was least sure about")
    p.add_argument("out", help="the file `run` wrote")
    p.add_argument("--limit", type=_count(1, 100_000), default=10, help="how many rows of each kind (10)")
    p = sub.add_parser("fix", help="put a person's labels into the output file")
    p.add_argument("out", help="the file `run` wrote")
    p.add_argument("labels", nargs="*", metavar="ID=LABEL")
    p.add_argument("--file", help="CSV file with the columns id and label, or an edited copy of the output file")
    return top


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = parser().parse_args(argv)
    try:
        return {"check": check, "run": run, "unsure": unsure, "fix": fix}[args.command](args)
    except bulk.JobError as error:
        asked = getattr(args, "asked", False)
        print(f"Nothing was sent. {error}" if args.command in ("check", "run") and not asked else str(error), file=sys.stderr)
        return UNFINISHED if asked else WRONG


if __name__ == "__main__":
    sys.exit(main())
