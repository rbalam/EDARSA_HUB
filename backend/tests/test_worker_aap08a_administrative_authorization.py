"""AAP-08A: exact administrative consent cannot authorize code or unrelated handoffs.

All state, identities, signing material and Git commits in this suite are isolated
test fixtures. The production validators and consent lifecycle run unmodified.
"""
from __future__ import annotations

import ast
import copy
import hashlib
import html
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for path in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "tools" / "mirror_sync"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from modules.worker_ingress import semantic_capabilities as sem_caps
from modules.worker_ingress import service as ingress
from tools.mirror_sync import worker_cross_domain_handoff as hm
from tools.mirror_sync import worker_lifecycle_recovery as lr


DOMAIN = "WORKER_CONTROL_PLANE"
SOURCE_DOMAIN = "SEC_RBAC"
GATE_ID = "AAP08A-TEST-ADMIN-R1"
AUTH_ID = f"GO-{GATE_ID}"
SOURCE_JOB = "AAP08A-TEST-ORIGINAL"
SUCCESSOR_JOB = "AAP08A-TEST-CERTIFIED"
SESSION_ID = "aap08a-interactive-test-session"
TEST_PATH = "backend/tests/test_aap08a_fixture.py"


def _actor(**overrides):
    return {
        "id": "8", "usuario_id": 8, "email": "aap08a-admin@example.test",
        "role": "SuperAdministrador", "role_code": "SUPERADMIN", "active": True,
        "permissions": ["RBAC_ADMIN", "CENTRO_CONTROL_VER", "worker:status", "worker:submit"],
        "scopes": ["worker:status", "worker:submit"],
        "auth_source": "SQL_CANONICAL_RBAC", "identity_verified": True,
        **overrides,
    }


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8")


def _certified_successor(qroot, job_id=SUCCESSOR_JOB, domain=SOURCE_DOMAIN):
    _write_json(qroot / "done" / f"{job_id}.json", {
        "job_id": job_id, "mode": "MUTATION",
        "objective": "Fixture de trabajo certificado para prueba administrativa.",
        "checks": [{"type": "git_diff_check"}],
        "scheduling": {"bounded_context": domain},
    })
    _write_json(qroot / "results" / f"{job_id}.json", {
        "schema": "edarsahub.worker-result.v2", "job_id": job_id,
        "status": "INTEGRATED", "certification": "CERTIFIED",
        "quality_gate": "PASS", "tests": "PASS", "work_completion": "COMPLETE",
        "percent_complete": 100, "blockers": [],
        "checks": [{"type": "git_diff_check", "status": "PASS"}],
        "completed_at_utc": "2026-11-26T04:50:00Z",
        "certified_source_sha": "c" * 40, "development_sha": "c" * 40,
        "git_sync_status": "CERTIFIED_GIT_SYNC",
        "files_changed": ["backend/modules/seguridad/aap08a_test_fixture.py"],
        "summary_es": "Evidencia de prueba aislada.", "production_touched": False,
    })


