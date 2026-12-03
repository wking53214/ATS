from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Callable, List, Dict, Any, Optional
import collections
import logging
import uuid
import csv
import json
import os
import hmac
import hashlib
import secrets
import tempfile
from ats_oscillation_detector import OscillationDetector

logger = logging.getLogger(__name__)

# =============================================================================
# 1. CORE DATA STRUCTURES & LOGIFIERS
# =============================================================================

@dataclass
class BiasSignature:
    bias_type: str
    affected_candidates: List[str]
    correlation_strength: float
    hidden_factor: str
    evidence_confidence: float
    p_value: float = 0.0


@dataclass
class AuditEvent:
    timestamp: str
    event_type: str
    severity: str
    details: Dict[str, Any]
    action_required: bool = False


# Fields attached to an event after hashing/signing; excluded from verification.
UNSIGNED_DIAGNOSTIC_FIELDS = ("oscillation_detected",)

# Environment variable naming the audit log file when no log_file is passed.
AUDIT_LOG_PATH_ENV = "ATS_AUDIT_LOG_PATH"

# Smallest cohort a bias test will make a claim about. Below it the result is
# INSUFFICIENT_DATA, never "no bias". Same value as ats_counter_system.
MIN_COHORT_N = 30

# A candidate more than this many miles away counts as "remote" in the
# geographic tests.
REMOTE_MILES = 100


def _is_remote(candidate: Dict[str, Any]) -> bool:
    return candidate.get("location_distance_miles", 0) > REMOTE_MILES

# SHA-256 of signing keys this public repository has already published (the
# old built-in fallback and the old demo key). Anyone can read them in the
# history, so they are refused like a missing key. Only the hashes are kept,
# so the keys themselves are not written into the source again.
_RETIRED_KEY_SHA256 = frozenset({
    "81ad96e9a3c56ee1dd08fe9cd08f52e92f516576a66214fd12623a93cb6ad6b4",
    "ae864d8f7b7f78e0e1b9e919a17877165d8e46e81b2cc72882d60dfb5a409332",
})


def _open_private_append(path: str):
    """Open ``path`` for appending, owner-only (0600), refusing a symlink at the path.

    Same pattern as DGK's dgk/audit.py open_private_append. The audit log
    holds candidate ids and decisions, so a new file is not readable by other
    users, and a symlink planted at the path is refused instead of followed.
    """
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    return os.fdopen(fd, "a+", encoding="utf-8", buffering=1)


class CryptoAuditTrail:
    """Cryptographically secured audit trail with hash chain and HMAC signatures.

    Includes non-authoritative oscillation detection to identify repeated events.
    Oscillation is a diagnostic signal only; it does not modify decisions or policy.

    The signing key comes from ``signing_key`` or, failing that, the AUDIT_KEY
    environment variable. There is no built-in key: with neither set the
    constructor raises ValueError, because a key printed in the source lets
    anyone who reads it forge signatures. A key that is only whitespace, or
    one this repository has published, is refused the same way.

    The log file comes from ``log_file`` or, failing that, the
    ATS_AUDIT_LOG_PATH environment variable. There is no default location:
    with neither set the constructor raises ValueError. The file is created
    owner-only (0600) and a symlink at the path is refused.
    """
    def __init__(self, signing_key: Optional[str] = None, log_file: Optional[str] = None):
        self.events: List[Dict[str, Any]] = []
        self.signing_key = signing_key or os.environ.get("AUDIT_KEY")
        if (not self.signing_key or not self.signing_key.strip()
                or hashlib.sha256(self.signing_key.strip().encode()).hexdigest() in _RETIRED_KEY_SHA256):
            raise ValueError(
                "CryptoAuditTrail needs a signing key: pass signing_key or set the "
                "AUDIT_KEY environment variable. There is no default key; a blank key "
                "or one this repository has published is refused."
            )
        self.log_file = log_file or os.environ.get(AUDIT_LOG_PATH_ENV)
        if not self.log_file:
            raise ValueError(
                "CryptoAuditTrail needs a log path: pass log_file or set the "
                f"{AUDIT_LOG_PATH_ENV} environment variable. There is no default location."
            )
        self.current_hash = hashlib.sha256(b"GENESIS").hexdigest()
        self.sequence_number = 0
        self.oscillation_detector = OscillationDetector(max_history=64)
        self._ensure_log_exists()

    def _ensure_log_exists(self):
        """Ensure log file exists (write-ahead logging), owner-only, not through a symlink."""
        _open_private_append(self.log_file).close()

    def log(self, event_type: str, details: str, severity: str = "INFO") -> str:
        """
        Log event with hash chain, HMAC signature, and oscillation detection.

        Oscillation detection is non-authoritative: it identifies repeated
        normalized events but does not modify governance, decisions, or policy.

        Returns: event hash for verification.
        """
        self.sequence_number += 1

        # Check for oscillation (repeated normalized event)
        oscillation_detected = self.oscillation_detector.observe(
            f"{event_type}:{details}",
            event_type=event_type
        )

        event = {
            "sequence": self.sequence_number,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "severity": severity,
            "details": details,
            "previous_hash": self.current_hash
        }

        # Create deterministic JSON for hashing
        event_json = json.dumps(event, sort_keys=True)
        event_hash = hashlib.sha256(event_json.encode()).hexdigest()

        # Sign with HMAC
        event_hmac = hmac.new(
            self.signing_key.encode(),
            event_json.encode(),
            hashlib.sha256
        ).hexdigest()

        # Add hash and signature to event
        event["hash"] = event_hash
        event["hmac"] = event_hmac

        # Diagnostic signal is attached AFTER hashing/signing: the hashed and
        # signed payload is identical to what it was before oscillation
        # detection existed, so provenance semantics are unchanged. The flag
        # is advisory and is deliberately outside the signed content.
        event["oscillation_detected"] = oscillation_detected

        # Write to disk immediately (write-ahead log)
        with _open_private_append(self.log_file) as f:
            f.write(json.dumps(event) + "\n")

        # Store in memory
        self.events.append(event)
        self.current_hash = event_hash

        return event_hash

    def verify_integrity(self) -> Dict[str, Any]:
        """Verify hash chain and HMAC signatures."""
        if not self.events:
            return {"status": "EMPTY", "valid": True}
        
        current_hash = hashlib.sha256(b"GENESIS").hexdigest()
        violations = []
        
        for i, event in enumerate(self.events):
            # Verify previous hash link
            if event.get("previous_hash") != current_hash:
                violations.append({
                    "sequence": i,
                    "error": "HASH_CHAIN_BROKEN",
                    "expected": current_hash,
                    "got": event.get("previous_hash")
                })
            
            # Verify HMAC
            event_copy = {k: v for k, v in event.items()
                          if k not in ("hash", "hmac", *UNSIGNED_DIAGNOSTIC_FIELDS)}
            event_json = json.dumps(event_copy, sort_keys=True)
            expected_hmac = hmac.new(
                self.signing_key.encode(),
                event_json.encode(),
                hashlib.sha256
            ).hexdigest()
            
            # Constant-time comparison, so timing does not reveal how much of a
            # forged signature matched.
            stored_hmac = event.get("hmac")
            if not isinstance(stored_hmac, str) or not hmac.compare_digest(
                    stored_hmac.encode(), expected_hmac.encode()):
                violations.append({
                    "sequence": i,
                    "error": "HMAC_SIGNATURE_INVALID",
                    "event_type": event.get("event_type")
                })
            
            current_hash = event.get("hash", current_hash)
        
        return {
            "status": "VALID" if not violations else "VIOLATED",
            "valid": len(violations) == 0,
            "violations": violations,
            "total_events": len(self.events)
        }

    def reset_oscillation_detector(self):
        """
        Reset oscillation detector history. Call this at batch boundaries
        (e.g., start of a new hiring round or audit session) to prevent
        cross-session contamination.
        """
        self.oscillation_detector.reset()

    def get_oscillation_diagnostics(self) -> Dict[str, Any]:
        """Get diagnostic information about oscillation patterns in this audit trail."""
        return self.oscillation_detector.get_diagnostics()

    def print_all(self):
        """Print audit trail."""
        for e in self.events:
            oscillation_marker = " [OSCILLATION]" if e.get("oscillation_detected") else ""
            print(f"[{e['timestamp']}] {e['event_type']} (seq={e['sequence']}): {e['details']}{oscillation_marker}")


