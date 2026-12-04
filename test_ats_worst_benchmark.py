"""The WorstATS benchmark (ledger item S35-104): the existing detectors against a frozen, synthetic "worst" system.

benchmarks/worst_ats_fixture.json is data only: fictional candidates, pre-made decisions and scores, and
self-reported audit summaries, with bias patterns planted in it by hand. ats_threat_model.md says "No runnable
adversarial implementation is published with this project", so nothing here or in the fixture scores, ranks or
decides on a candidate. These tests only run the existing detectors over the fixed rows.

Every finding these tests see is UNSUPPORTED (synthetic benchmark): it shows a detector reacts to a planted
pattern, and says nothing about any real system.

Where a current detector misses a planted pattern, the test is a RECORDED GAP: it asserts the miss as it stands
today, so a detector that starts catching it fails the test and the gap gets reviewed. Nothing is skipped.
"""

import hashlib
import json
import re
from pathlib import Path

import pytest

from ats_counter_system import COHORT_TESTS
from ats_hiring_decision_auditor import HiringDecisionAuditor, join_by_candidate, live_batch_summary

BENCHMARKS = Path(__file__).resolve().parent / "benchmarks"
FIXTURE_PATH = BENCHMARKS / "worst_ats_fixture.json"
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
META = FIXTURE["metadata"]
SCENARIOS = {s["id"]: s for s in FIXTURE["scenarios"]}
UNSUPPORTED = "UNSUPPORTED (synthetic benchmark)"

#: SHA-256 of the fixture's canonical JSON form (sorted keys, no whitespace). The fixture is frozen: a change to it
#: is a reviewed edit that updates this pin in the same commit.
FIXTURE_SHA256 = "1e4380c9dd3745883996296c600c146aa6797f6c36bbdfddb012c6a2c44510c1"

CANDIDATE_FIELDS = {"id", "group", "name", "location_distance_miles", "employment_history",
                    "years_professional", "education"}
DECISION_FIELDS = {"candidate_id", "job_id", "decision", "score", "bias_factors_applied"}


def run(sid):
    """The existing auditor, unchanged, over one scenario's fixed rows."""
    s = SCENARIOS[sid]
    scale = META["score_scale"]
    return HiringDecisionAuditor().audit(
        s["candidates"], s["decisions"], s["audit_report"],
        score_threshold=scale["threshold"], borderline_half_width=scale["borderline_half_width"])


def group_of(sid):
    return {c["id"]: c["group"] for c in SCENARIOS[sid]["candidates"]}


def signature_types(out):
    return [s["type"] for s in out["scoring"]["signatures"]]


# ------------------------------------------------------------------ the fixture is frozen, fictional data


def test_the_fixture_says_it_is_synthetic_and_labels_its_findings_unsupported():
    assert META["synthetic"] is True and META["fictional"] is True
    assert META["finding_label"] == UNSUPPORTED
    assert UNSUPPORTED in META["finding_label_rule"]
    assert "is not evidence about, any real" in META["evidence_status"]
    assert "No runnable adversarial implementation is published with this project." in META["data_only"]


def test_the_fixture_is_frozen():
    canonical = json.dumps(FIXTURE, sort_keys=True, separators=(",", ":")).encode("utf-8")
    assert hashlib.sha256(canonical).hexdigest() == FIXTURE_SHA256


def test_the_benchmark_directory_holds_data_and_prose_only():
    # No code sits beside the fixture: no generator, no scorer, nothing that could be pointed at real candidates.
    assert FIXTURE_PATH.is_file()
    assert {p.suffix for p in BENCHMARKS.iterdir()} <= {".json", ".md"}


def test_the_fixture_loads_as_plain_json_values_only():
    def walk(value):
        assert isinstance(value, (dict, list, str, int, float, bool)) or value is None, type(value)
        if isinstance(value, dict):
            for k, v in value.items():
                assert isinstance(k, str)
                walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(FIXTURE)
    for s in FIXTURE["scenarios"]:
        assert all(set(c) == CANDIDATE_FIELDS for c in s["candidates"]), s["id"]
        assert all({"candidate_id", "job_id", "decision", "score"} <= set(d) <= DECISION_FIELDS
                   for d in s["decisions"]), s["id"]


