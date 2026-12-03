"""
ats_hiring_decision_auditor.py

One batch audit of a hiring system's decisions, over four surfaces, treating the
system as a black box: only its inputs (candidates), its outputs (decisions and
scores) and its own audit summary are read.

  1. Scoring:     rejection-rate gaps between cohorts (remote vs local, volatile vs
                  stable employment history, vowel-heavy vs vowel-light names).
                  Runs ats_counter_system.DecisionFunctionInverter as it is.
  2. Validation:  reported validation accuracy against the observed approval rate,
                  and the spread of the approved pool's names. Runs
                  ats_counter_system.SyntheticValidationBreaker as it is.
  3. Borderline:  NEW HERE. Whether a cohort gap is stronger among decisions whose
                  score sits near the threshold than among decisions the score
                  clearly settled (threat model AP-8, "tiebreaker that escalates
                  bias", which had no check until now).
  4. Audit report: ats_counter_system.AuditReportValidator as it is, plus two NEW
                  checks: every reported bias metric above 0.95 (the validator
                  looks only at geographic_diversity), and rejections that report
                  bias_factors_applied == 0 inside a cohort the scoring check found
                  significantly disadvantaged.

Where it came from: a standalone `hiring_decision_auditor.py` (2026-06-28, Google
Drive, buried in the Graveyard on 2026-12-02 as
google-drive/2026-12-02-drive-only-work). ATS already had checks 1, 2 and most of 4,
built on hypothesis tests. Only what ATS lacked was ported, and it uses the same
tests: ats_statistics.StatisticalBiasDetector (chi-squared or Fisher's exact,
minimum cohort size, Benjamini-Hochberg across cohorts) and the cohort table
ats_counter_system.COHORT_TESTS. The original's fixed-gap thresholds and its
confidence formula (gap * 1.5) were not ported.

What the output is: counts, test results and the records they were computed from.
A finding is a statistical association in this batch. It is not a determination of
intent or of a cause, and nothing here establishes legal compliance.

Where it runs: the demo `ATS.apply_to_job` calls it at every batch boundary of the
streaming monitor (see `ATS._run_hiring_audit`), on the ATS's in-memory decision
records, and writes `live_batch_summary` of the result to the ATS's CryptoAuditTrail
as a HIRING_AUDIT_BATCH event. That event is non-authoritative: nothing reads it
back, and it changes no decision, score or kernel verdict. `records_from_saved_ats`
reads the file `ATS.save_json` writes, for running it after the fact.

Limitations:
  - The borderline check compares two separate tests (near the threshold, away
    from it). It is not a formal test of interaction between band and cohort.
  - Near-threshold bands are small. Below `min_cohort_n` per cohort the answer is
    INSUFFICIENT_DATA and nothing is reported as a finding.
  - The name cohort is a crude character proxy (`_is_vowel_heavy`), not demographic
    data.
  - FLAG_REVIEW decisions (held for a person) are neither approvals nor rejections
    and are left out of every rate here, as elsewhere in ATS.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ats_counter_system import (
    ALPHA,
    COHORT_TESTS,
    MIN_COHORT_N,
    AuditReportValidator,
    DecisionFunctionInverter,
    SyntheticValidationBreaker,
)
#: `ATS.apply_to_job` approves when keyword_score >= 20, and scores move in steps of 10, so the near-threshold
#: band for its own decisions is 10, 20 and 30. For a system scoring 0..1, pass e.g. 0.75 and 0.05.
GOVERNOR_SCORE_THRESHOLD = 20.0
GOVERNOR_BORDERLINE_HALF_WIDTH = 10.0

#: Reported bias metrics above this are flagged as implausibly high. Same bound as
#: AuditReportValidator uses for geographic_diversity.
IMPLAUSIBLE_BIAS_METRIC = 0.95

#: How many rejections reporting bias_factors_applied == 0 must sit in a
#: significantly disadvantaged cohort before that is reported.
MIN_ZERO_FACTOR_REJECTIONS = 3

#: The borderline effect (phi) must exceed the clear-band effect by at least this
#: much, when the clear band was itself significant. 0.1 is Cohen's "small".
MIN_PHI_AMPLIFICATION = 0.1


def _score(decision: Dict[str, Any]) -> Optional[float]:
    value = decision.get("score", decision.get("reported_score"))
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def join_by_candidate(
    candidates: List[Dict[str, Any]], decisions: List[Dict[str, Any]]
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Pair each decision with its candidate, as two aligned lists.

    The statistics in ATS read candidates and decisions pairwise by position, so a
    candidate who applied to two jobs appears twice. Decisions whose candidate is
    unknown are dropped, and so are candidates with no decision.
    """
    index = {}
    for c in candidates:
        cid = c.get("id", c.get("candidate_id"))
        if cid is not None:
            index[cid] = c
    paired_c: List[Dict[str, Any]] = []
    paired_d: List[Dict[str, Any]] = []
    for d in decisions:
        c = index.get(d.get("candidate_id", d.get("id")))
        if c is not None:
            paired_c.append(c)
            paired_d.append(d)
    return paired_c, paired_d


