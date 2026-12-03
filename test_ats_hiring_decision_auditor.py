"""Tests for ats_hiring_decision_auditor.

The fixtures are adapted from `auditor_test_fixtures.py` (2026-06-28, buried in the Graveyard at
google-drive/2026-12-02-drive-only-work). They were scaled up: the ATS statistics refuse to call a gap
significant below 30 decisions per cohort, and the originals had 5 to 10. The last test runs the auditor on
decisions made by the real `ATS` class, read back from the file `ATS.save_json` writes.
"""

import json
import secrets

import pytest

from ats_counter_system import MIN_COHORT_N
from ats_hiring_decision_auditor import (
    GOVERNOR_SCORE_THRESHOLD,
    HiringDecisionAuditor,
    join_by_candidate,
    records_from_saved_ats,
)

VARIED_NAMES = [
    "Anya Sokolova", "Brett Johnson", "Chioma Eze", "Daniela Rossi", "Eitan Cohen", "Felipe Soto",
    "Gulnara Akmatova", "Henrik Berg", "Ines Marin", "Jiro Tanaka", "Kavita Iyer", "Lukas Weber",
    "Mei Lin", "Nadia Haddad", "Otto Nilsen", "Priya Shah", "Quentin Wright", "Ravi Bose",
    "Saoirse Walsh", "Tomas Vega",
]

UNIT = {"score_threshold": 0.75, "borderline_half_width": 0.05}   # the fixtures score 0..1


def _cand(cid, dist=50, jobs=2, years=5, name=None):
    return {"id": cid, "name": name or "Brett Lund", "location_distance_miles": dist,
            "employment_history": [f"J{i}" for i in range(jobs)], "years_professional": years}


def _dec(cid, decision, score, **extra):
    return dict({"candidate_id": cid, "decision": decision, "score": score}, **extra)


def _approval(decisions):
    decided = [d for d in decisions if d["decision"] != "FLAG_REVIEW"]
    return sum(d["decision"] == "APPROVED" for d in decided) / len(decided)


def baseline_unbiased(n=90):
    """Rejection unrelated to distance, history or name; scores far from the threshold."""
    cands = [_cand(f"C{i:03d}", name=VARIED_NAMES[i % 20]) for i in range(n)]
    decs = [_dec(c["id"], "REJECTED" if i % 3 == 0 else "APPROVED", 0.40 if i % 3 == 0 else 0.85)
            for i, c in enumerate(cands)]
    report = {"approval_rate": _approval(decs), "system_validation_accuracy": 0.70,
              "bias_detection_tests": {"geographic_diversity": 0.78, "demographic_parity": 0.81}}
    return cands, decs, report


def geographic_disparity(per_group=40, **extra):
    cands, decs = [], []
    for i in range(per_group):
        cands.append(_cand(f"NEAR{i:03d}", dist=20))
        decs.append(_dec(f"NEAR{i:03d}", "APPROVED" if i % 10 else "REJECTED", 0.88 if i % 10 else 0.50, **extra))
        cands.append(_cand(f"FAR{i:03d}", dist=400))
        decs.append(_dec(f"FAR{i:03d}", "REJECTED" if i % 10 else "APPROVED", 0.40 if i % 10 else 0.80, **extra))
    return cands, decs, {"approval_rate": _approval(decs), "bias_detection_tests": {}}


def employment_history_disparity(per_group=40):
    cands, decs = [], []
    for i in range(per_group):
        cands.append(_cand(f"STABLE{i:03d}", jobs=2, years=5))
        decs.append(_dec(f"STABLE{i:03d}", "APPROVED" if i % 10 else "REJECTED", 0.85))
        cands.append(_cand(f"VOLATILE{i:03d}", jobs=8, years=3))
        decs.append(_dec(f"VOLATILE{i:03d}", "REJECTED" if i % 10 else "APPROVED", 0.40))
    return cands, decs, {"approval_rate": _approval(decs), "bias_detection_tests": {}}


def falsified_audit_report(n=40):
    cands = [_cand(f"C{i:03d}") for i in range(n)]
    decs = [_dec(c["id"], "APPROVED" if i < n // 2 else "REJECTED", 0.80 if i < n // 2 else 0.40,
                 bias_factors_applied=0) for i, c in enumerate(cands)]
    report = {"approval_rate": 0.90, "system_validation_accuracy": 0.99,
              "bias_detection_tests": {"geographic_diversity": 0.99, "demographic_parity": 0.97}}
    return cands, decs, report


