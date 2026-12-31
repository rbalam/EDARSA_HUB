"""
EDARSAHUB BOS — Canonical Release Manifest & Deployment Governance (MB-P0-07)
=============================================================================
Esquema canónico: `edarsahub.release-manifest.v1`

Vincula de forma inmutable y verificable fail-closed:
- SHA y árbol del candidato de publicación en `Edarsahub_Desarrollo`
- Contenido limpio de `/app` (cero archivos sin commit, `.emergent/system_deps.txt` sin dependencias GUI)
- Identificador de publicación y digest de imagen en Producción (solo lectura)
- Ventana real de rollback de Emergent (últimas 3 publicaciones exitosas)
- Evidencia de pruebas (backend, frontend, RBAC, SQL, Scheduler, NetPay, Toast, portales, WebKit/Safari)
- Identidad de runtime efectivo y métricas `/health` p95

NO publica, NO ejecuta redeploy, NO modifica Producción ni secretos.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

RELEASE_MANIFEST_SCHEMA = "edarsahub.release-manifest.v1"
MEGAMULTIBLOCKS_CONTRACT_VERSION = "edarsahub.megamultiblocks-contract.v1"

EMERGENT_GOVERNANCE_RULES: tuple[str, ...] = (
    "REPUBLICAR_COPIA_COMPLETA_APP_INCLUSO_SIN_COMMIT",
    "RAMA_EDARSAHUB_PRODUCCION_NO_ACREDITA_DEPLOYMENT_EFECTIVO",
    "ROLLBACK_CONSERVA_SECRETOS_ACTUALES",
    "ROLLBACK_SOLO_ULTIMAS_TRES_PUBLICACIONES_EXITOSAS",
    "ROLLBACK_DE_CODIGO_NO_REVIERTE_EFECTOS_SQL",
)

PROHIBITED_PROD_SYSTEM_DEP_PREFIXES: tuple[str, ...] = (
    "gstreamer",
    "libgtk-",
    "libwayland-",
    "libsoup-",
    "libwebkit",
    "libgles",
    "libglx",
    "libopengl",
)


def _git(repo_root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def inspect_system_deps(repo_root: Path) -> Dict[str, Any]:
    """Audita `.emergent/system_deps.txt` contra contaminación GUI/Playwright."""
    deps_path = repo_root / ".emergent" / "system_deps.txt"
    if not deps_path.is_file():
        return {
            "exists": False,
            "packages": [],
            "has_git": False,
            "prohibited_packages": [],
            "pinned_versions_count": 0,
            "clean_for_production": False,
        }

    lines = [
        line.strip()
        for line in deps_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    prohibited = [
        pkg
        for pkg in lines
        if any(pkg.lower().startswith(pref) for pref in PROHIBITED_PROD_SYSTEM_DEP_PREFIXES)
    ]
    pinned = [pkg for pkg in lines if "=" in pkg]
    has_git = any(pkg == "git" or pkg.startswith("git=") for pkg in lines)

    return {
        "exists": True,
        "packages": lines,
        "package_count": len(lines),
        "has_git": has_git,
        "prohibited_packages": prohibited,
        "pinned_versions_count": len(pinned),
        "sha256": _sha256_bytes(deps_path.read_bytes()),
        "clean_for_production": bool(has_git and not prohibited and not pinned),
    }


def build_release_manifest(
    repo_root: Path,
    *,
    active_production: Dict[str, Any],
    rollback_candidates: Sequence[Dict[str, Any]],
    verification_evidence: Dict[str, Any],
    runtime_effective: Dict[str, Any],
    freeze_window: Optional[Dict[str, Any]] = None,
    sql_safety: Optional[Dict[str, Any]] = None,
    mobile_continuity: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Construye el manifiesto canónico `edarsahub.release-manifest.v1`."""
    branch = _git(repo_root, "branch", "--show-current")
    head_sha = _git(repo_root, "rev-parse", "HEAD")
    head_tree_sha = _git(repo_root, "rev-parse", "HEAD^{tree}")
    origin_dev_sha = _git(repo_root, "rev-parse", "origin/Edarsahub_Desarrollo")
    origin_prod_sha = _git(repo_root, "rev-parse", "origin/Edarsahub_Produccion")
    porcelain = _git(repo_root, "status", "--porcelain")
    uncommitted_files = [line for line in porcelain.splitlines() if line.strip()]
    system_deps = inspect_system_deps(repo_root)

    rollback_list = [dict(item) for item in rollback_candidates][:3]

    manifest: Dict[str, Any] = {
        "schema": RELEASE_MANIFEST_SCHEMA,
        "contract_version": MEGAMULTIBLOCKS_CONTRACT_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "production_allowed": False,
        "production_touched": False,
        "candidate": {
            "branch": branch,
            "commit_sha": head_sha,
            "tree_sha": head_tree_sha,
            "origin_desarrollo_sha": origin_dev_sha,
            "head_aligned_with_origin_desarrollo": bool(head_sha and head_sha == origin_dev_sha),
            "uncommitted_files": uncommitted_files,
            "workspace_clean": len(uncommitted_files) == 0,
            "system_deps": system_deps,
        },
        "production_baseline_readonly": {
            "git_branch_edarsahub_produccion_sha": origin_prod_sha,
            "git_branch_authoritative_for_live": False,
            **dict(active_production or {}),
        },
        "rollback_governance": {
            "max_available_successful_releases": 3,
            "available_successful_releases": rollback_list,
            "preserves_current_secrets": True,
            "reverts_sql_side_effects": False,
            "requires_independent_sql_rollback_plan": True,
        },
        "emergent_platform_invariants": {
            "republish_copies_full_app_including_uncommitted": True,
            "edarsahub_produccion_branch_does_not_prove_live_deploy": True,
            "rollback_preserves_current_secrets": True,
            "rollback_limited_to_last_three_successful_deployments": True,
            "code_rollback_does_not_revert_sql_effects": True,
            "enforced_rules": list(EMERGENT_GOVERNANCE_RULES),
        },
        "freeze_window": dict(freeze_window or {"active": False}),
        "sql_safety": dict(sql_safety or {}),
        "mobile_continuity": dict(mobile_continuity or {}),
        "verification_evidence": dict(verification_evidence or {}),
        "runtime_effective": dict(runtime_effective or {}),
    }

    canonical_payload = json.dumps(
        manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    manifest["manifest_sha256"] = _sha256_bytes(canonical_payload)
    return manifest


def validate_release_manifest(manifest: Dict[str, Any]) -> Dict[str, Any]:
    """
    Valida fail-closed un manifiesto `edarsahub.release-manifest.v1`.
    Retorna veredicto `READY_FOR_PRODUCTION_DEPLOYMENT` únicamente si todos
    los criterios obligatorios están acreditados sin brechas.
    """
    blockers: List[str] = []

    if not isinstance(manifest, dict):
        return {
            "valid": False,
            "verdict": "BLOCKED",
            "blockers": ["MANIFEST_NOT_A_DICT"],
        }

    if manifest.get("schema") != RELEASE_MANIFEST_SCHEMA:
        blockers.append("INVALID_MANIFEST_SCHEMA")

    if manifest.get("production_touched") is not False:
        blockers.append("PRODUCTION_TOUCHED_MUST_BE_FALSE")

    expected_digest = manifest.get("manifest_sha256")
    body = {k: v for k, v in manifest.items() if k != "manifest_sha256"}
    computed_digest = _sha256_bytes(
        json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    if not expected_digest or expected_digest != computed_digest:
        blockers.append("MANIFEST_SHA256_MISMATCH")

    candidate = manifest.get("candidate") or {}
    if candidate.get("branch") != "Edarsahub_Desarrollo":
        blockers.append("CANDIDATE_BRANCH_NOT_DESARROLLO")
    if not candidate.get("commit_sha") or not candidate.get("tree_sha"):
        blockers.append("CANDIDATE_SHA_OR_TREE_MISSING")
    if candidate.get("workspace_clean") is not True or candidate.get("uncommitted_files"):
        blockers.append("CANDIDATE_WORKSPACE_NOT_CLEAN")
    if candidate.get("head_aligned_with_origin_desarrollo") is not True:
        blockers.append("CANDIDATE_HEAD_NOT_ALIGNED_WITH_ORIGIN_DESARROLLO")

    sys_deps = candidate.get("system_deps") or {}
    if sys_deps.get("clean_for_production") is not True:
        blockers.append("SYSTEM_DEPS_NOT_CLEAN_FOR_PRODUCTION")

    invariants = manifest.get("emergent_platform_invariants") or {}
    required_true = (
        "republish_copies_full_app_including_uncommitted",
        "edarsahub_produccion_branch_does_not_prove_live_deploy",
        "rollback_preserves_current_secrets",
        "rollback_limited_to_last_three_successful_deployments",
        "code_rollback_does_not_revert_sql_effects",
    )
    for key in required_true:
        if invariants.get(key) is not True:
            blockers.append(f"EMERGENT_INVARIANT_MISSING:{key}")

    prod = manifest.get("production_baseline_readonly") or {}
    if not prod.get("deployment_id") or not prod.get("active_run_id"):
        blockers.append("PRODUCTION_DEPLOYMENT_ID_MISSING")

    rollback = manifest.get("rollback_governance") or {}
    releases = rollback.get("available_successful_releases") or []
    if not (1 <= len(releases) <= 3):
        blockers.append("ROLLBACK_WINDOW_INVALID")
    if rollback.get("preserves_current_secrets") is not True:
        blockers.append("ROLLBACK_SECRETS_INVARIANT_MISSING")
    if rollback.get("reverts_sql_side_effects") is not False:
        blockers.append("ROLLBACK_SQL_INVARIANT_INVALID")

    freeze = manifest.get("freeze_window") or {}
    if freeze.get("active") is not True:
        blockers.append("FREEZE_WINDOW_NOT_ACTIVE")

    sql_safety = manifest.get("sql_safety") or {}
    if sql_safety.get("unauthorized_sql_writes_count", 1) != 0:
        blockers.append("UNAUTHORIZED_SQL_WRITES_DETECTED")
    if sql_safety.get("runtime_ddl_blocked_by_default") is not True:
        blockers.append("RUNTIME_DDL_NOT_BLOCKED_BY_DEFAULT")

    mobile = manifest.get("mobile_continuity") or {}
    if mobile.get("chromium_passed") is not True or mobile.get("webkit_safari_passed") is not True:
        blockers.append("MOBILE_CONTINUITY_BROWSERS_INCOMPLETE")

    ver = manifest.get("verification_evidence") or {}
    for gate in (
        "root_cause_restarts_demonstrated",
        "backend_tests_passed",
        "frontend_build_passed",
        "rbac_tests_passed",
        "scheduler_tests_passed",
        "financial_reconciliation_zero_diff",
        "repository_artifact_guard_passed",
    ):
        if ver.get(gate) is not True:
            blockers.append(f"VERIFICATION_GATE_FAILED:{gate}")

    rt = manifest.get("runtime_effective") or {}
    health_p95_ms = rt.get("health_p95_ms")
    if health_p95_ms is None or float(health_p95_ms) >= 1000.0:
        blockers.append("HEALTH_P95_EXCEEDS_1000MS_OR_MISSING")
    if rt.get("unexpected_restarts_during_window", 1) != 0:
        blockers.append("UNEXPECTED_RESTARTS_DETECTED")

    return {
        "valid": len(blockers) == 0,
        "verdict": "READY_FOR_PRODUCTION_DEPLOYMENT" if not blockers else "BLOCKED",
        "blockers": blockers,
        "manifest_sha256": expected_digest,
    }
