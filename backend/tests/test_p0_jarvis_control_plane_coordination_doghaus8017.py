"""P0 Architectural Coordination Regression & DOGHAUS 8017 Acceptance Suite.

Validates JARVIS + Universal Worker V4 + Control Plane + Capability Registry
coordination fixes in a 100% hermetic environment (zero shared SQL, zero network,
zero Production, zero DOGHAUS 8018):

1. Published contract clarity (`list_capabilities` -> `sub_modes` for
   `CROSS_DOMAIN_HANDOFF_REGISTER` and `covered_permissions` for
   `SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY`).
2. Early sub-mode validation diagnostics eliminating misleading hints for
   `HANDOFF_OWNER_REQUEST_INVALID`, `HANDOFF_OWNER_STATE_FORBIDDEN`, and
   `HANDOFF_SUCCESSOR_ID_FIELDS_INVALID`, plus fixed-SQL scope-mismatch warnings
   when requesting `SERVIDORES_EJECUTAR` on `SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY`.
3. Enriched `plan_jarvis_handoff()` (`REQUIRE_DOMAIN_CONTRACT`) and 6-field
   actionable blockers + read-only antecedent discovery in `get_go_context`.
4. Canonical 5-stage `certification_stage` (`SUBMITTED`, `COMPLETE`, `INTEGRATED`,
   `CERTIFIED_CODE`, `CERTIFIED_FUNCTIONAL`) preserving `lifecycle_stage` parity.
5. Non-repetitive human `GO` summary (`repeat_go_not_required`) when valid
   materialized authorization already covers the domain scope.
6. Real DOGHAUS 8017 acceptance case using exact handoffs
   `HO-CONEXIONESCOMU-SECRBAC-465E3FBFAEB5691D` and
   `HO-CONEXIONESCOMU-WORKERCONTROLP-4F37E46B24DA0535`:
   - Reconciles certified antecedents (`HO-CONEXIONESCOMU-SECRBAC-92A7F066EC367426` /
     `SEM-REQUEST-D465ABCFD025D7D77059A87D`) without duplicating handoffs or jobs.
   - Advances both stalled/unassigned handoffs via governed `CONTINUE_PENDING_BY_ID`
     with compatible READ_ONLY capability while preserving identity, `request_key`,
     `dependency_id`, RBAC, `grants_target_permissions=False`, and `production_touched=False`.
   - Fails closed on every security boundary (no self-granting permissions, no
     bypassing `HANDOFF_OWNER_REQUEST_INVALID` / `HANDOFF_SUCCESSOR_ID_FIELDS_INVALID`,
     no forging `dependency_satisfied=True` from generic audits).
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from modules.worker_ingress import semantic_capabilities as sem_caps  # noqa: E402
from modules.worker_ingress import service as ingress_service  # noqa: E402
from tools.mirror_sync import worker_cross_domain_handoff as wch  # noqa: E402
from tools.mirror_sync import worker_lifecycle_recovery as lifecycle_mod  # noqa: E402
from tools.mirror_sync import worker_result_reader as result_reader  # noqa: E402
from tools.mirror_sync import worker_result_status as result_status  # noqa: E402
from tools.mirror_sync import worker_v43_coordination as v43_coord  # noqa: E402


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")


def _actor() -> dict:
    return {
        "email": "ricardo@edarsa.com.mx",
        "rol": "SuperAdministrador",
        "usuario_id": 8,
        "roles": ["SUPERADMIN", "RBAC_ADMIN"],
        "permissions": ["CENTRO_CONTROL_VER", "WORKER_SUBMIT", "WORKER_STATUS"],
        "auth_source": "VERIFIED_CALLER",
    }


def _seed_doghaus_8017_handoffs(qroot: Path) -> tuple[dict, dict, dict]:
    """Seed exact DOGHAUS 8017 handoff structures and prior certified antecedent."""
    # Certified antecedent proving SERVIDORES_EJECUTAR has 0 rows in SQL
    ant_res_jid = "SEM-REQUEST-D465ABCFD025D7D77059A87D"
    _write_json(
        qroot / "results" / f"{ant_res_jid}.json",
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": ant_res_jid,
            "bounded_context": "SEC_RBAC",
            "scheduling": {"bounded_context": "SEC_RBAC"},
            "status": "READ_ONLY_COMPLETE",
            "certification": "CERTIFIED_READ_ONLY",
            "quality_gate": "PASS",
            "tests": "PASS",
            "work_completion": "COMPLETE",
            "percent_complete": 100,
            "production_touched": False,
            "files_changed": [],
            "blockers": [],
            "completed_at_utc": "2026-12-01T00:16:40Z",
            "summary_es": "Auditoria SEC_RBAC verificada en SQL EDARSAHUB (HRLectura): SERVIDORES_EJECUTAR con 0 filas.",
        },
    )
    antecedent = {
        "schema": wch.SCHEMA_HANDOFF,
        "handoff_id": "HO-CONEXIONESCOMU-SECRBAC-92A7F066EC367426",
        "dependency_id": "DEP-HO-CONEXIONESCOMU-SECRBAC-92A7F066EC367426",
        "request_key": "HO-CYC-R5B-SEC-RBAC-API-LOCAL-EXECUTE-SCOPE-20261130",
        "source_domain": "CONEXIONES_COMUNICACIONES",
        "target_domain": "SEC_RBAC",
        "owner_domain": "SEC_RBAC",
        "source_job_id": "SEM-REQUEST-CB5907CDB06C19512781EB8B",
        "source_objective": "Resolver contrato READ_ONLY de permiso SERVIDORES_EJECUTAR para API_LOCAL sin conceder permisos ni Producción.",
        "acceptance_criteria": [
            "Confirmar permiso explícito de EJECUTAR o identificar ausencia probada",
            "Proponer permiso mínimo y fail-closed sin concederlo ni modificar roles",
        ],
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "ESCALATED_HUMAN_REQUIRED",
        "executor_status": "ASSIGNED_PENDING_TARGET_DELIVERY",
        "has_executor": True,
        "requested_capability": "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
        "resolution_job_id": ant_res_jid,
        "certification": "CERTIFIED_READ_ONLY",
        "dependency_satisfied": False,
        "exception_code": "SEC_RBAC_SERVIDORES_EJECUTAR_AND_SCOPE_REMEDIATION_REQUIRED",
        "exception_reason": "SERVIDORES_EJECUTAR inexistente en Usuario_PermisosRolModulo (0 filas); remediacion SQL requiere autorizacion del propietario.",
        "semantic_validation": {
            "satisfied": False,
            "summary": "SERVIDORES_EJECUTAR inexistente en Usuario_PermisosRolModulo (0 filas en SQL).",
            "unmet_criteria": ["Proponer permiso mínimo y fail-closed sin concederlo ni modificar roles"],
        },
        "grants_target_permissions": False,
        "production_allowed": False,
        "production_touched": False,
        "updated_at_utc": "2026-12-14T16:08:53Z",
        "history": [],
    }
    wch.save_handoff(antecedent, state_root=qroot)

    common_criteria = [
        "Preparar perfil sellado específico bajo HRLectura, sin datos personales ni secretos",
        "Verificar contrato de permiso y alcance sin alterar controles",
        "Reutilizar auditorías certificadas; identificar autorización requerida para registro",
        "Sin 8018 ni Producción",
    ]
    common_obj = (
        "DOGHAUS 8017 P0: preparar propuesta de perfil sellado de solo lectura para verificar "
        "permiso SERVIDORES_EJECUTAR conforme al contrato existente, sin cambiar permisos ni datos; "
        "reconciliar auditoría general certificada y coordinar con el otro propietario."
    )

    ho_sec = {
        "schema": wch.SCHEMA_HANDOFF,
        "handoff_id": "HO-CONEXIONESCOMU-SECRBAC-465E3FBFAEB5691D",
        "dependency_id": "DEP-HO-CONEXIONESCOMU-SECRBAC-465E3FBFAEB5691D",
        "request_key": "DOGHAUS-8017-M17-EXACT-PROFILE-SEC_RBAC-R1",
        "source_domain": "CONEXIONES_COMUNICACIONES",
        "target_domain": "SEC_RBAC",
        "owner_domain": "SEC_RBAC",
        "source_job_id": "SEM-REQUEST-79AC616D37C0BE138E9882AF",
        "source_objective": common_obj,
        "acceptance_criteria": list(common_criteria),
        "handoff_mode": "READ_ONLY",
        "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
        "classification_reason": "BOUNDED_CONTEXT_OWNER_REQUIRED:SEC_RBAC",
        "lifecycle_state": "ESCALATED_HUMAN_REQUIRED",
        "executor_status": "UNASSIGNED_NO_EXECUTOR",
        "has_executor": False,
        "exception_code": "HANDOFF_NO_EXECUTOR_STALLED",
        "exception_reason": "Solicitud sin ejecutor activo tras 918s (UNASSIGNED_NO_EXECUTOR); no debe permanecer indefinidamente en WAIT.",
        "requires_human_intervention": True,
        "human_intervention_reason": "Solicitud sin ejecutor activo tras 918s (UNASSIGNED_NO_EXECUTOR); no debe permanecer indefinidamente en WAIT.",
        "next_allowed_action": "ASSIGN_COMPATIBLE_CAPABILITY",
        "requested_capability": None,
        "requested_constraints": {},
        "auto_dispatch": False,
        "resolution_job_id": None,
        "dependency_satisfied": False,
        "certification": "NOT_CERTIFIED",
        "requester_email": "ricardo@edarsa.com.mx",
        "priority_class": "P0",
        "risk_level": "LOW",
        "grants_target_permissions": False,
        "core_fingerprint": wch._handoff_core_fingerprint(
            source_domain="CONEXIONES_COMUNICACIONES",
            target_domain="SEC_RBAC",
            source_objective=common_obj,
            source_job_id="SEM-REQUEST-79AC616D37C0BE138E9882AF",
            incident_id=None,
            dependency_id="DEP-HO-CONEXIONESCOMU-SECRBAC-465E3FBFAEB5691D",
            acceptance_criteria=common_criteria,
            handoff_mode="READ_ONLY",
        ),
        "payload_fingerprint": "3433b9ab771f7180cc27f8f25f8a6f98b42d38d6407df9ea1d42d3ee8f775228",
        "initial_payload_fingerprint": "3433b9ab771f7180cc27f8f25f8a6f98b42d38d6407df9ea1d42d3ee8f775228",
        "production_allowed": False,
        "production_touched": False,
        "created_at_utc": "2026-12-22T17:39:19Z",
        "updated_at_utc": "2026-12-22T17:54:37Z",
        "history": [],
    }
    wch.save_handoff(ho_sec, state_root=qroot)

    ho_cp = {
        "schema": wch.SCHEMA_HANDOFF,
        "handoff_id": "HO-CONEXIONESCOMU-WORKERCONTROLP-4F37E46B24DA0535",
        "dependency_id": "DEP-HO-CONEXIONESCOMU-WORKERCONTROLP-4F37E46B24DA0535",
        "request_key": "DOGHAUS-8017-M17-EXACT-PROFILE-WORKER_CONTROL_PLANE-R1",
        "source_domain": "CONEXIONES_COMUNICACIONES",
        "target_domain": "WORKER_CONTROL_PLANE",
        "owner_domain": "WORKER_CONTROL_PLANE",
        "source_job_id": "SEM-REQUEST-79AC616D37C0BE138E9882AF",
        "source_objective": common_obj,
        "acceptance_criteria": list(common_criteria),
        "handoff_mode": "READ_ONLY",
        "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
        "classification_reason": "BOUNDED_CONTEXT_OWNER_REQUIRED:WORKER_CONTROL_PLANE",
        "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN",
        "executor_status": "UNASSIGNED_NO_EXECUTOR",
        "has_executor": False,
        "exception_code": "TECHNICAL_RESOLUTION_PLAN_REQUIRED",
        "exception_reason": "Bounded technical plan required; no consent inferred.",
        "requires_human_intervention": False,
        "next_allowed_action": "ASSIGN_COMPATIBLE_CAPABILITY",
        "requested_capability": None,
        "requested_constraints": {},
        "auto_dispatch": False,
        "resolution_job_id": None,
        "dependency_satisfied": False,
        "certification": "NOT_CERTIFIED",
        "requester_email": "ricardo@edarsa.com.mx",
        "priority_class": "P0",
        "risk_level": "LOW",
        "grants_target_permissions": False,
        "core_fingerprint": wch._handoff_core_fingerprint(
            source_domain="CONEXIONES_COMUNICACIONES",
            target_domain="WORKER_CONTROL_PLANE",
            source_objective=common_obj,
            source_job_id="SEM-REQUEST-79AC616D37C0BE138E9882AF",
            incident_id=None,
            dependency_id="DEP-HO-CONEXIONESCOMU-WORKERCONTROLP-4F37E46B24DA0535",
            acceptance_criteria=common_criteria,
            handoff_mode="READ_ONLY",
        ),
        "payload_fingerprint": "dd5accedd5e222ba2d0f21cd362fcd77c74424e358a95ff754c9fff21ed5858f",
        "initial_payload_fingerprint": "dd5accedd5e222ba2d0f21cd362fcd77c74424e358a95ff754c9fff21ed5858f",
        "production_allowed": False,
        "production_touched": False,
        "created_at_utc": "2026-12-22T17:39:25Z",
        "updated_at_utc": "2026-12-22T17:39:45Z",
        "history": [],
    }
    wch.save_handoff(ho_cp, state_root=qroot)
    return ho_sec, ho_cp, antecedent


def test_capability_catalog_publishes_handoff_submodes_and_rbac_matrix_scope() -> None:
    catalog = {c["code"]: c for c in sem_caps.capability_catalog()}
    assert len(catalog) == 22

    handoff_meta = catalog["CROSS_DOMAIN_HANDOFF_REGISTER"]
    sub_modes = handoff_meta["sub_modes"]
    assert set(sub_modes) == {
        "REGISTER_NEW",
        "CONTINUE_PENDING_BY_ID",
        "CLAIM_SEMANTIC_OWNER",
        "RECORD_SEMANTIC_ASSESSMENT_BY_ID",
        "REGISTER_SUCCESSOR_BY_ID",
    }
    assert set(sub_modes["CLAIM_SEMANTIC_OWNER"]["exact_required_constraints"]) == {
        "existing_handoff_id",
        "dependency_id",
        "target_domain",
        "resolution_job_id",
        "assign_semantic_owner",
    }
    assert "acceptance_criteria" in sub_modes["CONTINUE_PENDING_BY_ID"]["forbidden_constraints"]

    sec_meta = catalog["SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY"]
    covered = sec_meta["limits"]["covered_permissions"]
    assert "RBAC_ADMIN" in covered
    assert "SERVIDORES_EJECUTAR" not in covered
    assert "SERVIDORES_EJECUTAR" in sec_meta["limits"]["scope_note"]


def test_preflight_early_diagnostics_and_fixed_sql_scope_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qroot = tmp_path / "queue_diag"
    ho_sec, _ho_cp, _ant = _seed_doghaus_8017_handoffs(qroot)
    monkeypatch.setattr(ingress_service, "STATE_ROOT", qroot)
    monkeypatch.setattr(wch, "_verify_caller_rbac_and_scope", lambda **kwargs: "ricardo@edarsa.com.mx")
    actor = _actor()

    # 1. Fixed SEC_RBAC Gate 1B audit asked about SERVIDORES_EJECUTAR warns BEFORE submission
    pf_sql = ingress_service.preflight_semantic_objective(
        {
            "objective": "DOGHAUS 8017: verificar permiso SERVIDORES_EJECUTAR en SQL sin cambios.",
            "bounded_context": "SEC_RBAC",
            "mode": "READ_ONLY_SQL",
            "capability": "SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY",
            "constraints": {},
        },
        current_user=actor,
    )
    assert pf_sql["ok"] is True
    assert pf_sql["objective_scope_check"]["scope_coverage"] == "UNCOVERED_PERMISSION_IN_FIXED_PROFILE"
    assert pf_sql["objective_scope_check"]["uncovered_permissions"] == ["SERVIDORES_EJECUTAR"]
    assert "SERVIDORES_EJECUTAR" in pf_sql["scope_warning"]

    # 2. HANDOFF_OWNER_REQUEST_INVALID gives exact 5-key contract + CONTINUE_PENDING_BY_ID guidance
    pf_owner = ingress_service.preflight_semantic_objective(
        {
            "objective": "Reclamar ownership sin resolution_job_id en handoff estancado.",
            "bounded_context": "SEC_RBAC",
            "mode": "READ_ONLY",
            "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
            "request_key": ho_sec["request_key"],
            "constraints": {
                "existing_handoff_id": ho_sec["handoff_id"],
                "target_domain": "SEC_RBAC",
                "assign_semantic_owner": True,
            },
        },
        current_user=actor,
    )
    assert pf_owner["ok"] is False
    assert pf_owner["error_code"] == "HANDOFF_OWNER_REQUEST_INVALID"
    assert "CLAIM_SEMANTIC_OWNER" in pf_owner["allowed_correction"]
    assert "CONTINUE_PENDING_BY_ID" in pf_owner["allowed_correction"]

    # 3. HANDOFF_SUCCESSOR_ID_FIELDS_INVALID explains forbidden acceptance_criteria & exact allowed keys
    pf_id_bad = ingress_service.preflight_semantic_objective(
        {
            "objective": "Actualizar handoff existente pasando acceptance_criteria prohibido.",
            "bounded_context": "CONEXIONES_COMUNICACIONES",
            "mode": "READ_ONLY",
            "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
            "request_key": ho_sec["request_key"],
            "constraints": {
                "existing_handoff_id": ho_sec["handoff_id"],
                "target_domain": "SEC_RBAC",
                "acceptance_criteria": ho_sec["acceptance_criteria"],
                "auto_dispatch": True,
            },
        },
        current_user=actor,
    )
    assert pf_id_bad["ok"] is False
    assert pf_id_bad["error_code"] == "HANDOFF_SUCCESSOR_ID_FIELDS_INVALID"
    assert "CONTINUE_PENDING_BY_ID" in pf_id_bad["allowed_correction"]
    assert "NO incluir acceptance_criteria" in pf_id_bad["allowed_correction"]


def test_five_certification_stages_differentiated_without_breaking_lifecycle_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qroot = tmp_path / "queue_stages"
    monkeypatch.setattr(ingress_service, "STATE_ROOT", qroot)
    sha = "6de07d66748ee885e81d99735ff0837b1251504a"

    # Stage 1: SUBMITTED (pending)
    _write_json(qroot / "pending" / "JOB-STAGE-SUB.json", {"job_id": "JOB-STAGE-SUB"})
    st_sub = ingress_service.get_job_status("JOB-STAGE-SUB")
    assert st_sub["lifecycle_stage"] == "SUBMITTED"
    assert st_sub["certification_stage"] == "SUBMITTED"
    assert st_sub["functional_certification_verified"] is False

    # Stage 2: COMPLETE (diagnostic finished, NOT certified)
    _write_json(
        qroot / "results" / "JOB-STAGE-COMP.json",
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": "JOB-STAGE-COMP",
            "status": "READ_ONLY_COMPLETE",
            "certification": "DIAGNOSTIC_ONLY_NOT_CERTIFIED",
            "quality_gate": "PASS",
            "tests": "PASS",
            "files_changed": [],
            "blockers": [],
            "percent_complete": 50,
            "completed_at_utc": "2026-12-23T01:55:00Z",
            "production_touched": False,
        },
    )
    st_comp = ingress_service.get_job_status("JOB-STAGE-COMP")
    assert st_comp["certification_stage"] == "COMPLETE"
    assert st_comp["functional_certification_verified"] is False

    # Stage 3: INTEGRATED (commit integrated, pending audit certification)
    _write_json(
        qroot / "results" / "JOB-STAGE-INT.json",
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": "JOB-STAGE-INT",
            "status": "INTEGRATED",
            "certification": "PENDING_AUDIT_EVIDENCE",
            "work_completion": "PENDING_CERTIFICATION",
            "quality_gate": "PASS",
            "tests": "PASS",
            "files_changed": ["backend/modules/api_connections/routes.py"],
            "blockers": [],
            "percent_complete": 95,
            "completed_at_utc": "2026-12-23T01:58:00Z",
            "development_sha": sha,
            "production_touched": False,
        },
    )
    st_int = ingress_service.get_job_status("JOB-STAGE-INT")
    assert st_int["lifecycle_stage"] == "INTEGRATED"
    assert st_int["certification_stage"] == "INTEGRATED"
    assert st_int["functional_certification_verified"] is False

    # Stage 4: CERTIFIED_CODE (code certified, NOT yet functionally validated in Preview)
    _write_json(
        qroot / "results" / "JOB-STAGE-CODE.json",
        {
            "schema": "edarsahub.worker-result.v2",
            "job_id": "JOB-STAGE-CODE",
            "status": "INTEGRATED",
            "slot_class": "MUTATION",
            "certification": "CERTIFIED",
            "work_completion": "COMPLETE",
            "git_sync_status": "CERTIFIED_GIT_SYNC",
            "certification_basis": "SHA_BOUND_ATTESTATION_PLUS_ARTIFACT_CONVERGENCE",
            "attestation_sha256": "a" * 64,
            "quality_gate": "PASS",
            "tests": "PASS",
            "files_changed": ["backend/modules/api_connections/routes.py"],
            "blockers": [],
            "percent_complete": 100,
            "completed_at_utc": "2026-12-23T01:59:00Z",
            "development_sha": sha,
            "certified_source_sha": sha,
            "converged_head": sha,
            "production_touched": False,
        },
    )
    st_code = ingress_service.get_job_status("JOB-STAGE-CODE")
    assert st_code["lifecycle_stage"] == "CERTIFIED"
    assert st_code["certification_stage"] == "CERTIFIED_CODE"
    assert st_code["functional_certification_verified"] is False

    # Stage 5: CERTIFIED_FUNCTIONAL (code certified + SHA-bound Preview operational evidence PASS)
    _write_json(
        qroot / "preview_validations" / "JOB-STAGE-CODE.json",
        {
            "schema": result_status.PREVIEW_VALIDATION_SCHEMA,
            "job_id": "JOB-STAGE-CODE",
            "commit_sha": sha,
            "preview_activated": True,
            "operational_tests": "PASS",
            "functional_result": "PASS",
            "validated_at_utc": "2026-12-23T02:00:00Z",
            "production_touched": False,
        },
    )
    st_func = ingress_service.get_job_status("JOB-STAGE-CODE")
    assert st_func["lifecycle_stage"] == "ACTIVE_IN_PREVIEW"
    assert st_func["certification_stage"] == "CERTIFIED_FUNCTIONAL"
    assert st_func["functional_certification_verified"] is True

    # MCP get_job_status_tool contract exposes certification_stage & functional_certification_verified
    mcp_src = (REPO_ROOT / "backend" / "modules" / "worker_mcp" / "server.py").read_text(encoding="utf-8")
    assert '"certification_stage": result.get("certification_stage")' in mcp_src
    assert '"functional_certification_verified": result.get("functional_certification_verified")' in mcp_src


def test_doghaus_8017_acceptance_reconciliation_no_duplicates_and_no_repeat_go(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qroot = tmp_path / "queue_doghaus"
    ho_sec, ho_cp, ant = _seed_doghaus_8017_handoffs(qroot)

    # Seed an active valid materialized authorization covering CONEXIONES_COMUNICACIONES (no repeat GO needed)
    future_exp = (datetime.now(timezone.utc) + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_json(
        qroot / "maintenance" / "authorizations" / "DOGHAUS-8017-ACTIVE-AUTH-R1.json",
        {
            "schema": lifecycle_mod.SCHEMA_GATE_AUTHORIZATION,
            "gate_id": "DOGHAUS-8017-ACTIVE-AUTH-R1",
            "authorization_id": "DOGHAUS-8017-ACTIVE-AUTH-R1",
            "authorization_classes": ["DEVELOPMENT_MUTATION"],
            "mutation_authorized": True,
            "revoked": False,
            "expires_at_utc": future_exp,
            "production_allowed": False,
            "scope": {
                "domains": ["CONEXIONES_COMUNICACIONES"],
                "allowed_paths": ["backend/modules/api_connections/routes.py"],
            },
        },
    )

    monkeypatch.setattr(ingress_service, "STATE_ROOT", qroot)
    monkeypatch.setattr(wch, "_verify_caller_rbac_and_scope", lambda **kwargs: "ricardo@edarsa.com.mx")
    monkeypatch.setattr(wch, "_resolve_canonical_dispatch_identity", lambda handoff, **kwargs: _actor())
    actor = _actor()

    # 1. JARVIS planner provides actionable coordination plan (not just bare REQUIRE_DOMAIN_CONTRACT)
    plan_sec = v43_coord.plan_jarvis_handoff(ho_sec)
    assert plan_sec["action"] == "REQUIRE_DOMAIN_CONTRACT"
    assert plan_sec["reason_code"] == "NO_EXECUTOR_STALLED_REQUIRES_OWNER_CONTRACT"
    assert plan_sec["owner_domain"] == "SEC_RBAC"
    assert plan_sec["recommended_sub_mode"] == "CONTINUE_PENDING_BY_ID"
    assert "existing_handoff_id" in plan_sec["exact_allowed_constraint_keys"]
    assert "acceptance_criteria" not in plan_sec["exact_allowed_constraint_keys"]
    assert plan_sec["grants_target_permissions"] is False

    plan_cp = v43_coord.plan_jarvis_handoff(ho_cp)
    assert plan_cp["action"] == "REQUIRE_DOMAIN_CONTRACT"
    assert plan_cp["reason_code"] == "TECHNICAL_PLAN_REQUIRED_IN_INFRA_DOMAIN"
    assert plan_cp["owner_domain"] == "WORKER_CONTROL_PLANE"
    assert plan_cp["recommended_sub_mode"] == "CONTINUE_PENDING_BY_ID"

    # 2. get_go_context surfaces 6-field actionable blockers, certified antecedent, and repeat_go_not_required
    ctx = ingress_service.resolve_go_context(domain="CONEXIONES_COMUNICACIONES", current_user=actor)
    assert ctx["active_authorizations"]["reusable_authorization_summary"]["repeat_go_not_required"] is True
    assert "DOGHAUS-8017-ACTIVE-AUTH-R1" in ctx["active_authorizations"]["reusable_authorization_summary"]["active_authorization_ids"]
    assert ctx["continuity"]["repeat_go_not_required"] is True

    blockers_by_dep = {b["pending_dependency"]: b for b in ctx["actionable_blockers"]}
    assert ho_sec["dependency_id"] in blockers_by_dep
    assert ho_cp["dependency_id"] in blockers_by_dep
    sec_blocker = blockers_by_dep[ho_sec["dependency_id"]]
    for field in (
        "affected_component",
        "verified_cause",
        "owner_domain",
        "pending_dependency",
        "required_action",
        "required_evidence_to_close",
    ):
        assert sec_blocker.get(field), f"Missing required M3 blocker field: {field}"
    assert sec_blocker["owner_domain"] == "SEC_RBAC"
    assert any(a["handoff_id"] == ant["handoff_id"] for a in sec_blocker["reusable_antecedents"])
    assert sec_blocker["exact_contract"]["sub_mode"] == "CONTINUE_PENDING_BY_ID"

    # 3. Advance BOTH real DOGHAUS 8017 handoffs via CONTINUE_PENDING_BY_ID without duplicating them!
    submitted: list[dict] = []

    def fake_submit(job: dict, **kwargs) -> dict:
        submitted.append(job)
        return {"status": "SUBMITTED", "job_id": job["job_id"]}

    for target_ho, target_paths in (
        (ho_sec, ["backend/tests/test_servidores_ejecutar_permission_discrepancy.py"]),
        (ho_cp, ["backend/modules/worker_ingress/semantic_capabilities.py"]),
    ):
        req_continue = {
            "objective": f"Continuar {target_ho['handoff_id']} con auditoría acotada del propietario sin duplicar ni conceder permisos.",
            "bounded_context": target_ho["target_domain"],
            "mode": "READ_ONLY",
            "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
            "request_key": target_ho["request_key"],
            "constraints": {
                "existing_handoff_id": target_ho["handoff_id"],
                "target_domain": target_ho["target_domain"],
                "dependency_id": target_ho["dependency_id"],
                "requested_capability": "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
                "requested_constraints": {
                    "paths": target_paths,
                    "search_terms": ["SERVIDORES_EJECUTAR", "HRLectura"],
                    "max_results": 20,
                },
                "auto_dispatch": True,
            },
        }
        pf = ingress_service.preflight_semantic_objective(req_continue, current_user=actor)
        assert pf["ok"] is True, pf
        assert pf["handoff_update"] is True
        assert pf["handoff_id"] == target_ho["handoff_id"]

        reg = wch.register_cross_domain_handoff(
            req_continue,
            current_user=actor,
            state_root=qroot,
            submit_fn=fake_submit,
        )
        assert reg["handoff_id"] == target_ho["handoff_id"]
        assert reg["handoff_updated"] is True
        assert reg["duplicate_prevented"] is True
        assert reg["dispatched"] is True
        assert reg["production_touched"] is False

        saved = wch.load_handoff(target_ho["handoff_id"], state_root=qroot)
        assert saved is not None
        assert saved["lifecycle_state"] == "IN_PROGRESS"
        assert saved["has_executor"] is True
        assert saved["executor_status"] == "IN_FLIGHT_JOB"
        assert saved["grants_target_permissions"] is False
        assert saved["request_key"] == target_ho["request_key"]
        assert saved["dependency_id"] == target_ho["dependency_id"]

    # Zero duplicate handoffs created (still exactly the 3 seeded handoffs)
    assert len(wch.list_handoffs(state_root=qroot)) == 3
    assert len(submitted) == 2
    assert all(j["production_allowed"] is False for j in submitted)
    assert all("8018" not in json.dumps(j) for j in submitted)


def test_incident_review_requires_owner_evidence_without_dispatch() -> None:
    record = {
        "handoff_id": "HO-REVIEW", "incident_id": "INC-REVIEW", "source_domain": "WORKER_CONTROL_PLANE",
        "owner_domain": "DBA_INFRA", "target_domain": "DBA_INFRA", "handoff_mode": "READ_ONLY",
        "production_allowed": False, "production_touched": False, "grants_target_permissions": False,
        "lifecycle_state": "ESCALATED_HUMAN_REQUIRED", "executor_status": "UNASSIGNED_NO_EXECUTOR",
        "exception_code": "HANDOFF_NO_EXECUTOR_STALLED", "requires_human_intervention": True,
        "auto_dispatch": False, "acceptance_criteria": ["Independent review", "QA attestation"],
    }
    for domain in ("DBA_INFRA", "SEC_RBAC"):
        case = dict(record, owner_domain=domain, target_domain=domain)
        plan = v43_coord.plan_jarvis_handoff(case)
        assert plan["action"] == "REQUIRE_OWNER_REVIEW"
        assert plan["candidate"] is None and not plan["grants_target_permissions"]
        assert plan["required_evidence_to_close"] == record["acceptance_criteria"]
        assert plan["recommended_sub_mode"] == "NONE" and not plan["exact_allowed_constraint_keys"]
        assert domain in plan["required_action"]
    for overrides in ({"incident_id": None}, {"owner_domain": "OTHER"}, {"auto_dispatch": True},
                      {"source_job_id": "JOB"}, {"requires_human_intervention": False}):
        assert v43_coord.plan_jarvis_handoff({**record, **overrides})["action"] == "REQUIRE_DOMAIN_CONTRACT"
    for overrides, action in [
        ({"production_allowed": True}, "REQUIRE_POLICY_REVIEW"),
        ({"handoff_mode": "MUTATION"}, "REQUIRE_POLICY_REVIEW"),
        ({"resolution_job_id": "JOB"}, "FOLLOW_EXISTING_RESULT"),
        ({"dependency_satisfied": True}, "PRESERVE_EXISTING_STATE"),
        ({"requested_capability": "READ_ONLY_CANARY"}, "PRESERVE_DISABLED_DISPATCH"),
    ]:
        assert v43_coord.plan_jarvis_handoff({**record, **overrides})["action"] == action


def test_doghaus_8017_knowledge_loop_registration_and_gold_maxim_17() -> None:
    """Verify DOGHAUS 8017 is registered in the canonical Knowledge Loop as RESOLUCION_PENDIENTE
    and Gold Maxim 17 is incorporated in EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md without touching
    Production, DOGHAUS 8018, or creating a parallel Knowledge Loop."""
    import re
    from tools.mirror_sync import worker_repair_auto_loop as auto_loop

    lesson_id = "LESSON-P0-DOGHAUS-8017-RBAC-PERSISTENCE-COORDINATION"
    lessons_by_id = {row["lesson_id"]: row for row in auto_loop.list_knowledge_lessons()}
    assert lesson_id in lessons_by_id

    lesson = auto_loop.lookup_canonical_lesson(
        problem_signature="DOGHAUS_8017_SERVIDORES_EJECUTAR_403_PERSISTENCE_AND_HANDOFF_STALL"
    )
    assert lesson is not None
    assert lesson["lesson_id"] == lesson_id
    assert lesson["incident_id"] == "INC-P0-DOGHAUS-8017-20261223"
    assert lesson["resolution_status"] == "RESOLUCION_PENDIENTE"
    assert lesson["certification"] == "PENDING_FUNCTIONAL_CERTIFICATION"
    assert lesson["operational_validation"] == "PENDING_PREVIEW_VALIDATION"
    assert lesson["gold_maxim_ref"] == "MAXIMA_17_RBAC_BY_DESIGN_AND_SUPERADMIN_COVERAGE"
    assert lesson["production_touched"] is False
    assert lesson["doghaus_8018_touched"] is False
    assert lesson["grants_permissions"] is False
    assert lesson["auto_enables_capability"] is False

    # All 8 required lessons recorded
    lessons_learned = lesson["lessons_learned"]
    assert len(lessons_learned) == 8
    for idx in range(1, 9):
        assert any(item.startswith(f"{idx}.") for item in lessons_learned)

    # Reported AGY diagnosis strictly differentiated from independently verified evidence
    ev_sep = lesson["evidence_separation"]
    assert ev_sep["independently_verified_evidence"]["verification_status"] == "VERIFIED_CODE_AND_CONTRACTS_ONLY_NOT_FUNCTIONAL"
    assert ev_sep["reported_agy_diagnosis_evidence"]["verification_status"] == "REPORTED_BY_AGY_PENDING_INDEPENDENT_VERIFICATION"
    assert ev_sep["reported_agy_diagnosis_evidence"]["counts_as_functional_certification"] is False

    # Because resolution is pending, prevent_duplicate_historical_repair MUST NOT mark it closed/certified
    dup_check = auto_loop.prevent_duplicate_historical_repair(
        incident_id="INC-P0-DOGHAUS-8017-CHECK",
        source_job_id=lesson["source_job_id"],
        problem_signature=lesson["problem_signature"],
    )
    assert dup_check["duplicate_prevented"] is False

    # Gold Maxim 17 incorporated cleanly with unique sequential numbering 1..17
    maxims_text = (REPO_ROOT / "docs" / "EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md").read_text(encoding="utf-8")
    assert "### MÁXIMA 17: INTEGRIDAD RBAC DESDE EL DISEÑO Y COBERTURA CANÓNICA DE SUPERADMIN" in maxims_text
    assert "`SUPERADMIN` es la máxima autoridad del sistema" in maxims_text
    assert "No liberar funcionalidades con permisos inexistentes o incompletos" in maxims_text
    assert lesson_id in maxims_text
    nums = [int(n) for n in re.findall(r"^### MÁXIMA (\d+):", maxims_text, flags=re.MULTILINE)]
    assert nums == list(range(1, 18))
    assert len(nums) == len(set(nums))

    # Governance lessons ledger also records the canonical ID and pending status
    gov_lessons = (
        REPO_ROOT / "docs" / "agent-governance" / "lessons" / "ARCHITECTURAL_FAILURES_AND_LESSONS.md"
    ).read_text(encoding="utf-8")
    assert lesson_id in gov_lessons
    assert "RESOLUCIÓN PENDIENTE" in gov_lessons
    assert "MÁXIMA 17" in gov_lessons
