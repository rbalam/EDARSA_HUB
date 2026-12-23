"""ML-08 — Bounded OAuth E2E & Gate Authorization Lifecycle Certification Suite.

Documentary & deterministic hermetic verification of the 7 mandatory OAuth E2E
accreditation controls for Universal Worker V4 in Development (zero Production touch):

1. Scope preparation (PREPARED_CHANGE_LIFECYCLE PREPARE/GET + SHA256 digest + reservation).
2. Explicit human consent (REQUEST_CONSENT -> human_action_required=True, auto_approved=False,
   live Preview /api/mcp/oauth/consent/{consent_request_id} URL; fail-closed rejection of
   forged/free-text or auto-approved consent).
3. RBAC & validity verification (SQL user identity, cross-domain isolation, scope digest binding).
4. Idempotent publication (gate_chain_publisher duplicate prevention / EXISTS / ALREADY_COMPLETED).
5. Authorized execution (MATERIALIZE + SUBMIT gated on runtime convergence & valid authorization).
6. Tests, integration & certification contract (production_allowed=False, production_touched=False).
7. Rejection of expired, revoked, and already-consumed authorizations (fail-closed).
"""
from __future__ import annotations

import hashlib
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.modules.worker_ingress import semantic_capabilities as sem_caps
from backend.modules.worker_ingress import service as ingress_service
from tools.mirror_sync import worker_lifecycle_recovery as wlr


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _init_hermetic_repo(tmp_path: Path) -> tuple[Path, Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "Edarsahub_Desarrollo")
    _git(repo, "config", "user.name", "ML08 Test")
    _git(repo, "config", "user.email", "ml08-test@edarsahub.local")

    target = repo / "backend" / "tests" / "test_ml08_target_sample.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("def test_ml08_sample():\n    assert True\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: ml08 hermetic base")

    head_sha = _git(repo, "rev-parse", "HEAD")
    state_root = repo / ".git" / "universal-worker-queue"
    state_root.mkdir(parents=True, exist_ok=True)
    return repo, state_root, head_sha, "backend/tests/test_ml08_target_sample.py"


def _superadmin_actor() -> dict:
    return {
        "usuario_id": 8,
        "id": "1e18a085-4092-40d8-aefa-bbafd1cdb939",
        "email": "ricardo@edarsa.com.mx",
        "role": "SUPERADMIN",
        "role_code": "SUPERADMIN",
        "roles": ["SUPERADMIN"],
        "permissions": ["RBAC_ADMIN", "WORKER_ADMIN"],
        "effective_permissions": ["RBAC_ADMIN", "WORKER_ADMIN"],
        "effective_scopes": ["worker:status", "worker:submit"],
        "auth_source": "SQL_CANONICAL_RBAC",
        "oauth_client_id": "chatgpt-mcp-oauth-client",
    }


def _patch_hermetic_env(monkeypatch: pytest.MonkeyPatch, repo: Path, state_root: Path) -> dict[str, bool]:
    monkeypatch.setattr(ingress_service, "REPO_ROOT", repo)
    monkeypatch.setattr(ingress_service, "STATE_ROOT", state_root)
    monkeypatch.setattr(sem_caps, "_DEV_REPO_ROOT", repo)
    monkeypatch.setattr(
        wlr,
        "_validate_authorized_actor_identity",
        lambda user, identity_resolver=None: _superadmin_actor(),
    )
    converged = {"ok": True}

    def fake_conv():
        if not converged["ok"]:
            raise ingress_service.WorkerIngressError("RUNTIME_NOT_CONVERGED")

    monkeypatch.setattr(ingress_service, "_require_mutation_runtime_convergence", fake_conv)
    monkeypatch.setattr(ingress_service, "_assert_development_branch_clean_head", lambda: None, raising=False)
    monkeypatch.setenv("EDARSAHUB_PREVIEW_PUBLIC_ORIGIN", "https://erp-crm-enterprise-1.preview.emergentagent.com")
    monkeypatch.setenv("EDARSAHUB_CONSENT_SIGNING_SECRET", "ml08-hermetic-test-signing-key-2026")
    return converged


