"""
EDARSAHUB BOS — MB-P0-07 Deployment Governance, Release Manifest, Knowledge Loop & Broadcast Tests
==================================================================================================
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from tools.mirror_sync.release_manifest import (
    EMERGENT_GOVERNANCE_RULES,
    RELEASE_MANIFEST_SCHEMA,
    build_release_manifest,
    inspect_system_deps,
    validate_release_manifest,
)
from tools.mirror_sync.worker_repair_auto_loop import CANONICAL_KNOWLEDGE_LESSONS

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_mb_p0_07_system_deps_clean_for_production(tmp_path: Path):
    import subprocess
    from tools.mirror_sync.git_divergence_guard import _expected_platform_system_deps_drift

    if _expected_platform_system_deps_drift(REPO_ROOT):
        # Preview platform empties .emergent/system_deps.txt in worktree while HEAD keeps canonical `git`.
        # Release manifest MUST still fail closed on the empty worktree, while canonical HEAD stays clean.
        worktree_info = inspect_system_deps(REPO_ROOT)
        assert worktree_info["clean_for_production"] is False
        canonical = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "show", "HEAD:.emergent/system_deps.txt"],
            capture_output=True,
            check=True,
        ).stdout
        canonical_repo = tmp_path / "canonical_head"
        (canonical_repo / ".emergent").mkdir(parents=True)
        (canonical_repo / ".emergent" / "system_deps.txt").write_bytes(canonical)
        info = inspect_system_deps(canonical_repo)
    else:
        info = inspect_system_deps(REPO_ROOT)

    assert info["exists"] is True
    assert info["has_git"] is True
    assert info["prohibited_packages"] == []
    assert info["pinned_versions_count"] == 0
    assert info["clean_for_production"] is True

    # Fail-closed regression: GUI/Playwright packages MUST always be rejected.
    dirty_repo = tmp_path / "dirty_gui"
    (dirty_repo / ".emergent").mkdir(parents=True)
    (dirty_repo / ".emergent" / "system_deps.txt").write_text(
        "git\nlibwebkit2gtk-4.1-0\n",
        encoding="utf-8",
    )
    dirty_info = inspect_system_deps(dirty_repo)
    assert dirty_info["clean_for_production"] is False
    assert "libwebkit2gtk-4.1-0" in dirty_info["prohibited_packages"]


def test_mb_p0_07_release_manifest_fail_closed_and_ready_transitions():
    manifest = build_release_manifest(
        REPO_ROOT,
        active_production={
            "deployment_id": "d67c1ddb-94db-4b73-a442-8301063d5465",
            "deployment_name": "stock-tracker-990",
            "active_run_id": "87f7c057-f5fe-4c5f-82a7-baff47a3b67f",
            "image_digest": "sha256:5c5d3cee55cb9b1dccc10f8d86c139a617013084cd637b2d524686df0e29be2c",
            "inferred_commit_sha": "bc67d5c2b3",
        },
        rollback_candidates=[
            {"run_id": "87f7c057-f5fe-4c5f-82a7-baff47a3b67f", "status": "success"},
            {"run_id": "a829de51-025b-4d44-97bd-e0c82f34b7e3", "status": "success"},
            {"run_id": "a84b5ac4-a567-46bc-8dae-1bb077a8b42b", "status": "success"},
        ],
        freeze_window={"active": True, "worker_paused": True},
        sql_safety={
            "unauthorized_sql_writes_count": 0,
            "runtime_ddl_blocked_by_default": True,
        },
        mobile_continuity={
            "chromium_passed": True,
            "webkit_safari_passed": True,
        },
        verification_evidence={
            "root_cause_restarts_demonstrated": True,
            "backend_tests_passed": True,
            "frontend_build_passed": True,
            "rbac_tests_passed": True,
            "scheduler_tests_passed": True,
            "financial_reconciliation_zero_diff": True,
            "repository_artifact_guard_passed": True,
        },
        runtime_effective={
            "health_p95_ms": 18.4,
            "unexpected_restarts_during_window": 0,
        },
    )

    assert manifest["schema"] == RELEASE_MANIFEST_SCHEMA
    assert manifest["production_allowed"] is False
    assert manifest["production_touched"] is False
    assert set(manifest["emergent_platform_invariants"]["enforced_rules"]) == set(
        EMERGENT_GOVERNANCE_RULES
    )

    tampered = copy.deepcopy(manifest)
    tampered["manifest_sha256"] = "0" * 64
    res_tampered = validate_release_manifest(tampered)
    assert res_tampered["verdict"] == "BLOCKED"
    assert "MANIFEST_SHA256_MISMATCH" in res_tampered["blockers"]

    slow = copy.deepcopy(manifest)
    slow["runtime_effective"]["health_p95_ms"] = 1050.0
    body = {k: v for k, v in slow.items() if k != "manifest_sha256"}
    slow["manifest_sha256"] = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    res_slow = validate_release_manifest(slow)
    assert res_slow["verdict"] == "BLOCKED"
    assert "HEALTH_P95_EXCEEDS_1000MS_OR_MISSING" in res_slow["blockers"]

    clean = copy.deepcopy(manifest)
    clean["candidate"]["branch"] = "Edarsahub_Desarrollo"
    clean["candidate"]["workspace_clean"] = True
    clean["candidate"]["uncommitted_files"] = []
    clean["candidate"]["head_aligned_with_origin_desarrollo"] = True
    clean["candidate"]["system_deps"]["clean_for_production"] = True
    body_clean = {k: v for k, v in clean.items() if k != "manifest_sha256"}
    clean["manifest_sha256"] = hashlib.sha256(
        json.dumps(body_clean, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    res_clean = validate_release_manifest(clean)
    assert res_clean["verdict"] == "READY_FOR_PRODUCTION_DEPLOYMENT", res_clean["blockers"]
    assert res_clean["valid"] is True


def test_mb_p0_07_knowledge_loop_and_maximas_updated():
    lesson_ids = {item["lesson_id"] for item in CANONICAL_KNOWLEDGE_LESSONS}
    assert "LESSON-P0-PRODUCTION-STABILITY-EMERGENT-RELEASE-GOVERNANCE" in lesson_ids

    lessons_md = (
        REPO_ROOT / "docs/agent-governance/lessons/ARCHITECTURAL_FAILURES_AND_LESSONS.md"
    ).read_text(encoding="utf-8")
    assert "Estabilidad P0 de Producción, Aislamiento SQL y Gobernanza de Liberación Emergent" in lessons_md

    maximas_md = (REPO_ROOT / "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md").read_text(encoding="utf-8")
    assert "MÁXIMA 16: GOBERNANZA DE LIBERACIÓN EMERGENT" in maximas_md
    assert "edarsahub.release-manifest.v1" in maximas_md

    atomic_md = (REPO_ROOT / "docs/operacion/MODO_TRABAJO_CAMBIOS_ATOMICOS.md").read_text(encoding="utf-8")
    assert "edarsahub.release-manifest.v1" in atomic_md

    gov_md = (
        REPO_ROOT / "docs/operacion/GOBERNANZA_DESPLIEGUE_Y_MANIFIESTO_LIBERACION_P0.md"
    ).read_text(encoding="utf-8")
    for phrase in (
        "contenido completo de `/app`",
        "Edarsahub_Produccion",
        "conserva los secretos actuales",
        "últimas tres publicaciones exitosas",
        "no revierte efectos SQL",
    ):
        assert phrase in gov_md
