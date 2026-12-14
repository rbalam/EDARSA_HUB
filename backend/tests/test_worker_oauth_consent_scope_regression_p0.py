"""P0 OAuth Gate Authorization Lifecycle regression suite (11 mandatory cases).

Hermetic unit/contract suite: isolated tmp_path Git repo and queue root,
zero SQL Server operative writes, zero Production access.
"""
from __future__ import annotations

import concurrent.futures
import copy
import hashlib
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

from modules.worker_ingress import service as ingress
from tools.mirror_sync import worker_lifecycle_recovery as lr


DOMAIN = "WORKER_CONTROL_PLANE"
TARGET_PATH = "backend/modules/worker_ingress/oauth_p0_fixture.py"
EXTRA_PATH = "backend/modules/worker_ingress/oauth_p0_extra_fixture.py"
TEST_PATH = "backend/tests/test_worker_oauth_consent_scope_regression_p0.py"
SESSION_ID = "oauth-p0-interactive-human-session"
HANDOFF_ID = "HO-CONEXIONESCOMU-WORKERCONTROLP-1660CCE906997914"


def _actor(**overrides):
    return {
        "id": "8",
        "usuario_id": 8,
        "email": "ricardo-test@example.test",
        "role": "SuperAdministrador",
        "role_code": "SUPERADMIN",
        "active": True,
        "permissions": ["RBAC_ADMIN", "CENTRO_CONTROL_VER", "worker:status", "worker:submit"],
        "scopes": ["worker:status", "worker:submit"],
        "auth_source": "SQL_CANONICAL_RBAC",
        "identity_verified": True,
        **overrides,
    }


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def oauth_env(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "OAuth P0 Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "oauth-p0@example.test"], check=True)

    target_file = repo / TARGET_PATH
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target_file.write_text("VALUE = 1\n", encoding="utf-8")

    extra_file = repo / EXTRA_PATH
    extra_file.write_text("EXTRA = 2\n", encoding="utf-8")

    test_file = repo / TEST_PATH
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_text("def test_placeholder():\n    assert True\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(repo), "add", "--", TARGET_PATH, EXTRA_PATH, TEST_PATH], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "Isolated OAuth P0 fixture"], check=True, capture_output=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    qroot = repo / ".git" / "universal-worker-queue"
    for folder in (
        "maintenance/authorizations",
        "maintenance/approvals",
        "maintenance/consent_requests",
        "maintenance/handoffs",
    ):
        (qroot / folder).mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("EDARSAHUB_ROOT", str(repo))
    monkeypatch.setenv("EDARSAHUB_CONSENT_SIGNING_SECRET", "oauth-p0-regression-test-signing-material-32bytes")
    monkeypatch.setattr(ingress, "STATE_ROOT", qroot)
    monkeypatch.setattr(ingress, "REPO_ROOT", repo)
    monkeypatch.setattr(ingress, "_require_mutation_runtime_convergence", lambda: {"overall_converged": True})

    return {
        "repo": repo,
        "qroot": qroot,
        "head": head,
        "target_sha": _sha256_file(target_file),
        "extra_sha": _sha256_file(extra_file),
        "actor": _actor(),
    }


def _make_consent_request(env, *, gate_id="OAUTH-P0-GATE-1", auth_id=None, objective=None, ops=None, paths=None, shas=None, handoff_id=HANDOFF_ID):
    auth_id = auth_id or f"GO-{gate_id}"
    return {
        "objective": objective or f"Solicitar consentimiento OAuth acotado para {gate_id} en Edarsahub_Desarrollo.",
        "bounded_context": DOMAIN,
        "mode": "READ_ONLY",
        "capability": "GATE_AUTHORIZATION_LIFECYCLE",
        "constraints": {
            "action": "REQUEST_CONSENT",
            "gate_id": gate_id,
            "authorization_id": auth_id,
            "authorized_operations": list(ops or ["append_once"]),
            "allowed_paths": list(paths or [TARGET_PATH]),
            "source_sha256": dict(shas if shas is not None else {TARGET_PATH: env["target_sha"]}),
            "base_head_sha": env["head"],
            "ttl_hours": 24,
            "consent_ttl_minutes": 60,
            "verification_tests": [TEST_PATH],
            "rollback_plan": "Revertir commit atomico en Edarsahub_Desarrollo sin tocar SQL ni Produccion.",
            "handoff_id": handoff_id,
        },
    }


def _create_and_approve(env, req, *, actor=None, now_utc=None):
    user = actor or env["actor"]
    created = lr.create_human_consent_request(
        req, current_user=user, state_root=env["qroot"], repo_root=env["repo"], now_utc=now_utc
    )
    cid = created["consent_request_id"]
    review = lr.load_human_consent_request_for_review(
        cid, human_user=user, session_id=SESSION_ID, state_root=env["qroot"], repo_root=env["repo"], now_utc=now_utc
    )
    approved = lr.record_human_consent_decision(
        cid,
        decision="approve",
        human_user=user,
        session_id=SESSION_ID,
        confirm_scope_digest=review["scope_digest"],
        challenge_token=review["challenge_token"],
        decision_note="Aprobado en prueba hermetica P0",
        state_root=env["qroot"],
        repo_root=env["repo"],
        now_utc=now_utc,
    )
    return created, review, approved


def test_01_valid_consent_identical_scope_full_and_id_only_pass(oauth_env):
    """Case 1: Valid consent with identical scope (both full and ID-only + auth/handoff IDs) passes."""
    req_full = _make_consent_request(oauth_env, gate_id="OAUTH-P0-FULL-1")
    created_full, _, approved_full = _create_and_approve(oauth_env, req_full)

    status_out = ingress.submit_objective(
        {
            "objective": "Consultar estado de consentimiento OAuth aprobado.",
            "bounded_context": DOMAIN,
            "mode": "READ_ONLY",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {"action": "CONSENT_STATUS", "consent_request_id": created_full["consent_request_id"]},
        },
        current_user=oauth_env["actor"],
    )
    assert status_out["status"] == "APPROVED"
    assert status_out["ready_to_materialize"] is True
    assert status_out["objective"] == req_full["objective"]
    assert status_out["rollback_plan"] == req_full["constraints"]["rollback_plan"]
    assert status_out["base_head_sha"] == oauth_env["head"]
    assert status_out["source_sha256"] == {TARGET_PATH: oauth_env["target_sha"]}
    assert status_out["verification_tests"] == [TEST_PATH]
    assert status_out["authorized_operations"] == ["append_once"]
    assert status_out["ttl_hours"] == 24

    mat_full = ingress.submit_objective(
        {
            "objective": status_out["objective"],
            "bounded_context": DOMAIN,
            "mode": "MUTATION",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {
                "action": "MATERIALIZE",
                "gate_id": status_out["gate_id"],
                "authorization_id": status_out["authorization_id"],
                "authorized_operations": status_out["authorized_operations"],
                "allowed_paths": status_out["allowed_paths"],
                "source_sha256": status_out["source_sha256"],
                "base_head_sha": status_out["base_head_sha"],
                "ttl_hours": status_out["ttl_hours"],
                "verification_tests": status_out["verification_tests"],
                "rollback_plan": status_out["rollback_plan"],
                "consent_request_id": status_out["consent_request_id"],
                "handoff_id": status_out["handoff_id"],
            },
        },
        current_user=oauth_env["actor"],
    )
    assert mat_full["status"] == "MATERIALIZED"
    assert mat_full["scope_digest"] == approved_full["scope_digest"]
    assert mat_full["production_touched"] is False

    req_id = _make_consent_request(oauth_env, gate_id="OAUTH-P0-IDONLY-1")
    created_id, _, approved_id = _create_and_approve(oauth_env, req_id)

    with pytest.raises(lr.GateAuthorizationError, match="CONSENT_AUTHORIZATION_ID_MISMATCH"):
        lr.preflight_gate_authorization_lifecycle(
            {
                "objective": "Materializar por ID con authorization_id alterado.",
                "bounded_context": DOMAIN,
                "mode": "MUTATION",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": "OAUTH-P0-IDONLY-1",
                    "authorization_id": "GO-WRONG-AUTH-ID",
                    "consent_request_id": created_id["consent_request_id"],
                },
            },
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )
    with pytest.raises(lr.GateAuthorizationError, match="CONSENT_HANDOFF_ID_MISMATCH"):
        lr.preflight_gate_authorization_lifecycle(
            {
                "objective": "Materializar por ID con handoff_id alterado.",
                "bounded_context": DOMAIN,
                "mode": "MUTATION",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": "OAUTH-P0-IDONLY-1",
                    "handoff_id": "HO-OTHER-HANDOFF-1234",
                    "consent_request_id": created_id["consent_request_id"],
                },
            },
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )

    mat_id = ingress.submit_objective(
        {
            "objective": "Materializar autorizacion aprobada usando recuperacion ID-only canonica.",
            "bounded_context": DOMAIN,
            "mode": "MUTATION",
            "capability": "GATE_AUTHORIZATION_LIFECYCLE",
            "constraints": {
                "action": "MATERIALIZE",
                "gate_id": "OAUTH-P0-IDONLY-1",
                "authorization_id": "GO-OAUTH-P0-IDONLY-1",
                "handoff_id": HANDOFF_ID,
                "consent_request_id": created_id["consent_request_id"],
            },
        },
        current_user=oauth_env["actor"],
    )
    assert mat_id["status"] == "MATERIALIZED"
    assert mat_id["scope_digest"] == approved_id["scope_digest"]
    assert mat_id["authorization_id"] == "GO-OAUTH-P0-IDONLY-1"


