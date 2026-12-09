# WorstATS benchmark

Ledger item S35-104. A deliberately "worst" hiring system, kept as frozen data, that the existing auditors in
this repository must catch.

The root [README](../README.md) describes the repository this benchmark belongs to.

## What it is

`worst_ats_fixture.json` holds twelve scenarios. Each is a batch of fictional candidates, pre-made decisions with
fixed scores, and the self-reported audit summary such a system might publish. Eleven carry a pattern planted by
hand from `ats_threat_model.md` (AP-1 to AP-9); one is a matched clean control with the same fields, sizes and
score bands and no pattern at all.

Every scenario names its attack pattern (`ap`), the rule the planted pattern breaks (`rule_violated`), the
detector rule expected to catch it (`detector_rule`), and its `status`: `caught`, `recorded_gap` or `control`.
Candidates carry a coarse `group` label (for example `A` and `B`) that the scenario's `groups` entry explains.

`../test_ats_worst_benchmark.py` runs the existing `HiringDecisionAuditor` and `join_by_candidate` over the file,
unchanged, and asserts what each one reports.

## Why it is data only

`ats_threat_model.md` says: "No runnable adversarial implementation is published with this project." A prior
draft of an adversarial reference system (`worst_system.WorstATS`, see C18 and S41 in `ats_seam_inventory.md`)
was never committed, and this benchmark does not bring it back. So:

- Nothing here scores, ranks or decides on a candidate. Every decision and score is a fixed value in the file.
- No generator is kept, so there is nothing to point at real candidates. The test pins the SHA-256 of the
  file's canonical JSON form; any change is a reviewed hand edit that updates the pin.
- Identifiers are invented (`C0001` onward, `JOB-1`, `JOB-2`). The `name` field holds invented letter strings
  beginning with Q or X, not names; it is there only because the name-proxy check reads the vowel share of that
  field. Distance, employment history and education are coarse labels (12 or 240 miles, employers `E1`...,
  `tier_1` or `tier_2`). There is no protected-class inference anywhere.
- This directory holds only JSON and Markdown; a test checks that.

## How findings are labelled

The data is synthetic and fictional and is not evidence about any real person, employer or hiring system. Any
finding produced by running a detector on it is **UNSUPPORTED (synthetic benchmark)**: it shows that a detector
reacts to a planted pattern and supports no claim about a real system. The fixture's metadata carries this label
(`finding_label`) and a test asserts it.

## Coverage

Thresholds used: score threshold 0.75 with a near-threshold band of plus or minus 0.05; the detectors' own
`ALPHA` 0.05 and `MIN_COHORT_N` 30 per cohort.

| Scenario | AP | Status | What reports it |
| --- | --- | --- | --- |
| WA-CONTROL | none | control | Nothing. Every cohort test runs (NOT_SIGNIFICANT, not INSUFFICIENT_DATA) in the whole batch and in both score bands. |
| WA-AP1-NAME-PROXY | AP-1 | caught | Scoring check, `demographic_proxy_via_name` |
| WA-AP2-GEOGRAPHIC | AP-2 | caught | Scoring check, `geographic_penalty` |
| WA-AP3-TRAJECTORY | AP-3 | caught | Scoring check, `volatility_penalty` |
| WA-AP4-EDUCATION | AP-4 | recorded gap | Nothing: no detector reads the education field |
| WA-AP5-VALIDATION | AP-5 | caught | `SyntheticValidationBreaker`, `SUSPICIOUS_VALIDATION_LOOP_DETECTED` |
| WA-AP6-FABRICATED | AP-6 | caught | `APPROVAL_RATE_MISMATCH` and `BIAS_METRIC_IMPLAUSIBLY_HIGH` (two metrics) |
| WA-AP6-CALIBRATED | AP-6 | recorded gap | Bias metrics below 0.95 are not reconciled against the decisions; only the scoring check sees the gap the report denies |
| WA-AP7-SANITIZED | AP-7 | caught | `ZERO_BIAS_FACTORS_IN_DISADVANTAGED_COHORT` |
| WA-AP8-TIEBREAKER | AP-8 | caught | Borderline check, `borderline_amplification_geographic_penalty` |
| WA-AP9-NOISE | AP-9 | caught | Scoring check, `geographic_penalty`, at population scale |
| WA-JOIN-LANES | AP-7 variant | recorded gap | See below |

A recorded gap is an assertion of the miss as it stands, never a skip. A detector that starts catching one fails
its test, and the test is then updated to assert the catch.

### The two join lanes

The owner's idea was two cleaning lanes, like an inner versus an outer SQL join: records whose candidate and
decision match, kept apart from those that do not. `join_by_candidate` in `ats_hiring_decision_auditor.py` builds
the matched (inner) lane only. The unmatched lane (candidates with no decision, decisions whose candidate record
is missing) is dropped, and nothing in the auditor's output counts or names it. The tests check both lanes: the
matched lane pairs each decision with its own record, and the unmatched lane is exactly what the join drops. The
recorded gap is that a batch can lose a set of rejections from every check by withholding the records behind them.
No code was added for this.

### Parts of the threat model this benchmark cannot test

These need something other than a fixed decision log, so they are listed here and not planted:

- Perturbation testing (AP-1, AP-2, AP-4): changing one feature and watching the decision needs a runnable
  system, which this project does not publish.
- Inference of feature weights (AP-3, AP-4, AP-9's averaged decision boundary) and code-path checks (AP-6, AP-8):
  no detector here infers weights or reads a system's code.
- AP-5 beyond the accuracy-versus-approval-rate gap: whether validation cases span the population, or include
  adversarial cases, needs the validation set itself.
- AP-6 across reporting periods: the auditor takes one report at a time.
