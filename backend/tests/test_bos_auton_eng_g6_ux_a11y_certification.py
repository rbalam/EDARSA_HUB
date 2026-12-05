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
    assert ok["proven"] is True
    assert ok["certified_domains_count"] >= 3
    assert ok["unmet_criteria"] == []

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