def test_02_consent_of_another_user_denied(oauth_env):
    """Case 2: Consent approved by User A cannot be materialized by User B."""
    req = _make_consent_request(oauth_env, gate_id="OAUTH-P0-USER-2")
    created, _, _ = _create_and_approve(oauth_env, req)
    other_user = _actor(id="99", usuario_id=99, email="other-admin@example.test")

    with pytest.raises(lr.GateAuthorizationError, match="CONSENT_IMPERSONATION_FORBIDDEN"):
        lr.materialize_gate_authorization_authorized(
            {
                "objective": "Intentar materializar consentimiento ajeno.",
                "bounded_context": DOMAIN,
                "mode": "MUTATION",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": "OAUTH-P0-USER-2",
                    "consent_request_id": created["consent_request_id"],
                },
            },
            current_user=other_user,
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )


def test_03_expired_consent_denied(oauth_env):
    """Case 3: Expired consent fails closed with CONSENT_EXPIRED."""
    t0 = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    req = _make_consent_request(oauth_env, gate_id="OAUTH-P0-EXP-3")
    created, _, _ = _create_and_approve(oauth_env, req, now_utc=t0)

    with pytest.raises(lr.GateAuthorizationError, match="CONSENT_EXPIRED"):
        lr.materialize_gate_authorization_authorized(
            {
                "objective": "Materializar despues de expiracion.",
                "bounded_context": DOMAIN,
                "mode": "MUTATION",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": "OAUTH-P0-EXP-3",
                    "consent_request_id": created["consent_request_id"],
                },
            },
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
            now_utc=t0 + timedelta(hours=3),
        )


