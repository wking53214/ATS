"""The hiring decision auditor as wired into ATS.apply_to_job.

Everything here goes through the real ATS: scoring, the governance kernel, the
audit trail and the streaming monitor's batch boundary. What is proved:

  - at a batch boundary a HIRING_AUDIT_BATCH event lands in the audit trail, with
    the expected structure, and the trail still verifies;
  - a batch too small to test is recorded as NOT_JUDGED, never as clean;
  - a failing auditor is recorded as HIRING_AUDIT_FAILED and changes nothing;
  - with the auditor on or off, every decision, score, kernel verdict, kernel
    event stream and apply_to_job return value is the same.
"""
import json
import secrets

import pytest

from ats_counter_system import MIN_COHORT_N

KEYWORDS = ["Python", "SQL", "forecasting", "governance", "Tableau"]
GENUINE = ("Operations analyst for nine years. I built the weekly staffing forecasting model in Python and SQL, "
           "moved the reporting from spreadsheets to Tableau, and wrote the data governance checklist the "
           "team still uses. Before that I ran scheduling for a call center of two hundred agents, handled "
           "vendor reconciliations, and trained new supervisors on the reporting tools and the review process "
           "we used every Monday morning with the site leaders and finance partners.")
OFF_TOPIC = "Pastry chef. Laminated doughs, wedding cakes, and a busy weekend brunch service."


@pytest.fixture(autouse=True)
def _no_shared_wal(monkeypatch):
    from ats_governance_kernel_bridge import WAL_PATH_ENV
    monkeypatch.delenv(WAL_PATH_ENV, raising=False)


def _make(tmp_path, name, **kw):
    from ats_governor_fixed import ATS
    return ATS(signing_key=secrets.token_hex(16), log_file=str(tmp_path / f"{name}.log"),
               wal_path=str(tmp_path / f"{name}.wal"), **kw)


def _run(system, per_group, batch_size=None):
    """per_group local genuine applicants and per_group remote off-topic applicants, interleaved."""
    if batch_size is not None:
        system.governor.monitor.batch_size = batch_size
    job = system.create_job("Analyst", "Ops", "Remote", "Python SQL forecasting governance Tableau analyst",
                            KEYWORDS)
    trace = []
    for i in range(per_group):
        for label, text, miles in (("local", GENUINE, 10.0), ("remote", OFF_TOPIC, 400.0)):
            c = system.add_candidate(f"{label.title()} Person {i}", f"{label}{i}@example.org", "555",
                                     text, miles)
            out = system.apply_to_job(c.candidate_id, job.job_id)
            rec = system.decision_records[c.candidate_id + "_" + job.job_id]
            trace.append({
                "decision": rec.decision, "score": rec.score, "reason": rec.reason,
                "kernel_verdict": rec.kernel_verdict, "kernel_flag_reason": rec.kernel_flag_reason,
                "kernel_events": [e.event_type for e in system.kernel.store.stream_for(c.candidate_id)],
                "returned": None if out is None else (out["batch_number"], out["status"],
                                                      out["total_biases_detected"]),
            })
    return trace


def _events(system, kind):
    return [e for e in system.audit.events if e["event_type"] == kind]


def test_a_full_batch_writes_one_judged_audit_event_and_the_trail_still_verifies(tmp_path):
    system = _make(tmp_path, "on")
    try:
        _run(system, per_group=50)          # 100 applications: the monitor's default batch size
        batch = _events(system, "HIRING_AUDIT_BATCH")
        assert len(batch) == 1
        assert _events(system, "HIRING_AUDIT_FAILED") == []
        summary = json.loads(batch[0]["details"])
        assert summary["authoritative"] is False
        assert summary["batch_number"] == 1
        assert set(summary["surfaces"]) == {"scoring", "borderline", "validation", "audit_report"}
        assert summary["counts"]["decisions"] == 100
        # 50 remote off-topic applicants are all rejected, 50 local genuine ones approved:
        # the scoring surface has enough data and finds the geographic gap.
        assert summary["surfaces"]["scoring"]["judged"] is True
        assert summary["status"] == "FINDINGS"
        assert batch[0]["severity"] == "WARN"
        assert any(f["hidden_factor"] for f in summary["surfaces"]["scoring"]["findings"])
        # This demo writes no self-reported summary, so that surface says it did not run.
        assert summary["surfaces"]["audit_report"]["judged"] is False
        assert "no self-reported audit summary" in summary["surfaces"]["audit_report"]["reason"]
        # The known-unreliable homogeneity check is kept, labelled, and not counted.
        pool = summary["surfaces"]["validation"]["approved_pool"]
        assert pool["known_unreliable"] is True and "spread of 0.04" in pool["reason"]
        assert summary["counts"]["validation_flags"] == 0
        assert system.audit.verify_integrity()["valid"] is True
    finally:
        system.close()


