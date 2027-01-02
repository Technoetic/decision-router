# Deviations from cited sources

[`docs/references.md`](references.md) says which papers, standards and projects this plugin adopted something from. This document says, source by source, **where the code differs from what the source describes**. A reader who knows a cited paper should not assume the plugin does what the paper does: in most rows only one idea was taken, and it was changed to fit a six-second hook that uses the Python standard library only.

Every row of `references.md` whose role starts with "Adopted" or "Partial adoption" has an entry here, under a heading that carries the same link. `tests/test_v080_upgrades.py` (`DeviationDocTests`) fails when a row has no entry or an entry has no row. Rows with another role ("design background", "threat model", "caveat", "evaluation reference") implement nothing from their source, so there is nothing to compare.

"Default mode" in the entries below means the mode without marked text, in which only the names of matched intent markers are sent. It was the default up to v0.33.0. Since v0.34.0 it runs only with `"ask_without_text": true`.

`decision_router/inputs.py` and `decision_router/providers.py` stand in `plugins/decision-router/skills/label-many/scripts/` since v0.34.0. Both plugins load them from there.

## How this document was produced, and how far to trust it

- **The repository side** of each entry was written from the code at v0.8.0, read line by line. The entries for UTS #39, gitleaks and detect-secrets were written, and the Reciprocal Rank Fusion entry extended, from the code at v0.10.0. The entries for arXiv:2605.27752, Certifying algorithms, PEP 578, Hypothesis, Metamorphic Testing, the AstroQ object route, the simulation tutorial of Morris, White & Crowther, arXiv:2608.00183 and RouterArena were written, and the Trust or Escalate, symmetric-q-stability-lean and LiteLLM entries amended, from the code at v0.11.0. The entries for scikit-learn calibration, betacal, dcurves, Howard et al., Ramdas et al., Open Bandit Pipeline and confseq were written from the code at v0.12.0; their source side rests on the 2026-12-15 survey record (titles, licences and the named methods) and no source code was copied. The Section 8 entries (Venn-Abers, Dual Mirror Descent, tail-cost routing, Learn then Test 2D, CSLS, QB-Norm, scikit-hubness, E-detectors, PSIS, SWITCH-DR, off-policy confidence sequences, and the AstroQ/BioQ endpoint contracts) were written from the code at v0.13.0 and the 2026-12-16 live-verified arXiv/GitHub/AstroQ/BioQ audit record, with no source code copied. Where a statement about the code is covered by a test, the entry names it.
- **The source side** of each entry was read through an automated page-fetch tool that answers questions about a page with a small language model. Those answers are summaries. No sentence below is a quotation, and no entry was checked against the source by a person. An entry can therefore misdescribe its source. Treat the source side as a reading aid and read the paper before relying on it.
- One page did not open through that tool: the ACM page for the Reciprocal Rank Fusion paper. Its entry rests on the widely known content of that source and is marked. For v0.10.0, the UTS #39 page (Revision 34), the Unicode data file `DerivedCoreProperties-18.0.0.txt`, the gitleaks rule file and the detect-secrets plugin file were downloaded as raw text and read directly by the implementing agent (a language model), not through the summarising tool. Those three entries say so. For v0.9.0, the sentence about Nasr et al. in the Spotlighting entry was read the same way, from the arXiv HTML full text.
- For the v0.11.0 entries on certification, verification and the AstroQ route, no source was opened again while they were written. Each of the five verification and calibration entries says what the research record says was read (an abstract, Crossref metadata or the PEP page); the author names in `references.md` were checked against Crossref and the arXiv abstract page. The AstroQ entry was read from the connector's tool descriptions, loaded as text, not through the page-fetch tool. The three evaluation entries (Morris, White & Crowther; arXiv:2608.00183; RouterArena) were written by the implementing agent, who read the parts each entry names through the page-fetch tool; their titles and authors were checked against Crossref and the arXiv abstract pages.
- Of arXiv:2612.11578, only the abstract was read. The verification practices were taken from the accompanying repository's own documents.

Each entry uses three labels:

- **Same**: the part of the source's method that the code follows.
- **Differs**: the code does something else in the place where the source does this.
- **Not implemented**: part of the source's method that has no counterpart in the code.

## 1. Certified escalation threshold

### [Trust or Escalate: LLM Judges with Provable Guarantees for Human Agreement (arXiv:2407.18370)](https://arxiv.org/abs/2407.18370)

This is the only place where the plugin prints a statistical statement, so it gets the longest entry.

**The statement.** If the first judgment is kept whenever its strength is at least the certified threshold, the error rate among kept judgments is at most `alpha`. The procedure that produced the threshold gives a true statement of this kind with probability at least `1 - delta` over the draw of the labelled records.

**Same**

- Thresholds are tested in a fixed order from the highest step down, and testing stops at the first step that fails (fixed-sequence testing). No correction for multiple tests is applied, because the order is fixed and nothing below a failing step is examined.
- Each step is tested with the exact binomial distribution of the number of errors among the kept judgments.
- The certified threshold is the lowest step reached with every higher step passing.

**Differs**

| Point | Source (as read) | This repository |
|---|---|---|
| Form of the test | Computes an upper confidence bound on the error rate at each threshold and accepts while the bound is at most `alpha`. | Tests `P(Bin(kept, alpha) <= errors) <= delta` directly. The two forms can disagree only when the tail equals `delta` exactly; the checker counts equality as a pass. |
| Threshold set | A set of confidence thresholds scanned downward. | A finite grid fixed before the labels are read: 0.99 down to 0.50 in steps of 0.01 by default, at most 200 steps. The tool cannot see when the grid was chosen. |
| Confidence signal | "Simulated Annotators": several prompts with different in-context examples, averaged. | The strength the model reports for its own answer (`max(p, 1 - p)` or `confidence`), after the isotonic profile when one is configured. |
| What is judged | Agreement of an LLM judge with human annotation. | Correctness of the first routing judgment, as labelled by the user. |
| Cascade | Each judge has its own threshold, calibrated on the cases earlier judges abstained on, with `delta` divided among the judges. | One threshold per run of the command, for one model's first judgment. Nothing divides `delta` unless `--planned-runs M` is given, which certifies each run at `delta / M` rounded down, for runs or models planned before any label was seen (union bound). Running the command for several models and applying every result gives a weaker joint statement than each result alone. |
| Low confidence | The last judge abstains. | A judgment below the threshold goes to another model for re-evaluation. The final answer is returned even when its strength is low. |
| Arithmetic | Not examined. | A floating-point search (`calibration.certify_threshold`) proposes a threshold. An exact integer checker (`decision_router/spec.py`) then decides, and a result the checker rejects is reported as not certified. `alpha` and `delta` are read as plain decimal strings, so `0.1` means one tenth. |
| Limits | Not examined. | At most 20,000 records, `delta` below one half, `alpha` and `delta` at most 40 characters. With no errors at all, at least 22 kept judgments are needed at `alpha = delta = 0.1`. |

**Not implemented**

- Simulated Annotators, per-judge calibration and abstention.
- Any claim about thresholds outside the grid. The checker confirms that a stated threshold is valid for the records, and a more cautious threshold from the same grid also passes. Since v0.11.0 the certificate records where the walk stopped, and `certify` confirms with `spec.counts_at` and `spec.step_passes` that this next step fails (`fixed_sequence_result` in `--check`). A search that stopped above that point is reported (`checker.discrepancy`) and not corrected.
- Judgments whose re-evaluation was skipped because of `cost_budget` are outside the statement.

**What the statement rests on**

The Lean project this practice was taken from sorts its trust base into three parts. The same sorting applies here.

| Part | Contents |
|---|---|
| **Trusted.** If one of these is wrong, the statement can be wrong and nothing in this repository will notice. | `decision_router/spec.py`, which is the whole definition of "certified". Python's integer and `fractions.Fraction` arithmetic. The paper's argument that the binomial test gives the stated guarantee, which is not re-derived here. The labels being right. The records being an independent sample of the inputs the threshold will later be applied to. The grid having been fixed before the labels were read. `decision_router/gate.py` and SHA-256, for what the gate reports. That the model behind a model id did not change: `typesafe/jev-latest` is an alias the provider can move, and the protocol block cannot see that. |
| **Checked.** A failure here is reported. | Every result of the search, by the exact checker (`certify.checked`). A certificate from elsewhere, by `python -B -m decision_router.certify pairs.json --check certificate.json`. The bytes of the three locked files, against `SPEC_LOCK.sha256`. What the specification imports and which modules it loads, by `python -B -m decision_router.gate`. The checker's arithmetic against the textbook sum on every small case, in `tests/test_spec_sanity.py`. The 300-trial simulation in `decision_router.evaluate`, counted after the checker. Where the walk stopped, by `certify.confirm_stop` with the specification's `counts_at` and `step_passes`, for every result and on `--check`. The protocol a certificate was issued under (model, question-template digest, calibration-profile digest), by `--check --model`. Every statement of `spec.py` running on at least one of thirteen sample certificates, and no audited event while they run, by `python -B -m decision_router.gate`. Five seeded properties of the search-plus-checker pipeline, and the exact tail against a direct `Fraction` sum up to 20,000 records, in `tests/test_v0110_properties.py`. |
| **Not trusted.** These may be wrong without affecting the statement. | The floating-point search and `binomial_cdf`. Any certificate file. Comments and docstrings outside `spec.py`. |

The lock is a review aid, not a seal. Anyone who can edit `spec.py` can also write a new lock. What the lock gives is that a change to the definition cannot pass unnoticed: the tests fail until the lock is rewritten, and the rewritten lock shows up as its own line in the diff.

### [Same Answer, Different Confidence: Protocol Sensitivity in LLM Confidence Calibration (arXiv:2605.27752)](https://arxiv.org/abs/2605.27752)

Read: abstract only (arXiv API record, per the research file). The paper was not read.

- **Same**: a confidence score is treated as a product of the protocol that elicited it, so a threshold derived from scores is recorded together with that protocol. The abstract reports that most of the shift comes from changes to the instruction, so the router's instructions are what the digest covers.
- **Differs**: the paper measures how verbalized and token confidences of open LLMs move with the protocol. Nothing is measured here. The certificate records three things: the SHA-256 of the questions `router._question` builds with fixed placeholder inputs, the model named with `--model`, and the SHA-256 of the calibration profile the settings give that model. `--check --model` compares them with the current values. Whether the decision API's strength moves with the template wording is untested. A matching model id does not prove the same model, since `typesafe/jev-latest` is an alias the provider can move.
- **Not implemented**:
  - refusing a certified threshold at run time when the protocol differs;
  - a response-schema version;
  - the paper's reporting checklist for live evaluation;
  - the user's label text and the framing of the state in the digest.

## 2. Verification practices

### [google-research/symmetric-q-stability-lean (Apache-2.0)](https://github.com/google-research/symmetric-q-stability-lean)

