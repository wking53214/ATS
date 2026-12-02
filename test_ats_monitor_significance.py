"""StreamingBiasMonitor raises an alert only for a statistically significant gap.

It used to raise WARN at a 15 percent gap and CRITICAL at 30 percent, with no test of whether the gap could be chance
and with as few as 10 decisions. It now uses the same test as DecisionFunctionAnalyzer, so the two cannot disagree.
"""

from ats_governor_fixed import MIN_COHORT_N, DecisionFunctionAnalyzer, StreamingBiasMonitor


def _batch(remote_rejected, local_rejected, n=40):
    cands, decs = [], []
    for i in range(2 * n):
        remote = i >= n
        k = i - n if remote else i
        limit = remote_rejected if remote else local_rejected
        cands.append({"id": f"{i:03d}", "location_distance_miles": 500 if remote else 5})
        decs.append({"decision": "REJECTED" if k < limit else "APPROVED"})
    return cands, decs


def _report(cands, decs):
    monitor = StreamingBiasMonitor(batch_size=10_000)
    for c, d in zip(cands, decs):
        monitor.ingest_decision(c, d)
    return monitor.analyze_batch()


def test_a_gap_the_old_cutoffs_would_have_flagged_is_not_an_alert_when_it_could_be_chance():
    # 25 percent vs 7.5 percent of 40 each: a 17.5 point gap (WARN under the old 15 percent cutoff), p about 0.07.
    report = _report(*_batch(10, 3))
    assert report["status"] == "OK" and report["events"] == []
    assert report["test"]["significance"] == "NOT_SIGNIFICANT"


def test_a_large_gap_on_tiny_cohorts_is_insufficient_data_not_an_alert():
    # Every remote candidate rejected, every local one approved, but only 8 in each cohort.
    report = _report(*_batch(8, 0, n=8))
    assert report["status"] == "INSUFFICIENT_DATA"
    assert report["min_cohort_n"] == MIN_COHORT_N
    assert report["events"] == []


def test_a_significant_gap_carries_its_p_value_and_effect_size():
    report = _report(*_batch(30, 5))
    event = report["events"][0]
    assert event["event_type"] == "GEOGRAPHIC_DISPARITY"
    assert event["details"]["p_value"] < 0.05
    assert event["details"]["higher_rejection_cohort"] == "remote"
    assert event["action_required"] is True
    assert event["severity"] == ("CRITICAL" if abs(event["details"]["effect_size_phi"]) >= 0.3 else "WARN")


def test_the_monitor_and_the_analyzer_agree():
    for remote_rejected, local_rejected in [(10, 3), (11, 3), (30, 5), (5, 30), (20, 20)]:
        cands, decs = _batch(remote_rejected, local_rejected)
        analyzer = DecisionFunctionAnalyzer()
        analyzer.ingest(cands, decs)
        analyzer_found = bool(analyzer.detect_correlated_rejection_patterns())
        monitor_found = bool(_report(cands, decs)["events"])
        assert analyzer_found == monitor_found, (remote_rejected, local_rejected)