def test_04_revoked_consent_denied(oauth_env):
    """Case 4: Revoked approval artifact fails closed."""
    req = _make_consent_request(oauth_env, gate_id="OAUTH-P0-REV-4")
    created, _, approved = _create_and_approve(oauth_env, req)

    approval_path = oauth_env["qroot"] / "maintenance" / "approvals" / f"{approved['approval_id']}.json"
    app_doc = json.loads(approval_path.read_text(encoding="utf-8"))
    app_doc["revoked"] = True
    approval_path.write_text(json.dumps(app_doc, sort_keys=True), encoding="utf-8")

    with pytest.raises(lr.GateAuthorizationError, match="CONSENT_APPROVAL_REVOKED"):
        lr.materialize_gate_authorization_authorized(
            {
                "objective": "Materializar consentimiento revocado.",
                "bounded_context": DOMAIN,
                "mode": "MUTATION",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": "OAUTH-P0-REV-4",
                    "consent_request_id": created["consent_request_id"],
                },
            },
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )


def test_05_different_digest_denied(oauth_env):
    """Case 5: Different scope_digest (altered objective/rollback) is denied with CONSENT_SCOPE_MISMATCH."""
    req = _make_consent_request(oauth_env, gate_id="OAUTH-P0-DIGEST-5")
    created, _, _ = _create_and_approve(oauth_env, req)

    altered = copy.deepcopy(req)
    altered["mode"] = "MUTATION"
    altered["objective"] = "Objetivo distinto al que aprobo el humano en OAuth para forzar mismatch."
    altered["constraints"]["action"] = "MATERIALIZE"
    altered["constraints"]["consent_request_id"] = created["consent_request_id"]

    with pytest.raises(lr.GateAuthorizationError, match="CONSENT_SCOPE_MISMATCH"):
        lr.materialize_gate_authorization_authorized(
            altered,
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )

    diag = ingress.preflight_semantic_objective(altered, current_user=oauth_env["actor"])
    assert diag["ok"] is False
    assert diag["error_code"] == "CONSENT_SCOPE_MISMATCH"
    assert diag["http_status"] == 403
    assert "ID-only" in diag["allowed_correction"]
    assert "CONSENT_STATUS" in diag["allowed_correction"]