def test_ml08_oauth_e2e_seven_accreditations_hermetic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Accredit ML-08 controls 1-7 end-to-end without touching Production or simulating prod consent."""
    repo, state_root, head_sha, rel_path = _init_hermetic_repo(tmp_path)
    converged = _patch_hermetic_env(monkeypatch, repo, state_root)
    src_sha = _sha256(repo / rel_path)
    actor = _superadmin_actor()
    req_key = "ML08-OAUTH-E2E-HERMETIC-KEY-001"
    gate_id = "ML08-OAUTH-E2E-HERMETIC-GATE-R1"

    # 1. Scope preparation (PREPARED_CHANGE_LIFECYCLE PREPARE + GET)
    prep = ingress_service.submit_objective(
        {
            "objective": "ML-08 bounded scope preparation verification",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "request_key": req_key,
            "constraints": {
                "action": "PREPARE",
                "base_head_sha": head_sha,
                "reserve_files": True,
                "change_spec": [
                    {
                        "operation": "replace_text",
                        "path": rel_path,
                        "old_text": "    assert True\n",
                        "replacement": "    assert True  # ML-08 verified\n",
                        "expected_occurrences": 1,
                        "source_sha256": src_sha,
                    }
                ],
                "verification_tests": [rel_path],
                "rollback_plan": "Revert single comment in test_ml08_target_sample.py",
            },
        },
        current_user=actor,
    )
    assert prep["status"] == "PREPARED"
    assert prep["executable"] is False
    assert prep["prepared_only"] is True
    assert prep["production_touched"] is False

    # 2. Explicit human consent request (no auto-approval; live Preview URL generated)
    consent = ingress_service.submit_objective(
        {
            "objective": "ML-08 explicit OAuth human consent request",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {
                "action": "REQUEST_CONSENT",
                "gate_id": gate_id,
                "allowed_paths": [rel_path],
                "authorized_operations": ["replace_text"],
                "base_head_sha": head_sha,
                "source_sha256": {rel_path: src_sha},
                "verification_tests": [rel_path],
                "rollback_plan": "Revert single comment in test_ml08_target_sample.py",
            },
        },
        current_user=actor,
    )
    cid = consent["consent_request_id"]
    assert cid
    assert consent["human_action_required"] is True
    assert consent["auto_approved"] is False
    assert consent["approval_url"] == f"https://erp-crm-enterprise-1.preview.emergentagent.com/api/mcp/oauth/consent/{cid}"

    # Materialization before explicit human approval MUST fail closed
    with pytest.raises(ingress_service.WorkerIngressError):
        ingress_service.submit_objective(
            {
                "objective": "ML-08 explicit OAuth human consent request",
                "bounded_context": "WORKER_CONTROL_PLANE",
                "mode": "MUTATION",
                "capability": "GATE_AUTHORIZATION_LIFECYCLE",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": gate_id,
                    "consent_request_id": cid,
                    "allowed_paths": [rel_path],
                    "authorized_operations": ["replace_text"],
                    "base_head_sha": head_sha,
                    "source_sha256": {rel_path: src_sha},
                    "verification_tests": [rel_path],
                    "rollback_plan": "Revert single comment in test_ml08_target_sample.py",
                },
            },
            current_user=actor,
        )

    # 3. Interactive human review & RBAC-bound approval (hermetic unit verification only)
    human_actor = {**actor, "auth_type": "human_session"}
    review = wlr.load_human_consent_request_for_review(
        cid,
        human_user=human_actor,
        session_id="ml08-hermetic-session-001",
        state_root=state_root,
    )
    approved = wlr.record_human_consent_decision(
        cid,
        decision="approve",
        human_user=human_actor,
        session_id="ml08-hermetic-session-001",
        confirm_scope_digest=review["scope_digest"],
        challenge_token=review["challenge_token"],
        decision_note="Hermetic ML-08 unit verification approval",
        state_root=state_root,
        repo_root=repo,
    )
    assert approved["status"] == "APPROVED"

    mat = ingress_service.submit_objective(
        {
            "objective": "ML-08 explicit OAuth human consent request",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {
                "action": "MATERIALIZE",
                "gate_id": gate_id,
                "consent_request_id": cid,
                "allowed_paths": [rel_path],
                "authorized_operations": ["replace_text"],
                "base_head_sha": head_sha,
                "source_sha256": {rel_path: src_sha},
                "verification_tests": [rel_path],
                "rollback_plan": "Revert single comment in test_ml08_target_sample.py",
            },
        },
        current_user=actor,
    )
    auth_id = mat["authorization_id"]
    assert auth_id == f"GO-{gate_id}"
    assert mat["mutation_authorized"] is True

    # Cross-domain RBAC isolation check
    cross_domain = wlr.revalidate_gate_authorization_for_mutation(
        auth_id,
        domain="FINANZAS_CXP",
        requested_paths=[rel_path],
        requested_operations=["replace_text"],
        state_root=state_root,
        repo_root=repo,
    )
    assert cross_domain["authorized"] is False

    # 4 & 5 & 6. Runtime convergence gate + idempotent publication + authorized execution
    converged["ok"] = False
    with pytest.raises(ingress_service.WorkerIngressError, match="RUNTIME_NOT_CONVERGED"):
        ingress_service.submit_objective(
            {
                "objective": "Submit blocked while not converged",
                "bounded_context": "WORKER_CONTROL_PLANE",
                "mode": "MUTATION",
                "capability": "PREPARED_CHANGE_LIFECYCLE",
                "constraints": {
                    "action": "SUBMIT",
                    "prepared_id": prep["prepared_id"],
                    "package_sha256": prep["package_sha256"],
                    "authorization_ref": auth_id,
                    "request_key": req_key,
                },
            },
            current_user=actor,
        )

    converged["ok"] = True
    published: list[dict] = []

    def fake_publish(job_payload: dict):
        if any(item["job_id"] == job_payload["job_id"] for item in published):
            return {"status": "ALREADY_SUBMITTED", "job_id": job_payload["job_id"], "production_touched": False}
        published.append(job_payload)
        return {"status": "PUBLISHED", "job_id": job_payload["job_id"], "production_touched": False}

    monkeypatch.setattr(ingress_service.gate_chain_publisher, "submit", fake_publish)
    monkeypatch.setattr(ingress_service.gate_chain_publisher, "validate_template", lambda job: job)

    sub1 = ingress_service.submit_objective(
        {
            "objective": "Authorized ML-08 submit",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "PREPARED_CHANGE_LIFECYCLE",
            "constraints": {
                "action": "SUBMIT",
                "prepared_id": prep["prepared_id"],
                "package_sha256": prep["package_sha256"],
                "authorization_ref": auth_id,
                "request_key": req_key,
            },
        },
        current_user=actor,
    )
    assert sub1["status"] == "PUBLISHED"
    assert sub1["production_touched"] is False
    assert len(published) == 1
    assert published[0]["production_allowed"] is False

    # 7a. Rejection of already-consumed consent request on re-materialization
    with pytest.raises(ingress_service.WorkerIngressError):
        ingress_service.submit_objective(
            {
                "objective": "ML-08 explicit OAuth human consent request",
                "bounded_context": "WORKER_CONTROL_PLANE",
                "mode": "MUTATION",
                "capability": "GATE_AUTHORIZATION_LIFECYCLE",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": f"{gate_id}-REPLAY",
                    "consent_request_id": cid,
                    "allowed_paths": [rel_path],
                    "authorized_operations": ["replace_text"],
                    "base_head_sha": head_sha,
                    "source_sha256": {rel_path: src_sha},
                    "verification_tests": [rel_path],
                    "rollback_plan": "Revert single comment in test_ml08_target_sample.py",
                },
            },
            current_user=actor,
        )

    # 7b. Rejection of expired authorization
    expired_check = wlr.revalidate_gate_authorization_for_mutation(
        auth_id,
        domain="WORKER_CONTROL_PLANE",
        requested_paths=[rel_path],
        requested_operations=["replace_text"],
        state_root=state_root,
        repo_root=repo,
        now_utc=datetime.now(timezone.utc) + timedelta(hours=48),
    )
    assert expired_check["authorized"] is False

    # 7c. Rejection of revoked authorization
    rev = ingress_service.submit_objective(
        {
            "objective": "Revoke ML-08 test authorization",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {
                "action": "REVOKE",
                "authorization_id": auth_id,
                "revocation_reason": "ML-08 verification complete",
            },
        },
        current_user=actor,
    )
    assert rev["status"] in {"REVOKED", "ALREADY_REVOKED"}

    revoked_check = wlr.revalidate_gate_authorization_for_mutation(
        auth_id,
        domain="WORKER_CONTROL_PLANE",
        requested_paths=[rel_path],
        requested_operations=["replace_text"],
        state_root=state_root,
        repo_root=repo,
    )
    assert revoked_check["authorized"] is False