The repository accompanies [arXiv:2612.11578](https://arxiv.org/abs/2612.11578), a Lean 4 proof about Boolean functions. Its mathematics has no bearing on routing. Four working practices were taken from it.

| Practice | Source | This repository |
|---|---|---|
| Locked specification | The statements to be proved live in specification files that import only the standard library, and a digest file pins their bytes. | `decision_router/spec.py` imports only `fractions.Fraction`. `SPEC_LOCK.sha256` pins it, the gate and the sanity tests. |
| Checker apart from data | Numerical certificates are produced by programs outside the proof and accepted only by a small checker, with a theorem that the checker is sound. | The threshold is produced by a floating-point search and accepted only by the exact checker. **There is no soundness theorem.** The checker is short, has no branch on floating-point values, and is compared with the textbook sum in tests. |
| Deviations document | Lists where the formal proof differs from the manuscript. | This document. It compares code with cited sources, and its source side comes from summarised reading. |
| Two gates | A text scan with comments and strings removed, and a second gate over what the proof kernel reports the theorems depend on. The second is the authoritative one. | A scan of the syntax tree of `spec.py` (imports, forbidden names, calls to `float`, true division, fractional literals), and a second gate that starts a clean interpreter, imports the specification, runs thirteen sample certificates (one for each verdict and each early return of the helpers), lists the modules that were loaded, records which statements of `spec.py` ran (`sys.settrace`; every statement must run) and records PEP 578 audit events (none may occur while the samples run). |

**Differs**

- Nothing here is proved. A Lean kernel checks every step of a proof. Here a test compares outputs on finitely many cases.
- The second gate sees what importing the specification and running thirteen certificates loads, executes and audits. Every statement runs on at least one sample, but a statement that ran once can do something else on other inputs, so this is still not an analysis of every path through the code. The syntax scan covers the rest: an `import` anywhere in the file is reported, including inside a function.
- The Python interpreter and its standard library are in the trust base. Lean's kernel is far smaller.

**Not implemented**: Lean, Mathlib, the paper's mathematics, and the exact rational and interval cross-checks of its certificates.

### [Certifying algorithms (doi:10.1016/j.cosrev.2010.09.009)](https://doi.org/10.1016/j.cosrev.2010.09.009)

Read: Crossref metadata and search snippets of the definition (a certifying algorithm returns a witness with its output, and a separate checker confirms the pair), per the research file. The paper was not read.

- **Same**: the output carries a witness, and code apart from the program that produced it confirms the witness. The search's threshold now comes with where its walk stopped (`stopped_at`: the next grid step with its kept and error counts, or `grid_exhausted`). `certify` confirms that step with `spec.counts_at` and `spec.step_passes`. "This is where fixed-sequence testing stops on these records" is therefore checked rather than taken from the floating-point search. For a result that certifies nothing, the top step is confirmed to fail.
- **Differs**: the stop is confirmed in `certify.py`, outside the locked `spec.check_certificate`. The definition of "certified" and its lock did not change, and the confirmation uses only the specification's primitives. A search that stopped too early is reported (`checker.discrepancy`, `fixed_sequence_result: false`), not corrected: the more cautious threshold is still the one printed. The witness covers one grid and says nothing about thresholds outside it. No proof shows that the checker is correct; it is tested.
- **Not implemented**: a size or branch budget for the checker, and formal verification of the checker.

### [PEP 578 – Python Runtime Audit Hooks](https://peps.python.org/pep-0578/)

Read: the PEP page, per the research file. Its record notes four points: the PEP is not sandboxing; `import` events carry the module name; insertions into `sys.modules` are not audited; hooks cannot be removed. The page was not re-read for this release.

- **Same**: `sys.addaudithook` records audited events, including `import` events with the module name. The hook is installed only in the gate's clean child interpreter, because a hook cannot be removed.
- **Differs**: the gate keeps event names only, plus module names for `import`, not the other arguments. It expects exactly the `import` events of `decision_router` and `decision_router.spec` while the specification is imported, and no audited event at all while the thirteen sample certificates are checked without tracing. It does not diff against a second baseline child. The existing `sys.modules` difference stays beside it, because insertions into `sys.modules` are not audited.
- **Not implemented**: blocking anything. As the PEP says, this is not a sandbox: code that avoids audited operations is invisible to it. The syntax scan and the line coverage are the other checks.

### [Hypothesis: A new approach to property-based testing (doi:10.21105/joss.01891)](https://doi.org/10.21105/joss.01891)

Read: Crossref metadata only, per the research file. The paper was not read. The pattern followed is the widely known one of property-based testing: generated inputs for a stated property, and shrinking of a failing input.

- **Same**: each property is stated once and checked on many generated record sets. A failing record set is shrunk to a smaller one that still fails before it is reported.
- **Differs**: Hypothesis is not a dependency, in keeping with the standard-library-only rule. Inputs come from `random.Random` with 24 fixed seeds, so every run checks the same cases. There is no example database and no adaptive search. Shrinking deletes chunks of records, a simplified delta debugging, and does not shrink scores, alpha, delta or the grid.
- **Not implemented**: strategies, stateful testing, health checks, and an optional CI job running the same properties under Hypothesis.

### [Metamorphic Testing: A Review of Challenges and Opportunities (doi:10.1145/3143561)](https://doi.org/10.1145/3143561)

Read: Crossref metadata only, per the research file. The survey was not read. The two relations used are textbook examples of the technique.

- **Same**: where the correct output for one input is not known in advance, a relation between the outputs for related inputs is checked. Two relations are used. Reordering the records changes neither the pipeline result nor any checker verdict. Applying one order-preserving map to the scores and the grid maps the threshold and leaves every count and verdict unchanged.
- **Differs**: the relations are unit tests on 24 seeded record sets, not a systematic process over a catalogue of relations. The map is squaring, applied to floats. It keeps ties because equal floats map to equal floats, and the generated scores are far enough apart that no two collapse.
- **Not implemented**: the survey's methods for identifying and prioritising relations, and every other relation.

### [Using simulation studies to evaluate statistical methods (doi:10.1002/sim.8086)](https://doi.org/10.1002/sim.8086)

Read through the page-fetch tool: sections 5.2 (table 6) and 5.3 of the arXiv version ([arXiv:1712.03198v3](https://arxiv.org/abs/1712.03198v3)). The rest of the tutorial was not read.

- **Same**: the Monte Carlo standard error of a proportion estimated from repetitions is sqrt(p(1 - p) / n_sim), which the tutorial gives for coverage, and the number of repetitions for a required standard error is p(1 - p) divided by the square of that standard error, with an expected value for p. `certified_threshold.simulation.monte_carlo` reports both for the violation rate of the 300-run coverage simulation, together with the seed.
- **Differs**: the tutorial uses the second formula to choose the number of repetitions before a simulation is run. Here the 300 runs stay fixed by `eval/dataset.json`, and the planning figures are printed after the run: 475 runs at the observed rate 0.05 and 900 at `delta` 0.1 for a standard error of 0.01. The one-sided exact Clopper-Pearson bound printed beside them (0.0759 for 15 of 300), the digest of per-trial integer outcomes and checker verdicts, and the platform fields are this repository's additions. The pass rule stays `violation_rate <= delta`, and none of these figures gates.
- **Not implemented**: the other performance measures of table 6 (bias, empirical standard error, mean squared error and the model-based standard error measures) and their Monte Carlo standard errors.

### [Always Valid Inference: Continuous Monitoring of A/B Tests (Howard et al., doi:10.1287/opre.2021.2135)](https://doi.org/10.1287/opre.2021.2135)

- **Same**: a confidence sequence that stays valid at every stopping or looking time, so monitoring a rate repeatedly does not inflate the error probability the way repeated fixed-horizon intervals would.
- **Differs**: the source develops asymptotic and empirical-Bernstein sequences for A/B tests. Here the sequence is a betting test martingale on a fixed 201-point grid for a bounded mean, split into two one-sided sequences at alpha/2, with a predictable plug-in betting fraction. It monitors escalation and labelled error rates report-only; no experiment is assigned and nothing acts on an alert automatically.
- **Not implemented**: always-valid p-values, sequential A/B assignment, and the source's variance-adaptive boundaries.

### [Game-Theoretic Statistics and Safe Anytime-Valid Inference (Ramdas et al., doi:10.1214/23-STS894)](https://doi.org/10.1214/23-STS894)

- **Same**: validity comes from a nonnegative test martingale (wealth) and Ville's inequality: a candidate mean is rejected once wealth reaches the reciprocal of its alpha share, and rejected candidates stay rejected.
- **Differs**: the framework is general; the specific betting fraction (approximate Kelly from the running mean and variance, clipped so every factor stays positive), the fixed grid widened by one step, and the two one-sided split are this repository's choices. A sorted or drifting sequence can leave an interval that does not contain the sample mean, up to the whole [0, 1] range; the lower-bound alert is the part that stays valid when every conditional mean is at most the target.
- **Not implemented**: e-values as a reported output, merging of evidence across runs, and composite-null constructions beyond the one-sided split.

## 3. Calibration, cascading and model selection

### [UCCI: Calibrated Uncertainty for Cost-Optimal LLM Cascade Routing (arXiv:2605.18796)](https://arxiv.org/abs/2605.18796)

- **Same**: isotonic regression maps a raw confidence to a calibrated one, and a top-1 minus top-2 margin is used as an uncertainty signal.
- **Differs**: the source computes the margin from token-level probabilities, averaged over the tokens of an answer. `calibration.margin` uses the label probabilities the judgment API returns for one answer, and is `None` when the answer has no distribution. `fit_isotonic` pools tied scores first and merges bins down to at most 64.
- **Not implemented**: choosing the threshold by minimising cost under an accuracy constraint on a validation set. Thresholds here come from a named dial, a user setting, or the certification command.

### [Calibration-Aware Uncertainty Cascades for Efficient Heterogeneous Model Collaboration (arXiv:2609.11446)](https://arxiv.org/abs/2609.11446)

- **Same**: each model's confidence is calibrated separately after the fact, so that two models can be compared on one scale, and a small model's answer is kept when its calibrated confidence reaches a threshold.
- **Differs**: the source calibrates with temperature scaling. `calibration.reliability` uses a per-model isotonic profile supplied in the settings, and returns the raw strength when no profile is configured. The source sets the threshold from the large model's accuracy on calibration data. Here the threshold is a setting.
- **Not implemented**: fusing the two models' outputs with confidence-weighted logits. `arbitrate_cascade` reports agreement or names a preferred answer and leaves the decision to the host.

### [Agreement-Based Cascading for Efficient Inference (arXiv:2407.02348)](https://arxiv.org/abs/2407.02348)

- **Same**: agreement between models is treated as evidence that an answer can be relied on, with no training.
- **Differs**: in the source, agreement within an ensemble of models at the same tier **decides** whether to defer to the next tier. Here escalation is decided by the confidence threshold. Agreement is computed afterwards between the first answer and the re-evaluation, and appears in the output as `[agreed]` or `[conflict; prefer X]`. It also feeds the decision cache's error ledger.
- **Not implemented**: same-tier ensembles and a voting threshold.

### [FrugalGPT: How to Use Large Language Models While Reducing Cost and Improving Performance (arXiv:2305.05176)](https://arxiv.org/abs/2305.05176)

- **Same**: a cheaper model answers first, and a more expensive one is called only when a score for the first answer is below a threshold.
- **Differs**: the source trains a scoring model and optimises the model order and thresholds under an average cost budget. Here the score is the model's own strength, the order and thresholds are settings, and `cost_budget` is a hard cap on one submission's projected spend that refuses the extra call.
- **Not implemented**: the learned scorer, the optimiser, prompt adaptation and LLM approximation.

### [MetaLLM: Let the Language Models (Meta-LLM) Choose (arXiv:2407.10834)](https://arxiv.org/abs/2407.10834)

- **Same**: choosing which model to call is treated as a multi-armed bandit that trades accuracy against cost.
- **Differs**: the source uses a contextual linear bandit over sentence embeddings of the query, with a reward of accuracy minus a cost term computed from ground-truth labels. `bandit.Bandit` has no context: it runs Thompson sampling over one Beta distribution per model. A reward is applied only when the user confirms or rejects a first judgment with a one-time receipt code. `bandit_reward`, an agreement-based reward from v0.5, remains in the module and is not used for learning.
- **Not implemented**: query embeddings and the linear model.

### [AutoMix: Automatically Mixing Language Models (arXiv:2310.12963)](https://arxiv.org/abs/2310.12963)

- **Same**: a first signal about an answer is treated as noisy and is checked a second time before it is relied on.
- **Differs**: the source asks the small model to verify its own answer several times with a few-shot prompt, then passes that estimate to a meta-verifier (a threshold or a POMDP) that decides routing. Here no verification call is made. `meta_score` is a fixed formula, reliability plus a quarter of the margin minus a quarter of the normalised entropy. It is used only after an escalation whose two answers disagree, to name a preferred answer and to say whether the gap is at least 0.1.
- **Not implemented**: self-verification prompts and the POMDP meta-verifier.

### [Hybrid LLM: Cost-Efficient and Quality-Aware Query Routing (arXiv:2404.14618)](https://arxiv.org/abs/2404.14618)

- **Same**: one setting moves the balance between cost and quality at run time.
- **Differs**: the source trains a router that predicts, before any model is called, whether the small model's answer would be good enough, and tunes a threshold on that prediction. `QUALITY_DIALS` is three named presets (`cost`, `balanced`, `quality`) that set the escalation threshold and the number of allowed escalations together. The decision is made after the first model has answered.
- **Not implemented**: the trained router.

### [ParetoBandit: Budget-Paced Adaptive Routing for Non-Stationary LLM Serving (arXiv:2604.00136)](https://arxiv.org/abs/2604.00136)

- **Same**: older feedback is forgotten geometrically so that recent results count for more.
- **Differs**: the source forgets on the statistics of a contextual linear bandit, for the arm that was pulled, with an exponent that counts the requests since that arm was last updated. Here the statistics are Beta counts, and every arm's counts are multiplied by `discount` each time a reward is applied. `discount` is limited to 0.5 through 1, and 1 keeps the earlier behaviour.
- **Not implemented**: the budget pacer and the contextual model.

### [scikit-learn calibration (BSD-3-Clause)](https://scikit-learn.org/1.8/modules/calibration.html)

- **Same**: several calibration families are compared on data held out from fitting, with proper scoring rules (log-loss and Brier) rather than accuracy, and a candidate that does not beat the uncalibrated score is rejected.
- **Differs**: scikit-learn cross-validates a classifier's predicted probabilities with sigmoid or isotonic calibration. Here the input is one model's chronological strength/correctness rows, the hold-out is the last 30% in time order (never shuffled), temperature and beta candidates join Platt and isotonic, and the winner is refitted on all rows and emitted in the existing binned profile format. Fits are deterministic standard-library searches, not sklearn estimators.
- **Not implemented**: calibration curves as plots, `CalibratedClassifierCV`, and any classifier training.

### [betacal/python (MIT)](https://github.com/betacal/python)

- **Same**: the beta calibration map `sigmoid(a*ln(x) - b*ln(1-x) + c)` with non-negative `a` and `b`, which contains the identity map and the Platt/temperature families as special cases.
- **Differs**: the source fits by maximum likelihood with a general optimiser. Here a small deterministic Nelder-Mead search over log-parameters enforces monotonicity, the result is binned to at most 64 profile bins before it is scored, and it must beat identity on both log-loss and Brier on time-held-out rows or it is not applied. A minimum-sample and per-class guard refuses small inputs.
- **Not implemented**: the package's other calibration variants and its scikit-learn integration.

### [dcurves (Apache-2.0)](https://pypi.org/project/dcurves/0.0.3/)

- **Same**: net benefit at a threshold, `TP/N - FP/N * t/(1-t)`, reported beside the accept-all and accept-none references.
- **Differs**: the source evaluates clinical prediction models over a threshold range. Here "accept" means keeping the first judgment without review, a true positive is an accepted correct judgment and a false positive an accepted wrong one, and the curve is computed on the calibration command's held-out rows at a fixed threshold set plus the configured threshold. It informs the threshold choice; it does not set it.
- **Not implemented**: standardised net benefit, interventions avoided, and plotting.

## 4. Tool retrieval, reranking and abstention

### [Reciprocal Rank Fusion outperforms Condorcet and individual Rank Learning Methods (doi:10.1145/1571941.1572114)](https://doi.org/10.1145/1571941.1572114)

The source page did not open; this entry rests on the commonly cited formula, a sum of `1 / (k + rank)` over the rankings with `k = 60`.

- **Same**: `reciprocal_rank_fusion` uses that formula with `k = 60` by default (`rrf_k`).
- **Differs**: only entries with a positive BM25 score get a lexical rank. An entry with no lexical match receives its embedding-rank term alone. When no entry has a lexical match, the embedding order is returned unchanged. Ties are broken by embedding position.
- **Differs**: in default mode the two fused rankings do not answer the same text. The embedding ranking, and the reranker after it, get the descriptor state: a fixed prefix plus the names of the matched intent markers. BM25 gets only the content words of those markers. It does not get the prefix, the marker that started the search (`find tools or information`) or connector words such as `or` (`router._lexical_query`, `catalog.descriptor_query`). Before v0.10.0 BM25 scored the whole state, so every entry whose text held one of those words received a lexical rank for every request. A selected span (`allow_selected_text`) is the query of all three stages.

### [Towards Trustworthy Reranking: A Simple yet Effective Abstention Mechanism (arXiv:2402.12997)](https://arxiv.org/abs/2402.12997)

- **Same**: reranker scores are used to decide not to answer, without access to the model's internals.
- **Differs**: the source makes one decision per query, abstain or return the list, from statistics of the score list or from a regression fitted on labelled reference queries. `filter_reranked` drops individual candidates below `rerank_min_score`, abstains when none remain, and can prune candidates far below the best one (`rerank_min_gap_ratio`). Since v0.34.0 `rerank_min_score` is 0.2 by default and `null` switches it off; before that both settings were off by default.
- **Not implemented**: the reference-based regression.

### [ScaleMCP: Dynamic and Auto-Synchronizing Model Context Protocol Tools for LLM Agents (arXiv:2505.06416)](https://arxiv.org/abs/2505.06416)

- **Same**: a tool's vector is a weighted average of vectors for separate parts of its document.
- **Differs**: the source's parts are name, description, parameters and synthetic questions, with several weightings tried and none recommended. Here the parts are name (0.25), description (0.55) and user-written examples (0.20). Each part is normalised before weighting and the sum is normalised again.
- **Not implemented**: parameter text, generated questions, and automatic synchronisation with MCP servers.

### [Search Engines Never Say No: How Frozen Agents React When the Retrieval Tool Refuses (arXiv:2610.05348)](https://arxiv.org/abs/2610.05348)

- **Same**: when retrieval finds nothing suitable, the agent is told so in words, with an instruction not to invent a tool call.
- **Differs**: the source measures how agents react to different refusal wordings and placements, and finds that placement matters by model. The router emits one fixed sentence in the hook output. Its effect on the three supported hosts has not been measured here.

### [An Analysis of Fusion Functions for Hybrid Retrieval (arXiv:2210.11934)](https://arxiv.org/abs/2210.11934)

- **Same**: an opt-in convex combination of a normalised semantic score and a normalised lexical score.
- **Differs**: the source normalises with theoretical bounds of each scoring function and tunes the weight on in-domain validation data. `convex_fusion` uses the plain minimum and maximum over the current candidate list, and `fusion_alpha` defaults to 0.5 without tuning. Rank fusion stays the default, although the source reports the convex combination as the stronger of the two.

### [SkillRouter: Skill Routing for LLM Agents at Scale (arXiv:2603.22455)](https://arxiv.org/abs/2603.22455)

- **Same**: the full body of an entry is treated as useful retrieval evidence, beyond its name and description.
- **Differs**: the source uses the body in both the embedding and the reranking stage, with a retriever and a reranker fine-tuned for it. Here an entry's `body` feeds the local BM25 index only. It is never sent to the embedding or reranking API and never shown to the host.

### [Evidence-Unit Fairness and the Limits of Query-Adaptive Sparse-Dense Fusion in Financial Document Retrieval (arXiv:2608.00183)](https://arxiv.org/abs/2608.00183)

Read through the page-fetch tool: the arXiv abstract page and the significance-testing paragraphs of the HTML full text (section IV-C). The rest of the paper was not read.

- **Same**: a change in fusion is tested at the unit of independence rather than per query, with a sign-flip permutation test, and the level is divided among the chosen weights (Bonferroni); the two metrics are not corrected against each other. When the evidence does not separate two methods, no winner is reported.
- **Differs**:
  - The unit is the outbound query state, not a company cluster. In default mode distinct queries become the same intent-marker state and receive the same shortlist, so identical (state, gold) pairs count once and each state's differences are summed before testing.
  - In the source the primary test is a clustered bootstrap with 10,000 replicates, and the sign-flip test is a cross-check. Here the sign-flip test (exact over all sign patterns up to 20 differing states, otherwise 20,000 seeded random patterns) is the only test for reciprocal-rank differences. The binary "gold in the rerank pool" metric uses the exact sign test, to which the sign-flip test reduces when every difference is +1 or -1.
  - The source compares a fixed blend with per-query adaptive weighting on an expert-labelled benchmark, and reports from an exploratory comparison that untuned RRF beat an equal-weight blend. Here RRF is compared with convex fusion at the configured `fusion_alpha`, or at up to three weights chosen in advance, on the user's own labels and catalog. Nothing in routing changes.
  - When fewer states differ than any outcome would need to reach the level (6 at 0.05, 7 with two or three weights), the verdict is `undecidable` whatever the p-value (the test and its p-value are still printed).
- **Not implemented**: the clustered bootstrap and its intervals, grouped cross-validation, adaptive per-query weighting, and the source's choice of evidence windows that fit the dense encoder's input length.

## 5. Caching, privacy and input handling

### [vCache: Verified Semantic Prompt Caching (arXiv:2502.03771)](https://arxiv.org/abs/2502.03771)

- **Same**: a cached answer is reused only while its observed error stays within a bound `delta`.
- **Differs**: the source is a semantic cache. It matches by embedding similarity, fits a correctness model per cached entry, and explores with a probability derived from confidence bounds to keep a stated guarantee. The decision cache here is exact-match: the key is a SHA-256 hash over the model, the request state, the questions and the calibration tag. The bound is the plain ratio `errors / verified` per entry, with no confidence interval and no guarantee. Feedback comes from whether a later re-evaluation agreed with the cached answer.
- **Not implemented**: similarity matching, the per-entry model and exploration.

### [Semantic Caches for LLM Web Services Leave Their Error Budget Unspent (arXiv:2611.02498)](https://arxiv.org/abs/2611.02498)

- **Same**: realised errors are counted against a budget rather than assumed.
- **Differs**: the source keeps a ledger that compares realised errors with the budget accrued so far and tightens the reuse threshold when the budget is overspent. As read, it does not describe deleting entries. Here the ledger is per entry, and an entry is deleted when its error ratio exceeds `delta`. That deletion rule is this repository's own.
- **Not implemented**: budget accrual over time and threshold adjustment.

### [Minim: Privacy-Aware Minimal View for Agents via Trusted Local Sanitization (arXiv:2606.13949)](https://arxiv.org/abs/2606.13949)

- **Same**: content is reduced on the local machine before anything is sent out, with three outcomes: keep, replace with a placeholder, or withhold.
- **Differs**: the source scores each element with a learned model for sensitivity and for how much the task needs it, and decides from the two scores. Here the decision is made by fixed patterns with no notion of task need: a secret pattern or a card number blocks the selected text, known contact patterns are replaced with type placeholders when `sanitize_selected_text` is on, and everything else is kept. A pattern cannot find sensitive content it was not written for.
- **Not implemented**: the learned scorer and task-conditioned necessity.

### [Unicode Technical Standard #39: Unicode Security Mechanisms](https://www.unicode.org/reports/tr39/)

Revision 34 (Version 18.0.0, dated 2026-08-27; https://www.unicode.org/reports/tr39/tr39-34.html) was read for v0.10.0. The page text was downloaded, and Table 1, section 3.3, section 4 (`internalSkeleton`), section 5.4 and the list of modifications were read directly. The `Default_Ignorable_Code_Point` ranges were copied from `DerivedCoreProperties-18.0.0.txt` (dated 2026-08-07) of the Unicode Character Database, which defines the property.

- **Same**:
  - `internalSkeleton` (section 4) removes `Default_Ignorable_Code_Point` characters. `has_stealth_unicode` reports the same set and `normalize_for_scan` removes it before any pattern is applied, on every path: prompts, selected text, labels and catalog entries. The set is embedded as the 27 ranges of the data file (4,174 code points) because Python's `unicodedata` does not expose the property.
  - Section 5.4 lists optional checks for unlikely combining-mark sequences: more than four nonspacing marks (general category Mn or Me) in a row, and a repeated nonspacing mark. Selected text that fails either check is not sent.
- **Differs**:
  - The standard defines these mechanisms for identifiers and for confusable detection. Here they are applied to free text before it leaves the machine, and a finding blocks the text instead of marking two strings as confusable.
  - `internalSkeleton` works on NFD. `normalize_for_scan` applies NFKC, which Unicode Standard Annex #15 defines, and then removes the ignorable set. It also removes every `Cf` and `Cc` character except tab, carriage return and line feed, which is wider than the property: for example U+0600..U+0605 and U+FFF9..U+FFFB are format characters that are not default-ignorable.
  - The mark checks run on the NFD form, so a precomposed letter followed by its own mark counts as a repeat. Section 5.4 names no normalization form. A repeated mark is read as the same mark twice in a row, following the wording section 3.3 uses for quoted strings in e-mail addresses.
  - Selected text with an unassigned code point (general category Cn) is not sent. Table 1 restricts unassigned characters in identifiers, not in free text, so this rule is the repository's own extension. The category comes from the interpreter's Unicode tables (13.0 on Python 3.10, 15.0 on 3.12), so a character newer than those tables counts as unassigned. The ignorable table is fixed at Unicode 18.0 instead.
  - The unassigned and mark checks apply to selected text only. Labels and catalog entries are not checked, so a configuration that contains a character newer than an old interpreter's tables keeps validating.
- **Not implemented**: identifier profiles and restriction levels, confusable skeletons including `bidiSkeleton`, mixed-script and mixed-number detection, and the other suggestions of section 5.4 (checking characters against CLDR exemplar sets, a base letter plus an overlaid mark that looks like the letter alone, and two different sequences that render the same). U+2800 BRAILLE PATTERN BLANK is not default-ignorable and is not caught. `script_class` groups telemetry by script and is not a security check.

### [gitleaks/gitleaks (MIT)](https://github.com/gitleaks/gitleaks)

The default rule file `config/gitleaks.toml` (header `minVersion = "v8.25.0"`), the README and the licence were read as raw text on 2026-12-14. The README says the project is feature complete and will receive security fixes only. The rules come from a project under the MIT License, Copyright (c) 2019 Zachary Rice; the attribution is kept next to `_GITLEAKS_RULES` in `inputs.py`.

- **Same**: nine rules of the default configuration with their prefixes, body lengths and alphabets: `gitlab-cicd-job-token`, `gitlab-deploy-token`, `gitlab-feature-flag-client-token`, `gitlab-feed-token`, `gitlab-pat`, `gitlab-rrt`, `gitlab-runner-authentication-token`, `gitlab-scim-token` and `square-access-token`. As in the source, matching is case-sensitive and the GitLab rules have no boundaries.
- **Differs**:
  - Only formats that can be shorter than 30 characters were taken. Every token of the longer GitLab formats (`gitlab-ptt`, `gitlab-incoming-mail-token`, `gitlab-kubernetes-agent-token`, `gitlab-oauth-app-secret`, `gitlab-session-cookie` and the two routable formats) is already blocked by the 30-character run in `SECRET_HARD_BLOCK`.
  - The source's regular-expression engine treats `\w` as ASCII. The rules spell it out as `[0-9A-Za-z_]`, because Python's `\w` also matches non-ASCII letters.
  - The Square rule's word boundary is an ASCII look-behind, and its list of closing delimiters (backtick, quotes, whitespace, semicolon, an escaped line break or the end of input) is replaced by "no further token character". A token followed by a comma or a full stop is therefore caught here and not by the source rule.
  - The source keeps a match only above a Shannon-entropy threshold (3 for the GitLab rules, 2 for Square), after a keyword pre-filter, and then applies allowlists. None of these is used: any match blocks the selected text, and a false match only sends the request back to intent markers.
  - The rules run on the NFKC form of the selected text, while the raw path sends the text as written. A combining mark directly after a token, or a compatibility character such as a full-width letter directly before a Square token, can change the normalized form so that no rule matches although the sent text still holds the token.
  - The rules apply to selected text only. Labels and catalog entries are not checked against them.
- **Not implemented**: the other rules of the configuration, entropy, keyword pre-filtering, allowlists, scanning of files and commits, and reporting what matched.

### [Yelp/detect-secrets (Apache-2.0)](https://github.com/Yelp/detect-secrets)

The plugin file `detect_secrets/plugins/basic_auth.py` and the licence were read as raw text on 2026-12-14. No text was copied; the rule was written anew from the idea.

- **Same**: credentials are found between `://` and `@` whatever the scheme, as a user part, a colon and a non-empty password part. Whitespace, `:`, `/` and `@` are excluded from both parts, so a password that contains `:` or `/` is not caught, as in the source. With `sanitize_selected_text` the e-mail redactor may then still send the user name and the start of such a password.
- **Differs**:
  - The source also excludes the other reserved characters and the sub-delimiters of RFC 3986 from both parts and requires a non-empty user. Here a password with characters such as `#`, `?`, `!` or `$` is caught, the user part may be empty (`redis://:password@cache`), and both parts are bounded at 256 characters to keep matching linear.
  - `http` and `https` are excluded. Earlier versions already block such URLs as a whole in raw selected text or replace them with `<URL>` under `sanitize_selected_text`, and that handling is kept.
  - The rule applies to selected text only, and a match blocks it. The source records findings in a baseline file for review.
- **Not implemented**: the other plugins, the entropy detectors, and the baseline and audit workflow.

### [Defending Against Indirect Prompt Injection Attacks With Spotlighting (arXiv:2403.14720)](https://arxiv.org/abs/2403.14720)

- **Same**: untrusted text is marked off from instructions, and the model is told to treat it as data.
- **Differs**: of the source's three variants, only delimiting has a counterpart, and the source calls it the weakest because an attacker who knows the delimiter can include it. The router adds a step the source does not describe: selected text that contains anything resembling the `<route-input>` delimiter is rejected and the request falls back to intent tokens. Nasr et al. ([arXiv:2510.09023](https://arxiv.org/abs/2510.09023), section 5.1 and Table 7) report that on AgentDojo the static "important instruction" attack succeeded against Spotlighting in 0–28% of cases across four models, while their search-based adaptive attack succeeded in 99% of cases on three of them and 47% on GPT-5 Mini; the data-only framing here is therefore not claimed robust, and the guarantee for the host message rests on closed choices and fixed templates instead.
- **Not implemented**: datamarking and encoding.

## 6. Open-source patterns

### [BerriAI/litellm (MIT)](https://github.com/BerriAI/litellm)

Only the project's README was read, and it does not name the settings below. The pattern was taken from the project as generally known, with no code copied and no dependency.

- **Same**: a transient failure moves to another model, repeated failures open a cooldown window, and cost is estimated per call from token usage.
- **Differs**: the built-in fallback table has four entries. Jev, Gemini and Wiz have one fallback each, and the Perplexity decider has two (Jev, then Gemini). Once any option that uses the Perplexity decider is on, every model has two. `fallback_models` replaces the table. `circuit_allowed_fails` opens the circuit after that many consecutive transient failures plus one. No price table is bundled, so cost is reported only when the user supplies `cost_prices`.
- **Not implemented**: load balancing across deployments, provider adapters, and spend tracking per key or team (v0.11.0 adds only a local per-day cap on attempts and estimated USD, described under the AstroQ entry).

### [RouterArena: An Open Platform for Comprehensive Comparison of LLM Routers (arXiv:2510.00202)](https://arxiv.org/abs/2510.00202)

Read through the page-fetch tool: the arXiv abstract page and the README of [RouteWorks/RouterArena (Apache-2.0)](https://github.com/RouteWorks/RouterArena). The abstract does not describe the robustness metric. The README does, without naming its noise types. The paper's body was not read.

- **Same**: robustness is how often the router's selection changes after a prompt is perturbed, and measuring it needs no model inference.
- **Differs**: RouterArena compares many routers on its own benchmark with noise it generates. Here one router is checked on its 13 fixed runtime examples with 103 rewrites: 44 made by rule (doubled spaces, Hangul words joined, a final `.` or `!`) and 59 written by hand in `eval/perturbations.json` (polite endings, the same word in Hangul or Latin script, one spacing rewrite, typos). The selection compared is the router's first step (`tool_rerank`, `tool_search` or the first decision model), and intent-marker changes are reported beside it. Counts are reported per kind and flips are listed per example. No score or rank is computed, typo flips are labelled as information, and the section does not feed `all_pass`.
- **Not implemented**: RouterArena's other metrics (accuracy, cost, optimality, latency), its dataset, its leaderboard and any comparison across routers. No RouterArena code or data is used.

## 7. Connector conventions

### [AstroQ API documentation: object, new and lightcurve routes (AstroQ, astroq.us/docs)](https://astroq.us/docs#get-object)

Read from the AstroQ connector's tool descriptions for the object, known, new and lightcurve routes, which were loaded as text on 2026-12-14 and not called, and from the research record that quotes them. The documentation page itself, whose anchors the record names, was not opened for this entry.

- **Same**: each part of a composite answer carries its own status and its own milliseconds, so a partial failure is visible rather than silent. Output carries a constant format identifier. A self-imposed daily limit stops calls before an outside allowance is exhausted, says so until 00:00 UTC, and the refused request costs nothing.
- **Differs**: the per-part record goes only to opt-in local telemetry and never to the answer the host sees. The parts are the router's six model routes, and the status words are the router's own (`ok`, `failed:<code>` with the send stage, `skipped:<reason>`, `unavailable:budget`, `not_attempted:local_cap`) rather than ok, absent and unavailable. A part that runs out of time is `failed:timeout` when a request may already have been sent; only a part that could not start is `unavailable:budget`. The identifier names the telemetry format (`avdr.telemetry/2`), not a route contract. The daily limit is chosen by the user, is off by default, counts every attempt including failures (and, optionally, estimated USD from the user's `cost_prices`), and is kept in local SQLite. The call that crosses the cost limit is still sent, because its cost is known only from its reply. An invalid cap setting stops all sending until it is corrected (since v0.24.0; before that the router went on without a cap).
- **Not implemented**: an overall complete or partial status (the router's messages already name the parts that failed), per-part results in the hook output, a limit derived from a provider's published allowance, and a separate quota to which refusals are "not charged" (nothing is sent, so nothing is billed).

### [st-tech/zr-obp: Open Bandit Pipeline (Apache-2.0)](https://github.com/st-tech/zr-obp/)

- **Same**: logged actions carry their propensities, and a candidate policy is estimated off-policy with IPS, SNIPS and a doubly robust estimator that combines importance weights with a reward model.
- **Differs**: the source is a bandit research pipeline over logged feedback datasets. Here the logging policy is the live escalation threshold, exploration is an opt-in epsilon draw only where a candidate threshold disagrees inside a band, rewards are supplied by the user after labelling shadow events, and the reward model is a cross-fitted strength-bin/action mean. A counterfactual row with propensity 1 has no support, so the estimators return null with `unsupported_counterfactual_rows` instead of a number.
- **Not implemented**: the source's policy learners, slate/contextual estimators, and confidence intervals for the estimates.

### [gostevehoward/confseq (MIT)](https://github.com/gostevehoward/confseq)

- **Same**: betting confidence sequences for a bounded mean, updated incrementally as observations arrive.
- **Differs**: the source is a C++ library with Python bindings and several boundary constructions. Here the sequence is standard-library Python: two one-sided plug-in betting wealths per grid point, alpha split between sides and again between the two monitored rates. No code is copied and no dependency is added.
- **Not implemented**: the source's other boundaries (empirical Bernstein, hedged capital) and its sequential tests.

## 8. v0.13.0 additions: E-detectors, PSIS/SWITCH-DR/OPE CS, Venn-Abers, pacing, hubness, 2D LTT, and readiness checks

### [Venn-Abers predictors (Vovk & Petej, UAI 2014, arXiv:1211.0025)](https://arxiv.org/abs/1211.0025)

- **Same**: for each test score `x`, exact isotonic regression (PAVA) is fitted twice with virtual observations `(x, 0)` and `(x, 1)` to produce multiprobability interval `[p0, p1]` and regularized probability `p = p1 / (1 - p0 + p1)`.
- **Differs**: implemented in pure standard-library Python inside `fit_profile.py` (`venn_abers_intervals`, `venn_abers_summary`) as an accompanying uncertainty report beside the four point-calibration candidates (`beta`, `platt`, `temperature`, `isotonic`) rather than replacing the runtime 64-bin profile format. Scores are rounded to 6 decimal places before tie-pooling, matching `fit_isotonic`.
- **Not implemented**: transductive Venn-Abers re-fitting of an underlying classifier or runtime multi-probability escalation rules.

### [Large-scale probabilistic predictors with and without guarantees of validity (Vovk et al., NeurIPS 2015, arXiv:1511.00213)](https://arxiv.org/abs/1511.00213)

- **Same**: Inductive Venn-Abers (IVAP) splits the labelled sequence into an earlier calibration set and a held-out evaluation set to report multiprobability intervals `[p0, p1]` without retraining the base model.
- **Differs**: uses the same chronological train/validation split already used by `fit_profile.py` (holding out the final 30% in time order rather than random splitting), and reports interval width summaries (`mean_width`, `median_width`, `max_width`) and fixed-grid intervals beside proper-score validation metrics.
- **Not implemented**: Cross-Venn-Abers (CVAP) K-fold geometric-mean aggregation and multiclass Venn-Abers extensions.

### [The Best of Many Worlds: Dual Mirror Descent for Online Allocation Problems (Balseiro, Lu & Mirrokni, arXiv:2011.10124)](https://arxiv.org/abs/2011.10124)

- **Same**: maintains a dual budget multiplier `mu >= 0` updated online against the target spend pace so resource allocation tightens smoothly when consumption runs ahead of schedule and relaxes when consumption lags behind.
- **Differs**: the router is a short-lived hook process, so `mu` is persisted per UTC day in local SQLite (`daily_pacing`) and projected onto `[0, 1]` using Euclidean projected subgradient updates `mu <- clip(mu + step_size * (spend_fraction - day_fraction), 0, 1)` against `daily_cost_cap_usd` (or `daily_call_cap`). The multiplier maps linearly to a bounded escalation threshold drop (`max_threshold_drop`, floored at `0.5`) rather than solving a multi-resource LP over reward estimates. Opt-in and off by default.
- **Not implemented**: non-Euclidean entropy/KL mirror maps, multi-resource coupling across heterogeneous constraints, and adversarial-vs-stochastic regret tuning.

### [Pathwise-Budgeted LLM Routing: Online Allocation with K-Bit Tail-Cost Learning (arXiv:2611.05835)](https://arxiv.org/abs/2611.05835)

- **Same**: accounts for heavy-tailed escalation costs before committing a strong-model call near a daily budget boundary.
- **Differs**: instead of K-bit quantized tail-cost estimators, tracks up to 200 recent per-day estimated escalation costs in SQLite (`daily_cost_samples`), computes the empirical nearest-rank quantile (`tail_quantile`, default `0.9`, once at least 3 escalation samples exist), and skips Gemini escalation with `budget_stop: "tail_cost_guard"` when remaining daily USD falls below that quantile. Opt-in inside `budget_pacing` and off by default.
- **Not implemented**: K-bit feedback protocols, pathwise regret bounds, or per-query token-length prediction models.

### [Learn then Test: Calibrating Predictive Algorithms to Achieve Risk Control (Angelopoulos et al., arXiv:2110.01052)](https://arxiv.org/abs/2110.01052)

- **Same**: controls family-wise error rate (FWER) across multiple risk functions simultaneously by combining finite-sample valid p-values over a pre-specified hyperparameter grid.
- **Differs**: implemented opt-in via `certify.py --max-escalation` strictly outside locked `spec.py` (`SPEC_LOCK.sha256` unchanged). Splits `delta` equally via union bound (also multiplying by `--planned-runs`) across two exact integer fixed-sequence walks built on `spec.counts_at` and `spec.step_passes`: a downward walk for accepted error rate `<= alpha` and an upward walk for escalation rate `P(score < threshold) <= max_escalation` (which is monotonically non-decreasing in threshold). Selects the lowest threshold in the intersection, or fails closed with `escalation_bound_above_max`.
- **Not implemented**: general non-monotone multi-dimensional hyperparameter graphs, Holm/graphical testing procedures, or continuous loss bounds beyond binary error and escalation indicators.

### [Word Translation Without Parallel Data (Conneau et al., ICLR 2018, arXiv:1710.04087)](https://arxiv.org/abs/1710.04087)

- **Same**: Cross-domain Similarity Local Scaling (CSLS) penalizes hub targets by subtracting their mean cosine similarity to their `k` nearest neighbors (`2 * cos(q, d) - r_T(d)`).
- **Differs**: applied opt-in (`hubness_norm: "csls"`, default `"off"`) to dense tool-catalog scores before hybrid fusion in `catalog.py`. When no separate querybank probe vectors are provided, `r_T(d)` is computed over the catalog's own peer document vectors so zero extra embedding API calls are sent. The query-side constant `r_S(q)` is omitted because it does not change document ordering for a single query.
- **Not implemented**: adversarial bilingual alignment, Procrustes refinement, or bipartite matching.

### [Cross Modal Retrieval with Querybank Normalisation (Bogolin et al., CVPR 2022, arXiv:2112.12777)](https://arxiv.org/abs/2112.12777)

- **Same**: Dynamic Inverted Softmax (QB-Norm) normalizes each document's query similarity against a bank of background similarities using a temperature-scaled softmax to demote universal hubs.
- **Differs**: implemented opt-in (`hubness_norm: "qbnorm"`, default `"off"`) in log space inside `catalog.py` (`hubness_normalize_scores`) with fixed default `temperature = 0.1`. Falls back cleanly to peer catalog vectors when no querybank probes are supplied, avoiding extra API calls.
- **Not implemented**: offline gallery-level dynamic querybank selection, dual-softmax over full query batches, or learned temperature tuning.

### [VarIr/scikit-hubness (BSD-3-Clause)](https://github.com/VarIr/scikit-hubness)

- **Same**: quantifies embedding hubness with k-occurrence skewness and the Robin Hood hubness index over nearest-neighbor occurrence counts.
- **Differs**: implemented as a small pure-stdlib offline diagnostic (`catalog.hubness_diagnostics` and `evaluate.py --hubness`) reading only locally cached catalog vectors from `vectors.sqlite3` (leave-one-out over catalog vectors or supplied probes). Reports `hubness_warning` when skewness `> 1.0` or Robin Hood index `> 0.4`. No code is copied and no dependency is added.
- **Not implemented**: approximate nearest-neighbor indexes, mutual proximity, local scaling transforms, or scikit-learn estimator interfaces.

### [E-detectors: a nonparametric framework for sequential change detection (Shin, Ramdas & Rinaldo, arXiv:2203.03532)](https://arxiv.org/abs/2203.03532)

- **Same**: constructs sequential Shiryaev-Roberts (`R_t = e_t * (R_{t-1} + 1)`) and CUSUM (`C_t = e_t * max(C_{t-1}, 1)`) e-detectors from valid e-values under the pre-change null `E[X_t | F_{t-1}] <= target`, achieving `ARL_0 >= 1 / gamma` when stopping at `1 / gamma`.
- **Differs**: uses a fixed 5-point discrete uniform mixture of positive approximate-Kelly betting fractions targeting upward shifts `{0.05, 0.10, 0.20, 0.35, 0.50}` (clipped to `0.9 / target`) tracked in log space (`BettingEDetector` in `monitor.py`). Report-only via `evaluate --monitor --error-target / --escalation-target [--e-gamma]`; does not trigger automatic recalibration.
- **Not implemented**: two-sided or downward changepoints, continuous/predictable mixture weights learned online, or unbounded sub-Gaussian/exponential-family e-values.

### [Pareto Smoothed Importance Sampling (Vehtari et al., JMLR 2024, arXiv:1507.02646)](https://arxiv.org/abs/1507.02646)

- **Same**: fits a Generalized Pareto Distribution (GPD) to the upper tail of positive importance weights using the Zhang & Stephens (2009) empirical Bayes profile likelihood with weak shrinkage toward `0.5`, reports tail shape `k_hat` (`< 0.5` good, `< 0.7` ok, `>= 0.7` unreliable), and computes truncated Pareto-smoothed importance weights (`psis_ips`).
- **Differs**: pure standard-library Python inside `shadow.py` (`psis_diagnostics`) applied to off-policy evaluation weights rather than Bayesian LOO-CV posterior draws; constant positive weights short-circuit directly to `k_hat = 0.0` (`"good"`), and tails with fewer than 10 positive weights report `"insufficient_tail"`.
- **Not implemented**: MCMC effective sample size (`S_eff`), Pareto-smoothed LOO-CV, or moment matching.

### [Optimal and Adaptive Off-policy Evaluation in Contextual Bandits (Wang, Agarwal & Dudík, ICML 2017, arXiv:1612.01205)](https://arxiv.org/abs/1612.01205)

- **Same**: SWITCH-DR uses the doubly robust estimate when importance weight `w_i <= tau` and switches to the direct reward model `mu_candidate` when `w_i > tau` to prevent extreme propensity ratios from inflating variance.
- **Differs**: uses a fixed configurable cutoff `tau` (default `10.0`, adjustable via `--switch-tau`) instead of data-driven MSE minimization over a grid of candidate cutoffs, and forces `promotion_gate` to `"hold"` whenever any row is switched so truncation bias cannot trigger an automatic `"promote"` verdict.
- **Not implemented**: adaptive risk-minimizing `tau` selection or SWITCH-IPS without a reward model.

### [Off-policy Confidence Sequences (Karampatziakis, Mineiro & Ramdas, ICML 2021, arXiv:2102.09540)](https://arxiv.org/abs/2102.09540)

- **Same**: provides an anytime-valid confidence sequence for off-policy value comparison that stays simultaneously valid under continuous monitoring of shadow logs.
- **Differs**: scales bounded per-row SWITCH-DR differences `v_i - r_i` into `[0, 1]` using fixed a-priori reward and weight bounds and feeds them into `monitor.BettingConfidenceSequence` (`off_policy_confidence_sequence` in `shadow.py`), paired with a conservative `promotion_gate` (`"promote"` / `"hold"` / `"reject"`). Does not solve the paper's dual log-optimal betting optimization directly on unbounded importance ratios.
- **Not implemented**: asymptotic empirical-Bernstein or direct dual-optimization importance-weighted confidence sequences without a finite weight envelope.

### [Anytime-valid off-policy inference for contextual bandits (Waudby-Smith et al., ACM/IMS JDS 2024, arXiv:2210.10768)](https://arxiv.org/abs/2210.10768)

- **Same**: fits the doubly-robust reward model sequentially from past observations `0..t-1` only (`_online_predictable_mu`) so each doubly-robust difference stays predictable and preserves martingale validity for the confidence sequence.
- **Differs**: uses a lightweight online shrunk strength-bin/action mean rather than arbitrary online regression models, and pairs it with bounded betting martingales (`BettingConfidenceSequence`) rather than asymptotic variance-adaptive confidence sequences (AsympCS). The point `doubly_robust` estimate in `off_policy_evaluation` keeps the v0.12.0 5-fold cross-fitted model for backward compatibility.
- **Not implemented**: non-stationary contextual policy comparison, AsympCS, or inverse-propensity stabilization across changing logging policies.

### [AstroQ API documentation: controls/sample route (AstroQ, astroq.us/docs)](https://astroq.us/docs#post-controls-sample)

- **Same**: reports covariate balance across strata and explicit `shortfall` counts when a comparison group lacks matched controls.
- **Differs**: applied inside `shadow.covariate_balance` over strength bins comparing matched vs differing rows in logged off-policy evaluation data (`shortfall` counts strength bins that have differing rows with zero matched observations). No control sampling is performed and no AstroQ endpoint is called.
- **Not implemented**: Mahalanobis/caliper control matching, multi-feature tolerance constraints, or automated sample augmentation.

### [AstroQ API documentation: revisit and object/anomalies routes (AstroQ, astroq.us/docs)](https://astroq.us/docs#get-revisit)

- **Same**: checks ordinary known explanations before surfacing an unexplained anomaly, recording `explanations_tried` and marking explainable alerts as `needs_confirmation`.
- **Differs**: implemented as `monitor.triage_alert` for routing rate alerts, checking five fixed operational conditions (`uncalibrated_raw`, `fallback_recovered`, `budget_override`, `alias_unpinned`, `low_independent_runs`) from caller-supplied flags/context. Report-only and never echoes user text or calls AstroQ.
- **Not implemented**: astronomical cross-matching, catalog lookup rules, or multi-survey anomaly scoring.

### [AstroQ API documentation: ready route and LayerInfo (AstroQ, astroq.us/docs)](https://astroq.us/docs#get-ready)

- **Same**: exposes a pre-flight readiness check separating declared static `facts` from `measured` local state with explicit `passed`/`degraded`/`failed` status.
- **Differs**: implemented as an offline CLI command `python -B -m decision_router.doctor` (never imported by `router.py`) that checks `BIZROUTER_API_KEY` presence (boolean only), local config validity, read-only SQLite/JSONL state, and optional `--certificate` protocol parity. Sends no network traffic and is not an HTTP health endpoint.
- **Not implemented**: remote service liveness probes, database migration checks, or multi-layer astronomical coverage metadata.

### [BioQ API specification: 3-bucket quota, engine integrity, and independent-run guard (BioQ, bioq.bio/llms-full.txt)](https://bioq.bio/llms-full.txt)

- **Same**: splits daily call budgets across three separate resource buckets, checks whether the local vector index covers the declared source catalog, and flags low independent-run counts before treating an alert as confirmed.
- **Differs**: the three buckets are mapped to the router's own models (`cheap`: Jev/Wiz, `escalation`: Gemini, `retrieval`: Embed/Rerank) via opt-in `daily_bucket_caps` stored lazily in `daily_usage.sqlite3`; index-vs-source integrity runs read-only inside `doctor.py` comparing catalog digests against `vectors.sqlite3`; the minimum-independent-runs guard (`default: 3`) lives inside `monitor.triage_alert`. Nothing calls BioQ and no BioQ code or data is used.
- **Not implemented**: per-tier remote quota headers, full DuckDB/Parquet manifest hashes, or statistical meta-analysis across experimental runs.

## 9. v0.14.0 additions: Conformal Arbitrage, C3PO unlabeled budget, bounded personalization, exact-name resolution, Peak-Rank/null baseline, and k-NN familiarity tiers

The entries in this section were written from the code at v0.14.0 and the 2026-12-17 abstract check recorded in issue #10; no source code was copied. Every new runtime behavior is opt-in and off by default (`arbitrage_gate.enabled: false`, `usage_boost_cap: 0`, `exact_name_fast_path: false`, `catalog_digest: false`, `familiarity: null`, `ood_escalate: false`, and `fusion` stays `"rrf"`).

### [Conformal Arbitrage: Risk-Controlled Balancing of Competing Objectives in Language Models (Overman & Bayati, arXiv:2506.00911)](https://arxiv.org/abs/2506.00911)

- **Same**: treats two competing objectives (cost of a stronger review versus accepting a weak judgment) as a risk-controlled trade-off and makes the trade-off explicit rather than reading a single point estimate.
- **Differs**: implemented as opt-in `calibration.arbitrage_gate` over the inductive Venn-Abers interval profile the router's own `fit_profile` emits (`apply.calibration.venn_abers`). The gate escalates to Gemini when `p1 - p0 > max_width` (default 0.25) or `p0 < min_p0` (default 0.8), inside the existing `max_escalations`, `cost_budget` and `daily_bucket_caps["escalation"]` limits; without budget the weak judgment is accepted as before. `meta.arbitrage` records only `{p0, p1, width, reason}` numbers and fixed reason words (`ok`, `width`, `min_p0`, `width_and_min_p0`). The interval is looked up on the raw strength the first model reported, not a refitted conformal score.
- **Not implemented**: the paper's continuous randomized arbitration between competing model outputs, joint risk-budget allocation across many objectives, or learned score functions.

### [C3PO: Optimized Large Language Model Cascades with Probabilistic Cost Constraints for Reasoning (Valkanas et al., arXiv:2511.07396)](https://arxiv.org/abs/2511.07396)

- **Same**: configures a cascade threshold under a cost/rate constraint rather than optimizing accuracy alone.
- **Differs**: implemented as opt-in `certify --unlabeled-budget RATE`, a deterministic grid search over the same descending threshold grid on an unlabeled local log of `{s_jev, s_gemini, agreed}` rows: among thresholds whose escalation rate (`s_jev < threshold`) stays at or below `RATE`, pick the one with the lowest `agreed: false` rate among accepted rows (ties: lower escalation rate, then higher threshold). The output uses its own schema `avdr.unlabeled-budget/1` with `guarantee: "none"` and an explicit note; it never prints a certificate or enters the locked `spec.py` checker. `s_gemini` is validated but not used in the objective; only `agreed` labels the disagreement.
- **Not implemented**: the paper's probabilistic cost-constraint solver, multi-step reasoning-cascade planning, or any finite-sample error guarantee.

### [Ranking Beyond Retrieval: Bounded Personalization, LLM Reranking and Exact-Name Resolution for Enterprise MCP Tool Discovery (Saha, Arulmozhi & Manoharan, arXiv:2612.06553)](https://arxiv.org/abs/2612.06553)

- **Same**: bounds personalization so frequent-use boosts cannot dominate ranking, and resolves an exactly named registered tool without going through retrieval.
- **Differs**: `usage_boost_cap` (default 0, recommended 0.06) boosts only the top 20 fused candidates and clamps the total boost to at most `cap * best_fused_score`; local usage counts come from the existing `daily_usage.sqlite3` file (lazy `tool_usage` table written only when the cap is above zero). `exact_name_fast_path` (default false) matches whole-token registered names in the prompt and returns only those names as `found_by: "exact-name"` with no embedding or rerank call when the user did not explicitly ask for a rerank. `catalog_digest` (default false) hashes descriptions and schema keys and reports a change only against the previous stored digest; the hash is never mixed into `_key` / `_tdwa_key` embedding cache keys.
- **Not implemented**: LLM-based reranking of tool descriptions, learned personalization weights, or enterprise directory integration.

### [Beyond Single-Shot: Multi-step Tool Retrieval via Query Planning (Fang & Glass, arXiv:2601.07782)](https://arxiv.org/abs/2601.07782)

- **Same**: fuses multiple rankings by each candidate's best rank rather than only summing ranks, and evaluates retrieval changes against a permutation null.
- **Differs**: `fusion: "peak"` (`fusion_order_scores`) takes the dense order and the BM25 order for one query (the router does not generate multiple sub-queries), ranks by each tool's best rank, and breaks ties by dense position; `rrf` and `convex` remain unchanged and `rrf` stays the default. `evaluate --tool-retrieval` runs a report-only on/off comparison over `eval/dataset.json` `hybrid_cases` with `permutations` seeded shuffles of each case's dense rank list (`random.Random(seed)`, default seed 20261217, 200 permutations); an observed MRR@3 or Recall@3 delta at or inside the null quantiles is reported as `no_improvement`.
- **Not implemented**: an LLM query planner, multi-query execution, or live budget-aware planning.

### [Galaxy Morphology Classification: Uncertainty Modeling and Out of Distribution Detection (Prakash, Desai & Srijith, arXiv:2608.16654)](https://arxiv.org/abs/2608.16654)

- **Same**: uses a k-nearest-neighbour density distance in embedding space as an out-of-distribution signal.
- **Differs**: `catalog.knn_density` computes `1 - mean cosine(query, top-k document vectors)` from the query embedding and document vectors `ranked_candidates` already has (zero extra API calls, k default 5). Two thresholds classify the input: `familiar`, `related`, `novel`, or `unknown` when fewer than k vectors exist or no cache/vector is present. `catalog.familiarity_thresholds` derives `familiar_max` (median) and `related_max` (90th percentile) from document leave-one-out distances, and the settings block `familiarity` can override them. Only `ood_escalate: true` (default false) changes behavior: on a novel tool-search input it records `meta.abstained` and returns an abstention message instead of reranking; with the default the tier is reported in `meta` only and the output is unchanged.
- **Not implemented**: multi-band photometric features, Bayesian uncertainty modelling, or automatic threshold learning from labels.

### BioQ API documentation: `potency_model` familiarity stratification and `cell_neighbour` permutation null

- **Same**: reports quality metrics separately by familiarity tier instead of one global number, and compares a ranking change against a permutation null distribution.
- **Differs**: `fit_profile.stratified_metrics` (also `fit_profile --tiers`) and `evaluate --tool-retrieval` report per-tier `n`, error rate, Brier, ECE and net benefit; tier counts, errors and Brier sums add up to the totals (`ECE` is per tier and not additive). The permutation null shuffles the fixture rankings with `random.Random(seed)` in Python's standard library, not BioQ's `cell_neighbour` implementation, and no BioQ endpoint is called or code copied.
- **Not implemented**: remote potency models, cell-neighbour graph construction, or cross-experiment meta-analysis.

## 10. v0.17.0 additions: Hydra relative reward and evaluation hygiene, via-align retrieval axes

The entries in this section were written from the code at v0.17.0 after reading the Hydra PDF (sections 3.3, 4.2, 7.1, 7.2) and the via-align README and METHODS.md on 2026-12-19/20; no source code was copied. Every new runtime behavior is opt-in and off by default (`bandit.reward_model: "legacy"`, `score_axes: false`, `score_bands: null`, `tool_adjust: false`, `content_key_order: false`; `feedback` keeps `correct`/`incorrect` and adds `infra-error`/`policy-error`).

### [Hydra: Scaling Multi-Agent Reinforcement Learning for Research (Gudibande et al., Perplexity Frontier Research, PDF)](https://r2cdn.perplexity.ai/research/perplexity-hydra-1.pdf)

- **Same**: shapes a receipt's reward by one USD cost scale and latency relative to the mean of its group, with a nonzero-group gate so an all-failed group is not penalised, a zero denominator contributing no penalty, and a [0, 1] clamp. Classifies failures so infrastructure failures are left out of learning while policy failures (timeout after sending, malformed response) receive reward 0. Evaluation separates an excluded-infrastructure view from an error-as-zero view that keeps the same denominator. Audit flags are scored 0 for clean metrics without dropping flagged rows.
- **Differs**: the router's reward is a bandit Thompson-sampling update, not RL training over G group rollouts. Usually one prompt gets one decision, so a group holds the recent receipts that share the same salted `group_digest` (HMAC-SHA-256 of the prepared-state boundary and question kind under a local random salt; no prompt text, label, tool name or host ID is stored). A group smaller than `min_group` (default 2), a missing cost (`cost_incomplete`), a missing latency (`latency_missing`), or a receipt that was never completed skips shaping (`reward_shaping: "not_applied"`) and applies the legacy base reward instead of an estimate. Cost comes from the user's `cost_prices` (`cost_usd` total, `tool_cost_usd` = EMBED/RERANK share); latency is the measured `stages[*].ms` sum, generalised as `critical_path_ms(stage_ms, lanes=...)` so parallel lanes contribute their maximum (`max`), rather than Hydra's modelled `a + b*in + c*out`. `lambda_cost` and `lambda_latency` default to 0.1. `feedback` records `infra-error` as an excluded receipt (counted in `excluded_feedback`, no posterior change) and `policy-error` as reward 0; the fixed `failure_kind` vocabulary (`none`/`infra`/`policy`/`not_an_outcome`) maps `local_cap`, budget skips and configuration errors to `not_an_outcome`. In `--ope`, `infra` and `not_an_outcome` rows are excluded from the main estimate (`excluded_infra` reported) and `policy` rows are forced to reward 0; the separate `error_as_zero` block keeps infra in the denominator at reward 0 (this repository's choice in place of Hydra section 7.1's single error-as-zero table). In `--monitor`, `infra`/`policy` failures force error=1 over the same denominator in `error_as_zero`; flagged rows similarly force error=1 in `audit.clean_error_rate`. Audit flags are derived only from local fixture fields (`query_names_answer` when the expected name is in the query, `exact_name_shortcut` when the exact-name fast path matched) plus the fixed vocabulary for rows supplied by the user (`catalog_lint`, `delimiter_spoof`, `pii_or_secret_leak`, `user_flagged`); no LLM judge is called and the bias direction of flagged tasks is not estimated.
- **Not implemented**: 321B MoE asynchronous RL training, SPACE sandbox, QuickJS code mode, K=4+ peer/message boards, virtual tool-call context compression, MoE routing replay, per-turn credit redistribution, the RL optimiser itself, and the `r.jina.ai`-style mirror blocklist. The `step_budget` 50/75/90/95% milestone metadata is deferred (roadmap only).

### [anthropics/via-align (Apache-2.0)](https://github.com/anthropics/via-align)

- **Same**: displays a relevance axis (`score`) beside a size/length-adjusted Z-score `z = (score - m(L)) / (0.5 * m(L))`, warns when the two rankings disagree, and offers three-step reliability bands; adjusts hits by a third-party `query -> neighbor -> hit` vote with weaker-link path strength and a drop guard; fixes ties by a content-based seed instead of input order; reports truncation non-monotonicity.
- **Differs**: these are report-only or opt-in additions to tool retrieval, not protein structure alignment. `score_axes` (default false) never changes the ranking order: it adds `score_z`, `len_chars` and `axis_band` to each shown suggestion and a `disagreement` flag (different top-1, or top-5 sets differ among z-scored items). `m(L)` is a linear interpolation table fitted from local `(description length, rerank score)` samples recorded only when `score_axes` is on (stored as numbers in `score_axes_samples.json`, at most 500); with fewer than 20 samples or fewer than two distinct lengths `z` is null and the band is `unknown`. Bands use `score + z` against `score_bands: {"high", "medium"}`; without configured bands the band is `uncalibrated`, and via-align's protein-scale 20/12 constants are not ported. `tool_adjust` (default false) votes only among the current query's shortlist (up to 25) using already-cached document vectors; each path's strength is `min(cos(q,c), cos(c,h))` clamped at 0, the strongest `max_neighbors` (default 16) paths per hit are kept, and both base relevance and votes are normalised to shares before `adj = (1 - vote_weight) * base_share + vote_weight * vote_share` (default `vote_weight` 0.2) so the two terms share one scale. Guards: a candidate that would drop more than `max_rank_drop` (default 1) places, or whose adjusted share drops below `base_share - max_score_drop_ratio * max(base_share)` (default 0.1), keeps its base share and is counted in `guard_blocked`. The adjustment reorders the input passed to the reranker and never changes reranker scores. `content_key_order` (default false) breaks dense, fusion, usage-boost and multi exact-name ties by the SHA-256 of the entry's canonical `{name, description, examples, body}` JSON (name as final tie-break) rather than a seed hash that ignores names; `evaluate --tool-retrieval` adds `order_invariance` (20 seeded catalog shuffles) and `truncation_monotonicity` (k in 25/20/10/5, m in 1/5; plain-path breaks are gated in tests, usage-boost and tool_adjust breaks are observations).
- **Not implemented**: C++ binary, `mkdssp` dependency, PDB/mmCIF parsing, 3D protein structure alignment (S, Z, RMSD, domain splitting, alignment search), index/block/graph algorithms and protein-specific numeric constants (such as the 20/12 bands, +3 link bonuses, and 32/16 vote counts).

## 11. v0.18.1 additions: intervention-frequency guard and profile freshness

The entries in this section were written from the code at v0.18.1 after a
survey of the source discussion on 2026-12-20; no source code was copied and
no quoted figure from the discussion is relied on. Every new runtime behavior
is opt-in and off by default (`intervention_guard: false`,
`calibration.profile_meta` empty, `profile_max_age_days: null`).

### Proactive-agent design discussion (티타임즈TV, 2026-12-18)

- **Same**: treats intervention timing as a failure surface of its own (too
  early, too late, too often), stays silent once an issue is resolved, and
  keeps long-term state fresh by discounting or invalidating rather than
  deleting history.
- **Differs**: the router is a per-submission hook, so there is no proactive
  push, no personal memory store and no implicit-preference extraction; those
  belong to the host and to agentic-vault. The guard keys on an HMAC digest
  of the host session, the exact request, the prepared state and the question
  kind under the existing local salt, so neither prompt text nor a session ID
  is stored, and a reworded repeat is a new issue. (Up to v0.26.0 the digest
  held only the prepared state and question kind. In default mode those are
  intent markers, so unrelated requests, also from other sessions, counted as
  repeats.) A suppressed repeat returns an empty hook result; without a
  session nothing is suppressed, and a submission that failed is not recorded.
  Explicit user requests bypass suppression. So does a submission that reports
  a changed tool catalog, and it drops what was recorded about the request.
  Resolved marks come only from review agreement or tiebreaker consensus and
  always expire. Profile freshness is
  reported by `doctor` and `evaluate`, never enforced by deleting or
  disabling a profile; the recency refit discounts older rows exponentially
  and still has to win the existing validation discipline.
- **Not implemented**: personal memory storage, LLM preference extraction,
  proactive notifications or outbound actions, feedback scope tagging
  (deferred: schema change), and distractor-injection evaluation (deferred).

## v0.19.0 — Scope of the five design references

### Physics First Exam budget protocol

The fixed cases use synthetic provider responses and check the routing path and advisory result. Limits are 1–10 calls per case. A separate warmup can consume additional calls. The plugin performs no laboratory experiments and claims no physics score.

### ASTRA evidence and alternatives

The report connects each aggregate to the individual observations and records the fixture, case order, budgets, exclusions and cache assumptions. The comparison of private inputs returns change flags only. These JSON reports use their own schema. They do not implement or claim conformance to the ASTRA interchange format.

### SpannerCG navigation

A user maps five local intents and an optional explore fallback to registered tools. A matching entry gets a place in the shortlist. Index revisions are host declarations. The router never reads a worktree, indexes code, starts an MCP server or executes the suggested tool. The synthetic ranking check measures only the two declared ordering scenarios.

### Google Cloud task comparisons

A paired input must cover the same task IDs per arm. The host supplies outcomes and observed costs, including failed work. Users control the actual task, model, repository and harness. No published savings figure is transferred to this router.

### FlashProve verification scope

Matching a response identifier and meeting a decision arbitration criterion provide limited diagnostic information. No execution proof is requested or checked. The host remains responsible for grading completion. The report adds no verification service, provider requirements or model changes.

## v0.25.0 — Misspelled daily limits

The source side of this entry was read from the raw file, returned as text by a page-fetch agent. No code was copied.

### [axionMultiPhysics, `particles/_spec.py` (BSD-3-Clause)](https://github.com/bsafdi/axionMultiPhysics/blob/03b381d9ee2e449d581fd6015cbb5889c8d5ff95/python/axionmultiphysics/particles/_spec.py)

**Same**

- A name that is not known is refused instead of being ignored, and the message offers a close name found with Python's `difflib`.

**Differs**

- The source refuses every particle name that is not in its table. The plugin refuses only a top-level settings key that is close to one of its three daily limits, and sends nothing then. Every other unknown key is still only reported by `doctor`. Applying the idea to a spending limit is this project's reading.
- The source lists up to six candidates at a cutoff of 0.6. The plugin names one limit at a cutoff of 0.8, because a match stops sending. It compares names without case and separators, so `dailyCallCap` counts as `daily_call_cap`.
- The source repeats the name it refuses. The hook does not, because a key can hold a pasted token. `doctor` shows it under the rule of v0.20.0.
- A key does not count when its value is `null`, when the limit it resembles is set under its own name, or when it starts with `_`, `//` or `#`.

**Not implemented**

- A name that differs more, such as `max_daily_calls`, a limit inside another key, and a misspelled limit in a file that is not valid JSON are not found. No limit applies then, as before.

## v0.20.0 — Unknown settings keys

The source side of this entry was read from the raw file at the pinned commit, returned as text by a page-fetch agent. No code was copied.

### [ExecuTorch LLM server, `serving_chat.py` (BSD-3-Clause)](https://github.com/pytorch/executorch/blob/3c0b0e2a0cee5d5915c3f3c3ab3261b74d01d574/examples/llm_server/python/serving_chat.py)

**Same**

- An input that has no effect is named to the user instead of being ignored silently.

**Differs**

- The source checks the parameters of each chat request. The plugin checks the top-level keys of its own settings file. Applying the rule to a settings file is this project's reading, not something the source describes.
- The source rejects the request with HTTP 400. The plugin only reports: `doctor` marks the `settings` check `degraded`, `ready` stays true and the exit code stays 0. The hook does not run the check, so a settings file that worked before routes the same way. Since v0.25.0 this no longer holds for a misspelled daily limit (see the section above).
- The source lists known parameters that it does not support, and lets one pass when it holds its default value. The plugin lists the keys it reads and reports every other key whatever its value, so it cannot tell a misspelling from a note such as `_comment`.
- The plugin prints at most ten names, and only names of up to 40 characters made of English or Korean letters, `$`, `_`, `-` and `.`. Any other name is counted but not printed, because it could be a token pasted in the wrong place. A secret made only of those characters is not recognised and is printed.

**Not implemented**

- Only the top level is checked. An unknown key inside a `catalog` entry is still ignored, and so was a misspelled model name under `calibration` (`models`, `escalation_thresholds`, `venn_abers`, `profile_meta`) until v0.21.0, which reports the number of such entries and their blocks but not the names, because a token pasted there cannot be told from a model name. The option names of the other nested blocks were already checked before this version.

## v0.25.0 — Per-tool need check (`tool_need_check`)

### [gwskills: Curated skills and low-cost Jev routing close the weak-to-frontier agent gap in gravitational-wave research (Islam, Zhou & Wadekar, arXiv:2612.10543)](https://arxiv.org/abs/2612.10543)

Read: the arXiv HTML full text and the abstract page, through the page-fetch tool. The authors' repository did not open, so its code and licence were not seen. The code here was written from the paper's description.

- **Same**: Jev gives a probability for one yes/no question per entry, asked with the task and the entry's name and description. Up to four entries at 0.5 or above are used, highest first, and the two highest when none reaches 0.5.
- **Why the fallback is kept**: this plugin can abstain (`rerank_min_score`), but 0.5 has not been checked against a user's catalog. A wrong abstention would hide the right tool. The two highest are shown with a note that none reached the threshold.
- **Differs**:
  - the source asks about every skill in its library (307 in its loading study). Here only the candidates of the local shortlist, at most 25, are asked about, so a tool that retrieval missed is not recovered;
  - the source uses the task as given. Here the text is the selected span, and nothing is asked when no span may be sent. Intent markers alone do not say which tool is needed;
  - all questions travel in one request. The source does not say how it batches them. BizRouter documents that it handles each question of a request on its own;
  - the question wording is this project's. The source does not print its own;
  - the source names the chosen skills in the session instructions. Here they are suggestions, and the host decides;
  - a failed check falls back to the reranker. The source does not describe failures.
- **Not comparable**: the source reports that Haiku 4.5 loaded a needed skill in 23 of 24 SkillsBench sessions with this routing and in 2 of 24 without. That study compares against no routing at all, not against a reranker.
- **Measured here, once**: 30 made-up requests (15 Korean, 15 English, written by an AI) over 105 public MCP tools, with the real models. The right tool was among the results for 27 requests, against 25 with the reranker, and first for 23 against 20 (Korean 11 against 7, English 12 against 13). On average 2.4 tools were shown against 5. The median time of the one request was 391 ms against 297 ms. In the 3 misses the right tool was not on the shortlist. Three requests ranked the right tool lower than the reranker did. This is too few requests to claim better accuracy, so the setting stays off by default.

## v0.26.0 — Judgments marked as advice

### [Getting the most out of Opus 5.6 (claude.dev)](https://claude.dev/blog/getting-the-most-out-of-opus-5-6/)

Read: the passages about other agents, through the page-fetch tool.

- **Same**: a judgment from another model should be weighed, not obeyed.
- **Differs**:
  - the source suggests a line for the instructions file of the model that receives the message. The plugin does not write to that file. It puts one fixed sentence in its own message, in front of the judgment;
  - the source describes an agent that stops when another agent objects. This plugin sends classifications, probabilities and a preferred answer, not objections.
- **Not measured**: whether the sentence changes what a host does.

## v0.28.0 — Action boundaries, remindability gate, silence harness

### [AgentSpec (arXiv:2503.18666)](https://arxiv.org/abs/2503.18666)

- **Same**: rules are declared as readable data (TOML), evaluated
  trigger -> check -> enforce with priority deny -> ask -> allow ->
  default deny, before any model call.
- **Differs**: AgentSpec enforces on agent actions. This hook cannot block
  host tool execution, so the sentinel governs only whether this router
  intervenes: deny silences the router, ask attaches an approval-required
  notice to the judgment. Rules match finite public intent signals, not
  tool-call arguments. An unreadable boundaries file fails closed to deny.

### [MemoProAgent (arXiv:2610.22671)](https://arxiv.org/abs/2610.22671)

- **Same**: intervene only when the loop is open, not already resolved, and
  not a duplicate of a point already sent; silence is the default.
- **Differs**: the typed decision API returns probabilities, not text, so
  `open_loop` and `already_resolved` are extra yes/no questions and
  `evidence_span` is the finite signal descriptor set, never raw text.
  In v0.28.0 duplicate detection used a keyed coarse signal fingerprint.
  Since v0.29.0 the key binds the exact request, known session, question,
  judgment, responding model and reported catalog digest. Different wording
  is not merged; the ledger tracks local recommendation return, not
  host delivery. Missing gate answers fail toward silence.

### ProactiveBench / LongMemEval

- **Same**: silence is a scored label (reject-all), and cases include
  distractors, knowledge updates and abstention shapes.
- **Differs**: no dataset is vendored. The corpus is 28 hand-written
  synthetic failure pairs with a silence majority, scored for
  precision/recall, false-alarm rate and early/late/repeat timing errors.
  It measures the deterministic sentinel+gate only, not live model quality.


## v0.29.0 — Boundary branch coverage, scoped recommendation receipts, score shift

- OPA policy testing and AgentDojo motivate deterministic branch checks with a local mock provider. The router does not run OPA, validate host tool arguments, or enforce host actions.
- PASTABench and MEME motivate testing distinct requests and changed issue state through the real routing function and temporary SQLite receipt ledger. No external trajectories or data are imported; identical text is only evidence of an identical local request, not proof of identical real-world tasks; returned recommendation is not delivery.
- Score-Stratified Risk Control motivates reweighting fixed bins and testing the support and conditional-risk assumptions. The diagnostic reports point estimates only, withholding the full target estimate when support is incomplete. It does not use the paper's adjacent-bin bounds, certify transfer, select or apply a threshold, or measure actual models.

## v0.30.0 verification scope

### [OpenAI Math PR #11](https://github.com/openai/math/pull/11)

Read the PR, family 387 scope guide, NumberFieldBSD challenge, solution and Comparator configuration, and the December 25 manuscript correction. The challenge and solution are separate and the configuration names allowed axioms; the guide distinguishes formally addressed claims from comparison results outside Lean. **Differs**: Router instead checks two exact fixed-sequence risk walks against explicit expected input and plan, and reports checked versus unverified conditions. Digests bind the supplied artifacts, not their authenticity or statistical independence; optional case IDs show supplied overlap only. No Lean execution, paper theorem, proof-kernel guarantee, or runtime enforcement is imported. Existing locked Python spec and legacy checker remain unchanged.

## v0.31.0 — Correlated panel audit, weighted CRC, BaRP/ExAUL, active testing, slate OPE and catalog hardening

### [CopRoute: Dependence-Aware Conformal Routing for Language Models (arXiv:2610.13276)](https://arxiv.org/abs/2610.13276)

- **Same**: accounts for pairwise failure dependence between first-stage and escalation models instead of assuming independent errors, and ranks complementary escalation candidates by joint/conditional failure risk with cost trade-offs.
- **Differs**: uses empirical pairwise joint/conditional failure rates with Clopper-Pearson upper bounds and an opt-in `calibration.failure_dependence` lookup table rather than fitting parametric copulas or conformal set routers end to end.
- **Not measured**: live BizRouter multi-model error correlation or production accuracy lift.

### [Judging Without Gold: Gold-Free Estimation of LLM-Judge Accuracy and Its Failure Modes (arXiv:2612.28080)](https://arxiv.org/abs/2612.28080)

- **Same**: estimates per-model confusion matrices and class prevalence from multi-model disagreement logs via Dawid-Skene EM without gold labels, and explicitly warns about the correlated-judge failure mode.
- **Differs**: pure Python standard-library reimplementation (`decision_router/panel_audit.py`) with no NumPy or `mohammadi-hadi/judgepanel` dependency; omits bootstrap confidence intervals and relies on separate gold-labeled `effective_votes()` checks for correlation auditing.
- **Not measured**: real multi-model production panels.

### [Bayesian Calibration of Win Rate Estimation with LLM Evaluators (arXiv:2411.04424)](https://arxiv.org/abs/2411.04424)

- **Same**: applies Dirichlet smoothing (`prior_alpha > 0`) to regularize Dawid-Skene confusion-matrix and prevalence estimates against sparse/zero cells.
- **Differs**: uses MAP/regularized EM point updates rather than full MCMC Bayesian Win Rate Sampling (BWRS).
- **Not measured**: posterior credible coverage on real LLM pairwise win-rate logs.

### [Nine Judges, Two Effective Votes: Correlated Errors Undermine LLM Evaluation Panels (arXiv:2605.29800)](https://arxiv.org/abs/2605.29800)

- **Same**: measures pairwise error correlation across a model panel and computes the effective independent vote count `n_eff` to detect correlated-panel reliability collapse.
- **Differs**: implements a closed-form variance-inflation `n_eff = M / (1 + (M - 1) * max(0, mean_rho))` offline diagnostic alongside unsupervised Cohen's kappa (with `n_eff = null` without gold labels); does not reproduce the paper's full benchmark suite.
- **Not measured**: empirical `n_eff` across live BizRouter decision models.

### [Conformal Risk Control (arXiv:2208.02814)](https://arxiv.org/abs/2208.02814)

- **Same**: selects the smallest threshold along a fixed grid whose finite-sample upper expected risk `(n * R_hat + B) / (n + 1)` stays at or below `alpha` for bounded monotone losses.
- **Differs**: lives in standalone offline `decision_router/weighted_crc.py` without altering locked `spec.py` or `gate.py`; checks empirical monotonicity and falls back conservatively if violated, without certifying exchangeability of caller-supplied data.
- **Not measured**: live empirical risk on deployed routing traffic.

### [Non-Exchangeable Conformal Risk Control (arXiv:2310.01262)](https://arxiv.org/abs/2310.01262)

- **Same**: weights calibration losses by time decay or relevance weights with a worst-case test-point weight and an explicit total-variation drift penalty.
- **Differs**: reports Kish ESS and drift-penalized upper bounds offline in `decision_router/weighted_crc.py` (`certified: false`); callers supply weights and TVD estimates, and no automatic online weight adaptation is coupled to the hook.
- **Not measured**: real non-stationary drift trajectories on BizRouter prompts.

### [Conformal Prediction Under Covariate Shift (arXiv:1904.06019)](https://arxiv.org/abs/1904.06019)

- **Same**: reweights calibration strata by target-to-source density ratios with scale-invariant worst-case test-point weight `w_max / (W + w_max)`.
- **Differs**: operates on caller-fixed score-histogram strata via optional `score_shift --wcrc-alpha`, conservatively bounds clipped target mass at loss `1.0` when `weight_cap` binds, and warns that score-histogram TVD is only a lower bound on joint shift (conditional-error invariance remains unestablished).
- **Not measured**: actual covariate shift between historical and live router populations.

### [Monte Carlo conformal prediction for quantifying uncertainty in radio galaxy classification under ambiguous ground truth (arXiv:2603.20000)](https://arxiv.org/abs/2603.20000)

- **Same**: resamples ambiguous/soft ground-truth label probabilities across Monte Carlo trials to expose threshold sensitivity (`median`, `p95`, `worst_case`).
- **Differs**: uses deterministic standard-library Bernoulli draws over scalar `[score, p_correct]` pairs rather than image-classifier Monte Carlo dropout or full class-distribution draws.
- **Not measured**: real human inter-annotator disagreement on router receipts.

### [Certified Uncertainty via Mondrian Conformal Prediction (arXiv:2602.19363)](https://arxiv.org/abs/2602.19363)

- **Same**: computes separate per-subgroup thresholds so minority subgroups (e.g., `script_class` or familiarity tier) are not drowned out by majority coverage.
- **Differs**: falls back to the global threshold only for sparse subgroups (`n < min_group_samples`) and refuses to weaken infeasible populated subgroups (`threshold: null`, omitted from `apply.group_thresholds`); opt-in runtime lookup uses `calibration.group_thresholds`.
- **Not measured**: live Korean-vs-English subgroup coverage on BizRouter models.

### [Operational range bounding of spectroscopy models with anomaly detection (arXiv:2408.02581)](https://arxiv.org/abs/2408.02581)

- **Same**: gates model reliability (`reliable`, `partial`, `unreliable`) before trusting predictions when inputs or telemetry drift outside the operating envelope.
- **Differs**: uses deterministic threshold checks on feature-drift TVD, k-NN familiarity distance, profile staleness and signal absence (`assess_operational_reliability`), not a learned autoencoder or generative anomaly detector.
- **Removed in v0.34.0**: `assess_operational_reliability` is gone. No setting and no command reached it, so it could only be called from Python. This entry describes v0.31.0 to v0.33.0.
- **Not measured**: false-rejection rate of the gate on live prompts.

### [Learning to Route LLMs from Bandit Feedback: One Policy, Many Trade-offs (arXiv:2510.07429)](https://arxiv.org/abs/2510.07429)

- **Same**: learns arm quality separately from cost/latency under partial bandit feedback so one policy adapts to test-time cost preferences without retraining.
- **Differs**: opt-in `bandit.reward_model: "barp_decoupled"` stores tabular per-arm Beta quality posteriors and discounted cost/latency means in SQLite (scaling live `cost_preference` with `DailyCap.cost_used` when a cost cap is set), rather than contextual neural/linear preference embeddings.
- **Not measured**: online regret or cost-accuracy Pareto curves on live API traffic.

### [Online Conformal Abstention Under Adversarial Bandit Feedback (arXiv:2506.14067)](https://arxiv.org/abs/2506.14067)

- **Same**: adjusts an online abstention threshold under partial (accepted-only) feedback to track a target selective risk `alpha`.
- **Differs**: pure stdlib `OnlineConformalAbstainer` in `decision_router/bandit.py` uses bounded gradient steps on policy-accepted items and separates below-threshold exploration probes from policy selective risk; does not implement the full adversarial regret-to-risk conversion proof or hook persistence.
- **Removed in v0.34.0**: `OnlineConformalAbstainer` is gone. No setting and no command reached it, so it could only be called from Python. This entry describes v0.31.0 to v0.33.0.
- **Not measured**: adversarial shift convergence on live streams.

### [Active Testing: Sample-Efficient Model Evaluation (arXiv:2103.05331)](https://arxiv.org/abs/2103.05331)

- **Same**: samples unlabeled items without replacement using defensive-floor acquisition proposals and estimates finite-pool risk via the exact unbiased Levelled Unbiased Risk Estimator (LURE).
- **Differs**: pure stdlib offline CLI (`decision_router/active_eval.py`) operating solely on anonymous numeric receipt metadata with closed-form heuristic acquisition strategies (`uncertainty`, `margin`, `boundary`, `expected_error`, `uniform`) rather than surrogate Bayesian neural ensembles; no code from `jlko/active-testing` is used.
- **Not measured**: human labeling savings on real operator workflows.

### [Two-stage Risk Control with Application to Ranked Retrieval (arXiv:2404.17769)](https://arxiv.org/abs/2404.17769)

- **Same**: applies a calibrated conformal cutoff after two-stage retrieval/reranking to control prefix size and allow abstention when no candidate passes.
- **Differs**: `catalog.conformal_tool_cutoff` consumes an externally calibrated scalar threshold (`weighted_crc`) on scored candidates and does not perform end-to-end joint two-stage calibration or KV-cache eviction (from TRACE `arXiv:2611.34954`).
- **Removed in v0.34.0**: `conformal_tool_cutoff` is gone. No setting and no command reached it, so it could only be called from Python. This entry describes v0.31.0 to v0.33.0.
- **Not measured**: live tool-recall vs prompt-token savings on host sessions.

### [PC-SubMax: Efficient Prompt Compression via Regularized Submodular Maximization (arXiv:2609.32474)](https://arxiv.org/abs/2609.32474)

- **Same**: greedily selects a subset balancing query relevance, pairwise redundancy penalty (using cached embeddings), and token/character cost under an optional knapsack cap.
- **Differs**: `catalog.select_diverse_tools` uses max-cosine MMR redundancy over already-cached tool vectors and strict character-length cap `max_chars` (not log-determinant kernel matrices or prompt-sentence compression).
- **Removed in v0.34.0**: `select_diverse_tools` is gone. No setting and no command reached it, so it could only be called from Python. This entry describes v0.31.0 to v0.33.0.
- **Not measured**: multi-tool task completion lift on real host sessions.

### [Off-policy evaluation for slate recommendation (arXiv:1605.04812)](https://arxiv.org/abs/1605.04812)

- **Same**: computes the Pseudoinverse (PI) slate estimator with unsupported deterministic-slot guards and Kish ESS.
- **Differs**: assumes factorized per-slot marginal propensities and additive slot rewards in offline `shadow.pseudoinverse_slate_ope`; does not implement general matrix pseudoinverse over non-factorized joint slate logging distributions or reuse code from `adith387/slates_semisynth_expts`.
- **Removed in v0.34.0**: `pseudoinverse_slate_ope` is gone. No setting and no command reached it, so it could only be called from Python. This entry describes v0.31.0 to v0.33.0.
- **Not measured**: empirical variance on logged production tool slates.

### [aiueola/wsdm2022-cascade-dr (Apache-2.0)](https://github.com/aiueola/wsdm2022-cascade-dr)

- **Same**: evaluates top-to-bottom ranked lists via prefix-matched Cascade Doubly-Robust (`cascade_dr`) and Cascade-IPS (`cascade_ips`) estimators with slot-level reward models.
- **Differs**: pure stdlib reimplementation (`shadow.cascade_dr_ranking_ope`) using caller-supplied per-slot `q_hat` predictions and optional `clip_weight`; does not include automatic user-behavior model selection from `aiueola/kdd2023-aips` or embedding-space GMIPS/MRIPS (`arXiv:2506.00446`).
- **Removed in v0.34.0**: `cascade_dr_ranking_ope` is gone. No setting and no command reached it, so it could only be called from Python. This entry describes v0.31.0 to v0.33.0.
- **Not measured**: real host tool-click cascade behavior.

### [Distributional Off-Policy Evaluation for Slate Recommendations (arXiv:2308.14165)](https://arxiv.org/abs/2308.14165)

- **Same**: reports weighted empirical CDF quantiles (`p10`..`p90`) and exact lower-tail `CVaR_alpha` over observed and importance-weighted slate rewards.
- **Differs**: `shadow.distributional_slate_summary` uses finite-sample weighted empirical CDFs (keeping signed estimator-term dispersion separate under `estimator_term_distribution`) rather than doubly-robust kernel CDF estimation.
- **Removed in v0.34.0**: `distributional_slate_summary` is gone. No setting and no command reached it, so it could only be called from Python. This entry describes v0.31.0 to v0.33.0.
- **Not measured**: tail-risk calibration on live tool slates.

### [snyk/agent-scan (Apache-2.0)](https://github.com/snyk/agent-scan)

- **Same**: pins per-tool SHA-256 digests over name, description, examples and parameter schemas to detect silent post-approval mutations (rug-pulls), and checks statically for cross-tool shadowing and hidden parameter-schema instructions.
- **Differs**: pure local stdlib helpers (`catalog.tool_pin_digest`, `diff_catalog_pins`, `lint_catalog_security`) and read-only `doctor.py` pin-drift reporting with no external scanner service, proxy, or MCPTox dataset (`arXiv:2508.14925`) bundled; static heuristics cannot stop adaptive or paraphrased attacks.
- **Since v0.34.0**: no setting reached `lint_catalog_security` in v0.31.0 to v0.33.0; it could only be called from Python. Now `python -m decision_router.catalog_audit` runs it and lists what it found under `security_flags`.
- **Not measured**: detection recall against real-world MCP servers.

## v0.32.0 — Shared rate limits, catalog coverage and review checks

### [RFC 9110 §10.2.3, Retry-After](https://www.rfc-editor.org/rfc/rfc9110)

- **Same** — A valid HTTP date or decimal delay tells the client when it can retry.
- **Differs** — This hook applies the delay only to 429 on the same key and endpoint for the lifetime of one client. It does not implement a general redirect or 503 retry policy.

### [Completeness and Cost of Retrieval Structures for Multi-Tool Requests in LLM Agents](https://arxiv.org/abs/2610.41905)

- **Same** — A task needing several tools succeeds in the coverage metric only when all of them are present.
- **Differs** — This is a check of the supplied inventory and ranking. It does not evaluate execution quality, run a retriever or reproduce a retrieval benchmark.

### [Active learning with RESSPECT: Resource allocation for extragalactic astronomical transients](https://arxiv.org/abs/2010.05941)

- **Same** — Different jobs consume different amounts of a limited resource.
- **Differs** — We schedule one review pool using a weighted random order and a single integer time budget. No telescope allocation model, knapsack optimum or time-saving estimate is claimed.

### [SciPy hypergeometric distribution](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.hypergeom.html)

- **Same** — The probability of a count uses the hypergeometric mass for a simple random sample without replacement.
- **Differs** — The implementation uses standard-library integer combinations and a recurrence. It reports a one-sided bound on the population error count. No SciPy runtime is required.

### [Multicalibration for Confidence Scoring in LLMs](https://arxiv.org/abs/2404.04689)

- **Same** — Overall confidence can mask opposite errors in subgroups.
- **Differs** — The diagnostic uses disjoint, predeclared groups on a held-out set. It never changes predictions, searches for subgroups or certifies multicalibration.

## v0.33.0 — Evaluation evidence

- **Compound tool coverage**: This is a deterministic local proposal over the reviewed inventory with declared tasks. It does not learn readiness certificates, solve an optimal combinatorial program, execute prerequisites, or guarantee live task success.
- **Incomplete judgments**: Report known requirements, judgment coverage and bounded paired comparisons given a declared inventory. Do not infer an unjudged candidate is incorrect, replace human labels with an LLM judge, or claim all relevant tools are known.
- **Bound sample evidence**: Replay from a separately supplied pool and planned selection. Digests detect mismatch relative to the expected plan but do not certify that a seed was selected randomly before labels were seen, that labels are true, or that the population represents deployments. Weighted full-count LURE is conditional on correct probabilities. The finite planned uniform audit allocates alpha across specified looks; it is not an arbitrary-stopping confidence sequence.
- **Not measured**: Live provider costs or latency, real user tool execution, field sampling independence and truth, novel attack resistance, native host installation.

### [Active Testing: Sample-Efficient Model Evaluation](https://proceedings.mlr.press/v139/kossen21a.html)

- **Same** — LURE requires the actual sequential conditional acquisition probabilities.
- **Differs** — Replay an existing fixed local proposal rather than learning an acquisition policy. The checked receipt does not independently verify truth, randomized setup or collection.