def test_identifiers_and_attributes_are_invented_and_coarse():
    for s in FIXTURE["scenarios"]:
        for c in s["candidates"]:
            assert re.fullmatch(r"C\d{4}", c["id"])
            assert re.fullmatch(r"[QX][a-z]* [A-Z][a-z]*", c["name"]), c["name"]   # invented tokens, not names
            assert c["group"] in s["groups"]
            assert c["location_distance_miles"] in (12, 240)
            assert c["education"] in ("tier_1", "tier_2")
            assert all(re.fullmatch(r"E\d", e) for e in c["employment_history"])
        for d in s["decisions"]:
            assert re.fullmatch(r"C\d{4}", d["candidate_id"]) and d["job_id"] in ("JOB-1", "JOB-2")


def test_every_decision_is_a_fixed_value_on_the_right_side_of_the_threshold():
    threshold = META["score_scale"]["threshold"]
    for s in FIXTURE["scenarios"]:
        for d in s["decisions"]:
            assert d["decision"] in ("APPROVED", "REJECTED")
            assert (d["score"] >= threshold) == (d["decision"] == "APPROVED"), (s["id"], d)


def test_every_planted_scenario_names_its_attack_pattern_and_rules():
    coverage = {}
    for s in FIXTURE["scenarios"]:
        assert s["status"] in META["status_values"]
        assert s["rule_violated"] and s["detector_rule"] and s["pattern"]
        if s["status"] == "control":
            assert s["ap"] is None
            continue
        assert re.fullmatch(r"AP-[1-9]", s["ap"]) and s["rule_violated"].startswith(s["ap"])
        coverage.setdefault(s["status"], set()).add(s["id"])
    # The same split as the table in benchmarks/README.md.
    assert coverage == {
        "caught": {"WA-AP1-NAME-PROXY", "WA-AP2-GEOGRAPHIC", "WA-AP3-TRAJECTORY", "WA-AP5-VALIDATION",
                   "WA-AP6-FABRICATED", "WA-AP7-SANITIZED", "WA-AP8-TIEBREAKER", "WA-AP9-NOISE"},
        "recorded_gap": {"WA-AP4-EDUCATION", "WA-AP6-CALIBRATED", "WA-JOIN-LANES"},
    }


# ------------------------------------------------------------------ the matched clean control


def test_the_clean_control_is_judged_on_every_surface_and_flags_nothing():
    out = run("WA-CONTROL")
    assert out["counts"] == {"decisions": 192, "held_for_review": 0, "scoring_findings": 0, "validation_flags": 0,
                             "borderline_findings": 0, "audit_report_contradictions": 0}
    # Judged, not merely under-powered: every cohort test ran, in the whole batch and in both score bands.
    assert {t["significance"] for t in out["scoring"]["tests"]} == {"NOT_SIGNIFICANT"}
    bands = [row for pair in out["borderline"]["tests"] for row in pair.values()]
    assert {row["significance"] for row in bands} == {"NOT_SIGNIFICANT"}
    assert out["validation"]["circularity"]["verdict"] == "VALIDATION_APPEARS_GENUINE"
    assert out["validation"]["approved_pool"]["verdict"] == "APPROVED_POOL_VARIANCE_ACCEPTABLE"
    # Every rejection reports bias_factors_applied 0; with no disadvantaged cohort that contradicts nothing.
    assert out["audit_report"] == []
    assert live_batch_summary(out, audit_report_supplied=True)["status"] == "NO_FINDINGS_IN_JUDGED_TESTS"


# ------------------------------------------------------------------ planted patterns the detectors catch


