# Decision Router

[한국어](README.md)

A plugin for Claude Code, Codex and Antigravity CLI (`agy`) that **labels a file of many short texts in one go**: reviews, support tickets, comments, survey answers, headlines. Ask in plain words. Cheap decision models read the texts, several at a time, and the rows they are not sure about are marked.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/art/label-many-en-dark.svg">
  <img src="docs/art/label-many-en.svg" width="640" alt="1,000 news headlines, 7 sections: 41 s, 8.1 won. Of 599 sure rows 563 are right and 36 wrong. Of 401 rows for a person to look at 255 are right and 146 wrong. 1,000 film reviews, positive or negative: 35 s, 3.5 won. Of 814 sure rows 785 are right and 29 wrong. Of 186 rows for a person to look at 125 are right and 61 wrong.">
</picture>

> [!IMPORTANT]
> The texts go to [BizRouter](https://bizrouter.ai), an outside service in Korea. Nothing is sent without `--send`. Your BizRouter account pays: 8.1 won for 1,000 news headlines and 3.5 won for 1,000 film reviews (2027-01-02).

## First use

1. Install it.

| Program | Commands |
|---|---|
| Claude Code | `claude plugin marketplace add Technoetic/decision-router`<br>`claude plugin install decision-router@decision-router` |
| Codex | `codex plugin marketplace add Technoetic/decision-router`<br>`codex plugin add decision-router@decision-router` |
| Antigravity CLI | `agy plugin install https://github.com/Technoetic/decision-router/tree/v0.34.0/plugins/decision-router` |

2. Create a key at BizRouter (menu 관리/설정 → API Keys → Key 만들기), put it in the environment variable `BIZROUTER_API_KEY` and restart the program. Python 3.10 or newer is needed, no packages.

3. Ask in the folder that holds the file:

> `messages.csv` has customer messages. Use label-many to sort them into delivery, returns, praise and other. The texts may go to BizRouter.

The assistant writes the question and one sentence per label, tries 20 rows, then runs the rest. Your columns stay as they are; `label`, `sure`, `probability`, `second_label` and `status` are added. To look at it without a key, run `check` on the seven made-up messages in [examples/label-many](examples/label-many).

## How often it is right

These texts were not looked at while the tool was made. Each was asked once on 2027-01-02 with the default model, `perplexity/pplx-decider-v1.3`. The time runs from the first question to the last answer.

| Texts | Right | Sure rows | Right among the sure rows | Time | Cost |
|---|---:|---:|---:|---:|---:|
| Korean news headlines, 7 sections | 818 / 1,000 | 599 | 563 (94.0%) | 41 s | 8.1 won |
| Korean film reviews, positive or negative | 910 / 1,000 | 814 | 785 (96.4%) | 35 s | 3.5 won |
| English questions to a bank, 10 topics | 392 / 400 | 380 | 379 (99.7%) | 21 s | 3.4 won |
| Four kinds of made-up office texts | 399 / 400 | 394 | 394 (100.0%) | 17 s | 4.4 won |

- The headlines are from [KLUE-YNAT](https://github.com/KLUE-benchmark/KLUE), the reviews from [NSMC](https://github.com/e9t/nsmc); a headline counts as right when it has the section that at least two of three people chose, a review when it fits the writer's own star rating. On the 592 headlines where all three people agreed, 538 (90.9%) were right.
- The bank questions are all test questions of 10 topics drawn at random from the 77 of [Banking77](https://github.com/PolyAI-LDN/task-specific-datasets).
- The made-up texts are clear cases, written by one AI and checked by another; neither had seen the tool. Real office texts are less clear, so expect less.

The same 1,000 headlines given to Claude Code, with and without the plugin, with commands running in PowerShell only. Each was run twice.

| Who did it | Right | Time | Claude cost | BizRouter cost |
|---|---:|---:|---:|---:|
| Haiku alone | 796 · 807 | 170 · 230 s | $0.051 · $0.117 | none |
| Haiku with this plugin | 846 · 833 | 74 · 85 s | $0.006 · $0.007 | 12.2 · 8.5 won |
| Opus alone | 824 · 830 | 46 · 70 s | $0.578 · $0.704 | none |
| Opus with this plugin | 834 · 839 | 78 · 77 s | $0.169 · $0.171 | 10.1 · 10.0 won |

- With Haiku the plugin took less than half the time and got more right.
- **Opus alone was faster.** With the plugin it cost less than a third, and the rows worth a second look are marked.
- Where commands went through Git Bash, which takes 8 to 20 seconds to start on this PC, Haiku was slower with the plugin too (336·521 s against 278·473 s alone).
- On the 1,000 film reviews Claude without the plugin was more often right (Opus 937, Haiku 912, this tool 910).
- Asking a cheap chat model (GPT-5.4 nano) about 50 texts in one request was faster: 500 texts in 4 seconds. It was less often right (357 of 500 headlines, this tool 406; 448 of 500 film reviews, this tool 463) and cost more than twice as much. [Conditions](docs/measurements.md#값싼-대화-모델에-묶어-묻는-방법과-견주기) (Korean)
- Claude wrote its own question and label sentences, so its rows differ from the 818 above. Claude costs are API prices. [All values and conditions](docs/measurements.md#claude에-그대로-맡긴-경우와-견주기) (Korean)

**Measure on your own data.** If some rows already have a label you trust, name that column (`--known COLUMN`) and the report says how often the answers agree.

## Rows it is not sure about

`sure` is `yes` from a probability of 0.9. The `no` rows are for a person to look at. The assistant is told not to re-read them by itself: on 400 practice headlines this tool was right on 86 of the 134 unsure rows, Claude Opus on 81 and Haiku on 79. Ask to see them, or say “row 17 is delivery” and it goes into the file. If you changed labels in Excel, ask it to take yours over.

## What leaves the machine

Only the texts to be labelled, the question and the labels go out, and only to `api.bizrouter.ai`. Other columns, row numbers, file names and the conversation stay. Rows with a password, key, card or Korean resident number are never sent. Rows with a phone number, e-mail, street address, bank account, passport or licence number, or a personal link are held back, or sent with that part replaced when you use `--mask`.

This check finds usual forms only. It does not find names, and it can miss things. **Do not use it for files that must not leave your machine.** BizRouter [says](https://bizrouter.ai/docs/decisions) it does not store the texts or answers of these requests in its general logs; this project has not verified that.

The default model was not in BizRouter's public list on 2027-01-02, but it answers. If it stops answering (five calls in a row at the start, thirty once it has answered), the rest goes to `bizrouter/wiz`, and the report says which model answered how many. The answers are kept beside the output file in `….answers.jsonl`, without the texts, so that the same command goes on after a stop and pays for nothing twice.

## Without an assistant

```sh
python label.py check  messages.csv --job job.json                          # sends nothing
python label.py run    messages.csv --job job.json --out labels.csv --send  # run it again to go on after a stop
python label.py unsure labels.csv                                           # least sure rows first
python label.py fix    labels.csv 17=delivery 52=other
```

The program is `plugins/decision-router/skills/label-many/scripts/label.py`; `--help` explains every option.

## The automatic hook is a separate plugin

Up to v0.33.0 a hook at every submission was the main feature. With its default settings the models never saw the request, and most of the advice was wrong. Since v0.34.0 it is `decision-router-hook`. It asks a model only about text you mark with `<route-input>…</route-input>`, and only when the settings allow it. Install it with `claude plugin install decision-router-hook@decision-router`; [the hook guide](docs/hook.md) (Korean) has the rest. Updating from v0.33.0 removes the hook; run `claude plugin marketplace update decision-router` first ([update steps](docs/installation.md#갱신)). For Antigravity CLI, run `agy plugin uninstall decision-router` before you update.

## Limits

- One label per text. No scores, summaries or reasons.
- Texts up to 4,000 characters, 2 to 40 labels.
- For a few dozen texts, asking the assistant directly is simpler.
- Measured on about 2,300 Korean and 490 English texts, on one PC.
- To remove it: `claude plugin uninstall decision-router@decision-router`, `codex plugin remove decision-router@decision-router` or `agy plugin uninstall decision-router`.

[Installation](docs/installation.md) · [Measurements](docs/measurements.md) · [Release notes](docs/releases/v0.34.0.md) · [Security](SECURITY.md) · MIT [License](LICENSE)
