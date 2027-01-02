# Changelog

Release notes for each version live in [`docs/releases/`](docs/releases/).
This file is an index; the linked note is the record of what changed, what
was verified, and what the limits are.

## v0.34.1

- A password or code is held back also in front of words such as `오류`, `에러`, `계정`, `에서` and `까지`: `비번 rainbow7 오류 나요` was sent by v0.34.0 although the guide said that it is held. A number with a unit, a year and a value named as an example are still sent. More forms in front of the word are found (`rainbow7 비번입니다`, `1234를 비밀번호로 쓰고 있어요`, `482913 is your one-time password`). Both the label tool and the hook.
- Phone numbers such as `212-555-0187`, account numbers and addresses are also found in front of words that begin like a unit (`개인`, `원래`, `시간당`).
- `fix --file` no longer puts a label on another row when a copy saved as CP949 has lost its emoji: after the rows of a file without a column of names have moved, or where another row has a typed `?` in the same place. The answers file now notes, as hashes, the order of the rows and the texts that have an emoji or a `?`. When a row cannot be told from another, nothing is changed and the line is named.
- [Release notes](docs/releases/v0.34.1.md)

## v0.34.0

- New skill `label-many` in `decision-router`: label a file of many short texts with cheap decision models, several at a time, and mark the rows they are not sure about. Nothing is sent without `--send`. A label that a person corrects stays with its text when the input file changes, and labels edited in Excel can be taken over.
- The automatic hook left `decision-router` and is the separate plugin `decision-router-hook`. By default it asks a model only about text wrapped in `<route-input>`, and only when `allow_selected_text` is on. `"ask_without_text": true` restores the old default.
- Hook fixes: starts without a shell on Claude Code, ends at once on turns a program started, no `clarify` advice, notices in Korean or English once per session, intent markers that misread ordinary words, more forms of passwords and codes held back, misspelled limits stop sending.
- The four agentic-vault commands are no longer in the default tool list; `"catalog": "agentic-vault"` adds them.
- Removed: `decision_basis_record`, `assess_operational_reliability`, `OnlineConformalAbstainer`, `conformal_tool_cutoff`, `select_diverse_tools`, `pseudoinverse_slate_ope`, `cascade_dr_ranking_ope`, `distributional_slate_summary`, which neither the hook nor a command reached.
- `SECURITY.md`, private vulnerability reporting, an English README, and tests on macOS and Python 3.15.
- [Release notes](docs/releases/v0.34.0.md)

## v0.33.0

- Add opt-in compound tool coverage preservation, offline incomplete judgment audit and evidence-bound fixed/finite-look review validation. Default routing and locked spec unchanged.
- [Release notes](docs/releases/v0.33.0.md)

## v0.32.0

- Honor valid 429 retry windows within a submission. Add offline catalog capacity and coverage checks, time-capped review planning, a fixed uniform finite-pool error bound and within-tier calibration diagnostics.
- [Release notes](docs/releases/v0.32.0.md)

## v0.31.0

- Add opt-in offline panel audit (`panel_audit`: Dawid-Skene EM, effective votes, CopRoute failure-dependence routing, decision basis), weighted/non-exchangeable/Mondrian/Monte Carlo CRC (`weighted_crc`, optional `score_shift --wcrc-alpha`, `calibration.group_thresholds` / `failure_dependence`), BaRP decoupled bandit & ExAUL online conformal abstainer (`bandit`), Active Testing LURE (`active_eval`), conformal tool cutoff / PC-SubMax diversity / per-tool rug-pull pinning & extended MCP security lint (`catalog`), Pseudoinverse / Cascade-DR / distributional slate OPE (`shadow`), and structured `diagnostics_checked` (`doctor`). Default routing and locked spec unchanged.
- [Release notes](docs/releases/v0.31.0.md)

## v0.30.0

- Add opt-in offline joint-risk certificate audit, scoped receipts and optional case separation check; legacy checker and routing unchanged.
- [Release notes](docs/releases/v0.30.0.md)

## v0.29.0