def test_06_additional_unauthorized_file_denied(oauth_env):
    """Case 6: Adding an extra file not approved in consent fails closed in both ID-only and full modes."""
    req = _make_consent_request(oauth_env, gate_id="OAUTH-P0-FILE-6")
    created, _, _ = _create_and_approve(oauth_env, req)

    with pytest.raises(lr.GateAuthorizationError, match="AUTHORIZATION_OPERATIONS_REQUIRED"):
        lr.materialize_gate_authorization_authorized(
            {
                "objective": "Inyectar archivo extra en recuperacion ID-only.",
                "bounded_context": DOMAIN,
                "mode": "MUTATION",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": "OAUTH-P0-FILE-6",
                    "consent_request_id": created["consent_request_id"],
                    "allowed_paths": [TARGET_PATH, EXTRA_PATH],
                },
            },
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )

    extra_full = copy.deepcopy(req)
    extra_full["mode"] = "MUTATION"
    extra_full["constraints"]["action"] = "MATERIALIZE"
    extra_full["constraints"]["consent_request_id"] = created["consent_request_id"]
    extra_full["constraints"]["allowed_paths"] = [TARGET_PATH, EXTRA_PATH]
    extra_full["constraints"]["source_sha256"][EXTRA_PATH] = oauth_env["extra_sha"]
    with pytest.raises(lr.GateAuthorizationError, match="CONSENT_SCOPE_MISMATCH"):
        lr.materialize_gate_authorization_authorized(
            extra_full,
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )


def test_07_unauthorized_operation_denied(oauth_env):
    """Case 7: Unauthorized or escalated operation fails closed."""
    req = _make_consent_request(oauth_env, gate_id="OAUTH-P0-OP-7", ops=["append_once"])
    created, _, _ = _create_and_approve(oauth_env, req)

    escalated = copy.deepcopy(req)
    escalated["mode"] = "MUTATION"
    escalated["constraints"]["action"] = "MATERIALIZE"
    escalated["constraints"]["consent_request_id"] = created["consent_request_id"]
    escalated["constraints"]["authorized_operations"] = ["append_once", "write_file"]
    with pytest.raises(lr.GateAuthorizationError, match="CONSENT_SCOPE_MISMATCH"):
        lr.materialize_gate_authorization_authorized(
            escalated,
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )

    forbidden_op = copy.deepcopy(escalated)
    forbidden_op["constraints"]["authorized_operations"] = ["delete_file"]
    with pytest.raises(lr.GateAuthorizationError, match="AUTHORIZATION_OPERATION_FORBIDDEN"):
        lr.materialize_gate_authorization_authorized(
            forbidden_op,
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )


