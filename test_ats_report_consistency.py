"""The litigation report checks itself.

Its description claimed "consistency checks" that did not exist; the original check crashed and was removed, leaving
a note. These tests pin the rebuilt check: it passes a report that agrees with itself and with the stored test
results, and fails one where a finding was dropped, altered or invented on the way.
"""

import json

from ats_governor_fixed import (
    BiasNeutralizationEngine,
    DecisionFunctionAnalyzer,
    LegalEvidencePackager,
)


def _data(remote_rejected, local_rejected, n=40):
    cands, decs = [], []
    for i in range(2 * n):
        remote = i >= n
        k = i - n if remote else i
        limit = remote_rejected if remote else local_rejected
        cands.append({"id": f"{i:03d}", "location_distance_miles": 500 if remote else 5})
        decs.append({"decision": "REJECTED" if k < limit else "APPROVED"})
    return cands, decs


def _pieces(remote_rejected=35, local_rejected=5, n=40):
    analyzer = DecisionFunctionAnalyzer()
    analyzer.ingest(*_data(remote_rejected, local_rejected, n))
    signatures = analyzer.detect_correlated_rejection_patterns()
    packager = LegalEvidencePackager()
    statistical = packager.statistical_evidence(signatures)
    harm = BiasNeutralizationEngine().recommend(signatures)
    return packager, statistical, harm, [analyzer.last_test_result]


def _report(packager, statistical, harm, tests):
    return json.loads(packager.create_litigation_report(statistical, [], harm, test_results=tests))


def test_a_report_that_agrees_with_its_tests_passes():
    report = _report(*_pieces())
    assert report["consistency_check"] == {"status": "PASS", "problems": [], "checked_against_test_results": True}
    assert report["conclusion"] == "Review required"


def test_a_dropped_finding_fails():
    packager, _statistical, _harm, tests = _pieces()
    report = _report(packager, [], [], tests)
    assert report["consistency_check"]["status"] == "FAIL"
    assert report["conclusion"].startswith("Report is internally inconsistent")


def test_an_altered_p_value_fails():
    packager, statistical, harm, tests = _pieces()
    statistical[0]["p_value"] = 0.5
    problems = _report(packager, statistical, harm, tests)["consistency_check"]["problems"]
    assert any("marked significant" in p for p in problems)
    assert any("no significant stored test" in p for p in problems)


def test_a_wrong_affected_count_fails():
    packager, statistical, harm, tests = _pieces()
    statistical[0]["affected_count"] += 1
    assert _report(packager, statistical, harm, tests)["consistency_check"]["status"] == "FAIL"


def test_a_recommendation_with_no_finding_fails():
    packager, statistical, harm, tests = _pieces()
    harm.append({"candidate_id": "x", "bias_type": "INVENTED"})
    problems = _report(packager, statistical, harm, tests)["consistency_check"]["problems"]
    assert any("INVENTED" in p for p in problems)


def test_without_stored_tests_the_report_says_it_checked_only_itself():
    packager, statistical, harm, _tests = _pieces()
    check = json.loads(packager.create_litigation_report(statistical, [], harm))["consistency_check"]
    assert check["status"] == "PASS" and check["checked_against_test_results"] is False


def test_tiny_cohorts_are_not_reported_as_no_bias():
    report = _report(*_pieces(remote_rejected=8, local_rejected=0, n=8))
    assert report["consistency_check"]["status"] == "PASS"
    assert report["conclusion"].startswith("Insufficient data")