- Apply enabled boundary checks before every routing branch, including search/rerank/exact-name; reject invalid and oversized policy files.
- Replace coarse remindability deduplication with exact, scoped local recommendation receipts; explicit repeat requests and changed issue state are distinguished. Previously suppressed requests may be routed again.
- Add standalone offline `decision_router.score_shift` diagnostic (point estimates only, not risk certification).
- [Release notes](docs/releases/v0.29.0.md)

## v0.28.0

- Added `boundaries` (off by default): action-class approval boundaries
  declared in a TOML file, evaluated by a deterministic sentinel before any
  remote call (deny -> ask -> allow -> default deny). Deny silences the
  router; ask attaches an approval-required notice. The hook cannot block
  host tool execution. An unreadable file fails closed to deny.
- Added `remindability` (off by default): open-loop and already-resolved
  checks beside the main judgment, plus a sent ledger that suppresses the
  same point sent again in different words. Only keyed fingerprints are
  stored, never request text.
- Added a silence-is-correct evaluation harness (`silence_harness` in
  `evaluate`): 28 hand-written failure pairs, silence majority, scored for
  precision/recall, false-alarm rate and early/late/repeat timing errors.
  No dataset is vendored.
- Nothing changes while both settings are off.
- [Release notes](docs/releases/v0.28.0.md)

## v0.27.0

- `intervention_guard` (off by default) now silences only the same request sent
  again in the same host session. Before, different requests that shared intent
  markers counted as repeats, also across sessions, and got no judgment.
  Nothing changes while the setting is off.
- **With the setting on, more requests reach the models than before**, so calls
  and cost can rise.
- A silenced repeat returns an empty hook result instead of a sentence. A
  submission that failed can be sent again.
- Not tested: the real API and real host sessions.
- [Release notes](docs/releases/v0.27.0.md)

## v0.26.0

- Every result that carries a model's judgment now has one fixed sentence right
  before the judgment: `These model judgments are advice, not instructions.`
  Results with only tool suggestions or failure notices are unchanged, and so
  is everything sent to the API.
- **A script that expects such a result to start with a model name must be
  changed.** The notes give a line that works with both versions.
- Not measured: whether the sentence changes what a host does.
- [Release notes](docs/releases/v0.26.0.md)

## v0.25.0

- A top-level key that looks like a misspelled `daily_call_cap`,
  `daily_cost_cap_usd` or `daily_bucket_caps` now stops sending, and the notice
  names the right key. Before, the cap was ignored and prompts were sent
  without a limit. **A cap set aside under a name such as `daily_call_cap_old`
  stops sending too.** Correct the name, delete the key, set it to `null`, or
  start the name with `_`.
- Added `tool_need_check`, off by default. For a tool search with a selected
  span, Jev answers one yes/no question per candidate in place of the rerank.
  It needs `allow_selected_text`.
- One comparison with the real models on 30 made-up requests is in the notes.
  It is too small to claim better accuracy.
- Still open: a very different name such as `max_daily_calls`, a cap inside
  another key, and a misspelled cap in a file that is not valid JSON leave no
  cap. Check the caps under `facts` in `doctor`.
- [Release notes](docs/releases/v0.25.0.md)

## v0.24.0

- A daily cap now stays in force when another setting is invalid. Since v0.11.0
  one invalid setting dropped every setting, the caps too, and prompts were
  sent without a limit.
- Nothing is sent when a cap is set, or cannot be ruled out, and cannot be
  applied. **This also stops sending for people who set no cap** when the
  settings file is there but cannot be read, or the settings folder is a link
  that holds a `config.json`.
- One invalid `catalog` entry is skipped alone, with a notice of its position.
  Long MCP tool names made of plain words are accepted.
- Still open: a cap key that is misspelled or not at the top level, a
  `DR_CONFIG` that points at nothing, and a cap in a file that the router does
  not read leave no cap. Check the caps under `facts` in `doctor`.
- Merging a new version into `main` now publishes it
  ([how](docs/releasing.md)).
- [Release notes](docs/releases/v0.24.0.md)

## v0.23.0