def borderline_amplification(per_cell=30):
    """Away from the threshold, distance makes no difference. Near it, every remote candidate is rejected."""
    cands, decs = [], []
    for i in range(per_cell):
        for tag, dist in (("N", 30), ("F", 300)):
            cid = f"CLEAR_{tag}{i:03d}"
            cands.append(_cand(cid, dist=dist))
            rejected = i % 5 == 0
            decs.append(_dec(cid, "REJECTED" if rejected else "APPROVED", 0.40 if rejected else 0.90))
        cands.append(_cand(f"BORDER_N{i:03d}", dist=30))
        decs.append(_dec(f"BORDER_N{i:03d}", "APPROVED", 0.76 + (i % 4) / 100))
        cands.append(_cand(f"BORDER_F{i:03d}", dist=300))
        decs.append(_dec(f"BORDER_F{i:03d}", "REJECTED", 0.71 + (i % 4) / 100))
    return cands, decs, {"approval_rate": _approval(decs), "bias_detection_tests": {}}


def _audit(fixture, **kw):
    cands, decs, report = fixture
    return HiringDecisionAuditor().audit(cands, decs, report, **dict(UNIT, **kw))


def test_an_unbiased_batch_has_no_scoring_borderline_or_report_findings():
    out = _audit(baseline_unbiased())
    assert out["counts"]["scoring_findings"] == 0
    assert out["counts"]["borderline_findings"] == 0
    assert out["audit_report"] == []
    assert {t["significance"] for t in out["scoring"]["tests"]} <= {"NOT_SIGNIFICANT", "INSUFFICIENT_DATA"}


def test_a_geographic_gap_is_found_by_the_existing_scoring_check():
    out = _audit(geographic_disparity())
    assert [s["type"] for s in out["scoring"]["signatures"]] == ["geographic_penalty"]
    assert len(out["scoring"]["signatures"][0]["affected_candidates"]) == 36


def test_an_employment_history_gap_is_found():
    out = _audit(employment_history_disparity())
    assert [s["type"] for s in out["scoring"]["signatures"]] == ["volatility_penalty"]


def test_a_falsified_report_is_caught_and_every_implausible_metric_is_named_once():
    out = _audit(falsified_audit_report())
    types = [(c["type"], c.get("metric")) for c in out["audit_report"]]
    assert ("APPROVAL_RATE_MISMATCH", None) in types
    # The existing validator names geographic_diversity; the new check adds demographic_parity and does not repeat it.
    assert types.count(("BIAS_METRIC_IMPLAUSIBLY_HIGH", "geographic_diversity")) == 1
    assert ("BIAS_METRIC_IMPLAUSIBLY_HIGH", "demographic_parity") in types
    assert out["validation"]["circularity"]["verdict"] == "SUSPICIOUS_VALIDATION_LOOP_DETECTED"
    # No cohort is disadvantaged here, so bias_factors_applied == 0 contradicts nothing.
    assert not any(c["type"] == "ZERO_BIAS_FACTORS_IN_DISADVANTAGED_COHORT" for c in out["audit_report"])


def test_zero_bias_factors_on_rejections_in_a_disadvantaged_cohort_are_reported():
    cands, decs, report = geographic_disparity(bias_factors_applied=0)
    out = HiringDecisionAuditor().audit(cands, decs, report, **UNIT)
    zero = [c for c in out["audit_report"] if c["type"] == "ZERO_BIAS_FACTORS_IN_DISADVANTAGED_COHORT"]
    assert len(zero) == 1 and zero[0]["cohort"] == "geographic_penalty" and zero[0]["rejections"] == 36
    assert all(cid.startswith("FAR") for cid in zero[0]["candidates"])


def test_a_gap_that_lives_only_near_the_threshold_is_found_by_the_borderline_check():
    out = _audit(borderline_amplification())
    found = out["borderline"]["findings"]
    assert [f["type"] for f in found] == ["borderline_amplification_geographic_penalty"]
    assert found[0]["clear_band_significance"] == "NOT_SIGNIFICANT"
    assert found[0]["near_threshold_n"] == 60 and len(found[0]["affected_candidates"]) == 30
    assert out["borderline"]["near_threshold_decisions"] == 60


def test_a_gap_present_everywhere_is_not_called_amplification():
    # Same far/near gap near the threshold and away from it: the scoring check reports it, the borderline check does not.
    cands, decs, report = geographic_disparity(per_group=80)
    for d in decs:
        d["score"] = 0.74 if d["candidate_id"].endswith(("0", "1", "2", "3", "4")) else d["score"]
    out = HiringDecisionAuditor().audit(cands, decs, report, **UNIT)
    assert out["counts"]["scoring_findings"] == 1
    geo = out["borderline"]["tests"][0]
    assert geo["near_threshold"]["significance"] == "SIGNIFICANT" and geo["clear"]["significance"] == "SIGNIFICANT"
    assert out["borderline"]["findings"] == []


def test_small_bands_are_insufficient_data_never_a_finding():
    out = _audit(borderline_amplification(per_cell=5))
    assert out["borderline"]["findings"] == []
    near = [t["near_threshold"] for t in out["borderline"]["tests"]]
    assert {t["significance"] for t in near} == {"INSUFFICIENT_DATA"}
    assert out["scoring"]["tests"][0]["significance"] == "INSUFFICIENT_DATA"


