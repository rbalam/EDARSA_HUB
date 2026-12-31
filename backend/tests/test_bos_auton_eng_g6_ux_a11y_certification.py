"""Hermetic tests for BOS-AUTON-ENG-G6-UX-A11Y-AND-GATE19-HARDENING-R1.

Verifies real frontend UX/usability/accessibility certification (validate_ux_accessibility.js),
fail-closed behavior when UX verifier fails or is absent, and fail-closed sustained autonomy
window evaluation in autonomous_engineering.py.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from backend.modules.agent_harness import autonomous_engineering as ae


def test_real_frontend_ux_usability_accessibility_verifier_passes(tmp_path: Path) -> None:
    # Without certified frontend_build evidence in state_root, fails closed even when static UX/a11y passes
    partial = ae.evaluate_ux_usability_accessibility(REPO_ROOT, tmp_path)
    assert partial["static_ux_a11y_passed"] is True, partial
    assert partial["frontend_build_certified"] is False
    assert partial["certified"] is False
    assert partial["a11y_error_count"] == 0
    assert partial["a11y_files_checked"] >= 7
    assert partial["ux_pages_passed"] >= 7
    assert partial["production_touched"] is False

    # With certified frontend_build evidence in state_root/results, UX/a11y certifies cleanly
    res_dir = tmp_path / "results"
    res_dir.mkdir(parents=True, exist_ok=True)
    (res_dir / "G6-FRONTEND-BUILD-CERT.json").write_text(
        json.dumps({"job_id": "G6-FRONTEND-BUILD-CERT", "build": "PASS", "tests": "PASS", "production_touched": False}),
        encoding="utf-8",
    )
    out = ae.evaluate_ux_usability_accessibility(REPO_ROOT, tmp_path)
    assert out["certified"] is True, out
    assert out["status"] == "PASS"
    assert out["frontend_build_certified"] is True
    assert out["production_touched"] is False


def test_ux_verifier_fails_closed_when_missing(tmp_path: Path) -> None:
    out = ae.evaluate_ux_usability_accessibility(tmp_path, tmp_path)
    assert out["certified"] is False
    assert out["status"] == "MISSING_VERIFIER"
    assert out["production_touched"] is False


def test_sustained_autonomy_window_is_strictly_non_compensatory(tmp_path: Path) -> None:
    # Empty queue must fail closed
    empty = ae.evaluate_sustained_autonomy_window(
        state_root=tmp_path,
        handoff_triage={"unassigned_no_executor_count": 0},
        handoff_graph={"cycle_count": 0},
        lessons_count=5,
        ux_certified=True,
    )
    assert empty["proven"] is False
    assert "multi_domain_certified_jobs_min_3" in empty["unmet_criteria"]
    assert "qa_stress_1m_and_emergency_stop_certified" in empty["unmet_criteria"]

    # Populate 3 certified domains + 1M load + emergency stop
    res_dir = tmp_path / "results"
    pub_dir = tmp_path / "published"
    res_dir.mkdir(parents=True, exist_ok=True)
    pub_dir.mkdir(parents=True, exist_ok=True)

    jobs = [
        ("MASTER-DATA-CERT-1", {"job_id": "MASTER-DATA-CERT-1", "production_touched": False, "checks": []}),
        ("COMPRAS-CERT-1", {"job_id": "COMPRAS-CERT-1", "production_touched": False, "checks": []}),
        (
            "BOS_QA_STRESS-LOAD-1M",
            {
                "job_id": "BOS_QA_STRESS-LOAD-1M",
                "production_touched": False,
                "checks": [
                    {
                        "type": "qa_stress_isolated_load",
                        "status": "PASS",
                        "qa_stress_evidence": {
                            "status": "COMPLETED_CERTIFIED",
                            "summary_metrics": {"highest_tier_completed": 1_000_000},
                        },
                    }
                ],
            },
        ),
        (
            "BOS_QA_STRESS-STOP-1",
            {
                "job_id": "BOS_QA_STRESS-STOP-1",
                "production_touched": False,
                "checks": [
                    {
                        "type": "qa_stress_isolated_load",
                        "status": "PASS",
                        "qa_stress_evidence": {
                            "status": "EMERGENCY_STOP_CERTIFIED",
                            "recovery_evidence": {"recovery_verified": True},
                        },
                    }
                ],
            },
        ),
    ]
    for jid, payload in jobs:
        (res_dir / f"{jid}.json").write_text(json.dumps(payload), encoding="utf-8")
        (pub_dir / f"{jid}.json").write_text("published=2026-12-05T00:00:00Z\ncertification=CERTIFIED_READ_ONLY\n", encoding="utf-8")

    ok = ae.evaluate_sustained_autonomy_window(
        state_root=tmp_path,
        handoff_triage={"unassigned_no_executor_count": 0},
        handoff_graph={"cycle_count": 0},
        lessons_count=5,
        ux_certified=True,
    )
    assert ok["proven"] is False
    assert "knowledge_loop_lessons_min_5" in ok["unmet_criteria"]
    assert ok["verified_knowledge_lessons_count"] == 0
    assert ok["certified_domains_count"] >= 3

    # Flipping UX off MUST immediately fail closed
    no_ux = ae.evaluate_sustained_autonomy_window(
        state_root=tmp_path,
        handoff_triage={"unassigned_no_executor_count": 0},
        handoff_graph={"cycle_count": 0},
        lessons_count=5,
        ux_certified=False,
    )
    assert no_ux["proven"] is False
    assert "ux_usability_accessibility_certified" in no_ux["unmet_criteria"]



def test_knowledge_lesson_count_requires_certified_incident_and_result(tmp_path: Path, monkeypatch) -> None:
    from hashlib import sha256
    from tools.mirror_sync.worker_maintenance_history_readonly import count_verified_knowledge_lessons

    def write(rel, payload):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    source = "JOB-FAILED-001"
    repair = "JOB-REPAIR-001"
    commit = "b" * 40
    common = {"schema": "edarsahub.worker-result.v2", "production_touched": False,
              "completed_at_utc": "2026-12-05T00:00:00Z"}
    write(f"results/{source}.json", {**common, "job_id": source, "status": "GIT_TESTS_FAILED",
          "tests": "FAIL", "quality_gate": "FAIL", "certification": "NOT_CERTIFIED",
          "blockers": ["check_failed:pytest"], "work_completion": "NOT_CERTIFIED", "percent_complete": 80})
    repaired = {**common, "job_id": repair, "status": "INTEGRATED", "tests": "PASS",
                "quality_gate": "PASS", "certification": "CERTIFIED", "blockers": [],
                "work_completion": "COMPLETE", "percent_complete": 100, "development_sha": commit,
                "files_changed": ["backend/test.py"]}
    result_path = write(f"results/{repair}.json", repaired)
    write(f"published_results/{repair}.json", repaired)
    write(f"published/{repair}.json", {"job_id": repair, "status": "PUBLISHED",
          "certification": "CERTIFIED", "commit": "c" * 40,
          "result_sha256": sha256(result_path.read_bytes()).hexdigest()})
    write(f"test_attestations/{commit}.json", {"schema": "edarsahub.test-attestation.v1",
          "job_id": repair, "source_sha": commit, "tests": "PASS", "quality_gate": "PASS",
          "production_touched": False, "files_changed": repaired["files_changed"]})
    lesson = {"schema": "edarsahub.worker-knowledge-lesson.v1", "certification": "CERTIFIED",
              "source_job_id": source, "certified_repair_job_id": repair, "problem_signature": "SIG:TEST",
              "certified_commit_sha": commit, "production_touched": False}
    write("maintenance/knowledge_lessons/LESSON-ONE.json", lesson)
    assert count_verified_knowledge_lessons(tmp_path) == 0
    incident = {"state": "CERTIFIED", "source_job_id": source, "repair_job_id": repair,
                "problem_signature": "SIG:TEST", "production_touched": False,
                "repair_commit_sha": commit, "repair_result_sha256": sha256(result_path.read_bytes()).hexdigest()}
    write("maintenance/incidents/INC-ONE.json", incident)
    assert count_verified_knowledge_lessons(tmp_path) == 1
    from tools.mirror_sync import worker_repair_auto_loop as auto_loop
    import pytest
    lessons_dir = tmp_path / "maintenance" / "knowledge_lessons"
    # Curated evidence must match the actual incident, repair and commit.
    with monkeypatch.context() as mp:
        mp.setattr(auto_loop.maintenance, "INCIDENT_DIR", tmp_path / "maintenance" / "incidents")
        mp.setattr(auto_loop, "DYNAMIC_LESSONS_DIR", lessons_dir)
        assert auto_loop.record_certified_repair_lesson("INC-ONE")["status"] == "CAUSAL_EVIDENCE_REQUIRED"
        (lessons_dir / "LESSON-ONE.json").unlink()
        curated = {**lesson, "lesson_id": "LESSON-CURATED-TEST", "failure_class": "TEST_FAILURE",
                   "root_cause": "Regression", "reusable_guardrail": "Existing test",
                   "prevention_rule": "Keep regression test"}
        mp.setattr(auto_loop, "CANONICAL_KNOWLEDGE_LESSONS", ({**curated, "certified_commit_sha": "d" * 40},))
        assert auto_loop.record_certified_repair_lesson("INC-ONE")["status"] == "CAUSAL_EVIDENCE_REQUIRED"
        assert not list(lessons_dir.glob("*.json"))
        mp.setattr(auto_loop, "CANONICAL_KNOWLEDGE_LESSONS", (curated,))
        captured = auto_loop.record_certified_repair_lesson("INC-ONE")
        assert captured["status"] == "RECORDED"
        assert auto_loop.record_certified_repair_lesson("INC-ONE")["status"] == "ALREADY_RECORDED"
        assert len(list(lessons_dir.glob("*.json"))) == 1
        assert count_verified_knowledge_lessons(tmp_path) == 1
        (lessons_dir / (captured["lesson_id"] + ".json")).unlink()
    write("maintenance/knowledge_lessons/LESSON-ONE.json", lesson)
    kwargs = dict(lesson_id="LESSON-VERIFIED", failure_class="TEST_FAILURE", problem_signature="SIG:TEST",
                  root_cause="Regression", source_job_id=source, certified_repair_job_id=repair,
                  reusable_guardrail="Existing test", prevention_rule="Keep regression test",
                  certified_commit_sha=commit, lessons_dir=lessons_dir)
    saved = auto_loop.record_dynamic_knowledge_lesson(**kwargs)
    assert auto_loop.record_dynamic_knowledge_lesson(**kwargs) == saved
    from modules.agent_harness import autonomous_engineering as ae
    legacy = dict(state_root=tmp_path, problem_signature="SIG:TEST", root_cause="Regression",
                  bounded_context="WORKER_CONTROL_PLANE", repair_summary="Regression repair",
                  source_job_id=source, terminal_certification="CERTIFIED", tests_passed=True,
                  verification_tests=["backend/test.py"], reusable_conditions=["Keep regression test"],
                  head_sha=commit, certified_repair_job_id=repair, lesson_id="LESSON-VERIFIED",
                  failure_class="TEST_FAILURE", reusable_guardrail="Existing test",
                  prevention_rule="Keep regression test")
    assert ae.record_certified_knowledge_lesson(**legacy) == saved
    with pytest.raises(ae.AutonomousEngineeringError, match="KNOWLEDGE_LESSON_PROVENANCE_REQUIRED"):
        ae.record_certified_knowledge_lesson(**{**legacy, "certified_repair_job_id": "MISSING-REPAIR"})
    assert not list(lessons_dir.glob("KL-*.json"))
    with pytest.raises(ValueError, match="KNOWLEDGE_LESSON_IDEMPOTENCY_CONFLICT"):
        auto_loop.record_dynamic_knowledge_lesson(**{**kwargs, "root_cause": "Conflicting claim"})
    assert auto_loop.lookup_canonical_lesson(problem_signature="SIG:TEST", lessons_dir=lessons_dir) == saved
    assert count_verified_knowledge_lessons(tmp_path) == 1
    write("maintenance/knowledge_lessons/LESSON-DUPLICATE.json", lesson)
    assert count_verified_knowledge_lessons(tmp_path) == 1
    write("maintenance/incidents/INC-ONE.json", {**incident, "repair_result_sha256": "0" * 64})
    assert count_verified_knowledge_lessons(tmp_path) == 0
    assert not any(row.get("certified_repair_job_id") == repair for row in auto_loop.list_knowledge_lessons(lessons_dir=lessons_dir))