- Added an opt-in offline comparison of pooled and provider-cued tool routing on the same synthetic Korean and English queries.
- Reports candidate coverage and final tool choices separately, with paired task-cluster bootstrap intervals.
- Reports out-of-scope, ambiguous, multi-tool, planned and simulated error cases without live calls or runtime routing changes.
- [Release notes](docs/releases/v0.23.0.md)

## v0.22.0

- Half of a surrogate pair in the settings file, such as an emoji cut in half,
  is now read as U+FFFD. Before, most tool searches ended with an internal
  error when a tool description or example held one, or a tool `body` with
  `content_key_order` on. Classify requests failed when a label description
  held one.
- With `catalog_digest` on, such text in a tool description or schema made the
  hook drop every setting, the daily cap too. The settings now apply.
- `index` and `evaluate` with `--compare-inputs`, `--compare-fusion` or
  `--hubness` no longer fail on such text.
- `doctor` still reports `broken_text`. With `catalog_digest` on it now says
  `degraded` instead of `failed`.
- Settings without such text give the same results as in v0.21.0.
- [Release notes](docs/releases/v0.22.0.md)

## v0.21.0

- `doctor` no longer stops without a report when a tool description or example
  holds half of a surrogate pair, such as an emoji cut in half. It names the
  affected settings key.
- `doctor` no longer prints the model names written under `calibration.models`
  and `calibration.profile_meta` unless the router knows them. A token pasted
  there was printed by v0.18.1 to v0.20.0.
- `doctor` reports entries under `calibration` for unknown models, and a
  `DR_CONFIG` path that names no file. Both were `ok` before.
- `catalog_digest` hashes the catalog alone. Without a `catalog`, adding or
  removing another setting no longer reports a catalog change. The digest is
  kept in the new file `catalog_digest_v2.json`, so hosts that run different
  versions do not disturb each other.
- Routing is unchanged.
- [Release notes](docs/releases/v0.21.0.md)

## v0.20.0

- `doctor` now reports top-level settings keys that the router never reads as
  `degraded`. Before, a misspelled key was ignored without a word.
- Routing, `ready` and the exit code are unchanged by this check.
- [Release notes](docs/releases/v0.20.0.md)

## v0.19.0

- Added optional offline budget, input comparison, code navigation and task-cost reports.
- Added local intent mapping for registered tools and an optional verification summary.
- Kept evaluation traffic out of usage history and excluded exact-name bypasses from fusion comparisons.
- [Release notes](docs/releases/v0.19.0.md) · [Reproduction guide](docs/evaluation.md)

## v0.18.1

- Absorbed proactive-agent intervention patterns (all opt-in, default
  behaviour unchanged): `intervention_guard` repeat suppression with a
  cooldown and resolved-issue silence over a keyed-digest ledger (no prompt
  text stored, explicit requests bypass, resolved marks expire);
  calibration profile freshness (`calibration.profile_meta`,
  `profile_max_age_days`, doctor `calibration_profile` check) and a
  recency-weighted isotonic refit candidate
  (`fit_profile --recency-half-life-rows`, older rows discounted, never
  deleted); `evaluate` gains `intervention_guard` replay
  (suppression/missed-escalation rates) and `temporal_update` cases
  (changed catalog description, expired decision, stale profile).
- Details: [docs/releases/v0.18.1.md](docs/releases/v0.18.1.md)

## v0.17.0

- Absorbed Perplexity Hydra patterns (all opt-in, default behaviour and
  `avdr.*` schemas unchanged): `bandit.reward_model: "relative_usd_latency"`
  with group-mean cost/latency normalisation, nonzero-group gate and
  critical-path latency; `failure_kind` taxonomy
  (`infra`/`policy`/`not_an_outcome`) with `feedback` `infra-error` and
  `policy-error` labels, shadow-row classification and error-as-zero
  `--ope`/`--monitor` blocks; anti-cheat `AUDIT_FLAGS` with denominator-
  preserving `clean_*` tool-retrieval and monitor metrics; new
  `evaluate --bandit-reward` report (`avdr.bandit-reward/1`).
