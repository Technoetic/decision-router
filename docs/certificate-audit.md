# Offline joint certificate audit

`certificate_audit` is an opt-in companion to `certify --max-escalation`.
It checks the two fixed-sequence risk statements against the supplied rows
and an independently supplied expected plan, reconstructs both walks using
locked `spec.py` integer primitives, and compares the selected threshold,
counts, stop witnesses and allocation. It does not run the floating search,
call a provider, write settings or apply a threshold. The existing `certify
--check` remains an error-risk-only arithmetic check.

## Example (synthetic, not evidence of a deployed model)

Create a local `rows.json` with 100 `[0.995, true]` rows and save an expected
risk plan **before** inspecting labels. For this illustration, use:

```text
{"alpha":"0.1","delta":"0.1","max_escalation":"0.2","planned_runs":1,"grid":[0.99,0.9,0.81,0.72,0.63,0.54],"model":null}
```

These JSON data files are not Router settings. The plan grid must exactly match the issuer's grid. The example uses the
same arguments as the following commands (in the repository directory):

```sh
python -B -m decision_router.certify rows.json --alpha 0.1 --delta 0.1 --max-escalation 0.2 --top 0.99 --bottom 0.54 --step 0.09 > report.json
python -B -m decision_router.certificate_audit rows.json plan.json --bind report.json > receipt.json
python -B -m decision_router.certificate_audit rows.json plan.json --check receipt.json
```

Use a UTF-8 file on Windows (PowerShell versions may write UTF-16 when
redirecting). The input format is the same as `certify`, plus a separate
plan. Rates are plain decimal strings exactly representable by the original
issuer's float-to-decimal convention; planned runs is an integer 1–10,000.
Grid and row limits come from the locked spec; files are limited to 4 MiB,
JSON duplicate keys and nonfinite numeric values rejected. Case order is
preserved. Numeric scores are normalized to the actual Python float semantics,
0 and 0.0 compare alike, and label booleans/0/1 are normalized. The digest binds
this semantic row representation, not original file bytes.

The model (`null` or a configured decision model name) and current resolved
question-template and calibration-profile digests are compared using the same
local protocol machinery as `certify`. No API key is emitted. The original
issuer's equal split, conservatively rounded as in `planned_delta`, must fit
`2 * planned_runs * split <= delta` by exact fractions. The claim contains the
complete error and escalation stop witnesses and ordered intersection. A
report's nested certificate and relevant exact outer fields must match; the
receipt deliberately does not attest approximate displayed upper bounds,
`apply`, prose, or other report fields. A new receipt is issued only for a
positive joint result that matches. Exit 0: exact scoped checks hold; 1: no
joint certificate or mismatch; 2: invalid input. Read `scope` instead of
interpreting exit 0 as unconditional validation. `walks` counts the independently
passing steps of each risk and their intersection; `scope.spec_identity`,
`scope.protocol_identity` and (during recheck) `scope.evidence_fields` make
identity mismatches inspectable without printing the supplied input data.

`--bind` establishes which inputs were checked **now**, not which rows the
original issuer saw. Two unrelated sets with the same counts may both pass
arithmetic; a receipt already bound to one set will not match the other.
Protect the original receipt and plan separately; a digest is not a signature
or a trusted timestamp. Replacing a receipt and all corresponding inputs is
not detected by self-consistency checks. The verifier cannot see the provider
revision behind a mutable model alias. The recorded question-template digest
uses the existing placeholder questions, not the user’s actual label text.

## Optional sample separation

Pass `--case-manifest cases.json` to both bind and check. This is a single
local shared ID namespace, declared by the caller:

```text
{"namespace":"experiment-opaque-ids","fit_cases":["f1","f2"],"certification_cases":["c1","c2"]}
```

Use one stable opaque ID per case, in certification row order, and the
**entire** fit/refit set, including the validation suffix used to select
calibration. The certification list length must equal the number of rows;
IDs must be unique within each list. Missing manifest is `not_verified`;
intersecting IDs yield `mismatch` and exit 1. A disjoint supplied manifest
means only that its IDs do not overlap: the verifier cannot independently
establish the declared IDs identify those rows, that the fit list is complete,
that cases are independent or representative, that near-duplicate/group
leakage is absent, or that labels are right. For incomparable ID namespaces,
omit the manifest rather than manufacturing a common namespace. Only local
counts and digest are output, not raw IDs; use non-sensitive opaque IDs and
do not publish private receipts. The reported status is separate from
arithmetic and binding.

This is a finite exact arithmetic recheck, not Lean formal verification or
a proof of statistical assumptions. It says nothing about host tool execution,
actual escalation due to other routing policy, live accuracy or cost. The
original statistical conditions and frozen plan still matter.
