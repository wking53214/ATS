"""ATS.apply_to_job runs every application through the governance kernel.

Until 2026-12-01 the kernel bridge was a separate demo that only ever saw hand-made signals. These tests pin that
the real ATS now calls it: each application gets a kernel verdict, a hash-chained ledger entry and a WAL record, an
ISOLATE verdict holds an application for a human, and the kernel never rejects anyone.
"""

import json
import os
import secrets

import pytest

from ats_governance_kernel_bridge import WAL_PATH_ENV
from ats_governor_fixed import ATS

KEYWORDS = ["Python", "SQL", "forecasting", "governance", "Tableau"]
DESCRIPTION = "Python SQL forecasting governance Tableau analyst"

# A long, ordinary resume that matches every keyword: no policy fires.
GENUINE = ("Operations analyst for nine years. I built the weekly staffing forecasting model in Python and SQL, "
           "moved the reporting from spreadsheets to Tableau, and wrote the data governance checklist the "
           "team still uses. Before that I ran scheduling for a call center of two hundred agents, handled "
           "vendor reconciliations, and trained new supervisors on the reporting tools and the review process "
           "we used every Monday morning with the site leaders and finance partners.")
# Short and built from the posting: the kernel's synthetic-alignment policy fires (ISOLATE).
SYNTHETIC = "Analyst: Python, SQL, forecasting, governance and Tableau for the team."
# Nothing in common with the posting: rejected on score.
OFF_TOPIC = "Pastry chef. Laminated doughs, wedding cakes, and a busy weekend brunch service."


@pytest.fixture(autouse=True)
def _no_wal_env(monkeypatch):
    monkeypatch.delenv(WAL_PATH_ENV, raising=False)


def _system(tmp_path, **kwargs):
    return ATS(signing_key=secrets.token_hex(16), log_file=str(tmp_path / "audit.log"), **kwargs)


def _apply(system, job, resume):
    cand = system.add_candidate("Name", "n@example.org", "555", resume, 5.0)
    system.apply_to_job(cand.candidate_id, job.job_id)
    return cand, system.decision_records[cand.candidate_id + "_" + job.job_id]


def _wal(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def test_the_wal_sits_beside_the_audit_log_by_default(tmp_path):
    system = _system(tmp_path)
    try:
        assert system.kernel.wal.path == str(tmp_path / "audit.log") + ".kernel-wal"
    finally:
        system.close()


def test_wal_path_argument_and_env_var_are_honoured(tmp_path, monkeypatch):
    system = _system(tmp_path, wal_path=str(tmp_path / "given.wal"))
    system.close()
    assert system.kernel.wal.path == str(tmp_path / "given.wal")
    monkeypatch.setenv(WAL_PATH_ENV, str(tmp_path / "env.wal"))
    system = _system(tmp_path)
    system.close()
    assert system.kernel.wal.path == str(tmp_path / "env.wal")


def test_every_application_reaches_the_kernel_ledger_and_wal(tmp_path):
    system = _system(tmp_path)
    job = system.create_job("Analyst", "Ops", "HQ", DESCRIPTION, KEYWORDS)
    records = [_apply(system, job, text)[1] for text in (GENUINE, SYNTHETIC, OFF_TOPIC)]
    system.close()

    wal = _wal(system.kernel.wal.path)
    assert [w["candidate_id"] for w in wal] == [r.candidate_id for r in records]
    for record, entry in zip(records, wal):
        assert record.kernel_verdict == entry["verdict"]
        assert record.kernel_block_hash == entry["block_hash"]
        assert system.kernel.store.verify_chain(record.candidate_id) == (True, None)


def test_an_isolate_verdict_holds_an_application_that_would_have_been_approved(tmp_path):
    system = _system(tmp_path)
    job = system.create_job("Analyst", "Ops", "HQ", DESCRIPTION, KEYWORDS)
    cand, record = _apply(system, job, SYNTHETIC)
    system.close()
    assert record.kernel_verdict == "ISOLATE"
    assert record.kernel_flag_reason == "synthetic_alignment_signature"
    assert record.decision == "FLAG_REVIEW"
    assert cand.stage == "Screen"
    assert "held for human review" in record.reason
    assert cand.candidate_id in system.pending_review


def test_a_clean_application_is_unchanged_by_the_kernel(tmp_path):
    system = _system(tmp_path)
    job = system.create_job("Analyst", "Ops", "HQ", DESCRIPTION, KEYWORDS)
    _, record = _apply(system, job, GENUINE)
    system.close()
    assert record.kernel_verdict == "ALLOW"
    assert record.decision == "APPROVED"


def test_the_kernel_never_turns_a_rejection_into_anything_else(tmp_path):
    system = _system(tmp_path)
    job = system.create_job("Analyst", "Ops", "HQ", DESCRIPTION, KEYWORDS)
    _, record = _apply(system, job, OFF_TOPIC)
    system.close()
    assert record.decision == "REJECTED"


def test_the_kernel_verdict_is_in_the_signed_audit_trail(tmp_path):
    system = _system(tmp_path)
    job = system.create_job("Analyst", "Ops", "HQ", DESCRIPTION, KEYWORDS)
    _, record = _apply(system, job, SYNTHETIC)
    system.close()
    submitted = [e for e in system.audit.events if e["event_type"] == "APPLICATION_SUBMITTED"]
    details = json.loads(submitted[-1]["details"])
    assert details["kernel_verdict"] == "ISOLATE"
    assert details["kernel_block_hash"] == record.kernel_block_hash
    assert system.audit.verify_integrity()["valid"]


def test_the_wal_file_is_owner_only(tmp_path):
    system = _system(tmp_path)
    system.close()
    assert os.stat(system.kernel.wal.path).st_mode & 0o777 == 0o600