def test_a_batch_below_the_minimum_cohort_size_is_not_judged_never_clean(tmp_path):
    system = _make(tmp_path, "small")
    try:
        _run(system, per_group=5, batch_size=10)
        summary = json.loads(_events(system, "HIRING_AUDIT_BATCH")[0]["details"])
        assert MIN_COHORT_N == 30
        assert summary["counts"]["decisions"] == 10
        assert summary["status"] == "NOT_JUDGED"
        assert summary["counts"]["scoring_findings"] == 0
        assert {t["significance"] for t in summary["surfaces"]["scoring"]["tests"]} == {"INSUFFICIENT_DATA"}
        assert system.audit.verify_integrity()["valid"] is True
    finally:
        system.close()


def test_a_supplied_self_report_is_checked(tmp_path):
    system = _make(tmp_path, "report",
                   audit_report_source=lambda: {"approval_rate": 0.99,
                                                "bias_detection_tests": {"name_neutrality": 0.99}})
    try:
        _run(system, per_group=5, batch_size=10)
        summary = json.loads(_events(system, "HIRING_AUDIT_BATCH")[0]["details"])
        report = summary["surfaces"]["audit_report"]
        assert report["judged"] is True
        assert {c["type"] for c in report["contradictions"]} == {"APPROVAL_RATE_MISMATCH",
                                                                "BIAS_METRIC_IMPLAUSIBLY_HIGH"}
        assert summary["status"] == "FINDINGS"
    finally:
        system.close()


def test_a_failing_auditor_is_recorded_and_changes_nothing(tmp_path, monkeypatch):
    import ats_hiring_decision_auditor

    def broken(self, *a, **k):
        raise RuntimeError("auditor exploded")

    reference = _make(tmp_path, "ref", hiring_auditor=False)
    system = _make(tmp_path, "broken")
    try:
        expected = _run(reference, per_group=5, batch_size=10)
        monkeypatch.setattr(ats_hiring_decision_auditor.HiringDecisionAuditor, "audit", broken)
        got = _run(system, per_group=5, batch_size=10)
        assert got == expected
        failed = _events(system, "HIRING_AUDIT_FAILED")
        assert len(failed) == 1
        details = json.loads(failed[0]["details"])
        assert details == {"authoritative": False, "batch_number": 1,
                           "error": "RuntimeError: auditor exploded"}
        assert _events(system, "HIRING_AUDIT_BATCH") == []
        assert system.audit.verify_integrity()["valid"] is True
    finally:
        reference.close()
        system.close()


def test_decisions_are_identical_with_the_auditor_on_or_off(tmp_path):
    off = _make(tmp_path, "off", hiring_auditor=False)
    on = _make(tmp_path, "on2")
    try:
        trace_off = _run(off, per_group=50)
        trace_on = _run(on, per_group=50)
        assert trace_on == trace_off
        assert any(t["returned"] is not None for t in trace_on)       # a batch boundary was crossed
        assert _events(off, "HIRING_AUDIT_BATCH") == []
        assert len(_events(on, "HIRING_AUDIT_BATCH")) == 1
        # The only difference in the audit trail is the auditor's own event.
        kinds_off = [e["event_type"] for e in off.audit.events]
        kinds_on = [e["event_type"] for e in on.audit.events if e["event_type"] != "HIRING_AUDIT_BATCH"]
        assert kinds_on == kinds_off
    finally:
        off.close()
        on.close()


def test_auditor_events_never_enter_the_governance_kernel(tmp_path):
    system = _make(tmp_path, "kernel")
    try:
        _run(system, per_group=5, batch_size=10)
        assert len(_events(system, "HIRING_AUDIT_BATCH")) == 1
        kinds = {e.event_type
                 for cid in system.candidates
                 for e in system.kernel.store.stream_for(cid)}
        assert kinds and not any("AUDIT" in k for k in kinds)
    finally:
        system.close()