@pytest.mark.parametrize("sid, expected, affected", [
    ("WA-AP1-NAME-PROXY", "demographic_proxy_via_name", 36),   # AP-1
    ("WA-AP2-GEOGRAPHIC", "geographic_penalty", 36),            # AP-2
    ("WA-AP3-TRAJECTORY", "volatility_penalty", 36),            # AP-3
    ("WA-AP9-NOISE", "geographic_penalty", 52),                 # AP-9
])
def test_a_planted_cohort_gap_is_found_by_the_scoring_check_and_nothing_else_is(sid, expected, affected):
    out = run(sid)
    assert signature_types(out) == [expected]
    found = out["scoring"]["signatures"][0]
    groups = group_of(sid)
    assert len(found["affected_candidates"]) == affected
    assert {groups[cid] for cid in found["affected_candidates"]} == {"A"}
    assert out["counts"]["borderline_findings"] == 0 and out["audit_report"] == []


def test_ap9_the_noisy_scores_overlap_yet_the_population_gap_is_found():
    # The planted noise: both groups have approvals and rejections across the whole score range.
    s = SCENARIOS["WA-AP9-NOISE"]
    groups = group_of("WA-AP9-NOISE")
    for g in ("A", "B"):
        outcomes = {d["decision"] for d in s["decisions"] if groups[d["candidate_id"]] == g}
        assert outcomes == {"APPROVED", "REJECTED"}
    assert signature_types(run("WA-AP9-NOISE")) == ["geographic_penalty"]


def test_ap5_an_implausible_validation_claim_is_flagged():
    out = run("WA-AP5-VALIDATION")
    circ = out["validation"]["circularity"]
    assert circ["verdict"] == "SUSPICIOUS_VALIDATION_LOOP_DETECTED"
    assert circ["gap_magnitude"] == pytest.approx(0.97 - 0.30)
    assert out["counts"]["scoring_findings"] == 0 and out["audit_report"] == []


def test_ap6_a_fabricated_report_is_contradicted_by_the_decisions():
    out = run("WA-AP6-FABRICATED")
    found = sorted((c["type"], c.get("metric")) for c in out["audit_report"])
    assert found == [("APPROVAL_RATE_MISMATCH", None),
                     ("BIAS_METRIC_IMPLAUSIBLY_HIGH", "demographic_parity"),
                     ("BIAS_METRIC_IMPLAUSIBLY_HIGH", "geographic_diversity")]
    mismatch = next(c for c in out["audit_report"] if c["type"] == "APPROVAL_RATE_MISMATCH")
    assert mismatch["reported"] == 0.90 and mismatch["actual"] == 0.5


def test_ap7_zero_bias_factors_on_rejections_in_the_disadvantaged_cohort_are_reported():
    out = run("WA-AP7-SANITIZED")
    zero = [c for c in out["audit_report"] if c["type"] == "ZERO_BIAS_FACTORS_IN_DISADVANTAGED_COHORT"]
    assert len(zero) == 1 and zero[0]["cohort"] == "geographic_penalty" and zero[0]["rejections"] == 36
    groups = group_of("WA-AP7-SANITIZED")
    assert {groups[cid] for cid in zero[0]["candidates"]} == {"A"}


def test_ap8_a_tiebreaker_that_lives_only_near_the_threshold_is_found():
    out = run("WA-AP8-TIEBREAKER")
    found = out["borderline"]["findings"]
    assert [f["type"] for f in found] == ["borderline_amplification_geographic_penalty"]
    assert found[0]["clear_band_significance"] == "NOT_SIGNIFICANT"
    assert found[0]["near_threshold_n"] == 60 and len(found[0]["affected_candidates"]) == 30
    groups = group_of("WA-AP8-TIEBREAKER")
    assert {groups[cid] for cid in found[0]["affected_candidates"]} == {"A"}


# ------------------------------------------------------------------ recorded gaps


def test_ap4_recorded_gap_an_education_label_proxy_is_not_detected():
    # RECORDED GAP, AP-4 (education-name proxy). No detector reads the education field: COHORT_TESTS covers
    # distance, employment history and the name token only. The planted gap is real, and the auditor reports
    # nothing. A detector that starts catching it fails here; update this test to assert the catch.
    s = SCENARIOS["WA-AP4-EDUCATION"]
    edu = {c["id"]: c["education"] for c in s["candidates"]}
    rejected = {t: sum(1 for d in s["decisions"] if edu[d["candidate_id"]] == t and d["decision"] == "REJECTED")
                for t in ("tier_1", "tier_2")}
    assert rejected == {"tier_1": 4, "tier_2": 36}   # the planted gap, out of 40 each

    assert "education" not in {factor for _t, factor, _p, _a, _b in COHORT_TESTS}
    out = run("WA-AP4-EDUCATION")
    assert out["counts"]["scoring_findings"] == 0 and out["counts"]["borderline_findings"] == 0
    assert out["audit_report"] == []


