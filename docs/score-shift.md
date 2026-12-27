# Offline score-stratified risk shift

The optional diagnostic does not run providers, read host state, alter routing,
or fit or apply a threshold. It is separate from `certify` and its locked
same-distribution specification. It is inspired by the score-stratified idea
in [Score-Stratified Risk Control](https://arxiv.org/abs/2612.33482); it does not
implement that paper's risk-control theorem, confidence bounds, or guarantee.

Run with Python 3.10+ and the repository on the module search path:

```sh
python -B -m decision_router.score_shift eval/score-shift.example.json
python -B -m decision_router.score_shift eval/score-shift-conditional.example.json
python -B -m decision_router.score_shift local.json --min-source-labels 20
```

## Input and comparison protocol

One JSON object with exactly three fields: `bin_edges`, `source`, and
`target`. See the runnable [score-count input fixture](../eval/score-shift.example.json)
and [conditional-shift control](../eval/score-shift-conditional.example.json).
These are diagnostic input documents, not Router configuration files.

- Supply the same decision-strength score in both populations (raw or identically
  calibrated). Preselect the decision cohort before inspecting labels: to
  estimate **accepted-decision error risk**, include only decisions accepted
  under the same frozen threshold, policy and outcome definition in both
  populations. Do not silently mix first-judgment, reviewed or budget-skipped
  outcomes. This command neither selects nor certifies a threshold.
- Fix bin edges and the minimum source labels before inspecting outcomes.
  Edges start at zero, end at one, and increase strictly. Bins are
  left-inclusive/right-exclusive except the final bin also includes one.
  The caller is responsible for fixed bins, comparable score/label semantics,
  representative samples, and reliable nonduplicated counts. The tool cannot
  independently verify those data provenance claims.
- Each record is a frequency count, not one extra equally weighted sample.
  `count` is its total number of observations; `labeled` is the number with
  independently adjudicated correctness; `errors` is the count of those
  labeled incorrect. For unlabeled target records use `labeled: 0, errors: 0`;
  this does **not** mean zero target errors. For a single observation use
  `count: 1`. A missing score is explicitly `null`, outside all bins.
- Input is strict JSON (duplicate keys, nonfinite values, booleans as numeric
  fields, count inconsistencies, extra keys and invalid edges are rejected).
  Maximum input 16 MiB, 100 bins, 100,000 records and 1 billion observations
  per population. The source and target can be empty; undefined rates are
  JSON `null`. Only anonymous scores and counts are needed; do not include
  requests, tokens, provider keys or personal data.

## Output and limitations

For each bin j, source errors e_j among labeled observations n_j yield a
descriptive observed source error rate e_j / n_j. With target count m_j, total
target count M, and support in every target-occupied bin, the diagnostic point
estimate is sum_j (m_j / M) (e_j / n_j). This is reweighting under the
**unverified** assumption that the source conditional error rate within each
fixed score bin is representative of the target conditional error rate.

A contributing source stratum must be fully labeled and meet the caller-set
minimum labels (default 20). This minimum is an explicit coverage heuristic,
not a sample-size or confidence guarantee. Missing score, unseen source
stratum, missing/partial source labels, or sparse source labels reduce
`target_support.coverage`; the full `reweighted_target_point_risk` is then
`null`, not zero or a renormalized all-target estimate. The separate
`supported_target_subset_point_risk` is normalized **only** over supported
target rows. Counts in `shortfalls` are disjoint and sum to unsupported target
count. Source strata absent from the target are not shortfalls.

`direct_target_error_rate` is the observed target errors / target observations
only if every target observation has a label (including those missing scores).
Partial target labels produce a labeled-subset error rate and label coverage,
not an all-target observed rate. With fully labeled source and target bins,
their descriptive error-rate gaps are reported separately. Histogram total
variation includes missing-score mass; even zero TVD does not establish
conditional-error invariance. Source monotonicity is only a check of observed
error rates in supported bins ordered by judgment strength, never proof of
monotonicity in the population. No confidence interval is computed.

All output is `avdr.score-shift/1`, `certified: false`,
`threshold_application: "none"`, and
`protocol.conditional_error_invariance: "not_established"`. Neither a complete
coverage flag nor a small point estimate implies risk control, calibration,
transfer, or a valid deployment/promotion decision.

## Authored illustrations, not Router measurements

| Synthetic scenario | Source observed risk | Reweighted point risk | Observed target risk | Histogram TVD |
|---|---:|---:|---:|---:|
| Mass shifts from 900 strong / 100 weak to 100 strong / 900 weak | 4.8% | 27.2% | Unlabeled | 0.8 |
| Same 900 strong / 100 weak histogram, but different conditional labels | 4.8% | 4.8% | 15.0% | 0.0 |

The first example assigns 2% strong-stratum and 30% weak-stratum source errors.
The second has the same score histogram but actual target error rates of 10%
and 60%. The 10.2 percentage-point gap between direct and reweighted risk in
that second example is a counterexample to automatic transfer claims, not a
claim about actual Router accuracy or an empirical result from the paper.

`score_shift` is intentionally offline and diagnostic-only; collect independent
target correctness labels and review any changes in support, calibration,
policy, cohort or conditional error before making a deployment decision.