@pytest.fixture
def admin_env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "AAP08A Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.test"], check=True)
    fixture = repo / TEST_PATH
    fixture.parent.mkdir(parents=True)
    fixture.write_text("def test_fixture():\n    assert 1 == 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "--", TEST_PATH], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "Isolated AAP08A fixture"], check=True, capture_output=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    qroot = repo / ".git" / "universal-worker-queue"
    for folder in ("results", "done", "published", "pending", "processing", "drafts",
                   "maintenance/authorizations", "maintenance/approvals", "maintenance/handoffs"):
        (qroot / folder).mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("EDARSAHUB_ROOT", str(repo))
    monkeypatch.setenv("EDARSAHUB_CONSENT_SIGNING_SECRET", "aap08a-test-signing-material-not-a-live-secret")
    monkeypatch.setattr(ingress, "STATE_ROOT", qroot)
    monkeypatch.setattr(ingress, "REPO_ROOT", repo)
    monkeypatch.setattr(ingress, "_require_mutation_runtime_convergence", lambda: {"overall_converged": True})
    actor = _actor()
    handoff = hm.register_cross_domain_handoff({
        "objective": "Revisar incidente historico conservando evidencia y permisos.",
        "bounded_context": SOURCE_DOMAIN, "mode": "READ_ONLY",
        "request_key": "aap08a-test-original-handoff",
        "constraints": {"target_domain": DOMAIN, "source_job_id": SOURCE_JOB, "auto_dispatch": False},
    }, current_user=actor, state_root=qroot)
    _certified_successor(qroot)
    scope = {
        "handoff_id": handoff["handoff_id"], "superseded_by_job_id": SUCCESSOR_JOB,
        "expected_source_job_id": SOURCE_JOB, "notification_only": False,
        "reason": "El trabajo posterior ya fue integrado y certificado.",
    }
    request = {
        "objective": "Autorizar exclusivamente cierre administrativo del handoff de prueba.",
        "bounded_context": DOMAIN, "mode": "READ_ONLY", "capability": "GATE_AUTHORIZATION_LIFECYCLE",
        "constraints": {
            "action": "REQUEST_CONSENT", "gate_id": GATE_ID, "authorization_id": AUTH_ID,
            "authorization_class": "ADMINISTRATIVE_MUTATION", "administrative_scope": scope,
            "authorized_operations": ["CROSS_DOMAIN_HANDOFF_SUPERSEDE"],
            "allowed_paths": [], "source_sha256": {}, "base_head_sha": head,
            "ttl_hours": 2, "consent_ttl_minutes": 30,
            "verification_tests": [TEST_PATH],
            "rollback_plan": "Revocar la autorizacion y preservar el historial administrativo original.",
        },
    }
    return {"repo": repo, "qroot": qroot, "head": head, "actor": actor,
            "scope": scope, "request": request, "now": datetime.now(timezone.utc).replace(microsecond=0)}


def _create(env):
    return lr.create_human_consent_request(
        env["request"], current_user=env["actor"], state_root=env["qroot"],
        repo_root=env["repo"], now_utc=env["now"],
    )


def _review(env, consent_id):
    return lr.load_human_consent_request_for_review(
        consent_id, human_user=env["actor"], session_id=SESSION_ID,
        state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"],
    )


def _approve(env, consent_id, review=None):
    review = review or _review(env, consent_id)
    return lr.record_human_consent_decision(
        consent_id, decision="approve", human_user=env["actor"], session_id=SESSION_ID,
        confirm_scope_digest=review["scope_digest"], challenge_token=review["challenge_token"],
        state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"],
    )


def _materialization_request(consent_id):
    return {
        "objective": "Materializar alcance administrativo previamente aprobado.",
        "bounded_context": DOMAIN, "mode": "MUTATION", "capability": "GATE_AUTHORIZATION_LIFECYCLE",
        "constraints": {"action": "MATERIALIZE", "gate_id": GATE_ID, "consent_request_id": consent_id},
    }


def _materialize(env):
    created = _create(env)
    _approve(env, created["consent_request_id"])
    request = _materialization_request(created["consent_request_id"])
    materialized = lr.materialize_gate_authorization_authorized(
        request, current_user=env["actor"], state_root=env["qroot"],
        repo_root=env["repo"], now_utc=env["now"],
    )
    return created, request, materialized


def _revalidate(env, **overrides):
    args = {"domain": DOMAIN, "administrative_scope": env["scope"], "current_user": env["actor"],
            "state_root": env["qroot"], "now_utc": env["now"], **overrides}
    return lr.revalidate_gate_authorization_for_administration(AUTH_ID, **args)


def _auth_doc(env):
    return env["qroot"] / "maintenance" / "authorizations" / f"{GATE_ID}.json"


def _consent_doc(env, consent_id):
    return lr._consent_requests_dir(env["qroot"]) / f"{consent_id}.json"


def test_administrative_consent_complete_lifecycle_is_scoped_and_idempotent(admin_env):
    env = admin_env
    pf = lr.preflight_consent_request(env["request"], current_user=env["actor"],
                                      state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"])
    assert pf["ok"] is True
    assert pf["authorization_class"] == "ADMINISTRATIVE_MUTATION"
    assert pf["administrative_scope"] == env["scope"]
    assert pf["allowed_paths"] == [] and pf["source_sha256"] == {}
    assert not _auth_doc(env).exists()
    created = _create(env)
    assert _create(env)["consent_request_id"] == created["consent_request_id"]
    assert created["status"] == "PENDING_HUMAN_CONSENT"
    review = _review(env, created["consent_request_id"])
    assert review["live_scope_valid"] is True
    assert review["administrative_scope"] == env["scope"]
    assert review["authorization_class"] == "ADMINISTRATIVE_MUTATION"
    assert review["scope_digest"] == pf["scope_digest"]
    approved = _approve(env, created["consent_request_id"], review)
    assert approved["status"] == "APPROVED"
    request = _materialization_request(created["consent_request_id"])
    materialized = lr.materialize_gate_authorization_authorized(
        request, current_user=env["actor"], state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"])
    assert materialized["status"] == "MATERIALIZED"
    saved = json.loads(_auth_doc(env).read_text())
    assert saved["authorization_classes"] == ["ADMINISTRATIVE_MUTATION"]
    assert saved["mutation_authorized"] is False
    assert saved["administrative_mutation_authorized"] is True
    assert saved["scope"]["allowed_paths"] == []
    assert saved["source_sha256"] == {}
    assert saved["administrative_scope"] == env["scope"]
    assert _revalidate(env)["authorized"] is True
    replay = lr.materialize_gate_authorization_authorized(
        request, current_user=env["actor"], state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"])
    assert replay["status"] == "EXISTS" and replay["duplicate_prevented"] is True
    inspected = lr.inspect_gate_authorization(AUTH_ID, domain=DOMAIN, state_root=env["qroot"], now_utc=env["now"])
    assert inspected["authorization_class"] == "ADMINISTRATIVE_MUTATION"
    assert inspected["administrative_scope"] == env["scope"]
    assert inspected["production_touched"] is False


def test_administrative_grant_never_authorizes_code_or_domain_mutation(admin_env):
    env = admin_env
    _materialize(env)
    denied = lr.revalidate_gate_authorization_for_mutation(
        AUTH_ID, domain=DOMAIN, requested_paths=["backend/modules/arbitrary.py"],
        requested_operations=["write_file"], state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"])
    assert denied["authorized"] is False
    saved = json.loads(_auth_doc(env).read_text())
    allowed, _reason, _ref = ingress._evaluate_explicit_mutation_authorization(
        domain_upper=DOMAIN, authorization_context=saved, now_utc=env["now"])
    assert allowed is False
    assert lr.resolve_active_domain_authorization(DOMAIN, state_root=env["qroot"], now_utc=env["now"]) is None
    assert "CROSS_DOMAIN_HANDOFF_SUPERSEDE" not in lr.ALLOWED_MUTATION_OPERATIONS


@pytest.mark.parametrize("changed", [
    {"handoff_id": "HO-UNRELATED-TEST"}, {"superseded_by_job_id": "SEM-UNRELATED-TEST"},
    {"expected_source_job_id": "AAP08A-OTHER-ORIGINAL"}, {"notification_only": True},
    {"reason": "Una justificacion diferente no fue aprobada por el usuario."},
])
def test_administrative_grant_is_not_portable_to_other_scope(admin_env, changed):
    _materialize(admin_env)
    scope = {**admin_env["scope"], **changed}
    assert _revalidate(admin_env, administrative_scope=scope)["authorized"] is False


@pytest.mark.parametrize("actor", [
    _actor(usuario_id=9, id="9"), _actor(email="other-admin@example.test"),
    _actor(permissions=["worker:submit"]), _actor(permissions=["RBAC_ADMIN"], scopes=["worker:status"]),
    _actor(permissions=["*"]), _actor(active=False), _actor(self_granted=True),
    _actor(usuario_id=True), _actor(email="worker@edarsahub.local"), None,
])
def test_administrative_grant_requires_bound_identity_and_current_rbac(admin_env, actor):
    _materialize(admin_env)
    assert _revalidate(admin_env, current_user=actor)["authorized"] is False


def test_administrative_grant_uses_current_canonical_identity_resolver(admin_env):
    _materialize(admin_env)
    assert _revalidate(admin_env, identity_resolver=lambda _email: _actor())["authorized"] is True
    assert _revalidate(admin_env, identity_resolver=lambda _email: _actor(usuario_id=9, id="9"))["authorized"] is False


def test_administrative_grant_rejects_wrong_owner_domain(admin_env):
    _materialize(admin_env)
    assert _revalidate(admin_env, domain=SOURCE_DOMAIN)["authorized"] is False


def test_administrative_grant_expires_and_revocation_is_enforced(admin_env):
    env = admin_env
    _materialize(env)
    assert _revalidate(env, now_utc=env["now"] + timedelta(hours=3))["authorized"] is False
    lr.revoke_gate_authorization(GATE_ID, domain=DOMAIN, revocation_reason="Revocacion de prueba AAP08A.",
                                 current_user=env["actor"], state_root=env["qroot"], now_utc=env["now"])
    assert _revalidate(env)["authorized"] is False


def test_administrative_grant_remains_valid_after_issuance_token_expires(admin_env):
    env = admin_env
    _materialize(env)
    saved = json.loads(_auth_doc(env).read_text())
    later = env["now"] + timedelta(hours=1)
    assert lr._parse_iso_utc_dt(saved["consent_attestation"]["expires_at_utc"]) <= later
    assert lr._parse_iso_utc_dt(saved["expires_at_utc"]) > later
    validated = _revalidate(env, now_utc=later)
    assert validated["authorized"] is True, validated


def test_revoking_canonical_human_approval_blocks_existing_grant(admin_env):
    env = admin_env
    _materialize(env)
    saved = json.loads(_auth_doc(env).read_text())
    assert _revalidate(env)["authorized"] is True
    approval_path = lr._approvals_dir(env["qroot"]) / f"{saved['consent_evidence']['approval_id']}.json"
    approval = json.loads(approval_path.read_text())
    approval["revoked"] = True
    _write_json(approval_path, approval)
    denied = _revalidate(env)
    assert denied["authorized"] is False
    assert denied["reason"] == "CONSENT_APPROVAL_REVOKED"


def test_recomputed_admin_digest_cannot_replace_original_signed_consent(admin_env):
    env = admin_env
    _materialize(env)
    path = _auth_doc(env)
    saved = json.loads(path.read_text())
    signed_consent = copy.deepcopy(saved["consent_attestation"])
    saved["administrative_scope"]["reason"] = "Motivo administrativo alterado despues del consentimiento firmado."
    changed_digest = lr.compute_authorization_scope_digest(
        domain=DOMAIN, gate_id=saved["gate_id"], objective=saved["objective"],
        authorized_operations=saved["authorized_operations"], allowed_paths=[], source_sha256={},
        base_head_sha=saved["base_head_sha"], ttl_hours=saved["ttl_hours"],
        verification_tests=saved["verification_tests"], rollback_plan=saved["rollback_plan"],
        authorization_class="ADMINISTRATIVE_MUTATION", administrative_scope=saved["administrative_scope"],
    )
    assert changed_digest != saved["scope_digest"]
    saved["scope_digest"] = changed_digest
    saved["consent_evidence"]["scope_digest"] = changed_digest
    _write_json(path, saved)
    assert saved["consent_attestation"] == signed_consent
    denied = _revalidate(env, administrative_scope=saved["administrative_scope"])
    assert denied["authorized"] is False
    assert denied["reason"] == "CONSENT_SCOPE_MISMATCH"


@pytest.mark.parametrize("field,value", [
    ("authorized_operations", ["replace_text"]),
    ("authorized_operations", ["CROSS_DOMAIN_HANDOFF_SUPERSEDE", "write_file"]),
    ("allowed_paths", ["backend/modules/arbitrary.py"]),
    ("source_sha256", {"backend/modules/arbitrary.py": "a" * 64}),
    ("gate_package", {"schema": "unexpected-package"}),
    ("package_digest", "a" * 64),
    ("ttl_hours", 0), ("ttl_hours", 25), ("ttl_hours", True),
    ("authorization_class", "UNRECOGNIZED_MUTATION"),
])
def test_administrative_scope_rejects_code_permissions_and_invalid_contract(admin_env, field, value):
    env = admin_env
    request = copy.deepcopy(env["request"])
    request["constraints"][field] = value
    with pytest.raises(lr.GateAuthorizationError):
        lr.preflight_consent_request(request, current_user=env["actor"], state_root=env["qroot"],
                                      repo_root=env["repo"], now_utc=env["now"])
    assert not _auth_doc(env).exists()


@pytest.mark.parametrize("change", [
    {"handoff_id": "HO-NONEXISTENT-TEST"}, {"superseded_by_job_id": "SEM-NONEXISTENT-TEST"},
    {"expected_source_job_id": "AAP08A-WRONG-SOURCE"}, {"notification_only": "false"},
    {"expected_notice_request_key": "notice-fields-on-non-notice"}, {"handoff_id": "*"},
])
def test_consent_preflight_requires_real_exact_semantic_target(admin_env, change):
    env = admin_env
    request = copy.deepcopy(env["request"])
    request["constraints"]["administrative_scope"].update(change)
    with pytest.raises(lr.GateAuthorizationError):
        lr.preflight_consent_request(request, current_user=env["actor"], state_root=env["qroot"],
                                      repo_root=env["repo"], now_utc=env["now"])


def test_uncertified_successor_cannot_obtain_consent(admin_env):
    env = admin_env
    path = env["qroot"] / "results" / f"{SUCCESSOR_JOB}.json"
    result = json.loads(path.read_text())
    result.update(certification="NOT_CERTIFIED", status="BLOCKED", tests="FAIL", blockers=["test failure"])
    _write_json(path, result)
    with pytest.raises(lr.GateAuthorizationError):
        _create(env)


def test_prepared_consent_cannot_be_materialized_without_human_approval(admin_env):
    env = admin_env
    created = _create(env)
    with pytest.raises(lr.GateAuthorizationError):
        lr.materialize_gate_authorization_authorized(
            _materialization_request(created["consent_request_id"]), current_user=env["actor"],
            state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"])
    assert not _auth_doc(env).exists()


def test_agent_cannot_approve_its_own_administrative_consent(admin_env):
    env = admin_env
    created = _create(env)
    review = _review(env, created["consent_request_id"])
    with pytest.raises(lr.GateAuthorizationError, match="SELF_AUTHORIZATION"):
        lr.record_human_consent_decision(
            created["consent_request_id"], decision="approve",
            human_user={**env["actor"], "auth_channel": "MCP"}, session_id=SESSION_ID,
            confirm_scope_digest=review["scope_digest"], challenge_token=review["challenge_token"],
            state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"])


def test_review_detects_tampered_admin_scope_without_gate_package(admin_env):
    env = admin_env
    created = _create(env)
    path = _consent_doc(env, created["consent_request_id"])
    doc = json.loads(path.read_text())
    assert not doc.get("gate_package")
    doc["administrative_scope"]["reason"] = "El texto de la autorizacion fue cambiado despues de crearla."
    _write_json(path, doc)
    with pytest.raises(lr.GateAuthorizationError):
        _review(env, created["consent_request_id"])


def test_approval_rechecks_scope_after_the_human_review(admin_env):
    env = admin_env
    created = _create(env)
    review = _review(env, created["consent_request_id"])
    path = _consent_doc(env, created["consent_request_id"])
    doc = json.loads(path.read_text())
    doc["administrative_scope"]["reason"] = "Cambio de alcance entre revision humana y aprobacion."
    _write_json(path, doc)
    with pytest.raises(lr.GateAuthorizationError):
        _approve(env, created["consent_request_id"], review)
    assert not _auth_doc(env).exists()


def test_materialization_rechecks_admin_scope_after_human_approval(admin_env):
    env = admin_env
    created = _create(env)
    _approve(env, created["consent_request_id"])
    path = _consent_doc(env, created["consent_request_id"])
    doc = json.loads(path.read_text())
    doc["administrative_scope"]["reason"] = "Cambio no autorizado despues de la aprobacion humana."
    _write_json(path, doc)
    with pytest.raises(lr.GateAuthorizationError):
        lr.materialize_gate_authorization_authorized(
            _materialization_request(created["consent_request_id"]), current_user=env["actor"],
            state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"])
    assert not _auth_doc(env).exists()


def test_admin_scope_drift_invalidates_stale_consent(admin_env):
    env = admin_env
    created = _create(env)
    handoff = hm.load_handoff(env["scope"]["handoff_id"], state_root=env["qroot"])
    handoff["source_job_id"] = "AAP08A-DIFFERENT-ORIGINAL"
    hm.save_handoff(handoff, state_root=env["qroot"])
    result = lr.invalidate_stale_consent_request(
        created["consent_request_id"], current_user=env["actor"], domain=DOMAIN,
        reason="Alcance administrativo de origen cambiado.", state_root=env["qroot"],
        repo_root=env["repo"], now_utc=env["now"])
    assert result["invalidated"] is True
    assert result["status"] == "INVALIDATED_STALE_SCOPE"


@pytest.mark.parametrize("patch", [
    {"authorization_classes": ["DEVELOPMENT_MUTATION"]},
    {"mutation_authorized": True}, {"production_allowed": True},
    {"authorized_operations": ["write_file"]},
])
def test_tampered_materialized_authorization_fails_closed(admin_env, patch):
    env = admin_env
    _materialize(env)
    path = _auth_doc(env)
    doc = json.loads(path.read_text())
    doc.update(patch)
    _write_json(path, doc)
    assert _revalidate(env)["authorized"] is False


def test_supersession_revalidates_exact_grant_and_preserves_history(admin_env):
    env = admin_env
    _materialize(env)
    request = {"objective": "Cerrar administrativamente incidente mediante autorizacion exacta.",
               "bounded_context": DOMAIN, "mode": "MUTATION", "capability": "CROSS_DOMAIN_HANDOFF_SUPERSEDE",
               "constraints": {**env["scope"], "authorization_ref": AUTH_ID}}
    original = hm.load_handoff(env["scope"]["handoff_id"], state_root=env["qroot"])
    assert hm.preflight_supersede_cross_domain_handoff(request, current_user=env["actor"], state_root=env["qroot"])["status"] == "PREFLIGHT_READY"
    result = hm.supersede_cross_domain_handoff(request, current_user=env["actor"], state_root=env["qroot"])
    assert result["status"] == "SUPERSEDED"
    saved = hm.load_handoff(env["scope"]["handoff_id"], state_root=env["qroot"])
    assert saved["history"][:-1] == original["history"]
    assert saved["history"][-1]["event"] == "ADMINISTRATIVELY_SUPERSEDED"
    assert saved["dependency_satisfied"] is False and saved["certification"] == "NOT_CERTIFIED"
    assert saved["resolution_job_id"] is None and saved["source_resumed"] is False
    replay = hm.supersede_cross_domain_handoff(request, current_user=env["actor"], state_root=env["qroot"])
    assert replay["status"] == "EXISTS"
    assert len(hm.load_handoff(env["scope"]["handoff_id"], state_root=env["qroot"])["history"]) == len(saved["history"])


def test_successor_revoked_after_consent_blocks_supersession(admin_env):
    env = admin_env
    _materialize(env)
    path = env["qroot"] / "results" / f"{SUCCESSOR_JOB}.json"
    result = json.loads(path.read_text())
    result.update(certification="NOT_CERTIFIED", tests="FAIL", blockers=["evidence invalidated"])
    _write_json(path, result)
    request = {"objective": "Intentar cierre con evidencia posterior invalidada.",
               "bounded_context": DOMAIN, "mode": "MUTATION", "capability": "CROSS_DOMAIN_HANDOFF_SUPERSEDE",
               "constraints": {**env["scope"], "authorization_ref": AUTH_ID}}
    with pytest.raises(hm.HandoffSecurityError):
        hm.supersede_cross_domain_handoff(request, current_user=env["actor"], state_root=env["qroot"])
    assert hm.load_handoff(env["scope"]["handoff_id"], state_root=env["qroot"])["lifecycle_state"] != "SUPERSEDED"


def test_informational_notice_uses_real_admin_consent_and_exact_evidence_binding(admin_env):
    env = admin_env
    notice_gate = "AAP08A-TEST-NOTICE-R1"
    notice_key = "aap08a-test-informational-notice"
    evidence_ref = f"GO-{notice_gate}-20261128"
    handoff = hm.register_cross_domain_handoff({
        "objective": "Aviso informativo de consentimiento sin activar ejecutores.",
        "bounded_context": SOURCE_DOMAIN, "mode": "READ_ONLY", "request_key": notice_key,
        "constraints": {
            "target_domain": DOMAIN, "requested_capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "requested_constraints": {"action": "CONSENT_STATUS", "gate_id": notice_gate,
                                      "consent_request_id": "CONSENT-AAP08A-NOTICE"},
            "auto_dispatch": False,
        },
    }, current_user=env["actor"], state_root=env["qroot"])
    _certified_successor(env["qroot"], domain=DOMAIN)
    done_path = env["qroot"] / "done" / f"{SUCCESSOR_JOB}.json"
    done = json.loads(done_path.read_text())
    _write_json(done_path, {"job": {**done, "authorization_ref": evidence_ref}})
    env["scope"] = {
        "handoff_id": handoff["handoff_id"], "superseded_by_job_id": SUCCESSOR_JOB,
        "expected_source_job_id": None, "notification_only": True,
        "reason": "Aviso historico ya cubierto por la ejecucion posterior certificada.",
        "expected_notice_request_key": notice_key, "expected_notice_gate_id": notice_gate,
        "certified_job_authorization_ref": evidence_ref,
    }
    env["request"]["constraints"]["administrative_scope"] = env["scope"]
    _materialize(env)
    assert _revalidate(env)["authorized"] is True
    for changed in (
        {"expected_notice_request_key": "aap08a-other-notice"},
        {"expected_notice_gate_id": "AAP08A-OTHER-NOTICE"},
        {"certified_job_authorization_ref": "GO-AAP08A-OTHER-NOTICE-20261128"},
    ):
        assert _revalidate(env, administrative_scope={**env["scope"], **changed})["authorized"] is False
    request = {
        "objective": "Cerrar exclusivamente el aviso informativo aprobado.",
        "bounded_context": DOMAIN, "mode": "MUTATION", "capability": "CROSS_DOMAIN_HANDOFF_SUPERSEDE",
        "constraints": {**env["scope"], "authorization_ref": AUTH_ID},
    }
    assert hm.supersede_cross_domain_handoff(request, current_user=env["actor"], state_root=env["qroot"])["status"] == "SUPERSEDED"
    saved = hm.load_handoff(handoff["handoff_id"], state_root=env["qroot"])
    assert saved["informational_notice_closed"] is True
    assert saved["supersession_evidence_authorization_ref"] == evidence_ref
    assert saved["dependency_satisfied"] is False and saved["certification"] == "NOT_CERTIFIED"
    assert saved["resolution_job_id"] is None and saved["source_resumed"] is False
    assert hm.supersede_cross_domain_handoff(request, current_user=env["actor"], state_root=env["qroot"])["status"] == "EXISTS"


def test_legacy_code_consent_still_materializes_and_cannot_authorize_administration(admin_env):
    env = admin_env
    constraints = env["request"]["constraints"]
    constraints.pop("authorization_class")
    constraints.pop("administrative_scope")
    constraints.update(
        authorized_operations=["replace_text"], allowed_paths=[TEST_PATH],
        source_sha256={TEST_PATH: hashlib.sha256((env["repo"] / TEST_PATH).read_bytes()).hexdigest()},
    )
    _created, _request, materialized = _materialize(env)
    assert materialized["authorization_classes"] == ["DEVELOPMENT_MUTATION"]
    assert materialized["mutation_authorized"] is True
    assert _revalidate(env)["authorized"] is False
    validated = lr.revalidate_gate_authorization_for_mutation(
        AUTH_ID, domain=DOMAIN, requested_paths=[TEST_PATH], requested_operations=["replace_text"],
        state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"])
    assert validated["authorized"] is True


def test_legacy_scope_digest_remains_byte_compatible():
    fields = {
        "domain": DOMAIN, "gate_id": "LEGACY-GATE-R1", "objective": "Autorizacion de codigo heredada.",
        "authorized_operations": ["replace_text"], "allowed_paths": ["backend/modules/example.py"],
        "source_sha256": {"backend/modules/example.py": "a" * 64}, "base_head_sha": "b" * 40,
        "ttl_hours": 12, "verification_tests": ["backend/tests/test_example.py"],
        "rollback_plan": "Revertir exclusivamente el cambio de codigo autorizado.", "production_allowed": False,
    }
    expected = hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert lr.compute_authorization_scope_digest(**fields) == expected
    assert lr.compute_authorization_scope_digest(**fields, authorization_class="DEVELOPMENT_MUTATION") == expected


def test_administrative_scope_fields_are_advertised_by_existing_capability():
    contract = next(item for item in sem_caps.capability_catalog() if item["code"] == "GATE_AUTHORIZATION_LIFECYCLE")
    assert {"authorization_class", "administrative_scope"}.issubset(contract["allowed_constraints"])
    assert "ADMINISTRATIVE_MUTATION" not in lr.ALLOWED_MUTATION_OPERATIONS


def test_human_review_renders_all_exact_bindings_and_escapes_html():
    # Execute the production pure renderer without bootstrapping unrelated OAuth
    # database/session dependencies; this is the actual function body, not a copy.
    source_path = REPO_ROOT / "backend/modules/worker_mcp/oauth_server.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"), filename=str(source_path))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_render_administrative_scope_review_html")
    namespace = {"html": html}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source_path), "exec"), namespace)
    render = namespace[function.name]
    scope = {
        "handoff_id": "HO-VISIBLE-BINDING", "superseded_by_job_id": "SEM-VISIBLE-BINDING",
        "expected_source_job_id": None, "notification_only": True,
        "reason": '<script>alert("untrusted")</script>',
        "expected_notice_request_key": "visible-notice-request",
        "expected_notice_gate_id": "VISIBLE-NOTICE-GATE",
        "certified_job_authorization_ref": "GO-VISIBLE-NOTICE-GATE-20261128",
    }
    rendered = render({"authorization_class": "ADMINISTRATIVE_MUTATION", "administrative_scope": scope})
    for value in scope.values():
        assert f"<code>{html.escape(str(value), quote=True)}</code>" in rendered
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert "codigo, datos SQL y Produccion" in rendered
    assert render({"authorization_class": "DEVELOPMENT_MUTATION", "administrative_scope": scope}) == ""


def test_administrative_markers_cannot_be_downgraded_into_legacy_authorization(admin_env):
    """Removing primary class/scope fields must not redirect a grant to code authority."""
    env = admin_env
    _materialize(env)
    path = _auth_doc(env)
    doc = json.loads(path.read_text())
    doc["authorization_class"] = "DEVELOPMENT_MUTATION"
    doc["authorization_classes"] = ["DEVELOPMENT_MUTATION"]
    del doc["administrative_scope"]
    assert doc["administrative_mutation_authorized"] is True
    assert doc["mutation_authorized"] is False
    _write_json(path, doc)

    request = {
        "objective": "Intentar usar un documento administrativo degradado a legado.",
        "bounded_context": DOMAIN, "mode": "MUTATION",
        "capability": "CROSS_DOMAIN_HANDOFF_SUPERSEDE",
        "constraints": {
            **env["scope"], "authorization_ref": AUTH_ID,
            "reason": "Motivo diferente fuera del consentimiento firmado.",
        },
    }
    with pytest.raises(hm.HandoffSecurityError, match="AUTHORIZATION"):
        hm.preflight_supersede_cross_domain_handoff(
            request, current_user=env["actor"], state_root=env["qroot"])
    with pytest.raises(hm.HandoffSecurityError, match="AUTHORIZATION"):
        hm._verify_authorization_ref(
            AUTH_ID, source_domain=DOMAIN, target_domain=DOMAIN,
            handoff_mode="MUTATION", state_root=env["qroot"], now_utc=env["now"])
    verified = lr.verify_gate_authorization(
        GATE_ID, domain=DOMAIN, required_class="DEVELOPMENT_MUTATION",
        mutation_class="CODE_MUTATION", state_root=env["qroot"], now_utc=env["now"])
    assert verified["authorized"] is False
    explicit, _reason, _ref = ingress._evaluate_explicit_mutation_authorization(
        domain_upper=DOMAIN, authorization_context=doc, now_utc=env["now"])
    assert explicit is False
    saved = hm.load_handoff(env["scope"]["handoff_id"], state_root=env["qroot"])
    assert saved["lifecycle_state"] != "SUPERSEDED"
    assert all(event["event"] != "ADMINISTRATIVELY_SUPERSEDED" for event in saved["history"])
