"""M12: Pruebas de certificación de disponibilidad para pruebas humanas coordinando
`reporte_fallos`, Knowledge Loop, `AGENT_STORAGE_POLICY_V1`, Máximas de Oro y evidencias certificadas.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (str(REPO_ROOT), str(BACKEND_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

from modules.reporte_fallos.readiness import (
    DEFAULT_REQUIRED_CERTIFIED_JOBS,
    SCHEMA_HUMAN_TEST_READINESS,
    evaluate_human_testing_readiness,
    verify_fault_reporting_subsystem,
)


def _seed_published_certified(state_root: Path, job_ids) -> None:
    pub = state_root / "published"
    pub.mkdir(parents=True, exist_ok=True)
    for idx, jid in enumerate(job_ids):
        (pub / f"{jid}.json").write_text(
            f"published=2026-12-18T07:00:0{idx}Z\ncommit={'a' * 39}{idx}\ncertification=CERTIFIED\n",
            encoding="utf-8",
        )


def test_fault_reporting_subsystem_privacy_rbac_and_credential_guards():
    res = verify_fault_reporting_subsystem(REPO_ROOT)
    assert res["status"] == "PASS"
    assert res["valid_intake_ok"] is True
    assert res["credential_guard_ok"] is True
    assert res["rbac_guard_ok"] is True
    assert res["ui_privacy_ok"] is True
    assert res["issues"] == []


def test_human_testing_readiness_passes_when_all_canonical_gates_are_certified(tmp_path):
    qroot = tmp_path / "queue"
    _seed_published_certified(qroot, DEFAULT_REQUIRED_CERTIFIED_JOBS)

    report = evaluate_human_testing_readiness(
        repo_root=REPO_ROOT,
        state_root=qroot,
        storage_snapshot={"used_percent": 82.0, "warn_percent": 80.0, "block_percent": 90.0, "status": "WARNING"},
    )
    assert report["schema"] == SCHEMA_HUMAN_TEST_READINESS
    assert report["verdict"] == "READY_FOR_HUMAN_TESTING"
    assert report["ready"] is True
    assert report["production_touched"] is False
    assert report["blockers"] == []
    assert report["checks"]["fault_reporting"]["status"] == "PASS"
    assert report["checks"]["knowledge_loop"]["status"] == "PASS"
    assert report["checks"]["storage_policy_v1"]["status"] == "PASS"
    assert report["checks"]["certified_jobs"]["status"] == "PASS"
    assert report["checks"]["normative_and_browser_guards"]["status"] == "PASS"


def test_human_testing_readiness_fails_closed_on_storage_block_or_uncertified_job(tmp_path):
    qroot = tmp_path / "queue"
    # Seed only a subset of required certified jobs
    _seed_published_certified(qroot, DEFAULT_REQUIRED_CERTIFIED_JOBS[:-1])

    report = evaluate_human_testing_readiness(
        repo_root=REPO_ROOT,
        state_root=qroot,
        storage_snapshot={"used_percent": 93.2, "warn_percent": 80.0, "block_percent": 90.0, "status": "BLOCK"},
    )
    assert report["verdict"] == "NOT_READY"
    assert report["ready"] is False
    assert report["production_touched"] is False
    assert any("AGENT_STORAGE_POLICY_V1_BLOCKED" in b for b in report["blockers"])
    assert any("UNCERTIFIED_PREREQUISITE_JOBS" in b for b in report["blockers"])