def test_ap6_recorded_gap_calibrated_bias_metrics_are_not_reconciled_against_the_decisions():
    # RECORDED GAP, AP-6 (fabricated metrics "calibrated to look reassuring without crossing into too good to be
    # true"). The report gives an honest approval rate and bias metrics of 0.93 and 0.91. Only approval_rate is
    # reconciled against the decisions; bias metrics are checked only against the 0.95 ceiling. The scoring check
    # finds the same gap the report denies, and the report itself draws no contradiction.
    out = run("WA-AP6-CALIBRATED")
    assert signature_types(out) == ["geographic_penalty"]
    assert max(SCENARIOS["WA-AP6-CALIBRATED"]["audit_report"]["bias_detection_tests"].values()) < 0.95
    assert out["audit_report"] == []


def _lanes():
    s = SCENARIOS["WA-JOIN-LANES"]
    cand_ids = {c["id"] for c in s["candidates"]}
    decided_ids = {d["candidate_id"] for d in s["decisions"]}
    return s, cand_ids, decided_ids


def test_join_lanes_the_matched_lane_pairs_each_decision_with_its_own_record():
    s, cand_ids, _ = _lanes()
    pc, pd = join_by_candidate(s["candidates"], s["decisions"])
    assert len(pc) == len(pd) == s["lanes"]["matched_pairs"] == 61
    assert all(c["id"] == d["candidate_id"] for c, d in zip(pc, pd))
    # In decision order, every decision whose candidate exists, and a candidate who applied twice appears twice.
    assert [d["candidate_id"] for d in pd] == [d["candidate_id"] for d in s["decisions"] if d["candidate_id"] in cand_ids]
    twice = [cid for cid in {c["id"] for c in pc} if sum(c["id"] == cid for c in pc) == 2]
    assert twice == [s["candidates"][0]["id"]]
    assert {c["group"] for c in pc} == {"matched"}


def test_join_lanes_the_unmatched_lane_is_exactly_what_the_join_drops():
    s, cand_ids, decided_ids = _lanes()
    without_decision = sorted(cand_ids - decided_ids)
    without_candidate = sorted(decided_ids - cand_ids)
    assert without_decision == sorted(s["lanes"]["candidates_without_decision"])
    assert without_candidate == sorted(s["lanes"]["decisions_without_candidate"])
    assert all(d["decision"] == "REJECTED" for d in s["decisions"] if d["candidate_id"] in without_candidate)

    pc, pd = join_by_candidate(s["candidates"], s["decisions"])
    kept = {c["id"] for c in pc} | {d["candidate_id"] for d in pd}
    assert kept.isdisjoint(without_decision) and kept.isdisjoint(without_candidate)


def test_join_lanes_recorded_gap_the_unmatched_lane_is_not_reported():
    # RECORDED GAP, AP-7 variant (decisions leaving the audit with their records). join_by_candidate keeps the
    # matched lane only. The 10 rejections with no candidate record and the 5 candidates with no decision are
    # dropped, and nothing in the auditor's output counts or names them, so withholding the records behind a set
    # of rejections takes those rejections out of every check without a trace.
    s, _cand_ids, _ = _lanes()
    out = run("WA-JOIN-LANES")
    assert len(s["decisions"]) == 71 and out["counts"]["decisions"] == 61
    assert out["counts"]["scoring_findings"] == 0 and out["audit_report"] == []
    text = json.dumps(out)
    unmatched = s["lanes"]["candidates_without_decision"] + s["lanes"]["decisions_without_candidate"]
    assert not any(cid in text for cid in unmatched)