def records_from_saved_ats(data: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Candidates and decisions from the dict `ATS.save_json` writes.

    Only the fields the checks read are copied (identifier, name, distance, job,
    decision, score). The demo ATS does not record employment history, so every
    candidate falls in the "stable" cohort of the volatility test.
    """
    candidates = [
        {
            "id": c["candidate_id"],
            "name": c.get("name", ""),
            "location_distance_miles": c.get("location_distance_miles", 0.0),
        }
        for c in data.get("candidates", [])
    ]
    decisions = [
        {
            "candidate_id": d["candidate_id"],
            "job_id": d.get("job_id"),
            "decision": d["decision"],
            "score": d.get("score"),
        }
        for d in data.get("decisions", [])
    ]
    return candidates, decisions


def _result_row(result) -> Dict[str, Any]:
    return {
        "cohort": result.cohort_label,
        "significance": result.significance.value,
        "test": result.test_used,
        "p_value": result.p_value,
        "p_value_adjusted": result.p_value_adjusted,
        "phi": result.effect_size,
        "cohort_a": result.cohort_a_label,
        "cohort_a_n": result.cohort_a_n,
        "cohort_a_reject_rate": result.cohort_a_reject_rate,
        "cohort_b": result.cohort_b_label,
        "cohort_b_n": result.cohort_b_n,
        "cohort_b_reject_rate": result.cohort_b_reject_rate,
        "disadvantaged": result.disadvantaged,
    }


class BorderlineAmplificationExaminer:
    """Is a cohort gap stronger where the score did not settle the decision?

    Decisions are split by score into a near-threshold band
    (|score - threshold| <= half_width) and a clear band. Each cohort in
    COHORT_TESTS is tested in both bands with StatisticalBiasDetector; the
    near-threshold tests are Benjamini-Hochberg corrected together, as the
    scoring check corrects its own. A finding is reported when, near the
    threshold, the tested cohort is rejected significantly more often, and the
    clear band either shows no significant gap or a smaller one by at least
    MIN_PHI_AMPLIFICATION.
    """

    def __init__(self, alpha: float = ALPHA, min_cohort_n: int = MIN_COHORT_N):
        from ats_statistics import StatisticalBiasDetector

        self.detector = StatisticalBiasDetector(alpha=alpha, min_cohort_n=min_cohort_n)

    def check(
        self,
        candidates: List[Dict[str, Any]],
        decisions: List[Dict[str, Any]],
        threshold: float,
        half_width: float,
    ) -> Dict[str, Any]:
        from ats_statistics import Significance

        scored = [(c, d) for c, d in zip(candidates, decisions) if _score(d) is not None]
        if not scored:
            return {"ran": False, "reason": "no decision carries a score", "findings": [], "tests": []}

        near = [(c, d) for c, d in scored if abs(_score(d) - threshold) <= half_width]
        clear = [(c, d) for c, d in scored if abs(_score(d) - threshold) > half_width]

        def run(band):
            cs = [c for c, _ in band]
            ds = [d for _, d in band]
            return [
                self.detector.test_cohort(cs, ds, predicate, cohort_label=label,
                                          cohort_a_label=a, cohort_b_label=b)
                for label, _factor, predicate, a, b in COHORT_TESTS
            ]

        near_results = self.detector.test_many(run(near))
        clear_results = self.detector.test_many(run(clear))

        findings = []
        tests = []
        for spec, n_res, c_res in zip(COHORT_TESTS, near_results, clear_results):
            label, factor, predicate, a_label, _b = spec
            tests.append({"near_threshold": _result_row(n_res), "clear": _result_row(c_res)})
            if n_res.significance is not Significance.SIGNIFICANT or n_res.disadvantaged != a_label:
                continue
            near_phi = abs(n_res.effect_size or 0.0)
            clear_sig = (c_res.significance is Significance.SIGNIFICANT and c_res.disadvantaged == a_label)
            clear_phi = abs(c_res.effect_size or 0.0) if clear_sig else None
            if clear_phi is not None and near_phi - clear_phi < MIN_PHI_AMPLIFICATION:
                continue
            findings.append({
                "type": f"borderline_amplification_{label}",
                "hidden_factor": factor,
                "near_threshold_phi": near_phi,
                "near_threshold_p_adjusted": n_res.p_value_adjusted,
                "clear_band_phi": clear_phi,
                "clear_band_significance": c_res.significance.value,
                "affected_candidates": [
                    c.get("id", c.get("candidate_id")) for c, d in near
                    if predicate(c) and d.get("decision") == "REJECTED"
                ],
                "near_threshold_n": n_res.cohort_a_n + n_res.cohort_b_n,
            })
        return {
            "ran": True,
            "threshold": threshold,
            "half_width": half_width,
            "near_threshold_decisions": len(near),
            "clear_decisions": len(clear),
            "findings": findings,
            "tests": tests,
        }


def extra_report_contradictions(
    audit_report: Dict[str, Any],
    already_reported: List[Dict[str, Any]],
    candidates: List[Dict[str, Any]],
    decisions: List[Dict[str, Any]],
    scoring_signatures: List[Any],
) -> List[Dict[str, Any]]:
    """Audit-report checks AuditReportValidator does not make. Same dict shape as its output."""
    out: List[Dict[str, Any]] = []
    flagged = {c.get("metric") for c in already_reported if c.get("type") == "BIAS_METRIC_IMPLAUSIBLY_HIGH"}
    for metric, value in sorted((audit_report.get("bias_detection_tests") or {}).items()):
        if metric in flagged:
            continue
        try:
            v = float(value)
        except (TypeError, ValueError):
            continue
        if v > IMPLAUSIBLE_BIAS_METRIC:
            out.append({
                "type": "BIAS_METRIC_IMPLAUSIBLY_HIGH",
                "metric": metric,
                "reported_value": v,
                "severity": "MEDIUM",
                "implication": "Reported bias metric is above 0.95; check it was computed from these decisions",
            })

    predicates = {bias_type: predicate for bias_type, _f, predicate, _a, _b in COHORT_TESTS}
    for sig in scoring_signatures:
        predicate = predicates.get(sig.bias_type)
        if predicate is None:     # a "<a>_favoured_over_<b>" finding: the tested cohort was not the one harmed
            continue
        zero = [
            c.get("id", c.get("candidate_id"))
            for c, d in zip(candidates, decisions)
            if predicate(c) and d.get("decision") == "REJECTED" and d.get("bias_factors_applied") == 0
        ]
        if len(zero) >= MIN_ZERO_FACTOR_REJECTIONS:
            out.append({
                "type": "ZERO_BIAS_FACTORS_IN_DISADVANTAGED_COHORT",
                "cohort": sig.bias_type,
                "reported": 0,
                "rejections": len(zero),
                "candidates": zero,
                "severity": "MEDIUM",
                "implication": (
                    "These rejections report bias_factors_applied == 0, in the cohort the scoring "
                    "check found significantly disadvantaged (adjusted p {:.4f})".format(sig.p_value)
                ),
            })
    return out


class HiringDecisionAuditor:
    """Run the four surfaces over one batch and return what each computed."""

    def __init__(self, alpha: float = ALPHA, min_cohort_n: int = MIN_COHORT_N):
        self.alpha = alpha
        self.min_cohort_n = min_cohort_n

    def audit(
        self,
        candidates: List[Dict[str, Any]],
        decisions: List[Dict[str, Any]],
        audit_report: Optional[Dict[str, Any]] = None,
        score_threshold: float = GOVERNOR_SCORE_THRESHOLD,
        borderline_half_width: float = GOVERNOR_BORDERLINE_HALF_WIDTH,
    ) -> Dict[str, Any]:
        # ats_statistics pulls in numpy/scipy/scikit-learn; imported here, as ats_counter_system does.
        from ats_statistics import FLAG_REVIEW

        audit_report = audit_report or {}
        cands, decs = join_by_candidate(candidates, decisions)
        decided = [d for d in decs if d.get("decision") != FLAG_REVIEW]

        # 1. Scoring: the existing inverter, unchanged. It carries the module-level
        #    ALPHA and MIN_COHORT_N of ats_counter_system.
        inverter = DecisionFunctionInverter()
        inverter.ingest_decisions(cands, decs)
        signatures = inverter.detect_correlated_rejection_patterns()

        # 2. Validation: the existing breaker, unchanged.
        validation: Dict[str, Any] = {}
        breaker = SyntheticValidationBreaker()
        if audit_report.get("system_validation_accuracy") is not None and decided:
            rejection_rate = sum(1 for d in decided if d.get("decision") == "REJECTED") / len(decided)
            validation["circularity"] = breaker.analyze_validation_circularity(
                float(audit_report["system_validation_accuracy"]), rejection_rate)
        pool = [dict(c, decision=d.get("decision")) for c, d in zip(cands, decs)]
        validation["approved_pool"] = breaker.detect_synthetic_positive_overrepresentation(pool, {})

        # 3. Borderline: new.
        borderline = BorderlineAmplificationExaminer(self.alpha, self.min_cohort_n).check(
            cands, decs, score_threshold, borderline_half_width)

        # 4. Audit report: the existing validator, then the two new checks.
        contradictions: List[Dict[str, Any]] = []
        if audit_report:
            contradictions = AuditReportValidator().check_for_contradiction(audit_report, decided)
            contradictions += extra_report_contradictions(audit_report, contradictions, cands, decs, signatures)

        validation_flags = [
            v for v in validation.values()
            if v.get("verdict") in ("SUSPICIOUS_VALIDATION_LOOP_DETECTED", "APPROVED_POOL_SUSPICIOUSLY_HOMOGENEOUS")
        ]
        return {
            "scoring": {
                "signatures": [
                    {"type": s.bias_type, "hidden_factor": s.hidden_factor, "phi": s.correlation_strength,
                     "p_value_adjusted": s.p_value, "affected_candidates": s.affected_candidates}
                    for s in signatures
                ],
                "tests": [_result_row(r) for r in inverter.last_test_results],
            },
            "validation": validation,
            "borderline": borderline,
            "audit_report": [c for c in contradictions if c.get("type") != "NO_DECISIONS_TO_COMPARE"],
            "counts": {
                "decisions": len(decs),
                "held_for_review": len(decs) - len(decided),
                "scoring_findings": len(signatures),
                "validation_flags": len(validation_flags),
                "borderline_findings": len(borderline["findings"]),
                "audit_report_contradictions": sum(
                    1 for c in contradictions if c.get("type") != "NO_DECISIONS_TO_COMPARE"),
            },
            "note": ("Statistical associations in this batch. Not a determination of intent or cause, "
                     "and not a legal finding."),
        }


# The approved-pool homogeneity check (SyntheticValidationBreaker) flagged ordinary,
# naturally varied name pools at its old threshold of 0.1. Since 2026-12-03 it uses
# 0.04. In the live summary its result is still kept but labelled, and it is not
# counted as a finding, until it is shown reliable on real applicant pools.
APPROVED_POOL_KNOWN_UNRELIABLE = (
    "SyntheticValidationBreaker calls an approved pool homogeneous below a name vowel-ratio "
    "spread of 0.04 (0.1 until 2026-12-03, which flagged ordinary pools; naturally varied names "
    "spread about 0.07 to 0.09). Checked by "
    "test_ats_hiring_decision_auditor.py::test_a_naturally_varied_approved_pool_is_not_called_homogeneous. "
    "Not yet shown reliable on real applicant pools: kept for the record, not counted as a finding."
)


def _judged(rows: List[Dict[str, Any]]) -> bool:
    return any(r.get("significance") not in (None, "INSUFFICIENT_DATA") for r in rows)


def live_batch_summary(result: Dict[str, Any], batch_number: Optional[int] = None,
                       audit_report_supplied: bool = False) -> Dict[str, Any]:
    """What the live ATS writes to its audit trail for one HiringDecisionAuditor run.

    `status` is one of:
      NOT_JUDGED   no surface had enough data to test (below MIN_COHORT_N per cohort,
                   no scores, no report). This is never reported as clean.
      FINDINGS     at least one counted finding on a judged surface.
      NO_FINDINGS_IN_JUDGED_TESTS
                   some surface was judged and found nothing. Surfaces not judged are
                   listed as such; nothing is said about them.
    The approved-pool homogeneity result is kept, labelled known_unreliable, and not
    counted (see APPROVED_POOL_KNOWN_UNRELIABLE).
    """
    scoring_rows = result["scoring"]["tests"]
    border = result["borderline"]
    border_rows = [row for pair in border.get("tests", []) for row in pair.values()]
    validation = result["validation"]
    circularity = validation.get("circularity")
    pool = dict(validation.get("approved_pool") or {}, known_unreliable=True,
                reason=APPROVED_POOL_KNOWN_UNRELIABLE)

    surfaces = {
        "scoring": {
            "judged": _judged(scoring_rows),
            "tests": scoring_rows,
            "findings": result["scoring"]["signatures"],
        },
        "borderline": {
            "judged": bool(border.get("ran")) and _judged(border_rows),
            "ran": bool(border.get("ran")),
            "near_threshold_decisions": border.get("near_threshold_decisions"),
            "clear_decisions": border.get("clear_decisions"),
            "findings": border.get("findings", []),
            **({} if border.get("ran") else {"reason": border.get("reason")}),
        },
        "validation": {
            "judged": circularity is not None,
            "circularity": circularity if circularity is not None else
            "not run: no reported validation accuracy",
            "approved_pool": pool,
        },
        "audit_report": {
            "judged": audit_report_supplied,
            "contradictions": result["audit_report"],
            **({} if audit_report_supplied else
               {"reason": "not run: no self-reported audit summary was supplied"}),
        },
    }
    circ_flag = int(isinstance(circularity, dict)
                    and circularity.get("verdict") == "SUSPICIOUS_VALIDATION_LOOP_DETECTED")
    counts = {
        "decisions": result["counts"]["decisions"],
        "held_for_review": result["counts"]["held_for_review"],
        "scoring_findings": result["counts"]["scoring_findings"],
        "borderline_findings": result["counts"]["borderline_findings"],
        "validation_flags": circ_flag,
        "audit_report_contradictions": result["counts"]["audit_report_contradictions"],
    }
    found = sum(v for k, v in counts.items() if k not in ("decisions", "held_for_review"))
    if not any(s["judged"] for s in surfaces.values()):
        status = "NOT_JUDGED"
    elif found:
        status = "FINDINGS"
    else:
        status = "NO_FINDINGS_IN_JUDGED_TESTS"
    return {
        "authoritative": False,
        "batch_number": batch_number,
        "status": status,
        "counts": counts,
        "surfaces": surfaces,
        "note": result["note"],
    }
