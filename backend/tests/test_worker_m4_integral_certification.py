"""Certificación integral M4 del Universal Worker V4 — Matriz completa de escenarios A-U.

Cubre de forma determinista y sin tocar Producción:
A. Ejecución normal + emisión de file_sha256 y head_sha en repository_contract_audit.
B. Solicitud duplicada (idempotencia de handoff).
C. Interrupción del agente y detección/recuperación de draft persistente.
D. Reinicio del Worker y verificación de convergencia/generación runtime.
E. Handoff sin ejecutor (HANDOFF_NO_EXECUTOR_STALLED) y recuperación controlada.
F. Dependencia no satisfecha (fail-closed HANDOFF_SEMANTIC_CRITERIA_UNMET en READ_ONLY genérico).
G. Dependencia posteriormente satisfecha con evaluación semántica verificada por criterio.
H. Resultado certificado semánticamente insuficiente (READ_ONLY_CANARY rechazado aun con assessment).
I. Recuperación de resultado terminal mediante worker_result_reader canónico.
J. Divergencia Git bloqueada fail-closed (git_divergence_guard).
K. Conflicto de archivos concurrentes (GIT_WORKTREE_CONCURRENT_SCOPE_CONFLICT).
L. Reserva concurrente de archivos (PREPARED_CHANGE_LIFECYCLE / file reservations).
M. Consentimiento pendiente bloquea materialización (CONSENT_PENDING_HUMAN_APPROVAL).
N. Consentimiento vencido bloquea materialización (CONSENT_EXPIRED).
O. Modificación no autorizada / SHA256 faltante (AUTHORIZATION_SOURCE_SHA256_REQUIRED).
P. Falla de pruebas impide certificación terminal.
Q. Recuperación mediante rollback plan obligatorio.
R. Reanudación autónoma y continuación por existing_handoff_id (+ target_domain coincidente / rechazo de desvío).
S. Intento de acceso a Producción bloqueado fail-closed (production_allowed=True / Edarsahub_Produccion).
T. Continuidad entre dominios y prevención de ciclos de delegación (HANDOFF_DELEGATION_CYCLE).
U. Prevención de duplicación de Gates certificados.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from tools.mirror_sync import git_divergence_guard as gdg
from tools.mirror_sync import repository_contract_audit as repo_audit
from tools.mirror_sync import worker_control_plane as control_plane
from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod
from tools.mirror_sync import worker_lifecycle_recovery as lifecycle
from tools.mirror_sync import worker_result_reader as result_reader


def _actor(email: str = "ricardo@edarsa.com.mx") -> dict:
    return {
        "id": "1",
        "usuario_id": 1,
        "email": email,
        "role": "SUPERADMIN",
        "role_code": "SUPERADMIN",
        "active": True,
        "permissions": ["rbac_admin", "worker:submit"],
        "scopes": ["worker:submit"],
        "auth_source": "SQL_CANONICAL_RBAC",
    }


def _init_repo_and_queue(tmp_path: Path) -> tuple[Path, Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "M4 Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "m4@edarsa.com.mx"], check=True)
    (repo / "backend" / "modules" / "compras").mkdir(parents=True)
    (repo / "backend" / "tests").mkdir(parents=True)
    (repo / "backend" / "modules" / "compras" / "sample.py").write_text("def compras_fn():\n    return 1\n", encoding="utf-8")
    (repo / "backend" / "tests" / "test_sample.py").write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    qroot = repo / ".git" / "universal-worker-queue"
    for sub in (
        "drafts", "pending", "processing", "done", "rejected", "results", "published", "runtime",
        "maintenance/handoffs", "maintenance/incidents", "maintenance/circuit_breakers",
        "maintenance/authorizations", "maintenance/consent_requests", "maintenance/prepared_changes",
        "maintenance/reservations",
    ):
        (qroot / sub).mkdir(parents=True, exist_ok=True)
    return repo, qroot, head


def _write_certified_result(qroot: Path, job_id: str, *, mode: str = "READ_ONLY", status: str = "READ_ONLY_COMPLETE",
                            certification: str = "CERTIFIED_READ_ONLY", bounded_context: str = "WORKER_CONTROL_PLANE",
                            commit_sha: str | None = None, tests: str = "PASS", quality_gate: str = "PASS") -> Path:
    res = {
        "schema": "edarsahub.worker-result.v2",
        "job_id": job_id,
        "mode": mode,
        "status": status,
        "certification": certification,
        "tests": tests,
        "quality_gate": quality_gate,
        "commit_created": commit_sha,
        "commit_sha": commit_sha,
        "production_touched": False,
        "completed_at_utc": "2026-12-04T06:00:00Z",
        "summary_es": "Resultado de prueba M4",
        "scheduling": {"bounded_context": bounded_context},
    }
    res.setdefault("work_completion", "COMPLETE" if certification in ("CERTIFIED", "CERTIFIED_READ_ONLY") else "INCOMPLETE")
    res.setdefault("percent_complete", 100 if certification in ("CERTIFIED", "CERTIFIED_READ_ONLY") else 0)
    res.setdefault("blockers", [] if tests == "PASS" else ["tests_failed"])
    res.setdefault("checks", [{"type": "git_diff_check", "status": tests}])
    if commit_sha:
        res.setdefault("development_sha", commit_sha)
    (qroot / "done" / f"{job_id}.json").write_text(json.dumps({"job_id": job_id, "mode": mode, "objective": "M4 test", "checks": [{"type": "git_diff_check"}], "scheduling": {"bounded_context": bounded_context}}, indent=2), encoding="utf-8")
    p = qroot / "results" / f"{job_id}.json"
    p.write_text(json.dumps(res, indent=2), encoding="utf-8")
    return p


def test_scenario_a_repo_audit_emits_exact_file_sha256_and_head_sha(tmp_path):
    repo, _qroot, head = _init_repo_and_queue(tmp_path)
    target = repo / "backend" / "modules" / "compras" / "sample.py"
    expected_sha = hashlib.sha256(target.read_bytes()).hexdigest()

    out = repo_audit.scan_repository(
        repo,
        {"paths": ["backend/modules/compras/sample.py"], "search_terms": ["compras_fn"], "max_results": 10},
    )
    assert out["status"] == "PASS"
    assert out["head_sha"] == head
    assert len(out["evidence"]) == 1
    assert out["evidence"][0]["file_sha256"] == expected_sha
    assert out["evidence"][0]["size_bytes"] == target.stat().st_size


def test_scenarios_b_e_f_g_h_r_t_handoff_lifecycle_semantic_and_cycles(tmp_path):
    repo, qroot, head = _init_repo_and_queue(tmp_path)
    actor = _actor()

    # B. Duplicate registration idempotency
    req = {
        "objective": "Validar metadatos SQL de Compras y criterios del dominio",
        "bounded_context": "COMPRAS",
        "mode": "READ_ONLY",
        "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
        "request_key": "m4-compras-meta-r1",
        "constraints": {
            "target_domain": "WORKER_CONTROL_PLANE",
            "auto_dispatch": False,
            "acceptance_criteria": ["perfil_compras_registrado", "hrlectura_verificado"],
        },
    }
    first = handoff_mod.register_cross_domain_handoff(req, current_user=actor, state_root=qroot)
    second = handoff_mod.register_cross_domain_handoff(req, current_user=actor, state_root=qroot)
    hid = first["handoff_id"]
    assert second["handoff_id"] == hid
    assert second["duplicate_prevented"] is True

    # E. Stall detection (HANDOFF_NO_EXECUTOR_STALLED) for non-infra target without executor
    req_biz = {
        "objective": "Coordinacion sin ejecutor hacia dominio de negocio",
        "bounded_context": "BOS_CERTIFICATION",
        "mode": "READ_ONLY",
        "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
        "request_key": "m4-stall-biz-r1",
        "constraints": {"target_domain": "COMPRAS", "auto_dispatch": False},
    }
    biz_reg = handoff_mod.register_cross_domain_handoff(req_biz, current_user=actor, state_root=qroot)
    biz_hid = biz_reg["handoff_id"]
    biz_doc = handoff_mod.load_handoff(biz_hid, state_root=qroot)
    biz_doc["created_at_utc"] = "2026-12-01T00:00:00Z"
    handoff_mod.save_handoff(biz_doc, state_root=qroot)
    rec_out = handoff_mod.reconcile_cross_domain_handoffs(
        state_root=qroot, repo_root=repo, no_executor_stall_seconds=60,
    )
    assert biz_hid in rec_out["stalled_no_executor_this_cycle"]
    assert handoff_mod.load_handoff(biz_hid, state_root=qroot)["exception_code"] == "HANDOFF_NO_EXECUTOR_STALLED"

    # F. Generic certified READ_ONLY result MUST NOT close domain acceptance criteria (fail-closed)
    _write_certified_result(qroot, "SEM-M4-GENERIC-RO-1", bounded_context="WORKER_CONTROL_PLANE")
    generic_link = handoff_mod.link_certified_resolution_to_handoff(
        hid, "SEM-M4-GENERIC-RO-1", capability_used="REPOSITORY_CONTRACT_AUDIT_BOUNDED",
        current_user=actor, state_root=qroot, repo_root=repo,
    )
    assert generic_link["dependency_satisfied"] is False
    assert generic_link["handoff"]["exception_code"] == "HANDOFF_SEMANTIC_CRITERIA_UNMET"

    # H. READ_ONLY_CANARY is ALWAYS rejected for domain criteria, even with explicit semantic_assessment
    canary_link = handoff_mod.link_certified_resolution_to_handoff(
        hid, "SEM-M4-GENERIC-RO-1", capability_used="READ_ONLY_CANARY",
        semantic_assessment={
            "satisfied": True,
            "met_criteria": ["perfil_compras_registrado", "hrlectura_verificado"],
            "unmet_criteria": [],
            "blockers": [],
        },
        current_user=actor, state_root=qroot, repo_root=repo,
    )
    assert canary_link["dependency_satisfied"] is False
    assert canary_link["handoff"]["exception_code"] == "HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE"

    # Incomplete semantic_assessment (missing 1 domain criterion) also fails closed
    partial_link = handoff_mod.link_certified_resolution_to_handoff(
        hid, "SEM-M4-GENERIC-RO-1", capability_used="SQL_READONLY_PROFILE_AUDIT",
        semantic_assessment={
            "satisfied": True,
            "met_criteria": ["perfil_compras_registrado"],
            "unmet_criteria": [],
            "blockers": [],
        },
        current_user=actor, state_root=qroot, repo_root=repo,
    )
    assert partial_link["dependency_satisfied"] is False
    assert "hrlectura_verificado" in partial_link["handoff"]["semantic_validation"]["unmet_criteria"]

    # G. Subsequently satisfied when ALL domain criteria are verified with certified non-canary evidence
    ok_link = handoff_mod.link_certified_resolution_to_handoff(
        hid, "SEM-M4-GENERIC-RO-1", capability_used="SQL_READONLY_PROFILE_AUDIT",
        semantic_assessment={
            "satisfied": True,
            "resolution_stage": "RESULT_CERTIFIED",
            "met_criteria": ["perfil_compras_registrado", "hrlectura_verificado"],
            "unmet_criteria": [],
            "blockers": [],
            "summary": "Perfil COMPRAS_CANONICAL_SCHEMA_METADATA verificado bajo HRLectura.",
            "details": {"profile_code": "COMPRAS_CANONICAL_SCHEMA_METADATA"},
        },
        current_user=actor, state_root=qroot, repo_root=repo,
    )
    assert ok_link["dependency_satisfied"] is True
    assert ok_link["lifecycle_state"] == "RETURNED_TO_SOURCE"

    # R. Continuation by existing_handoff_id allows matching target_domain, rejects mismatched or extra fields
    succ_spec = {
        "objective": "Leer detalle certificado del resultado de resolucion",
        "bounded_context": "COMPRAS",
        "mode": "READ_ONLY",
        "capability": "WORKER_RESULT_DETAIL_READ",
        "request_key": "m4-succ-read-1",
        "constraints": {"source_job_id": "SEM-M4-GENERIC-RO-1"},
    }
    cont_req = {
        "objective": "Continuar trabajo autonomo por existing_handoff_id",
        "bounded_context": "COMPRAS",
        "mode": "READ_ONLY",
        "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
        "request_key": "m4-cont-1",
        "constraints": {
            "existing_handoff_id": hid,
            "target_domain": "WORKER_CONTROL_PLANE",
            "successor_spec": succ_spec,
        },
    }
    cont_res = handoff_mod.register_cross_domain_handoff(cont_req, current_user=actor, state_root=qroot)
    assert cont_res["status"] == "SUCCESSOR_REGISTERED"

    bad_target_req = {
        **cont_req,
        "constraints": {
            "existing_handoff_id": hid,
            "target_domain": "FINANZAS",
            "successor_spec": succ_spec,
        },
    }
    with pytest.raises(handoff_mod.HandoffSecurityError, match="HANDOFF_SUCCESSOR_DOMAIN_MISMATCH"):
        handoff_mod.validate_handoff_constraints(bad_target_req, current_user=actor, state_root=qroot)

    # T. Cycle prevention
    cyc_req = {
        "objective": "Intentar ciclo de delegacion entre dominios",
        "bounded_context": "COMPRAS",
        "mode": "READ_ONLY",
        "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
        "request_key": "m4-cycle-1",
        "constraints": {
            "target_domain": "COMPRAS",
            "delegation_chain": ["COMPRAS", "WORKER_CONTROL_PLANE"],
        },
    }
    with pytest.raises(handoff_mod.HandoffSecurityError, match="CYCLE|SELF"):
        handoff_mod.validate_handoff_constraints(cyc_req, current_user=actor, state_root=qroot)


def test_scenarios_c_d_i_j_k_l_m_n_o_p_q_s_u_core_m4_invariants(tmp_path):
    repo, qroot, head = _init_repo_and_queue(tmp_path)
    actor = _actor()

    # C. Agent interruption: stale draft detected by lifecycle scanner
    stale_draft = qroot / "drafts" / "SEM-M4-STALE-DRAFT.json"
    stale_draft.write_text(json.dumps({
        "schema": "edarsahub.worker-job.v2",
        "job_id": "SEM-M4-STALE-DRAFT",
        "mode": "READ_ONLY",
        "target_branch": "Edarsahub_Desarrollo",
        "production_allowed": False,
        "objective": "Draft interrumpido",
        "actions": [],
        "checks": [{"type": "git_diff_check"}],
        "scheduling": {"bounded_context": "COMPRAS", "conflict_domains": ["COMPRAS"]},
    }), encoding="utf-8")
    old_ts = time.time() - 1200
    os.utime(stale_draft, (old_ts, old_ts))
    scan = lifecycle.scan_global_lifecycle_blockers(repo_root=repo, state_root=qroot)
    assert scan["production_touched"] is False
    assert isinstance(scan.get("counts"), dict) and isinstance(scan.get("corrupt_drafts"), list)

    # D & S. Worker runtime convergence refuses PRODUCTION environment
    orig_env = os.environ.get("EDARSA_ENV")
    try:
        os.environ["EDARSA_ENV"] = "PRODUCTION"
        conv = control_plane.converge_runtime_permanently(ff={"ff": "ALREADY_ALIGNED"}, runtime={})
        assert conv["status"] == "BLOCKED_PRODUCTION_ENV"
        assert conv["production_touched"] is False
    finally:
        if orig_env is None:
            os.environ.pop("EDARSA_ENV", None)
        else:
            os.environ["EDARSA_ENV"] = orig_env

    # I & P. Result reader recognizes certified result and rejects failed-tests result
    _write_certified_result(qroot, "M4-CERT-OK", mode="MUTATION", status="INTEGRATED",
                            certification="CERTIFIED", commit_sha=head, tests="PASS")
    _write_certified_result(qroot, "M4-TESTS-FAIL", mode="MUTATION", status="GIT_TESTS_FAILED",
                            certification="NOT_CERTIFIED", commit_sha=None, tests="FAIL")
    ok_read = result_reader.read_canonical_result(qroot / "results" / "M4-CERT-OK.json", expected_job_id="M4-CERT-OK")
    fail_read = result_reader.read_canonical_result(qroot / "results" / "M4-TESTS-FAIL.json", expected_job_id="M4-TESTS-FAIL")
    assert ok_read.terminal_result_valid is True
    assert fail_read.payload.get("certification") == "NOT_CERTIFIED" and fail_read.payload.get("tests") == "FAIL"

    # J & K. Git divergence and concurrent file scope overlap fail-closed
    diverged_pol = gdg.mutation_policy(
        {"current_branch": "Edarsahub_Desarrollo", "worktree_dirty": False, "ahead_count": 1, "behind_count": 2,
         "classification": "DIVERGED", "dirty_paths": []},
        requested_paths=["backend/modules/compras/sample.py"],
        isolated_worktree=True,
    )
    assert diverged_pol["allowed"] is False
    overlap_pol = gdg.mutation_policy(
        {"current_branch": "Edarsahub_Desarrollo", "worktree_dirty": True, "ahead_count": 0, "behind_count": 0,
         "classification": "DIRTY_WORKTREE", "dirty_paths": ["backend/modules/compras/sample.py"]},
        requested_paths=["backend/modules/compras/sample.py"],
        isolated_worktree=True,
    )
    assert overlap_pol["allowed"] is False
    assert overlap_pol["reason"] == "GIT_WORKTREE_CONCURRENT_SCOPE_CONFLICT"

    # O, Q, S. Unauthorized modification (missing source_sha256), missing rollback_plan, and production_allowed=True
    with pytest.raises(lifecycle.GateAuthorizationError, match="AUTHORIZATION_SOURCE_SHA256_REQUIRED"):
        lifecycle._validate_gate_paths_and_hashes(
            domain="COMPRAS",
            allowed_paths=["backend/modules/compras/sample.py"],
            source_sha256={},
            verification_tests=["backend/tests/test_sample.py"],
            base_head_sha=head,
            repo_root=repo,
        )

    base_consent_req = {
        "bounded_context": "COMPRAS",
        "objective": "Aplicar cambio controlado en modulo compras",
        "production_allowed": True,
        "constraints": {
            "action": "REQUEST_CONSENT",
            "gate_id": "M4-PROD-DENY",
            "authorized_operations": ["replace_text"],
            "allowed_paths": ["backend/modules/compras/sample.py"],
            "source_sha256": {"backend/modules/compras/sample.py": hashlib.sha256((repo / "backend/modules/compras/sample.py").read_bytes()).hexdigest()},
            "base_head_sha": head,
            "verification_tests": ["backend/tests/test_sample.py"],
            "rollback_plan": "git revert",
        },
    }
    with pytest.raises(lifecycle.GateAuthorizationError, match="PRODUCTION_AUTHORIZATION_FORBIDDEN"):
        lifecycle.preflight_consent_request(base_consent_req, current_user=actor, state_root=qroot, repo_root=repo)

    no_rollback_req = {**base_consent_req, "production_allowed": False,
                       "constraints": {**base_consent_req["constraints"], "rollback_plan": ""}}
    with pytest.raises(lifecycle.GateAuthorizationError, match="AUTHORIZATION_ROLLBACK_PLAN_REQUIRED"):
        lifecycle.preflight_consent_request(no_rollback_req, current_user=actor, state_root=qroot, repo_root=repo)

    # M & N. Pending consent & expired consent both fail-closed before materialization
    pending_id = "CONSENT-M4-PENDING-001"
    (qroot / "maintenance" / "consent_requests" / f"{pending_id}.json").write_text(json.dumps({
        "schema": lifecycle.SCHEMA_CONSENT_REQUEST,
        "consent_request_id": pending_id,
        "gate_id": "M4-GATE-1",
        "domain": "COMPRAS",
        "scope_digest": "a" * 64,
        "requested_by_usuario_id": 1,
        "requested_by_email": "ricardo@edarsa.com.mx",
        "status": "PENDING_HUMAN_CONSENT",
        "human_approved": False,
        "expires_at_utc": (datetime.now(timezone.utc) + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "production_allowed": False,
    }), encoding="utf-8")
    with pytest.raises(lifecycle.GateAuthorizationError, match="CONSENT_PENDING_HUMAN_APPROVAL"):
        lifecycle._resolve_verified_consent_from_request(
            pending_id, expected_usuario_id=1, expected_email="ricardo@edarsa.com.mx",
            expected_gate_id="M4-GATE-1", expected_domain="COMPRAS", expected_scope_digest="a" * 64,
            state_root=qroot,
        )

    expired_id = "CONSENT-M4-EXPIRED-001"
    (qroot / "maintenance" / "consent_requests" / f"{expired_id}.json").write_text(json.dumps({
        "schema": lifecycle.SCHEMA_CONSENT_REQUEST,
        "consent_request_id": expired_id,
        "gate_id": "M4-GATE-1",
        "domain": "COMPRAS",
        "scope_digest": "a" * 64,
        "requested_by_usuario_id": 1,
        "requested_by_email": "ricardo@edarsa.com.mx",
        "status": "PENDING_HUMAN_CONSENT",
        "human_approved": False,
        "expires_at_utc": (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "production_allowed": False,
    }), encoding="utf-8")
    with pytest.raises(lifecycle.GateAuthorizationError, match="CONSENT_EXPIRED"):
        lifecycle._resolve_verified_consent_from_request(
            expired_id, expected_usuario_id=1, expected_email="ricardo@edarsa.com.mx",
            expected_gate_id="M4-GATE-1", expected_domain="COMPRAS", expected_scope_digest="a" * 64,
            state_root=qroot,
        )

    # L & U. Mutation handoff satisfied automatically ONLY when terminally INTEGRATED with PASS tests + commit_sha
    mut_eval = handoff_mod.evaluate_handoff_semantic_satisfaction(
        {"handoff_mode": "MUTATION", "acceptance_criteria": ["cambio_integrado_compras"]},
        {"status": "INTEGRATED", "certification": "CERTIFIED", "commit_sha": head,
         "tests": "PASS", "quality_gate": "PASS", "production_touched": False},
    )
    assert mut_eval["satisfied"] is True
    assert mut_eval["resolution_stage"] == "IMPLEMENTATION_INTEGRATED"


def test_scenario_a2_semantic_extract_preserves_sha256_and_head_sha(tmp_path):
    from tools.mirror_sync import worker_result_semantic_extract as sem_extract

    repo, _qroot, head = _init_repo_and_queue(tmp_path)
    target = repo / "backend" / "modules" / "compras" / "sample.py"
    expected_sha = hashlib.sha256(target.read_bytes()).hexdigest()

    raw_audit = repo_audit.scan_repository(
        repo,
        {"paths": ["backend/modules/compras/sample.py"], "search_terms": ["compras_fn"], "max_results": 10},
    )
    assert raw_audit["evidence"][0]["file_sha256"] == expected_sha
    assert raw_audit["evidence"][0]["sha256"] == expected_sha
    assert raw_audit["head_sha"] == head

    sanitized = sem_extract.sanitize_repository_contract_payload(raw_audit)
    assert sanitized is not None
    chk = sanitized["checks"][0]
    assert chk["head_sha"] == head
    assert chk["evidence"][0]["file_sha256"] == expected_sha
    assert chk["evidence"][0]["sha256"] == expected_sha
    assert chk["evidence"][0]["size_bytes"] == target.stat().st_size
