# ATS

Hiring bias-detection **demonstration** for ≡TACK. It shows domain-independent governance ideas on applicant-tracking decisions. It is not a compliance tool, not legal advice, and not on the orchestrator path (observe-perceive's) or any other decision path.

Status: demo. Flat Python modules, not a package. Last checked 2026-12-09 on `main` at `63c0402` (after PRs #31, the long-function split, #32, the hiring decision auditor wired into `ATS.apply_to_job`, and #33, the 0.04 homogeneity threshold). Commits after `63c0402` up to `9b9b5f3` changed only `README.md` and `benchmarks/README.md`. This repo's history was rewritten after the 2026-11-15 review, which used commit `770aab9` (its twin is `bfcd03b`). License: Apache-2.0 (`LICENSE`).

Contents: [Role](#role-within-tack), [Scope](#scope-and-exclusions), [Capabilities](#core-implemented-capabilities), [Domain warning](#domain-warning-automated-decisions), [Architecture](#architecture), [Interfaces](#interfaces), [Security](#security-and-trust), [Install](#install-and-quick-start), [Testing](#testing-and-verification), [Limitations](#known-limitations-and-outstanding-work), [Documentation](#documentation).

## Role Within ≡TACK

- **What it is.** A specialized inlet and domain demo: governance ideas (bias auditing, hash-chained audit trail, policy kernel) shown on hiring decisions.
- **What it owns.** Its own bias measurements (geographic, employment-volatility, name-proxy, remote-work gaps), its own audit trail, and a trimmed in-tree copy of a policy kernel (`gov4_kernel.py`; four parts were left out, see Known limitations).
- **What it contributes.** A worked example of the same governance ideas in a second domain. Parallel in concept to `interconnected_delta` fairness. No import in either direction.
- **What it does not own.** Enforcement, authorization, authentication, or any real hiring decision. HALT does not pause a real ATS. It does not share a ledger with sentinel_os.
- **Benchmark.** `benchmarks/README.md` (the WorstATS benchmark) runs the existing detectors against frozen synthetic data; see Security and trust for what that does and does not show.
- **Depends on.** numpy, scipy, scikit-learn. Optionally CNS v5.0.0 (`requirements-cns.txt`) for the binding connector only.
- **Depended on by.** UNKNOWN. No consumer was found or inspected.
- **Verified versus declared.** The CNS connector is optional and tested in CI with CNS installed; nothing else here imports CNS (`test_ats_cns_independence.py` checks this with CNS blocked). The ≡TACK `STACK.md` names observe-perceive as a hub; no import links them (INSPECTED). Slack and PagerDuty are named as operational endpoints in `ats_seam_inventory.md` with no local implementation. There is no message-bus integration.
- **Governance and control design.** None of its output is authoritative. The connector only binds a finding to a CNS verdict issued elsewhere. It maps no ATS finding to a CNS outcome and invents no verdict semantics.

## Scope and exclusions

Does not sit inside Greenhouse, Lever or Workday. Does not produce court-admissible work product (`LegalEvidencePackager` emits JSON). Does not implement the four-fifths (80%) rule: a search of the code found no such ratio (INSPECTED 2026-11-15). Makes no claim of EEOC, NYC Local Law 144 or any other legal compliance.

## Core implemented capabilities

IMPLEMENTED (tests passed in GitHub CI run 48407303890 at `9b9b5f3`, 2026-12-09; no test imports `ats_embeddings.py`, so that row is not exercised by them; this is not an audit of correctness):

| File | Role |
|---|---|
| `ats_counter_system.py` | Batch audit: geographic, employment-volatility, name-proxy; falsified-audit catches |
| `ats_governor_fixed.py` | Streaming governor (significance-tested), `CryptoAuditTrail`, demo `ATS` class; every application goes through the kernel bridge |
| `ats_statistics.py` | chi-squared and Fisher exact tests |
| `ats_embeddings.py` | TF-IDF default; abstract `embed` raises `NotImplementedError` |
| `ats_governance_kernel_bridge.py` | Called by `ATS.apply_to_job` for every application: forensic policies, hash-chained ledger entry, WAL record |
| `gov4_kernel.py` | Trimmed in-tree EventStore and PolicyVM; `Verdict` is ALLOW, THROTTLE, ISOLATE or HALT |
| `ats_gsa_core.py` | Scoring core; thresholds `approve_threshold=0.75`, `reject_floor=0.20` |
| `ats_hiring_decision_auditor.py` | Batch audit over four surfaces (scoring, validation, near-threshold decisions, the system's own audit report). Reuses `ats_counter_system` and `ats_statistics`; adds a near-threshold check (threat model AP-8) and two report checks. Wired into the demo `ATS.apply_to_job` at each streaming-monitor batch boundary; it writes a non-authoritative `HIRING_AUDIT_BATCH` event to the audit trail. `records_from_saved_ats` reads `ATS.save_json` output for after-the-fact runs |
| `ats_cns_connector.py` | Optional CNS binding (below) |

Name-proxy detection and `SafeguardVerifier.verify_independent_validation` did not carry into `ats_governor_fixed.py`. See `ats_seam_inventory.md`.

## Domain warning: automated decisions

The demo code makes decisions about example candidates. `ats_governor_fixed.py` sets "APPROVED" or "REJECTED" from a keyword score (`keyword_score >= 20`), or "FLAG_REVIEW" (held for a person). `ats_gsa_core.py` returns a `HIRED`, `HUMAN_REVIEW` or `REJECTED` status. Do not point this at real applicants.

- **Governance kernel on every application (since 2026-12-01).** `ATS.apply_to_job` sends each application's signals to `ATSGovernorKernel`. Its forensic policies give a verdict, the decision is written to the kernel's hash-chained ledger, and a record goes to its write-ahead log (WAL). The verdict, its reason and the ledger hash are stored on the `DecisionRecord` and in the signed audit trail. The kernel can only hold an application for a person: an ISOLATE (or worse) verdict on an application that would have been approved becomes FLAG_REVIEW. It never rejects anyone, and THROTTLE changes nothing. EXECUTED 2026-12-01 (`test_ats_kernel_wiring.py`). On 2026-12-30 the geographic-anomaly policy was removed (owner decision): it never held anyone, but it labelled a far-away full match as an anomaly in the ledger on distance alone. Ledger entries written earlier keep that label.
- **Hiring decision auditor at each batch boundary (since 2026-12-02).** When the streaming monitor reaches a batch boundary (100 decisions or 300 seconds), `ATS.apply_to_job` runs `ats_hiring_decision_auditor` over the ATS's in-memory decision records and writes the result to the signed audit trail as `HIRING_AUDIT_BATCH` (or `HIRING_AUDIT_FAILED` if it raised). It is read-only and non-authoritative: nothing reads the event back, it changes no decision, score or kernel verdict, and it sends nothing to the governance kernel (`test_ats_hiring_audit_wiring.py` runs the same applications with it on and off and compares). A batch below `MIN_COHORT_N` per cohort is recorded as `NOT_JUDGED`, not as clean. The demo writes no self-reported audit summary, so that surface is recorded as not run unless an `audit_report_source` is given. The approved-pool homogeneity result is kept but labelled known-unreliable and not counted (see Limitations). Switch it off with `ATS(hiring_auditor=False)`.
- **Short, well-matched resumes are held.** The kernel's synthetic-alignment policy fires on keyword coverage of 80 percent or more, TF-IDF similarity of 0.5 or more and fewer than 80 words. A short honest resume that matches the posting meets all three, so it is held for review. This threshold was invented when the bridge was written, not measured.
- **Held applications are a third outcome.** FLAG_REVIEW is neither an approval nor a rejection. Every bias test leaves it out of the gap math and the approval-rate check leaves it out of both sides, until a person moves the candidate to a stage (`move_stage`). Before 2026-12-01 it counted as approved, so a wave of flags in one cohort could hide a real gap. EXECUTED 2026-12-01 (`test_ats_flag_review_outcome.py`).
- **Gap direction.** Bias findings size the rejection-rate gap as an absolute number (`rate_gap`), and each result also says which group was rejected more often (`disadvantaged`, and `higher_rejection_cohort` on the batch event). A significant gap is called a penalty, and its safeguard proposed, only when the tested group was the one rejected more. When the other group was, the finding is reported under a neutral name such as `remote_favoured_over_local`, with that other group's rejected candidates as the affected ones (EXECUTED 2026-11-20).
- **One significance test.** The streaming monitor used to raise WARN or CRITICAL at fixed 15, 20 and 30 percent gaps with no test and from 10 decisions. It now uses the same test as `DecisionFunctionAnalyzer` (chi-squared or Fisher's exact, alpha 0.05, at least 30 per cohort), so the two cannot disagree. Severity reports effect size (phi 0.3 or more is CRITICAL), not whether the gap is real. EXECUTED 2026-12-01 (`test_ats_monitor_significance.py`).
- **The report checks itself.** `LegalEvidencePackager.check_consistency` confirms the report's numbers agree with each other and with the stored test results (nothing dropped, altered or invented). A report that fails says so in its conclusion. Too-small cohorts are reported as insufficient data, not as "no bias". EXECUTED 2026-12-01 (`test_ats_report_consistency.py`).

## Architecture

```text
ATS.apply_to_job --> ats_governance_kernel_bridge.py --> gov4_kernel.py (trimmed in-tree copy of GOV4)
         \--(each monitor batch boundary)--> ats_hiring_decision_auditor.py --> audit trail event only
no link to sentinel_os, interconnected_delta, observe-perceive
```

Multiple independent hash chains start from different `GENESIS` values. They are recomputed locally. They are not a shared custody plane.

## Interfaces

- `BiasSignature{bias_type, affected_candidates, correlation_strength, hidden_factor, evidence_confidence, p_value}`; `CandidateSignals`; `NormalizedEvent`; audit events with `previous_hash`, `hash`, `hmac`.
- Consumed: nothing external by default.
- Public calls: `ATS(signing_key, scorer, log_file, wal_path, hiring_auditor, audit_report_source)` with `create_job`, `add_candidate`, `apply_to_job`, `move_stage`, `save_json` and `load_json`; `CryptoAuditTrail(signing_key, log_file)` and `verify_integrity`; `ATSGovernorProduction.run_full_audit` (all in `ats_governor_fixed.py`); `CounterATS.audit_adversarial_system` (`ats_counter_system.py`); `HiringDecisionAuditor.audit` and `records_from_saved_ats` (`ats_hiring_decision_auditor.py`); `ATSGovernorKernel.evaluate_candidate` (`ats_governance_kernel_bridge.py`); `cns_available`, `audit_content`, `audit_digest`, `audit_binds`, `evidence_content`, `evidence_digest` and `evidence_binds` (`ats_cns_connector.py`).

### Entry points and environment variables

Each of these modules has a `__main__` demo that runs on synthetic data (checked 2026-12-09, each exits 0): `python3 ats_counter_system.py` (batch audit), `python3 ats_governor_fixed.py` (streaming governor and the `ATS` demo), `ats_gsa_core.py`, `ats_governance_kernel_bridge.py`, `ats_statistics.py`, `ats_embeddings.py`. Nothing is installed as a command.

| Variable | Used by | Effect |
|---|---|---|
| `AUDIT_KEY` | `CryptoAuditTrail`, the `ats_governor_fixed.py` demo | HMAC signing key. Required unless `signing_key` is passed. The demo makes a random one for the run if it is unset. |
| `ATS_AUDIT_LOG_PATH` | `CryptoAuditTrail`, the demo | Audit log location. Required unless `log_file` is passed. The demo makes a private temporary directory if it is unset. |
| `ATS_WAL_PATH` | the kernel bridge, `ATS` | Write-ahead log location. Without it `ATS` uses `<audit log>.kernel-wal`. |
| `ATS_REQUIRE_CNS` | tests only | Set to `1` to fail, not skip, the CNS connector test when `cns` is missing. |

Legacy labels: names that say "Production" (the class `ATSGovernorProduction`, the `production_pipeline_audit` key, the "PRODUCTION ENFORCEMENT SUMMARY" banner the demo prints) are old labels. They do not mean the code is ready for production use; see the domain warning above.

### Optional CNS connection

ATS does not need CNS. Nothing imports it, no main requirements file lists it, and `test_ats_cns_independence.py` checks this with CNS blocked. `ats_cns_connector.py` is the one place that knows CNS exists, and it imports `cns.gate` only when a function that needs it is called. Install with `pip install -r requirements-cns.txt`. Without CNS those calls raise `CnsNotInstalled` and nothing else changes.

It binds the counter audit (`CounterATS.audit_adversarial_system`) and the evidence package (`ATSGovernorProduction.run_full_audit`). For each there is a `*_content` (deterministic), a `*_digest` (`cns.gate.subject_digest` of it) and an `*_binds(result, output)` that is true only for a `cns.gate.GateResult` issued against exactly that output. The content never holds applicant names, emails or resume text, and volatile fields are left out. Binding only: this is not a gate.

## Security and trust

- No default HMAC key, since commit `18cc2cb` (2026-11-16). `CryptoAuditTrail` (and so `ATS` and `ATSGovernorProduction`) raises `ValueError` unless a `signing_key` is passed or `AUDIT_KEY` is set, and refuses a blank key and the key this repo once published as its default. It also needs a log path (`log_file` or `ATS_AUDIT_LOG_PATH`); the bridge's write-ahead log needs `wal_path` or `ATS_WAL_PATH` and no longer defaults to a shared `/tmp` file. The `ATS` class takes `wal_path` too; with neither set it puts the WAL beside the audit log (`<audit log>.kernel-wal`), owner-only. EXECUTED 2026-11-19 for the key and log-path refusals. Before that commit the default key was used and the HMAC proved nothing.
- An HMAC with a shared key is integrity checking. It is not authentication of who wrote an entry.
- No threat model is established as tested against a real system. `ats_threat_model.md` exists; its claims are not verified here (UNKNOWN). `benchmarks/README.md` does run the existing detectors against synthetic data with patterns AP-1 to AP-9 planted from that model (some outcomes are recorded gaps); that shows a detector reacts to a planted pattern and supports no claim about a real system.

## Install and quick start

```
pip install -r requirements.txt pytest
python -m pytest -q
```

Optional embedding backends are in `requirements-optional.txt`. Demo audit: `python3 ats_counter_system.py`.

## Testing and verification

EXECUTED 2026-11-15 (Python 3.13): 123 passed, 1 skipped. The skip is the CNS connector test, because `cns` was not installed in this run. On 2026-11-19 at `18cc2cb` (Python 3.12, the same setup): 169 passed, 1 skipped; the new tests cover the audit key and the log locations. `python3 ats_counter_system.py` runs without a key, because that demo does not write an audit trail. EXECUTED 2026-12-01 on branch `ats-open-items-dec01` (Python 3.12): 200 passed, 1 skipped; with CNS v4.3.0 installed and `ATS_REQUIRE_CNS=1`: 276 passed; `ruff check .` clean; both demos run. EXECUTED 2026-12-02 on `main` at `035bab8` (Python 3.13) with CNS v4.4.0 installed and `ATS_REQUIRE_CNS=1`: 288 passed, 1 expected failure (the `SyntheticValidationBreaker` threshold, see Known limitations); `ruff check .` clean with the CI's pinned ruff 0.15.22; both demos run. GitHub CI passed all four jobs at that commit. The same day a ghost_tools 1.11.0 scan (tests and the gitleaks 8.21.2 secrets check run, mutation and kernel checks not run) found no committed secrets and nothing MAJOR or CRITICAL in the code; its ledger flagged one returned finding, `detect_correlated_rejection_patterns` in `ats_counter_system.py` over the long-function limit again (83 lines against 80) since 2026-11-20. The same day that function, `ATS.apply_to_job`, `ATSGovernorKernel.evaluate_candidate` and `StatisticalBiasDetector.test_cohort` were split into smaller helpers with no change in behavior; a rescan found no function over the limit, and a fixed-seed comparison of decisions, kernel verdicts, bias findings and test results before and after the split matched exactly. EXECUTED 2026-12-03 on `main` at `ce412ed` (Python 3.13) with CNS v4.4.0 installed and `ATS_REQUIRE_CNS=1`: 295 passed, no expected failures (the threshold test passes since #33); `ruff check .` clean; both demos run. GitHub CI passed all four jobs at that commit. A ghost_tools 1.11.0 scan the same day (tests and the gitleaks 8.21.2 secrets check run, mutation and kernel checks not run) found no committed secrets, nothing MAJOR or CRITICAL, no function over the long-function limit and no stale baseline entry; 18 minor and 3 informational findings stay visible, 11 are baselined with recorded reasons, and the ledger chain (25 runs) verified. EXECUTED 2026-12-09 on `main` at `63c0402` (Python 3.13): 322 passed with CNS v4.4.0 installed and `ATS_REQUIRE_CNS=1`; 246 passed, 1 skipped without CNS (the connector test); `test_ats_private_logs.py` can also skip its symlink-refusal tests on a platform without `O_NOFOLLOW` (it did not skip in these runs); `ruff check .` clean with ruff 0.15.22. CI (`.github/workflows/tests.yml`) runs pytest on 3.11 and 3.12, ruff as a lint gate, and a second job with CNS installed. `ats_counter_system.py` has tests in `test_ats_counter_system.py`; `PROVENANCE.md` says otherwise as of 2026-09-07 and is updated.

## Known limitations and outstanding work

- `CounterATS.audit_adversarial_system` always sets `system_recommendation` to `DISABLE_SYSTEM_AND_IMPLEMENT_SAFEGUARDS`, whatever it finds. EXECUTED 2026-12-02: 40 approved candidates with no bias gave `biases_detected_count: 0` and still that recommendation. With an empty decision list it stops with a division-by-zero error. Read the counts, not the recommendation.
- `_is_vowel_heavy` is a crude check (vowel ratio above 0.4).
- `SyntheticValidationBreaker` calls an approved pool homogeneous below a name vowel-ratio spread of 0.04. Until 2026-12-03 the threshold was 0.1, which flagged natural pools (ordinary varied names spread about 0.07 to 0.09); `test_ats_hiring_decision_auditor.py` now checks that a naturally varied pool is not flagged. The hiring audit still labels this result and does not count it, because it has not been shown reliable on real applicant pools.
- The near-threshold check in `ats_hiring_decision_auditor.py` compares two separate tests (near the threshold and away from it); it is not a formal interaction test, and near-threshold bands are often below `MIN_COHORT_N`, which gives INSUFFICIENT_DATA.
- `MIN_COHORT_N=30`; an older n=1 bug is documented in the seam inventory.
- Two PDF files with no recorded origin were removed from this repo, history included, after the 2026-11-15 review. `PROVENANCE.md` records the removal; `ats_seam_inventory.md` still lists them as components C14 and C15, as it found them.
- Six guides that claimed production readiness, EEOC-format evidence, legal admissibility and a four-fifths computation were withdrawn to the Graveyard repo on 2026-12-01 (owner decision): `ats_governor_package.md`, `ats_governor_integration_guide.md`, `ats_bias_decision_framework.md`, `ats_governor_operations_toolkit.md`, `ats_governance_kernel_bridge_reference.md`, `ats_red_team_analysis.md`. `ats_threat_model.md` stays and carries a status banner; nothing in this repo establishes legal admissibility or compliance.
- `gov4_kernel.py` is a trimmed copy of the GOV4 SSOT v4.0.0 kernel. Four parts were left out when it was copied: the FastAPI web gateway, the content validators, Fortress and the Reservoir.
- The streaming monitor tests each batch on its own over an overlapping window. Repeated testing raises the chance that one batch alerts by chance; no correction is applied across batches.
- The embedding scorer has only ever been run with a stand-in test backend. No real model has been run, so its matching quality is unmeasured.
- Not built (planned in the original audit, none implemented): an appeal process for rejected candidates, fairness targets, data-retention rules, k-anonymity, rollback of decisions, detection of AI-written resumes, and checking scores against how hires actually performed.
- Before any real candidate data or any customer use, two gates outside the code are required: review by employment counsel, and validation against real hiring decisions with known outcomes. Everything here has run on synthetic data only.
- Not commercially relevant as a product.

## Documentation

- Start at this README's capabilities table. `ats_seam_inventory.md` (observed versus documented versus no evidence) is a historical inventory; its own banner says its labels were not re-checked, and it still lists removed and withdrawn files.
- `ats_threat_model.md`
- `benchmarks/README.md`: the WorstATS benchmark, frozen synthetic data the detectors are tested against
- `PROVENANCE.md`, `STACK.md`, `NOTICE`

Maintainer: William N. King.
