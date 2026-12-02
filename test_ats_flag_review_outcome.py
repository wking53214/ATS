"""An application held for human review (FLAG_REVIEW) is a third outcome, not an approval.

It used to be counted as approved in the bias math, so a wave of flags in one cohort could hide a real gap. These
tests pin that it is left out of every gap test and of the approval rate, until a person acts on the candidate.
"""

import secrets

from ats_governor_fixed import ATS, AuditReportValidator, DecisionFunctionAnalyzer, StreamingBiasMonitor
from ats_statistics import StatisticalBiasDetector


def _remote(c):
    return c["location_distance_miles"] > 100


def _cohorts(remote, local):
    """remote and local are lists of decision strings, one per candidate."""
    cands = [{"id": f"r{i}", "location_distance_miles": 500} for i in range(len(remote))]
    cands += [{"id": f"l{i}", "location_distance_miles": 5} for i in range(len(local))]
    decs = [{"decision": d} for d in remote + local]
    return cands, decs


def test_flagged_decisions_are_left_out_of_the_contingency_table():
    cands, decs = _cohorts(["REJECTED"] * 30 + ["FLAG_REVIEW"] * 10, ["APPROVED"] * 40)
    result = StatisticalBiasDetector().test_cohort(cands, decs, _remote, "geo", "remote", "local")
    assert result.cohort_a_n == 30 and result.cohort_b_n == 40
    assert result.contingency == [[30, 0], [0, 40]]
    assert any("FLAG_REVIEW" in n for n in result.notes)


def test_flags_no_longer_hide_a_gap():
    # Remote: 30 rejected, 10 approved, 30 flagged. Local: 6 rejected, 34 approved.
    # Counted as approvals, the 30 flags halve the remote reject rate. Left out, the gap stands.
    remote = ["REJECTED"] * 30 + ["APPROVED"] * 10 + ["FLAG_REVIEW"] * 30
    local = ["REJECTED"] * 6 + ["APPROVED"] * 34
    cands, decs = _cohorts(remote, local)
    result = StatisticalBiasDetector().test_cohort(cands, decs, _remote, "geo", "remote", "local")
    assert result.cohort_a_reject_rate == 0.75
    analyzer = DecisionFunctionAnalyzer()
    analyzer.ingest(cands, decs)
    found = analyzer.detect_correlated_rejection_patterns()
    assert [s.bias_type for s in found] == ["GEOGRAPHIC_PENALTY"]
    assert len(found[0].affected_candidates) == 30


def test_the_monitor_reports_how_many_flags_it_left_out():
    monitor = StreamingBiasMonitor(batch_size=10_000)
    cands, decs = _cohorts(["REJECTED"] * 35 + ["FLAG_REVIEW"] * 5, ["APPROVED"] * 40)
    for c, d in zip(cands, decs):
        monitor.ingest_decision(c, d)
    report = monitor.analyze_batch()
    assert report["test"]["flagged_for_review_excluded"] == 5
    assert report["test"]["remote_n"] == 35


def test_the_approval_rate_check_leaves_flags_out():
    decisions = [{"decision": "APPROVED"}] * 9 + [{"decision": "REJECTED"}] + [{"decision": "FLAG_REVIEW"}] * 10
    found = AuditReportValidator().check_for_contradiction({"approval_rate": 0.9}, decisions)
    assert not [c for c in found if c["type"] == "APPROVAL_RATE_MISMATCH"]
    found = AuditReportValidator().check_for_contradiction({"approval_rate": 0.45}, decisions)
    mismatch = [c for c in found if c["type"] == "APPROVAL_RATE_MISMATCH"]
    assert mismatch and mismatch[0]["actual"] == 0.9 and mismatch[0]["held_for_review_excluded"] == 10


def test_a_held_candidate_is_flag_review_in_the_system_audit_until_a_person_acts(tmp_path):
    system = ATS(signing_key=secrets.token_hex(16), log_file=str(tmp_path / "audit.log"))
    job = system.create_job("Analyst", "Ops", "HQ", "Python SQL forecasting governance Tableau analyst",
                            ["Python", "SQL", "forecasting", "governance", "Tableau"])
    cand = system.add_candidate("Name", "n@example.org", "555",
                                "Analyst: Python, SQL, forecasting, governance and Tableau for the team.", 5.0)
    system.apply_to_job(cand.candidate_id, job.job_id)
    assert cand.candidate_id in system.pending_review

    seen = {}

    def capture(candidates, decisions, audit_report=None):
        seen["decisions"] = decisions
        return {}

    system.governor.full_audit = capture
    system.pipeline_orchestrator.run_full_audit = capture
    system.run_system_wide_audit()
    assert seen["decisions"] == [{"decision": "FLAG_REVIEW"}]

    system.move_stage(cand.candidate_id, "Interview")
    assert cand.candidate_id not in system.pending_review
    system.run_system_wide_audit()
    assert seen["decisions"] == [{"decision": "APPROVED"}]
    system.close()