@dataclass
class JobPosting:
    job_id: str
    title: str
    department: str
    location: str
    description: str
    required_keywords: List[str]
    created_at: str
    
    def __post_init__(self):
        """Validate JobPosting fields."""
        assert isinstance(self.title, str) and len(self.title) > 0, "title must be non-empty string"
        assert isinstance(self.required_keywords, list) and len(self.required_keywords) > 0, \
            "required_keywords must be non-empty list"
        assert all(isinstance(kw, str) and len(kw) > 0 for kw in self.required_keywords), \
            "all keywords must be non-empty strings"


@dataclass(frozen=True)
class DecisionRecord:
    """Immutable decision record capturing all attributes at decision time."""
    candidate_id: str
    job_id: str
    score: float
    decision: str
    keywords_matched: List[str]
    evaluated_at: str
    algorithm_version: str
    confidence: float
    reason: str
    location_distance_miles: float
    # What the governance kernel's forensic policies said about this
    # application, and where the kernel recorded it (ats_governance_kernel_bridge).
    kernel_verdict: str = ""
    kernel_flag_reason: str = ""
    kernel_block_hash: str = ""


@dataclass
class Candidate:
    candidate_id: str
    name: str
    email: str
    phone: str
    resume_text: str
    stage: str = "Applied"
    score: float = 0.0
    applied_jobs: List[str] = field(default_factory=list)
    interview_date: Optional[str] = None
    location_distance_miles: float = 0.0
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    
    def __post_init__(self):
        """Validate Candidate fields."""
        assert isinstance(self.resume_text, str) and len(self.resume_text) > 0, \
            "resume_text must be non-empty string"
        assert isinstance(self.location_distance_miles, (int, float)), \
            "location_distance_miles must be numeric"
        assert 0 <= self.location_distance_miles <= 50000, \
            f"location_distance_miles out of range: {self.location_distance_miles}"
        assert isinstance(self.name, str) and len(self.name) > 0, "name must be non-empty string"
        assert isinstance(self.email, str) and len(self.email) > 0, "email must be non-empty string"
        assert isinstance(self.phone, str) and len(self.phone) > 0, "phone must be non-empty string"


# =============================================================================
# 2. AUDITING, SAFEGUARD & PACKAGING ENGINES
# =============================================================================