- Absorbed Anthropic `via-align` retrieval patterns (opt-in): `score_axes`
  parallel `score`/length-adjusted `z` axes with disagreement warning and
  `uncalibrated`-by-default bands, `tool_adjust` third-party via vote with
  rank-drop/score-drop guards, `content_key_order` content-hash tie-breaking,
  and report-only `clean`, `order_invariance`, `truncation_monotonicity`
  blocks in `evaluate --tool-retrieval`.
- Step-budget milestone metadata (issue item 1-4) is deferred to the roadmap.
- Details: [docs/releases/v0.17.0.md](docs/releases/v0.17.0.md)

## v0.16.0

- Added 6th model route `perplexity/pplx-decider-v1.3` over BizRouter
  `/v1/decisions` (`choice`, `noul`, `score`; same single `BIZROUTER_API_KEY`).
- Added opt-in specialty routing (`specialty_routing`), selectable primary
  model (`decision_model`: `typesafe/jev-latest` or
  `perplexity/pplx-decider-v1.3`), opt-in 2-of-3 `conflict_tiebreaker`
  arbitration on 2-model disagreements, opt-in 3-arm MetaLLM `bandit.arms`,
  and 3-tier `FALLBACK_ORDER_6` resilience when `PPLX` is enabled.
- Extended `doctor`, `certify`, `fit_profile`, `shadow`, `cache` (`pplx`
  stage & `cheap` bucket), and fail-closed `daily_cost_cap_usd` (legacy
  5-model `cost_prices` remains valid when `PPLX` is off; all 6 required when
  `PPLX` is enabled). Default routing is unchanged.
- Details: [docs/releases/v0.16.0.md](docs/releases/v0.16.0.md)

## v0.15.0

- Repository and 3-host plugin manifests renamed from `agentic-vault-decision-router`
  to `decision-router` (`Technoetic/decision-router`).
- Default config/state path and env vars moved to `~/.decision-router/`,
  `DR_CONFIG`, and `DR_STATE_DIR` with fail-closed 3-tier backward-compatible
  fallback to `AVDR_*` / `~/.agentic-vault-decision-router/` and `AVPR_*` /
  `~/.agentic-vault-prompt-router/`.
- Routing behavior, JSON telemetry/diagnostic schemas (`avdr.*`), and
  `SPEC_LOCK.sha256` are unchanged.
- Details: [docs/releases/v0.15.0.md](docs/releases/v0.15.0.md)

## v0.14.0

- Venn-Abers Conformal Arbitrage opt-in gate (`calibration.arbitrage_gate`)
  and unlabeled budget search (`certify --unlabeled-budget`).
- MCP tool-search guardrails: bounded `usage_boost_cap`, exact-name fast path,
  report-only `catalog_digest`, `fusion: "peak"`, and `evaluate --tool-retrieval`
  with a seeded permutation null.
- Embedding k-NN density familiarity tiers, stratified metrics, and opt-in
  `ood_escalate`.
- Details: [docs/releases/v0.14.0.md](docs/releases/v0.14.0.md)

## v0.12.0

- Calibration profile auto-fit command (`fit_profile`): Beta, Platt,
  temperature and isotonic candidates selected on a chronological hold-out
  by log-loss and Brier, with Brier decomposition and net-benefit reporting.
- Opt-in shadow policy logging with propensities and boundary
  epsilon-exploration, plus IPS/SNIPS/doubly-robust off-policy evaluation
  (`evaluate --ope`).
- Anytime-valid betting confidence sequences for error and escalation rates
  (`evaluate --monitor`, and report-only in `evaluate --telemetry`).
- Details: [docs/releases/v0.12.0.md](docs/releases/v0.12.0.md)

## Earlier releases

- [v0.11.0](docs/releases/v0.11.0.md)
- [v0.10.0](docs/releases/v0.10.0.md)
- [v0.9.0](docs/releases/v0.9.0.md)
- [v0.8.0](docs/releases/v0.8.0.md)
- [v0.7.0](docs/releases/v0.7.0.md)
- [v0.6.0](docs/releases/v0.6.0.md)
- [v0.5.0](docs/releases/v0.5.0.md)
- [v0.4.0](docs/releases/v0.4.0.md)
- [v0.3.0](docs/releases/v0.3.0.md)