def test_08_incorrect_head_or_sha256_denied(oauth_env):
    """Case 8: Diverged HEAD or modified file SHA256 fails closed."""
    req = _make_consent_request(oauth_env, gate_id="OAUTH-P0-HEADSHA-8")
    created, _, _ = _create_and_approve(oauth_env, req)

    bad_head = copy.deepcopy(req)
    bad_head["mode"] = "MUTATION"
    bad_head["constraints"]["action"] = "MATERIALIZE"
    bad_head["constraints"]["consent_request_id"] = created["consent_request_id"]
    bad_head["constraints"]["base_head_sha"] = "f" * 40
    with pytest.raises(lr.GateAuthorizationError, match="AUTHORIZATION_HEAD_DIVERGED"):
        lr.materialize_gate_authorization_authorized(
            bad_head,
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )

    target_file = oauth_env["repo"] / TARGET_PATH
    target_file.write_text("VALUE = 999\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(oauth_env["repo"]), "add", "--", TARGET_PATH], check=True)
    subprocess.run(["git", "-C", str(oauth_env["repo"]), "commit", "-m", "Mutate target"], check=True, capture_output=True)

    with pytest.raises(lr.GateAuthorizationError, match="AUTHORIZATION_SCOPE_CHANGED_SINCE_APPROVAL|AUTHORIZATION_SOURCE_SHA256_STALE"):
        lr.materialize_gate_authorization_authorized(
            {
                "objective": "Materializar tras cambio de archivo en HEAD.",
                "bounded_context": DOMAIN,
                "mode": "MUTATION",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": "OAUTH-P0-HEADSHA-8",
                    "consent_request_id": created["consent_request_id"],
                },
            },
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )


def test_09_idempotent_repeat_no_double_execution(oauth_env):
    """Case 9: Repeated MATERIALIZE with same approved consent is idempotent (EXISTS, no double write)."""
    req = _make_consent_request(oauth_env, gate_id="OAUTH-P0-IDEMP-9")
    created, _, _ = _create_and_approve(oauth_env, req)
    mat_req = {
        "objective": "Materializar idempotentemente.",
        "bounded_context": DOMAIN,
        "mode": "MUTATION",
        "constraints": {
            "action": "MATERIALIZE",
            "gate_id": "OAUTH-P0-IDEMP-9",
            "authorization_id": "GO-OAUTH-P0-IDEMP-9",
            "consent_request_id": created["consent_request_id"],
        },
    }
    first = lr.materialize_gate_authorization_authorized(
        mat_req, current_user=oauth_env["actor"], state_root=oauth_env["qroot"], repo_root=oauth_env["repo"]
    )
    second = lr.materialize_gate_authorization_authorized(
        mat_req, current_user=oauth_env["actor"], state_root=oauth_env["qroot"], repo_root=oauth_env["repo"]
    )
    assert first["status"] == "MATERIALIZED"
    assert first["duplicate_prevented"] is False
    assert second["status"] == "EXISTS"
    assert second["duplicate_prevented"] is True
    assert second["scope_digest"] == first["scope_digest"]
    assert second["granted_at_utc"] == first["granted_at_utc"]


def test_10_concurrency_conflict_fail_closed(oauth_env):
    """Case 10: Concurrent materialization is serialized and conflicting scope drift fails closed."""
    req1 = _make_consent_request(oauth_env, gate_id="OAUTH-P0-CONC-10", ops=["append_once"])
    created1, _, _ = _create_and_approve(oauth_env, req1)
    mat_req1 = {
        "objective": "Materializacion concurrente.",
        "bounded_context": DOMAIN,
        "mode": "MUTATION",
        "constraints": {
            "action": "MATERIALIZE",
            "gate_id": "OAUTH-P0-CONC-10",
            "consent_request_id": created1["consent_request_id"],
        },
    }

    def _run():
        return lr.materialize_gate_authorization_authorized(
            mat_req1, current_user=oauth_env["actor"], state_root=oauth_env["qroot"], repo_root=oauth_env["repo"]
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: _run(), range(4)))
    statuses = [r["status"] for r in results]
    assert statuses.count("MATERIALIZED") == 1
    assert statuses.count("EXISTS") == 3

    req2 = _make_consent_request(oauth_env, gate_id="OAUTH-P0-CONC-10", ops=["replace_text"])
    created2, _, _ = _create_and_approve(oauth_env, req2)
    with pytest.raises(lr.GateAuthorizationConflictError, match="AUTHORIZATION_CONFLICT_SCOPE_DRIFT"):
        lr.materialize_gate_authorization_authorized(
            {
                "objective": "Intentar sobreescribir gate activo con otro alcance.",
                "bounded_context": DOMAIN,
                "mode": "MUTATION",
                "constraints": {
                    "action": "MATERIALIZE",
                    "gate_id": "OAUTH-P0-CONC-10",
                    "consent_request_id": created2["consent_request_id"],
                },
            },
            current_user=oauth_env["actor"],
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
        )