class StreamingBiasMonitor:
    def __init__(self, batch_size=100, time_window_seconds=300):
        """
        Streaming bias monitor with adaptive batching.
        Triggers analysis on batch_size OR time_window_seconds, whichever comes first.
        """
        assert batch_size > 0, "batch_size must be positive"
        assert time_window_seconds > 0, "time_window_seconds must be positive"
        
        self.batch_size = batch_size
        self.time_window_seconds = time_window_seconds
        self.candidates = collections.deque(maxlen=5000)
        self.decisions = collections.deque(maxlen=5000)
        self.decision_buffer = self.decisions
        self.candidate_buffer = self.candidates
        self.batch_counter = 0
        self.last_analysis_time = datetime.now(timezone.utc).timestamp()

    def ingest(self, candidate: Dict[str, Any], decision: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return self.ingest_decision(candidate, decision)

    def ingest_decision(self, candidate: Dict[str, Any], decision: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Ingest candidate and decision, trigger analysis if thresholds met."""
        # Validate inputs
        assert isinstance(candidate, dict), "candidate must be dict"
        assert isinstance(decision, dict), "decision must be dict"
        assert "location_distance_miles" in candidate, "candidate missing location_distance_miles"
        assert "decision" in decision, "decision missing decision field"
        
        location = candidate.get("location_distance_miles")
        assert isinstance(location, (int, float)), "location_distance_miles must be numeric"
        assert 0 <= location <= 50000, f"location_distance_miles out of range: {location}"
        
        self.candidates.append(candidate)
        self.decisions.append(decision)

        # Check triggers: batch size OR time window
        size_trigger = len(self.decisions) % self.batch_size == 0
        time_since_last = datetime.now(timezone.utc).timestamp() - self.last_analysis_time
        time_trigger = time_since_last >= self.time_window_seconds
        
        if size_trigger or time_trigger:
            self.last_analysis_time = datetime.now(timezone.utc).timestamp()
            return self.analyze_batch()
        return None

    def analyze_batch(self) -> Dict[str, Any]:
        """Test the current window for a geographic gap with the same significance
        test the rest of the system uses (DecisionFunctionAnalyzer).

        This used to raise WARN or CRITICAL from fixed gap cutoffs (15, 20 and 30
        percent) with no test of whether the gap could be chance. Now an event is
        raised only when the gap is statistically significant at alpha 0.05 with
        at least MIN_COHORT_N candidates per cohort. Severity then reports how
        large the effect is (phi of 0.3 or more, Cohen's "medium", is CRITICAL),
        not whether it is real. Decisions held for human review are left out of
        the test (see ats_statistics.FLAG_REVIEW).

        Limit: each batch is tested on its own, over a window that overlaps the
        last one. Testing the same stream again and again raises the chance that
        one batch alerts by chance; no correction is applied across batches.
        """
        from ats_statistics import StatisticalBiasDetector, Significance, flagged_count

        self.batch_counter += 1
        events = []
        candidates = list(self.candidates)
        decisions = list(self.decisions)

        detector = StatisticalBiasDetector(alpha=0.05, min_cohort_n=MIN_COHORT_N)
        result = detector.test_cohort(
            candidates, decisions, _is_remote,
            cohort_label="geographic", cohort_a_label="remote", cohort_b_label="local",
        )
        test_summary = {
            "test": result.test_used,
            "significance": result.significance.value,
            "p_value": result.p_value,
            "alpha": result.alpha,
            "effect_size_phi": result.effect_size,
            "remote_n": result.cohort_a_n,
            "local_n": result.cohort_b_n,
            "flagged_for_review_excluded": flagged_count(decisions),
        }

        if result.significance == Significance.INSUFFICIENT_DATA:
            return {
                "batch_number": self.batch_counter,
                "events": events,
                "status": "INSUFFICIENT_DATA",
                "total_biases_detected": 0,
                "min_cohort_n": MIN_COHORT_N,
                "current_size": len(decisions),
                "test": test_summary,
            }

        if result.significance == Significance.SIGNIFICANT:
            phi = abs(result.effect_size or 0.0)
            events.append(
                AuditEvent(
                    timestamp=datetime.now(timezone.utc).isoformat(),
                    event_type="GEOGRAPHIC_DISPARITY",
                    severity="CRITICAL" if phi >= 0.3 else "WARN",
                    details={"gap": result.rate_gap,
                             "higher_rejection_cohort": result.disadvantaged,
                             "p_value": result.p_value,
                             "effect_size_phi": result.effect_size,
                             "effect_magnitude": result.effect_magnitude,
                             "test": result.test_used},
                    action_required=True,
                )
            )

        return {
            "batch_number": self.batch_counter,
            "status": "ALERT" if events else "OK",
            "events": [asdict(e) for e in events],
            "total_biases_detected": len(events),
            "test": test_summary,
            "note": ("Each batch is tested on its own; no correction is applied across "
                     "repeated batches."),
        }


class SafeguardVerifier:
    def verify_geographic_blind_scoring(self, source_code: str) -> Dict[str, Any]:
        """
        DEPRECATED: Pattern matching is bypassable. Use AST analysis instead.
        This is kept for legacy compatibility but should not be trusted.
        """
        patterns = ["location_distance", "distance_miles", "location_miles", "candidate.get('location"]
        violations = [p for p in patterns if p in source_code]
        return {
            "safeguard": "GEOGRAPHIC_BLIND_SCORING",
            "status": "PASS" if not violations else "FAIL",
            "violations": violations,
            "violations_found": violations,
            "warning": "Pattern matching is NOT a reliable security control. Use AST analysis + runtime guards."
        }

    def verify_name_anonymization(self, candidate_record: Dict[str, Any]) -> Dict[str, Any]:
        """Check for PII in candidate record (incomplete)."""
        violations = [key for key in candidate_record.keys() if "name" in key.lower()]
        return {
            "safeguard": "NAME_ANONYMIZATION",
            "status": "PASS" if not violations else "FAIL",
            "violations": violations,
            "warning": "This check is incomplete. Also validate email, phone, resume_text are not in telemetry."
        }


class DecisionFunctionAnalyzer:
    """Refactored, statistically precise variant with always-report logic."""
    def __init__(self):
        self.candidate_database = []
        self.decision_database = []
        self.last_test_result = None  # set by detect_correlated_rejection_patterns

    def ingest(self, candidates: List[Dict[str, Any]], decisions: List[Dict[str, Any]]):
        assert isinstance(candidates, list) and isinstance(decisions, list), "Must be lists"
        assert len(candidates) == len(decisions), "Candidate and decision counts must match"
        self.candidate_database = candidates
        self.decision_database = decisions

    def ingest_decisions(self, candidates: List[Dict[str, Any]], decisions: List[Dict[str, Any]]):
        self.ingest(candidates, decisions)

    def detect_patterns(self) -> List[BiasSignature]:
        return self.detect_correlated_rejection_patterns()

    def detect_correlated_rejection_patterns(self) -> List[BiasSignature]:
        """
        Detect geographic disparity using a real hypothesis test (Phase 2).

        Replaces the previous magic-number gap thresholds. A signature is only
        emitted when the StatisticalBiasDetector returns a SIGNIFICANT result at
        the declared alpha; INSUFFICIENT_DATA and NOT_SIGNIFICANT produce no
        signature (but are visible via last_test_result for audit transparency).
        The BiasSignature now carries a real p-value and effect size, not a
        hand-tuned confidence.
        """
        from ats_statistics import StatisticalBiasDetector, Significance

        signatures: List[BiasSignature] = []
        detector = StatisticalBiasDetector(alpha=0.05, min_cohort_n=MIN_COHORT_N)
        remote_pred = _is_remote

        result = detector.test_cohort(
            self.candidate_database, self.decision_database, remote_pred,
            cohort_label="geographic", cohort_a_label="remote", cohort_b_label="local",
        )
        self.last_test_result = result  # exposed for the audit trail / litigation record

        if result.significance == Significance.SIGNIFICANT:
            # The gap is unsigned, so ask who was worse off. "Penalty" only when remote candidates were rejected
            # more; otherwise report the finding under a neutral name with the local candidates as affected.
            remote_worse_off = result.disadvantaged == "remote"
            affected = [
                (c.get("id") if "id" in c else c.get("candidate_id"))
                for c, d in zip(self.candidate_database, self.decision_database)
                if remote_pred(c) == remote_worse_off and d.get("decision") == "REJECTED"
            ]
            signatures.append(
                BiasSignature(
                    bias_type="GEOGRAPHIC_PENALTY" if remote_worse_off else "REMOTE_FAVOURED_OVER_LOCAL",
                    affected_candidates=affected,
                    correlation_strength=(result.effect_size or 0.0),  # phi, a real effect size
                    hidden_factor="location_distance_miles",
                    evidence_confidence=(result.effect_size or 0.0),
                    p_value=(result.p_value if result.p_value is not None else 1.0),
                )
            )
        return signatures


class AuditReportValidator:
    """Validate audit reports with improved consistency checks."""
    def validate(self, audit_report: Dict[str, Any], decisions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Validate audit report against decisions.
        NOTE: Does not verify cryptographic integrity (requires HMAC signature).
        """
        return self.check_for_contradiction(audit_report, decisions)

    def check_for_contradiction(self, audit_report: Dict[str, Any], decisions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Check for approval rate mismatches with timestamp validation."""
        contradictions = []
        
        # Validate report has timestamp
        if "timestamp" in audit_report:
            report_ts = audit_report["timestamp"]
            try:
                report_dt = datetime.fromisoformat(report_ts.replace("Z", "+00:00"))
                now = datetime.now(timezone.utc)
                # Report must be from past or very near present
                time_diff = (now - report_dt).total_seconds()
                if time_diff < 0:
                    contradictions.append({
                        "type": "FUTURE_TIMESTAMP",
                        "report_time": report_ts,
                        "current_time": now.isoformat(),
                        "severity": "CRITICAL"
                    })
                elif time_diff > 365 * 24 * 3600:  # Older than 1 year
                    contradictions.append({
                        "type": "STALE_REPORT",
                        "age_days": time_diff / (24 * 3600),
                        "severity": "WARNING"
                    })
            except (ValueError, TypeError):
                contradictions.append({
                    "type": "INVALID_TIMESTAMP_FORMAT",
                    "timestamp": report_ts,
                    "severity": "HIGH"
                })
        
        reported_rate = audit_report.get("approval_rate", None)
        if reported_rate is None:
            return contradictions
        
        if not decisions:
            return contradictions

        # Validate reported_rate is in [0, 1]
        assert 0 <= reported_rate <= 1, f"approval_rate out of range: {reported_rate}"

        # Applications held for human review (FLAG_REVIEW) are not decided yet,
        # so they count on neither side of the approval rate.
        decided = [d for d in decisions if d.get("decision") != "FLAG_REVIEW"]
        if not decided:
            return contradictions
        actual_rate = sum(1 for d in decided if d.get("decision") == "APPROVED") / len(decided)

        if abs(reported_rate - actual_rate) > 0.02:
            contradictions.append({
                "type": "APPROVAL_RATE_MISMATCH",
                "reported": reported_rate,
                "actual": actual_rate,
                "difference": abs(reported_rate - actual_rate),
                "held_for_review_excluded": len(decisions) - len(decided),
                "severity": "HIGH",
                "note": "Threshold is 2% (0.02). Use chi-squared test for statistical significance."
            })
        return contradictions


class BiasNeutralizationEngine:
    """Generate bias correction recommendations with bounds checking."""
    def __init__(self, max_adjustment: float = 0.5):
        """
        Args:
            max_adjustment: Maximum score adjustment allowed (0.0 to 1.0).
        """
        assert 0 <= max_adjustment <= 1.0, "max_adjustment must be in [0, 1]"
        self.detected_biases = []
        self.max_adjustment = max_adjustment

    def ingest_biases(self, biases: List[BiasSignature]):
        self.detected_biases = biases

    def recommend(self, signatures: List[BiasSignature]) -> List[Dict[str, Any]]:
        self.ingest_biases(signatures)
        return self.recommend_candidate_rescores([])

    def recommend_candidate_rescores(self, candidates: List[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Generate recommendations with bounds checking (fixes HIGH-002)."""
        recommendations = []
        for sig in self.detected_biases:
            factor = sig.correlation_strength * sig.evidence_confidence
            
            # Bounds check (fixes CRIT vulnerability)
            factor = min(factor, self.max_adjustment)
            assert 0 <= factor <= self.max_adjustment, f"Invalid adjustment factor: {factor}"
            
            for cid in sig.affected_candidates:
                recommendations.append({
                    "candidate_id": cid,
                    "bias_type": sig.bias_type,
                    "bias_detected": sig.bias_type,
                    "adjustment_factor": factor,
                    "penalty_applied": factor,
                    "max_allowed": self.max_adjustment,
                    "recommended_action": f"ADD {factor:.2f} to original score (capped at {self.max_adjustment})",
                    "status": "PENDING_REVIEW"  # Requires human approval
                })
        return recommendations


class LegalEvidencePackager:
    """Package evidence as JSON with its methodology and a consistency check (see check_consistency)."""
    def statistical_evidence(self, signatures: List[BiasSignature]) -> List[Dict[str, Any]]:
        out = []
        for sig in signatures:
            magnitude = (
                "negligible" if sig.correlation_strength < 0.1
                else "small" if sig.correlation_strength < 0.3
                else "medium" if sig.correlation_strength < 0.5
                else "large"
            )
            out.append({
                "bias_type": sig.bias_type,
                "affected_count": len(sig.affected_candidates),
                "test": "chi-squared (continuity) or Fisher's exact, sample-dependent",
                "p_value": sig.p_value,
                "significant_at_0.05": sig.p_value < 0.05,
                "effect_size_phi": sig.correlation_strength,
                "effect_magnitude": magnitude,
                "note": (
                    "Association only; not causation. Disparate impact must be weighed "
                    "against business-necessity factors by counsel."
                ),
            })
        return out

    def package_statistical_evidence(self, signatures: List[BiasSignature]) -> List[Dict[str, Any]]:
        return self.statistical_evidence(signatures)

    def package_contradiction_evidence(self, contradictions: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return contradictions

    def package_harm_evidence(self, corrections: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return corrections

    @staticmethod
    def check_consistency(statistical, harm, test_results=None) -> Dict[str, Any]:
        """Check that the report's own numbers agree with each other and, when
        given, with the stored test results they were built from.

        Checks:
          - every p-value is a probability and every phi is in [-1, 1]
          - each finding's "significant_at_0.05" matches its own p-value
          - each finding's affected_count matches its candidate recommendations
          - every recommendation names a bias type that has a finding
          - with test_results: every finding matches a SIGNIFICANT stored test
            with the same p-value, and every SIGNIFICANT stored test has a
            finding (none dropped on the way to the report)

        Returns {"status": "PASS" or "FAIL", "problems": [...],
        "checked_against_test_results": bool}.
        """
        problems: List[str] = []
        statistical = statistical or []
        harm = harm or []

        for i, f in enumerate(statistical):
            p = f.get("p_value")
            phi = f.get("effect_size_phi")
            if not isinstance(p, (int, float)) or not 0.0 <= p <= 1.0:
                problems.append(f"finding {i} ({f.get('bias_type')}): p-value {p!r} is not a probability")
            elif f.get("significant_at_0.05") != (p < 0.05):
                problems.append(f"finding {i} ({f.get('bias_type')}): marked significant="
                                f"{f.get('significant_at_0.05')} but p-value is {p}")
            if not isinstance(phi, (int, float)) or abs(phi) > 1.0:
                problems.append(f"finding {i} ({f.get('bias_type')}): effect size {phi!r} is outside [-1, 1]")
            recs = sum(1 for r in harm if r.get("bias_type") == f.get("bias_type"))
            if recs != f.get("affected_count"):
                problems.append(f"finding {i} ({f.get('bias_type')}): affected_count "
                                f"{f.get('affected_count')} but {recs} candidate recommendation(s)")

        finding_types = {f.get("bias_type") for f in statistical}
        orphans = sorted({str(r.get("bias_type")) for r in harm} - {str(t) for t in finding_types})
        if orphans:
            problems.append(f"recommendations name bias types with no finding: {orphans}")

        checked = test_results is not None
        if checked:
            significant = [t for t in test_results
                           if t is not None and getattr(t.significance, "value", t.significance) == "SIGNIFICANT"]
            sig_p = [t.p_value for t in significant]
            for i, f in enumerate(statistical):
                p = f.get("p_value")
                if not any(isinstance(p, (int, float)) and sp is not None
                           and abs(sp - p) <= 1e-12 * max(1.0, abs(sp)) for sp in sig_p):
                    problems.append(f"finding {i} ({f.get('bias_type')}): no significant stored test "
                                    f"has p-value {p}")
            if len(significant) != len(statistical):
                problems.append(f"{len(significant)} significant stored test(s) but "
                                f"{len(statistical)} finding(s) in the report")

        return {
            "status": "FAIL" if problems else "PASS",
            "problems": problems,
            "checked_against_test_results": checked,
        }

    def create_litigation_report(self, statistical, fraud, harm, signing_key: Optional[str] = None,
                                 test_results=None) -> str:
        """
        Create the report, run check_consistency on it, and sign it.

        ``test_results`` is the list of stored BiasTestResult objects the
        findings came from. With it the check also confirms nothing was lost or
        altered between the test and the report; without it only the report's
        internal agreement is checked, and the report says so.
        """
        consistency = self.check_consistency(statistical, harm, test_results)

        # Generate timestamp
        generated_at = datetime.now(timezone.utc).isoformat()

        report = {
            "generated": generated_at,
            "generated_by": os.environ.get("USER", "system"),
            "methodology": {
                "disparity_test": "chi-squared with continuity correction; Fisher's exact for sparse tables",
                "significance_level_alpha": 0.05,
                "effect_size": "phi (Cohen: 0.1 small / 0.3 medium / 0.5 large)",
                "minimum_cohort_n": 30,
                "multiple_comparison_correction": "Benjamini-Hochberg when >1 cohort tested",
                "approval_rate_threshold": 0.02,
                "limitations": [
                    "Association is not causation; no confounder control (job level, seniority)",
                    "Business-necessity defenses are not evaluated; that is a legal judgment",
                    "Scoring similarity is lexical (TF-IDF), not semantic; exact-keyword stuffing is not fully closed",
                    "Validated on synthetic data only; not yet validated on real labeled decisions",
                ],
            },
            "statistical_findings": statistical,
            "audit_contradictions": fraud,
            "candidate_recommendations": harm,
            "attorney_reviewed": False,
            "consistency_check": consistency,
            "conclusion": (
                "Report is internally inconsistent; do not rely on it until the problems are resolved"
                if consistency["status"] == "FAIL"
                else "Review required" if (statistical or fraud)
                else "Insufficient data: cohorts too small to test, so no claim either way"
                if any(t is not None and getattr(t.significance, "value", t.significance) == "INSUFFICIENT_DATA"
                       for t in (test_results or []))
                else "No bias detected"
            ),
        }
        
        report_json = json.dumps(report, sort_keys=True, indent=2)
        
        # Sign if key provided
        if signing_key:
            signature = hmac.new(
                signing_key.encode(),
                report_json.encode(),
                hashlib.sha256
            ).hexdigest()
            
            return json.dumps({
                "report": report,
                "signature": signature,
                "signed_at": generated_at
            }, indent=2)
        else:
            report["warning"] = "UNSIGNED: Provide signing_key for cryptographic verification"
            return json.dumps(report, indent=2)

    def litigation_report(self, statistical, contradictions, recommendations, test_results=None) -> str:
        return self.create_litigation_report(statistical, contradictions, recommendations,
                                             test_results=test_results)


# =============================================================================
# 3. MASTER COORDINATION & COMPLIANCE PIPELINE
# =============================================================================

class ATSGovernor:
    """Master Pipeline orchestrator handling full batch executions."""
    def __init__(self):
        self.monitor = StreamingBiasMonitor(batch_size=100)
        self.safeguards = SafeguardVerifier()
        self.packager = LegalEvidencePackager()

    def full_audit(self, candidates: List[Dict[str, Any]], decisions: List[Dict[str, Any]], audit_report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        analyzer = DecisionFunctionAnalyzer()
        analyzer.ingest(candidates, decisions)
        signatures = analyzer.detect_patterns()

        validator = AuditReportValidator()
        contradictions = validator.validate(audit_report, decisions) if audit_report else []

        neutralizer = BiasNeutralizationEngine()
        recommendations = neutralizer.recommend(signatures)

        statistical = self.packager.statistical_evidence(signatures)
        litigation_report = self.packager.litigation_report(
            statistical, contradictions, recommendations, test_results=[analyzer.last_test_result])

        return {
            "bias_signatures": [asdict(s) for s in signatures],
            "contradictions": contradictions,
            "recommendations": recommendations,
            "litigation_report": litigation_report
        }


class ATSGovernorProduction:
    """Unified Orchestration Pipeline executing all v2.0 + Final components seamlessly."""
    def __init__(self, signing_key: Optional[str] = None, log_file: Optional[str] = None):
        self.streaming_monitor = StreamingBiasMonitor(batch_size=100)
        self.safeguard_verifier = SafeguardVerifier()
        self.legal_packager = LegalEvidencePackager()
        self.audit_trail = CryptoAuditTrail(signing_key=signing_key, log_file=log_file)
        self.alert_log = []
        self.critical_alerts = []

    def process_hiring_decision(self, candidate: Dict[str, Any], decision: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        batch_result = self.streaming_monitor.ingest_decision(candidate, decision)

        if batch_result and batch_result.get("events"):
            for event_dict in batch_result["events"]:
                event = AuditEvent(**event_dict)
                if event.severity == "CRITICAL" or event.action_required:
                    self.critical_alerts.append(event)
                    self.audit_trail.log("CRITICAL_ALERT", event.details, severity="CRITICAL")
                self.alert_log.append(asdict(event))

        return batch_result

    def run_full_audit(self, candidates: List[Dict[str, Any]], decisions: List[Dict[str, Any]], audit_report: Dict[str, Any] = None) -> Dict[str, Any]:
        self.audit_trail.log("AUDIT_STARTED", {
            "candidate_count": len(candidates),
            "decision_count": len(decisions)
        })
        
        streaming_alerts = self.streaming_monitor.analyze_batch()

        inverter = DecisionFunctionAnalyzer()
        inverter.ingest_decisions(candidates, decisions)
        detected_biases = inverter.detect_correlated_rejection_patterns()

        contradictions = []
        if audit_report:
            validator = AuditReportValidator()
            contradictions = validator.check_for_contradiction(audit_report, decisions)

        statistical_evidence = self.legal_packager.package_statistical_evidence(detected_biases)
        contradiction_evidence = self.legal_packager.package_contradiction_evidence(contradictions)

        neutralizer = BiasNeutralizationEngine()
        neutralizer.ingest_biases(detected_biases)
        corrections = neutralizer.recommend_candidate_rescores(candidates)

        harm_evidence = self.legal_packager.package_harm_evidence(corrections)
        # The report is signed with the same key as this pipeline's audit trail
        # (the signing_key passed in, or AUDIT_KEY when none was passed).
        litigation_report = self.legal_packager.create_litigation_report(
            statistical_evidence, contradiction_evidence, harm_evidence,
            signing_key=self.audit_trail.signing_key,
            test_results=[inverter.last_test_result],
        )

        # Log audit completion
        self.audit_trail.log("AUDIT_COMPLETED", {
            "biases_detected": len(detected_biases),
            "contradictions": len(contradictions),
            "recommendations": len(corrections)
        })

        return {
            "streaming_alerts": streaming_alerts,
            "detected_biases": [asdict(b) for b in detected_biases],
            "audit_contradictions": contradictions,
            "candidate_corrections": corrections,
            "legal_evidence": {
                "statistical": statistical_evidence,
                "fraud": contradiction_evidence,
                "harm": harm_evidence
            },
            "litigation_report": litigation_report,
            "system_recommendation": (
                "IMMEDIATE_PAUSE_AND_INVESTIGATE" if (detected_biases and contradictions)
                else "CONTINUE_WITH_MONITORING"
            ),
            "audit_trail_valid": self.audit_trail.verify_integrity()
        }


# =============================================================================
# 4. PRIMARY APPLICANT TRACKING SYSTEM (ATS)
# =============================================================================

class ATS:
    STAGES = ["Applied", "Screen", "Interview", "Offer", "Hired", "Rejected"]
    ALGORITHM_VERSION = "v2.0_tfidf_similarity+keyword_coverage"  # Track algorithm version

    def __init__(self, signing_key: Optional[str] = None, scorer: Optional[Any] = None,
                 log_file: Optional[str] = None, wal_path: Optional[str] = None,
                 hiring_auditor: bool = True,
                 audit_report_source: Optional[Callable[[], Optional[Dict[str, Any]]]] = None):
        """
        Every application goes through the governance kernel
        (ats_governance_kernel_bridge.ATSGovernorKernel): its forensic policies
        give a verdict, the decision is written to its hash-chained ledger, and
        a record goes to its write-ahead log (WAL).

        The WAL holds candidate ids and verdicts, so like the audit log it has
        no shared default. It comes from ``wal_path``, else the ATS_WAL_PATH
        environment variable, else the audit log's own path with
        ".kernel-wal" added, so it sits beside the audit log the caller chose.

        ``hiring_auditor`` (default on): at every batch boundary of the streaming
        monitor, run ats_hiring_decision_auditor over this ATS's decision records
        and write the result to the audit trail as a HIRING_AUDIT_BATCH event. It
        is read-only and non-authoritative (see ``_run_hiring_audit``).
        ``audit_report_source``, if given, is called at each boundary for the
        system's own self-reported audit summary; this demo writes none, so by
        default that surface is recorded as not run.
        """
        from ats_statistics import SemanticScorer
        from ats_governance_kernel_bridge import ATSGovernorKernel, WAL_PATH_ENV
        self.jobs: Dict[str, JobPosting] = {}
        self.candidates: Dict[str, Candidate] = {}
        self.decision_records: Dict[str, DecisionRecord] = {}  # NEW: immutable decisions
        # Candidates whose latest application is held for human review and not
        # yet acted on. They are the third outcome in the bias math.
        self.pending_review: set = set()
        self.audit = CryptoAuditTrail(signing_key=signing_key, log_file=log_file)
        self.governor = ATSGovernor()
        self.pipeline_orchestrator = ATSGovernorProduction(signing_key=signing_key, log_file=log_file)
        self.kernel = ATSGovernorKernel(
            wal_path=wal_path or os.environ.get(WAL_PATH_ENV) or self.audit.log_file + ".kernel-wal"
        )
        # Drop-in scorer: defaults to lexical TF-IDF; inject EmbeddingScorer for
        # semantic matching without touching any other code.
        self.scorer = scorer or SemanticScorer()
        self.hiring_auditor_enabled = hiring_auditor
        self.audit_report_source = audit_report_source

    def close(self):
        """Close the kernel's WAL file."""
        self.kernel.close()

    def create_job(self, title, department, location, description, required_keywords) -> JobPosting:
        job = JobPosting(
            job_id=str(uuid.uuid4()),
            title=title,
            department=department,
            location=location,
            description=description,
            required_keywords=required_keywords,
            created_at=datetime.now(timezone.utc).isoformat()
        )
        self.jobs[job.job_id] = job
        self.audit.log("JOB_CREATED", json.dumps({"job_id": job.job_id, "title": job.title}))
        return job

    def add_candidate(self, name, email, phone, resume_text, location_distance_miles=0.0) -> Candidate:
        c = Candidate(
            candidate_id=str(uuid.uuid4()),
            name=name,
            email=email,
            phone=phone,
            resume_text=resume_text,
            location_distance_miles=location_distance_miles
        )
        self.candidates[c.candidate_id] = c
        self.audit.log("CANDIDATE_CREATED", json.dumps({"candidate_id": c.candidate_id}))
        return c

    def apply_to_job(self, candidate_id: str, job_id: str) -> Optional[Dict[str, Any]]:
        """Apply candidate to job and record immutable decision."""
        c = self.candidates[candidate_id]
        j = self.jobs[job_id]

        if job_id not in c.applied_jobs:
            c.applied_jobs.append(job_id)

        screen = self._screen_application(c, j)
        kernel_record = self._apply_kernel_verdict(c, j, screen)
        decision_status = screen["decision_status"]

        if decision_status == "FLAG_REVIEW":
            self.pending_review.add(candidate_id)
        else:
            self.pending_review.discard(candidate_id)

        c.score = screen["keyword_score"]
        self._record_decision(c, j, screen, kernel_record)

        # Telemetry for the streaming monitor. FLAG_REVIEW is passed through as
        # its own outcome; the bias tests leave it out of the gap math.
        telemetry_candidate = {"id": candidate_id, "location_distance_miles": c.location_distance_miles}
        telemetry_decision = {
            "job_id": job_id,
            "decision": decision_status,
        }

        # Stream through pipelines
        self.pipeline_orchestrator.process_hiring_decision(telemetry_candidate, telemetry_decision)
        batch = self.governor.monitor.ingest(telemetry_candidate, telemetry_decision)
        if batch is not None and self.hiring_auditor_enabled:
            self._run_hiring_audit(batch.get("batch_number"))
        return batch

    def _screen_application(self, c: Candidate, j: JobPosting) -> Dict[str, Any]:
        """Score the application and make the first decision, before the kernel.

        Sets the candidate's stage. Returns the signals and the decision as a
        dict that the kernel step and the decision record read."""
        # --- Scoring (Phase 2) ---
        # Two complementary signals:
        #   keyword_coverage: interpretable and defensible ("matched 2 of 3 skills")
        #   semantic similarity (TF-IDF cosine): down-ranks unrelated keyword stuffing
        keyword_score = self.calculate_score(c, j)  # 0..100, +10 per matched required keyword
        keywords_matched = [kw for kw in j.required_keywords if kw.lower() in c.resume_text.lower()]
        coverage = len(keywords_matched) / len(j.required_keywords)

        sem = self.scorer.score(c.resume_text, j.required_keywords, j.description)

        # Stuffing veto via keyword DENSITY, not similarity.
        # Tested finding: TF-IDF cosine REWARDS exact-term overlap, so pasting the
        # job's own keywords scores HIGHER than a genuine resume (0.60 vs 0.31 in
        # testing). A cosine floor therefore cannot catch stuffing. Density can:
        # a resume that is mostly job-keywords with little other content is the
        # naive-stuffing signature.
        # HONEST LIMIT: density only catches LAZY stuffing. A coherent AI-generated
        # resume that embeds the keywords in plausible sentences defeats it. Closing
        # that requires AI-generated-text detection or downstream verification
        # (skills test / structured interview), neither of which is lexical.
        kw_words = set(w.lower() for kw in j.required_keywords for w in kw.split())
        resume_words = [w for w in c.resume_text.lower().split() if w.isalpha()]
        density = (
            sum(1 for w in resume_words if w in kw_words) / len(resume_words)
            if resume_words else 0.0
        )
        stuffing_suspected = coverage >= 0.6 and density > 0.5

        if stuffing_suspected:
            decision_status = "FLAG_REVIEW"
            c.stage = "Screen"  # do not auto-advance or auto-reject; route to a human
            reason = (
                f"Matched {len(keywords_matched)}/{len(j.required_keywords)} keywords but "
                f"keyword density {density:.0%} of the resume is implausibly high; "
                f"possible naive stuffing. Route to human review."
            )
            confidence = 0.4
        else:
            decision_status = "APPROVED" if keyword_score >= 20 else "REJECTED"
            c.stage = "Screen" if decision_status == "APPROVED" else "Rejected"
            reason = (
                f"Matched {len(keywords_matched)}/{len(j.required_keywords)} keywords; "
                f"similarity {sem.similarity:.3f}."
            )
            confidence = 0.6 if sem.confidence == "low" else 0.9

        return {
            "keyword_score": keyword_score,
            "keywords_matched": keywords_matched,
            "coverage": coverage,
            "sem": sem,
            "density": density,
            "decision_status": decision_status,
            "reason": reason,
            "confidence": confidence,
        }

    def _apply_kernel_verdict(self, c: Candidate, j: JobPosting, screen: Dict[str, Any]) -> Dict[str, Any]:
        """Send the screened application to the governance kernel.

        May change ``screen`` in place: an APPROVED application the kernel
        escalates becomes FLAG_REVIEW and goes back to the Screen stage.
        Returns the kernel's decision record."""
        candidate_id, job_id = c.candidate_id, j.job_id
        keyword_score = screen["keyword_score"]
        keywords_matched = screen["keywords_matched"]
        coverage = screen["coverage"]
        sem = screen["sem"]
        density = screen["density"]
        decision_status = screen["decision_status"]
        reason = screen["reason"]

        # --- Governance kernel ---
        # The kernel's forensic policies see the same signals and give a verdict;
        # the decision goes to its hash-chained ledger and WAL. The kernel can
        # only hold an application for a human: an ISOLATE (or worse) verdict on
        # an application that would have been APPROVED becomes FLAG_REVIEW. It
        # never rejects anyone. THROTTLE is recorded but changes nothing.
        from ats_governance_kernel_bridge import CandidateSignals
        from gov4_kernel import ESCALATION_THRESHOLD, verdict_severity
        kernel_record = self.kernel.evaluate_candidate(CandidateSignals(
            candidate_id=candidate_id,
            job_id=job_id,
            keyword_score=keyword_score,
            keyword_coverage=coverage,
            semantic_similarity=sem.similarity,
            keyword_density=density,
            decision=decision_status,
            confidence="low" if sem.confidence == "low" else "high",
            algorithm_version=self.ALGORITHM_VERSION,
            location_distance_miles=c.location_distance_miles,
            reason=reason,
            resume_word_count=len(c.resume_text.split()),
            matched_terms=keywords_matched,
            missing_terms=[kw for kw in j.required_keywords if kw not in keywords_matched],
        ))
        kernel_verdict = kernel_record["verdict"]
        if decision_status == "APPROVED" and verdict_severity(kernel_verdict) >= ESCALATION_THRESHOLD:
            decision_status = "FLAG_REVIEW"
            c.stage = "Screen"
            reason += (f" Governance kernel verdict {kernel_verdict} "
                       f"({kernel_record['flag_reason']}): held for human review.")
            screen["decision_status"] = decision_status
            screen["reason"] = reason
        return kernel_record

    def _record_decision(self, c: Candidate, j: JobPosting, screen: Dict[str, Any],
                         kernel_record: Dict[str, Any]) -> None:
        """Store the immutable decision record and write it to the signed audit trail."""
        candidate_id, job_id = c.candidate_id, j.job_id
        score = screen["keyword_score"]
        decision_status = screen["decision_status"]
        kernel_verdict = kernel_record["verdict"]

        # Create immutable decision record (fixes CRIT-005)
        decision_record = DecisionRecord(
            candidate_id=candidate_id,
            job_id=job_id,
            score=score,
            decision=decision_status,
            keywords_matched=screen["keywords_matched"],
            evaluated_at=datetime.now(timezone.utc).isoformat(),
            algorithm_version=self.ALGORITHM_VERSION,
            confidence=screen["confidence"],
            reason=screen["reason"],
            location_distance_miles=c.location_distance_miles,
            kernel_verdict=kernel_verdict,
            kernel_flag_reason=kernel_record["flag_reason"],
            kernel_block_hash=kernel_record["block_hash"],
        )
        self.decision_records[candidate_id + "_" + job_id] = decision_record

        self.audit.log("APPLICATION_SUBMITTED", json.dumps({
            "candidate_id": candidate_id,
            "job_id": job_id,
            "score": score,
            "similarity": screen["sem"].similarity,
            "decision": decision_status,
            "kernel_verdict": kernel_verdict,
            "kernel_block_hash": kernel_record["block_hash"],
        }))

    def _hiring_audit_records(self):
        """Candidates and decisions for the auditor, from memory: the fields its checks
        read (id, name, distance; job, decision, score), nothing else."""
        candidates = [
            {"id": c.candidate_id, "name": c.name,
             "location_distance_miles": c.location_distance_miles}
            for c in self.candidates.values()
        ]
        decisions = [
            {"candidate_id": d.candidate_id, "job_id": d.job_id,
             "decision": d.decision, "score": d.score}
            for d in self.decision_records.values()
        ]
        return candidates, decisions

    def _run_hiring_audit(self, batch_number: Optional[int]) -> None:
        """Run the hiring decision auditor once and record the result.

        Read-only: it runs after the decision is made, logged and streamed, reads
        only in-memory records, and its only write is one audit-trail event
        (HIRING_AUDIT_BATCH, or HIRING_AUDIT_FAILED if it raised). Nothing reads
        that event back; no decision, score, stage or kernel verdict depends on it,
        and nothing goes to the governance kernel. A failure is logged and recorded,
        never raised into apply_to_job.
        """
        try:
            from ats_hiring_decision_auditor import HiringDecisionAuditor, live_batch_summary
            candidates, decisions = self._hiring_audit_records()
            report = self.audit_report_source() if self.audit_report_source else None
            result = HiringDecisionAuditor().audit(candidates, decisions, report)
            summary = live_batch_summary(result, batch_number=batch_number,
                                         audit_report_supplied=report is not None)
            self.audit.log("HIRING_AUDIT_BATCH", json.dumps(summary, sort_keys=True, default=str),
                           severity="WARN" if summary["status"] == "FINDINGS" else "INFO")
        except Exception as exc:
            logger.exception("hiring decision auditor failed at batch %s", batch_number)
            try:
                self.audit.log("HIRING_AUDIT_FAILED", json.dumps({
                    "authoritative": False,
                    "batch_number": batch_number,
                    "error": f"{type(exc).__name__}: {exc}",
                }, sort_keys=True), severity="WARN")
            except Exception:
                logger.exception("could not record HIRING_AUDIT_FAILED at batch %s", batch_number)

    def calculate_score(self, candidate: Candidate, job: JobPosting) -> float:
        """Calculate score with validation (fixes HIGH-007)."""
        # Validate inputs
        assert candidate.resume_text is not None and isinstance(candidate.resume_text, str), \
            "resume_text is required and must be string"
        assert len(candidate.resume_text) > 0, "resume_text must not be empty"
        assert job.required_keywords is not None and len(job.required_keywords) > 0, \
            "required_keywords is required and must not be empty"
        
        resume = candidate.resume_text.lower().strip()
        if not resume:
            return 0.0
        
        score = 0
        for kw in job.required_keywords:
            assert isinstance(kw, str) and len(kw) > 0, f"Invalid keyword: {kw}"
            if kw.lower() in resume:
                score += 10
        
        # Bound score
        return min(score, 100)  # Cap at 100

    def move_stage(self, candidate_id, stage):
        if stage not in self.STAGES:
            raise ValueError("Invalid stage")

        c = self.candidates[candidate_id]
        old = c.stage
        c.stage = stage
        # A person has now acted on this candidate, so any hold for review is over.
        self.pending_review.discard(candidate_id)
        self.audit.log("STAGE_CHANGED", json.dumps({
            "candidate_id": candidate_id,
            "old_stage": old,
            "new_stage": stage
        }))

    def schedule_interview(self, candidate_id, date):
        c = self.candidates[candidate_id]
        c.interview_date = date
        self.audit.log("INTERVIEW_SCHEDULED", json.dumps({
            "candidate_id": candidate_id,
            "date": date
        }))

    def search_candidates(self, keyword: str) -> List[Candidate]:
        keyword = keyword.lower()
        return [
            c for c in self.candidates.values()
            if keyword in c.name.lower()
            or keyword in c.resume_text.lower()
            or keyword in c.email.lower()
        ]

    def candidates_by_stage(self, stage) -> List[Candidate]:
        return [c for c in self.candidates.values() if c.stage == stage]

    def dashboard(self):
        print("ATS DASHBOARD")
        print("Jobs:", len(self.jobs))
        print("Candidates:", len(self.candidates))
        for s in self.STAGES:
            print(s, len(self.candidates_by_stage(s)))

    def top_candidates(self, limit=10) -> List[Candidate]:
        return sorted(self.candidates.values(), key=lambda x: x.score, reverse=True)[:limit]

    def export_candidates_csv(self, filename="candidates.csv"):
        with open(filename, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["ID", "Name", "Email", "Phone", "Stage", "Score", "Interview"])
            for c in self.candidates.values():
                w.writerow([c.candidate_id, c.name, c.email, c.phone, c.stage, c.score, c.interview_date])

    def save_json(self, filename="ats.json"):
        data = {
            "jobs": [asdict(j) for j in self.jobs.values()],
            "candidates": [asdict(c) for c in self.candidates.values()],
            "decisions": [asdict(d) for d in self.decision_records.values()]
        }
        with open(filename, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    def load_json(self, filename="ats.json"):
        if not os.path.exists(filename):
            return

        with open(filename, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.jobs = {j["job_id"]: JobPosting(**j) for j in data["jobs"]}
        self.candidates = {c["candidate_id"]: Candidate(**c) for c in data["candidates"]}

    def run_system_wide_audit(self, audit_report_fixture: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Runs audit vectors through both orchestrators."""
        telemetry_candidates = []
        telemetry_decisions = []

        for c in self.candidates.values():
            telemetry_candidates.append({"id": c.candidate_id, "location_distance_miles": c.location_distance_miles})
            if c.candidate_id in self.pending_review:
                outcome = "FLAG_REVIEW"  # held for a human, not decided: left out of the gap math
            else:
                outcome = "APPROVED" if c.stage != "Rejected" else "REJECTED"
            telemetry_decisions.append({"decision": outcome})

        governor_output = self.governor.full_audit(telemetry_candidates, telemetry_decisions, audit_report_fixture)
        production_pipeline_output = self.pipeline_orchestrator.run_full_audit(
            telemetry_candidates, telemetry_decisions, audit_report_fixture
        )
        
        return {
            "batch_audit": governor_output,
            "production_pipeline_audit": production_pipeline_output
        }


# =============================================================================
# 5. INTEGRATED VERIFICATION RUNNER
# =============================================================================

if __name__ == "__main__":
    print("🚀 Initializing Remediated ATS Governor Framework...")
    
    # No key is written into the source. The demo uses AUDIT_KEY when it is
    # set, and otherwise a random key that exists only for this run.
    demo_key = os.environ.get("AUDIT_KEY") or secrets.token_hex(32)
    # Likewise no fixed log location: ATS_AUDIT_LOG_PATH when it is set,
    # otherwise a new private directory made for this run.
    demo_log = os.environ.get(AUDIT_LOG_PATH_ENV) or os.path.join(
        tempfile.mkdtemp(prefix="ats-audit-"), "audit.log")
    print(f"Audit log: {demo_log}")

    system = ATS(signing_key=demo_key, log_file=demo_log)

    job = system.create_job(
        title="Principal AI Research Engineer",
        department="Core Intelligence",
        location="San Francisco HQ",
        description="Must be skilled in building compliant AI workflows using Python.",
        required_keywords=["Python", "AI", "Compliance"]
    )

    print("\n📥 Simulating hiring stream with input validation...")
    for index in range(100):
        is_remote_profile = (index % 3 == 0)
        distance = 150.0 if is_remote_profile else 25.0
        
        resume_content = "Experienced Engineer working with Python, AI systems, and Governance frameworks."
        if is_remote_profile:
            resume_content = "Legacy engineer who does not match core keyword specs."

        candidate = system.add_candidate(
            name=f"Candidate Profile {index}",
            email=f"user_{index}@intelligence.io",
            phone="555-0199",
            resume_text=resume_content,
            location_distance_miles=distance
        )
        
        alert_snapshot = system.apply_to_job(candidate.candidate_id, job.job_id)
        if alert_snapshot and alert_snapshot.get("status") == "ALERT":
            print(f"⚠️  [Streaming Event Triggered] Disparity at index: {index}")

    print("\n📊 Executing Audit with Cryptographic Verification...")
    mock_external_compliance_log = {"approval_rate": 0.95, "timestamp": datetime.now(timezone.utc).isoformat()}
    audit_bundle = system.run_system_wide_audit(mock_external_compliance_log)

    print("\n=====================================================================")
    print("                      GENERATED LITIGATION REPORT                    ")
    print("=====================================================================")
    print(audit_bundle["batch_audit"]["litigation_report"])
    
    print("\n=====================================================================")
    print("                  AUDIT TRAIL INTEGRITY VERIFICATION                ")
    print("=====================================================================")
    integrity = system.audit.verify_integrity()
    print(f"Status: {integrity['status']}")
    print(f"Valid: {integrity['valid']}")
    print(f"Total Events: {integrity['total_events']}")
    if integrity['violations']:
        print(f"Violations: {len(integrity['violations'])}")
        for v in integrity['violations']:
            print(f"  - Seq {v['sequence']}: {v['error']}")
    
    print("\n=====================================================================")
    print("                     PRODUCTION ENFORCEMENT SUMMARY                  ")
    print("=====================================================================")
    print(f"Status Recommendation : {audit_bundle['production_pipeline_audit']['system_recommendation']}")
    print(f"Detected Contradictions: {len(audit_bundle['production_pipeline_audit']['audit_contradictions'])}")
    print(f"Audit Trail Valid: {audit_bundle['production_pipeline_audit']['audit_trail_valid']['valid']}")
    system.close()
    print("System execution completed with improvements applied.")
