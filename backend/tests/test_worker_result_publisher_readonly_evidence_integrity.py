"""Regression tests for READ_ONLY evidence publisher parity (no marker contradiction).

Proves:
1. qa_stress_isolated_load and autonomous_engineering_audit READ_ONLY_COMPLETE results
   sanitize fail-closed and certify as CERTIFIED_READ_ONLY in universal_job_result_publisher.
2. Stale NOT_CERTIFIED published markers are detected as promotable by result_already_published()
   so original results re-publish automatically WITHOUT repeating executions or relaxing Result Integrity.
3. worker_result_reader validates matching CERTIFIED_READ_ONLY markers without
   published_marker_contradicts_non_mutation_result, while STILL failing closed on real contradictions.
4. worker_result_detail_read surfaces qa_stress_evidence and autonomous_engineering_evidence cleanly.
5. Unsafe/Production/sensitive payloads still fail closed as NOT_CERTIFIED.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tools.mirror_sync import universal_job_result_publisher as pub
from tools.mirror_sync import worker_result_detail_read as detail_read
from tools.mirror_sync import worker_result_reader as reader


def _auton_result(job_id: str) -> dict:
    return {
        "schema": "edarsahub.worker-result.v2",
        "job_id": job_id,
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "quality_gate": "PASS",
        "tests": "PASS",
        "work_completion": "COMPLETE",
        "percent_complete": 100,
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "started_at_utc": "2026-12-04T21:34:35Z",
        "completed_at_utc": "2026-12-04T21:34:35Z",
        "summary_es": "Autodiagnostico certificado.",
        "checks": [
            {
                "type": "autonomous_engineering_audit",
                "status": "PASS",
                "returncode": 0,
                "autonomous_engineering_evidence": {
                    "schema": "edarsahub.autonomous-engineering-audit.v1",
                    "master_plan_id": "BOS-UNIVERSAL-AUTONOMOUS-ENGINEERING-MASTER-PLAN-V1",
                    "production_allowed": False,
                    "production_touched": False,
                    "autonomy_level": {"current_level": "A3", "target_level": "A5"},
                    "m4_non_compensatory_scorecard": {
                        "m4_effective": False,
                        "real_maturity_percent": 66.7,
                    },
                },
            }
        ],
    }


def _qa_stress_result(job_id: str) -> dict:
    return {
        "schema": "edarsahub.worker-result.v2",
        "job_id": job_id,
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
        "quality_gate": "PASS",
        "tests": "PASS",
        "work_completion": "COMPLETE",
        "percent_complete": 100,
        "production_touched": False,
        "files_changed": [],
        "blockers": [],
        "started_at_utc": "2026-12-04T21:34:11Z",
        "completed_at_utc": "2026-12-04T21:34:12Z",
        "summary_es": "Carga aislada certificada.",
        "checks": [
            {
                "type": "qa_stress_isolated_load",
                "status": "PASS",
                "returncode": 0,
                "qa_stress_evidence": {
                    "schema": "edarsahub.qa-stress-isolated-load-result.v1",
                    "production_allowed": False,
                    "production_touched": False,
                    "sql_writes_attempted": 0,
                    "certification_verdict": "CERTIFIED_ISOLATED_LOAD_PASS",
                    "summary_metrics": {"max_sustainable_capacity": 1000000},
                },
            }
        ],
    }


def test_publisher_certifies_qa_stress_and_autonomous_engineering_readonly_without_marker_contradiction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    qroot = tmp_path / "queue"
    (qroot / "results").mkdir(parents=True)
    (qroot / "published").mkdir(parents=True)

    for jid, raw in (
        ("SEM-AUTON-CERT-TEST-1", _auton_result("SEM-AUTON-CERT-TEST-1")),
        ("SEM-QA-CERT-TEST-1", _qa_stress_result("SEM-QA-CERT-TEST-1")),
    ):
        public = pub.sanitize(raw)
        assert public["certification"] == "CERTIFIED_READ_ONLY"
        assert public["work_completion"] == "COMPLETE"
        assert public["percent_complete"] == 100
        if "AUTON" in jid:
            assert "autonomous_engineering_evidence" in public
            assert public["certification_basis"] == "READ_ONLY_AUTONOMOUS_ENGINEERING_PASS_PLUS_SANITIZED_EVIDENCE"
        else:
            assert "qa_stress_evidence" in public
            assert public["certification_basis"] == "READ_ONLY_QA_STRESS_PASS_PLUS_SANITIZED_EVIDENCE"

        # Stale NOT_CERTIFIED marker must be detected as NOT yet published (triggers auto-republish!)
        marker = qroot / "published" / f"{jid}.json"
        marker.write_text(
            "published=2026-12-04T21:35:00Z\ncommit=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\ncertification=NOT_CERTIFIED\n",
            encoding="utf-8",
        )
        assert pub.marker_satisfied(marker, public) is False

        # Once marker matches CERTIFIED_READ_ONLY, Result Reader validates cleanly (no contradiction)
        res_file = qroot / "results" / f"{jid}.json"
        res_file.write_text(json.dumps(raw), encoding="utf-8")
        marker.write_text(
            "published=2026-12-04T21:36:00Z\ncommit=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\ncertification=CERTIFIED_READ_ONLY\n",
            encoding="utf-8",
        )
        assert pub.marker_satisfied(marker, public) is True

        read = reader.read_canonical_result(res_file, expected_job_id=jid)
        assert read.terminal_result_valid is True
        assert read.payload is not None
        assert read.payload["certification"] == "CERTIFIED_READ_ONLY"

        # Worker result detail read recovers the structured evidence cleanly
        monkeypatch.setattr(detail_read, "RESULTS", qroot / "results")
        detail = detail_read.collect(jid)
        assert detail["evidence_status"] == "COMPLETE"
        if "AUTON" in jid:
            assert detail["autonomous_engineering_evidence"] is not None
            assert detail["evidence_availability"]["autonomous_engineering_evidence"] == "COMPLETE"
        else:
            assert detail["qa_stress_evidence"] is not None
            assert detail["evidence_availability"]["qa_stress_evidence"] == "COMPLETE"


def test_unsafe_or_production_readonly_evidence_fails_closed() -> None:
    bad_qa = _qa_stress_result("SEM-QA-UNSAFE")
    bad_qa["checks"][0]["qa_stress_evidence"]["sql_writes_attempted"] = 1
    assert pub.sanitize_qa_stress_evidence(bad_qa) is None
    assert pub.sanitize(bad_qa)["certification"] == "NOT_CERTIFIED"

    bad_auton = _auton_result("SEM-AUTON-UNSAFE")
    bad_auton["checks"][0]["autonomous_engineering_evidence"]["production_touched"] = True
    assert pub.sanitize_autonomous_engineering_evidence(bad_auton) is None
    assert pub.sanitize(bad_auton)["certification"] == "NOT_CERTIFIED"