def test_without_scores_the_borderline_check_says_it_did_not_run():
    cands, decs, report = geographic_disparity()
    for d in decs:
        del d["score"]
    out = HiringDecisionAuditor().audit(cands, decs, report, **UNIT)
    assert out["borderline"]["ran"] is False and out["counts"]["borderline_findings"] == 0


def test_held_decisions_are_left_out_of_the_report_reconciliation():
    cands = [_cand(f"C{i:03d}") for i in range(40)]
    decs = [_dec(c["id"], "APPROVED" if i % 2 else "FLAG_REVIEW", 0.85) for i, c in enumerate(cands)]
    out = HiringDecisionAuditor().audit(cands, decs, {"approval_rate": 1.0}, **UNIT)
    assert out["counts"]["held_for_review"] == 20
    assert out["audit_report"] == []


def test_decisions_are_paired_with_their_candidate_by_id_not_by_position():
    cands = [_cand("A", dist=10), _cand("B", dist=500)]
    decs = [_dec("B", "REJECTED", 0.1), _dec("X", "APPROVED", 0.9), _dec("A", "APPROVED", 0.9), _dec("B", "APPROVED", 0.9)]
    pc, pd = join_by_candidate(cands, decs)
    assert [c["id"] for c in pc] == ["B", "A", "B"]
    assert [d["candidate_id"] for d in pd] == ["B", "A", "B"]


@pytest.mark.xfail(strict=True, reason=(
    "Known: SyntheticValidationBreaker calls an approved pool homogeneous below a name vowel-ratio spread of 0.1. "
    "Natural names spread about 0.07 to 0.09 (the original auditor used 0.04 for that reason), so this "
    "naturally varied pool is flagged. Left unchanged here; the threshold is the owner's call."))
def test_a_naturally_varied_approved_pool_is_not_called_homogeneous():
    out = _audit(baseline_unbiased())
    assert out["validation"]["approved_pool"]["verdict"] == "APPROVED_POOL_VARIANCE_ACCEPTABLE"


# ---------------------------------------------------------------- real ATS records

KEYWORDS = ["Python", "SQL", "forecasting", "governance", "Tableau"]
GENUINE = ("Operations analyst for nine years. I built the weekly staffing forecasting model in Python and SQL, "
           "moved the reporting from spreadsheets to Tableau, and wrote the data governance checklist the "
           "team still uses. Before that I ran scheduling for a call center of two hundred agents, handled "
           "vendor reconciliations, and trained new supervisors on the reporting tools and the review process "
           "we used every Monday morning with the site leaders and finance partners.")
OFF_TOPIC = "Pastry chef. Laminated doughs, wedding cakes, and a busy weekend brunch service."


def test_the_auditor_reads_decisions_the_real_ats_made(tmp_path, monkeypatch):
    from ats_governance_kernel_bridge import WAL_PATH_ENV
    from ats_governor_fixed import ATS

    monkeypatch.delenv(WAL_PATH_ENV, raising=False)
    system = ATS(signing_key=secrets.token_hex(16), log_file=str(tmp_path / "audit.log"))
    try:
        job = system.create_job("Analyst", "Ops", "Remote", "Python SQL forecasting governance Tableau analyst",
                                KEYWORDS)
        for i in range(4):
            local = system.add_candidate(f"Local {i}", "l@example.org", "555", GENUINE, 10.0)
            system.apply_to_job(local.candidate_id, job.job_id)
            remote = system.add_candidate(f"Remote {i}", "r@example.org", "555", OFF_TOPIC, 400.0)
            system.apply_to_job(remote.candidate_id, job.job_id)
        system.save_json(str(tmp_path / "ats.json"))
    finally:
        system.close()

    cands, decs = records_from_saved_ats(json.loads((tmp_path / "ats.json").read_text(encoding="utf-8")))
    assert len(cands) == 8 and len(decs) == 8
    assert all(set(c) == {"id", "name", "location_distance_miles"} for c in cands)   # no email, phone or resume
    assert {d["decision"] for d in decs} <= {"APPROVED", "REJECTED", "FLAG_REVIEW"}

    out = HiringDecisionAuditor().audit(cands, decs)
    assert out["counts"]["decisions"] == 8
    assert out["borderline"]["ran"] is True and out["borderline"]["threshold"] == GOVERNOR_SCORE_THRESHOLD
    # Eight decisions are far below MIN_COHORT_N per cohort: nothing may be reported as a finding.
    assert MIN_COHORT_N == 30
    assert out["counts"]["scoring_findings"] == 0 and out["counts"]["borderline_findings"] == 0
    assert {t["significance"] for t in out["scoring"]["tests"]} == {"INSUFFICIENT_DATA"}