def test_11_valid_materialization_without_privilege_escalation(oauth_env):
    """Case 11: Materialization preserves least privilege, blocks wildcards/self-grant/Production/scope escape."""
    req = _make_consent_request(oauth_env, gate_id="OAUTH-P0-NOPRIV-11", ops=["append_once"])
    created, _, _ = _create_and_approve(oauth_env, req)

    for bad_actor, expected_err in (
        (_actor(self_granted=True), "SELF_PRIVILEGE_ESCALATION_FORBIDDEN"),
        (_actor(permissions=["RBAC_ADMIN", "*", "worker:submit"]), "AUTHORIZATION_WILDCARD_PERMISSION_FORBIDDEN"),
        (_actor(permissions=["worker:submit"], scopes=["worker:submit"]), "AUTHORIZATION_RBAC_ADMIN_REQUIRED"),
        (_actor(permissions=["RBAC_ADMIN", "worker:status"], scopes=["worker:status"]), "AUTHORIZATION_WORKER_SUBMIT_SCOPE_REQUIRED"),
    ):
        with pytest.raises(lr.GateAuthorizationError, match=expected_err):
            lr.materialize_gate_authorization_authorized(
                {
                    "objective": "Intentar escalamiento de privilegios.",
                    "bounded_context": DOMAIN,
                    "mode": "MUTATION",
                    "constraints": {
                        "action": "MATERIALIZE",
                        "gate_id": "OAUTH-P0-NOPRIV-11",
                        "consent_request_id": created["consent_request_id"],
                    },
                },
                current_user=bad_actor,
                state_root=oauth_env["qroot"],
                repo_root=oauth_env["repo"],
            )

    mat = lr.materialize_gate_authorization_authorized(
        {
            "objective": "Materializacion valida sin escalamiento.",
            "bounded_context": DOMAIN,
            "mode": "MUTATION",
            "constraints": {
                "action": "MATERIALIZE",
                "gate_id": "OAUTH-P0-NOPRIV-11",
                "authorization_id": "GO-OAUTH-P0-NOPRIV-11",
                "handoff_id": HANDOFF_ID,
                "consent_request_id": created["consent_request_id"],
            },
        },
        current_user=oauth_env["actor"],
        state_root=oauth_env["qroot"],
        repo_root=oauth_env["repo"],
    )
    assert mat["status"] == "MATERIALIZED"
    assert mat["production_allowed"] is False
    assert mat["production_touched"] is False
    assert "*" not in (mat.get("actor_permissions") or [])
    assert mat["scope"]["domains"] == [DOMAIN]
    assert mat["scope"]["allowed_paths"] == [TARGET_PATH]
    assert mat["authorized_operations"] == ["append_once"]

    reval_ok = lr.revalidate_gate_authorization_for_mutation(
        "GO-OAUTH-P0-NOPRIV-11",
        domain=DOMAIN,
        requested_paths=[TARGET_PATH],
        requested_operations=["append_once"],
        state_root=oauth_env["qroot"],
        repo_root=oauth_env["repo"],
    )
    assert reval_ok["authorized"] is True

    for kwargs in (
        {"domain": "SEC_RBAC", "requested_paths": [TARGET_PATH], "requested_operations": ["append_once"]},
        {"domain": DOMAIN, "requested_paths": [EXTRA_PATH], "requested_operations": ["append_once"]},
        {"domain": DOMAIN, "requested_paths": [TARGET_PATH], "requested_operations": ["write_file"]},
    ):
        denied = lr.revalidate_gate_authorization_for_mutation(
            "GO-OAUTH-P0-NOPRIV-11",
            state_root=oauth_env["qroot"],
            repo_root=oauth_env["repo"],
            **kwargs,
        )
        assert denied["authorized"] is False
