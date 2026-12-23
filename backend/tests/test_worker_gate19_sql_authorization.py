"""Gate19 SQL grants use the real, hermetic human consent lifecycle.

The Git repository, user and signing material below exist only for tests. No SQL
is executed and no production authorization validator is stubbed.
"""
from __future__ import annotations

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

from tools.mirror_sync import worker_lifecycle_recovery as lr
from tools.mirror_sync import gate_chain_controller as controller

DOMAIN = "COMERCIAL_POS"
GATE_ID = "GATE19-SQL-AUTH-TEST-R1"
AUTH_ID = f"GO-{GATE_ID}"
SESSION_ID = "gate19-sql-hermetic-human-session"
MIGRATION_PATH = "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia.sql"
ROLLBACK_PATH = "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia_rollback.sql"
TEST_PATH = "backend/tests/test_gate19_sql_fixture.py"


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, sort_keys=True) + "\n", encoding="utf-8")


def commit_fixture(env, path, text):
    target = env["repo"] / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    subprocess.run(["git", "-C", str(env["repo"]), "add", "--", path], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(env["repo"]), "commit", "-m", "Change isolated fixture"], check=True, capture_output=True)
    return subprocess.check_output(["git", "-C", str(env["repo"]), "rev-parse", "HEAD"], text=True).strip()


@pytest.fixture
def sql_authorization_env(tmp_path, monkeypatch):
    repo = tmp_path / "sql-repo"
    repo.mkdir()
    for args in (
        ["init", "-b", "Edarsahub_Desarrollo"],
        ["config", "user.name", "Gate19 Test"],
        ["config", "user.email", "gate19@example.test"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    contents = {
        MIGRATION_PATH: "-- Isolated forward fixture; never executed.\nSELECT 1;\n",
        ROLLBACK_PATH: "-- Isolated rollback fixture; never executed.\nSELECT 2;\n",
        TEST_PATH: "def test_fixture():\n    assert True\n",
    }
    for path, content in contents.items():
        target = repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "--", *contents], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "Isolated SQL authorization fixture"], check=True, capture_output=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    qroot = repo / ".git" / "universal-worker-queue"
    qroot.mkdir()
    monkeypatch.setenv("EDARSAHUB_ROOT", str(repo))
    monkeypatch.setenv("EDARSAHUB_CONSENT_SIGNING_SECRET", "gate19-local-test-signing-material-only")
    actor = {
        "id": "8", "usuario_id": 8, "email": "gate19-admin@example.test",
        "role": "SuperAdministrador", "role_code": "SUPERADMIN", "active": True,
        "permissions": ["RBAC_ADMIN", "CENTRO_CONTROL_VER", "worker:status", "worker:submit"],
        "scopes": ["worker:status", "worker:submit"],
        "auth_source": "SQL_CANONICAL_RBAC", "identity_verified": True,
    }
    scope = {
        "migration_path": MIGRATION_PATH,
        "migration_sha256": hashlib.sha256((repo / MIGRATION_PATH).read_bytes()).hexdigest(),
        "rollback_path": ROLLBACK_PATH,
        "rollback_sha256": hashlib.sha256((repo / ROLLBACK_PATH).read_bytes()).hexdigest(),
        "preflight_audit_profile": "sql_runtime_principal_permissions_v1",
        "post_audit_profile": "api_factory_persistence_state_v1",
        "writer_policy": "DEDICATED_ONLY", "environment": "Development",
    }
    request = {
        "objective": "Autorizar exclusivamente la migracion versionada de prueba con rollback revisado.",
        "bounded_context": DOMAIN, "capability": "GATE_AUTHORIZATION_LIFECYCLE", "mode": "READ_ONLY",
        "constraints": {
            "action": "REQUEST_CONSENT", "gate_id": GATE_ID, "authorization_id": AUTH_ID,
            "authorization_class": "SQL_MIGRATION_DEVELOPMENT", "sql_migration_scope": scope,
            "authorized_operations": ["SQL_MIGRATION_DEVELOPMENT"],
            "allowed_paths": sorted([MIGRATION_PATH, ROLLBACK_PATH]),
            "source_sha256": {MIGRATION_PATH: scope["migration_sha256"], ROLLBACK_PATH: scope["rollback_sha256"]},
            "base_head_sha": head, "ttl_hours": 2, "consent_ttl_minutes": 30,
            "verification_tests": [TEST_PATH],
            "rollback_plan": "Detener ante fallo y solicitar autorizacion separada para el rollback versionado.",
        },
    }
    return {"repo": repo, "qroot": qroot, "head": head, "actor": actor,
            "scope": scope, "request": request, "gate_id": GATE_ID, "authorization_ref": AUTH_ID,
            "auth_path": qroot / "maintenance" / "authorizations" / f"{GATE_ID}.json",
            "now": datetime.now(timezone.utc).replace(microsecond=0)}


def create_sql_consent(env):
    return lr.create_human_consent_request(
        env["request"], current_user=env["actor"], state_root=env["qroot"],
        repo_root=env["repo"], now_utc=env["now"],
    )


def review_sql_consent(env, consent_id):
    return lr.load_human_consent_request_for_review(
        consent_id, human_user=env["actor"], session_id=SESSION_ID,
        state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"],
    )


def approve_sql_consent(env, consent_id, review=None):
    review = review or review_sql_consent(env, consent_id)
    return lr.record_human_consent_decision(
        consent_id, decision="approve", human_user=env["actor"], session_id=SESSION_ID,
        confirm_scope_digest=review["scope_digest"], challenge_token=review["challenge_token"],
        state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"],
    )


def sql_materialization_request(consent_id):
    return {
        "objective": "Materializar exclusivamente la autorizacion SQL aprobada.",
        "bounded_context": DOMAIN, "mode": "MUTATION", "capability": "GATE_AUTHORIZATION_LIFECYCLE",
        "constraints": {"action": "MATERIALIZE", "gate_id": GATE_ID, "consent_request_id": consent_id},
    }


def materialize_sql_authorization(env):
    created = create_sql_consent(env)
    approve_sql_consent(env, created["consent_request_id"])
    request = sql_materialization_request(created["consent_request_id"])
    materialized = lr.materialize_gate_authorization_authorized(
        request, current_user=env["actor"], state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"],
    )
    return created, request, materialized


def sql_revalidate(env, **overrides):
    args = {
        "domain": DOMAIN, "migration_path": env["scope"]["migration_path"],
        "migration_sha256": env["scope"]["migration_sha256"],
        "preflight_audit_profile": env["scope"]["preflight_audit_profile"],
        "post_audit_profile": env["scope"]["post_audit_profile"],
        "state_root": env["qroot"], "repo_root": env["repo"], "now_utc": env["now"], **overrides,
    }
    return lr.revalidate_gate_authorization_for_sql_migration(AUTH_ID, **args)


def test_sql_human_consent_lifecycle_is_scoped_idempotent_and_reviewable(sql_authorization_env):
    env = sql_authorization_env
    created = create_sql_consent(env)
    assert created["status"] == "PENDING_HUMAN_CONSENT"
    assert not env["auth_path"].exists()
    assert created["sql_migration_scope"] == env["scope"]
    assert create_sql_consent(env)["consent_request_id"] == created["consent_request_id"]
    review = review_sql_consent(env, created["consent_request_id"])
    assert review["live_scope_valid"] is True
    assert review["sql_migration_scope"] == env["scope"]
    assert review["source_sha256"] == env["request"]["constraints"]["source_sha256"]
    approve_sql_consent(env, created["consent_request_id"], review)
    request = sql_materialization_request(created["consent_request_id"])
    materialized = lr.materialize_gate_authorization_authorized(
        request, current_user=env["actor"], state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"],
    )
    assert materialized["status"] == "MATERIALIZED"
    assert materialized["mutation_authorized"] is False
    assert materialized["administrative_mutation_authorized"] is False
    assert materialized["sql_migration_authorized"] is True
    actual = sql_revalidate(env, expected_base_head_sha=env["head"])
    assert actual["authorized"] is True, actual
    assert actual["base_head_sha"] == actual["approved_base_head_sha"] == env["head"]
    assert actual["sql_migration_scope"] == env["scope"]
    assert actual["authorized_actor_email"] == env["actor"]["email"]
    assert actual["sql_usuario_id"] == env["actor"]["usuario_id"]
    inspected = lr.inspect_gate_authorization(AUTH_ID, state_root=env["qroot"], now_utc=env["now"])
    assert inspected["sql_migration_scope"] == env["scope"]
    assert inspected["sql_migration_authorized"] is True
    replay = lr.materialize_gate_authorization_authorized(
        request, current_user=env["actor"], state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"],
    )
    assert replay["status"] == "EXISTS"
    assert replay["duplicate_prevented"] is True


@pytest.mark.parametrize("field", [
    "migration_path", "migration_sha256", "rollback_path", "rollback_sha256",
    "preflight_audit_profile", "post_audit_profile", "writer_policy", "environment",
])
def test_every_sql_scope_field_is_required(sql_authorization_env, field):
    env = sql_authorization_env
    env["scope"].pop(field)
    with pytest.raises(lr.GateAuthorizationError, match="SQL_MIGRATION_SCOPE_FIELDS_INVALID"):
        create_sql_consent(env)
    assert not env["auth_path"].exists()


@pytest.mark.parametrize("extra,value", [
    ("sql", "SELECT 1"), ("credentials", {}), ("production_allowed", True),
    ("canonical_writer", True), ("authorization_verified", True),
])
def test_extra_scope_fields_never_become_authority(sql_authorization_env, extra, value):
    env = sql_authorization_env
    env["scope"][extra] = value
    with pytest.raises(lr.GateAuthorizationError, match="SQL_MIGRATION_SCOPE_FIELDS_INVALID"):
        create_sql_consent(env)


@pytest.mark.parametrize("field,value,error", [
    ("environment", "Production", "SQL_MIGRATION_DEVELOPMENT_ONLY"),
    ("writer_policy", "CANONICAL_FALLBACK", "SQL_MIGRATION_DEDICATED_WRITER_REQUIRED"),
    ("writer_policy", "HRLectura", "SQL_MIGRATION_DEDICATED_WRITER_REQUIRED"),
    ("migration_sha256", "f" * 63, "SQL_MIGRATION_SHA256_INVALID"),
    ("rollback_sha256", "F" * 64, "SQL_MIGRATION_SHA256_INVALID"),
    ("preflight_audit_profile", "SELECT 1", "SQL_MIGRATION_AUDIT_PROFILE_FORBIDDEN"),
    ("post_audit_profile", "unregistered_profile", "SQL_MIGRATION_AUDIT_PROFILE_FORBIDDEN"),
    ("migration_path", "backend/database/migrations/../unsafe.sql", "SQL_MIGRATION_PATH_FORBIDDEN"),
    ("rollback_path", MIGRATION_PATH, "SQL_MIGRATION_ROLLBACK_MUST_BE_DISTINCT"),
])
def test_sql_scope_values_fail_closed(sql_authorization_env, field, value, error):
    env = sql_authorization_env
    env["scope"][field] = value
    with pytest.raises(lr.GateAuthorizationError, match=error):
        create_sql_consent(env)


@pytest.mark.parametrize("mutation,error", [
    (lambda c: c["allowed_paths"].append(TEST_PATH), "SQL_MIGRATION_FILE_SCOPE_MISMATCH"),
    (lambda c: c["source_sha256"].update({TEST_PATH: "a" * 64}), "SQL_MIGRATION_FILE_SCOPE_MISMATCH"),
    (lambda c: c["source_sha256"].pop(ROLLBACK_PATH), "SQL_MIGRATION_FILE_SCOPE_MISMATCH"),
    (lambda c: c.update({"gate_package": {}}), "SQL_MIGRATION_GATE_PACKAGE_FORBIDDEN"),
    (lambda c: c.update({"package_digest": "a" * 64}), "SQL_MIGRATION_GATE_PACKAGE_FORBIDDEN"),
    (lambda c: c.update({"administrative_scope": {}}), "ADMINISTRATIVE_SCOPE_REQUIRES_ADMINISTRATIVE_CLASS"),
    (lambda c: c["authorized_operations"].append("write_file"), "AUTHORIZATION_OPERATION_FORBIDDEN"),
    (lambda c: c.update({"ttl_hours": 2.5}), "AUTHORIZATION_TTL_INVALID"),
    (lambda c: c.update({"verification_tests": []}), "AUTHORIZATION_VERIFICATION_TESTS_REQUIRED"),
    (lambda c: c.update({"rollback_plan": ""}), "AUTHORIZATION_ROLLBACK_PLAN_REQUIRED"),
])
def test_sql_grant_cannot_widen_file_operation_or_lifecycle_scope(sql_authorization_env, mutation, error):
    env = sql_authorization_env
    mutation(env["request"]["constraints"])
    with pytest.raises(lr.GateAuthorizationError, match=error):
        create_sql_consent(env)


def test_sql_grant_requires_existing_domain_ownership(sql_authorization_env):
    env = sql_authorization_env
    env["request"]["bounded_context"] = "WORKER_CONTROL_PLANE"
    with pytest.raises(lr.GateAuthorizationError, match="AUTHORIZATION_PATH_FORBIDDEN"):
        create_sql_consent(env)


def test_uncommitted_sql_cannot_be_approved_by_hash_alone(sql_authorization_env):
    env = sql_authorization_env
    path = env["repo"] / MIGRATION_PATH
    path.write_text("-- Uncommitted changed fixture.\n", encoding="utf-8")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    env["scope"]["migration_sha256"] = sha
    env["request"]["constraints"]["source_sha256"][MIGRATION_PATH] = sha
    with pytest.raises(lr.GateAuthorizationError, match="AUTHORIZATION_SOURCE_SHA256_STALE"):
        create_sql_consent(env)


def test_sql_requires_human_approval_and_canonical_request(sql_authorization_env):
    env = sql_authorization_env
    created = create_sql_consent(env)
    request = sql_materialization_request(created["consent_request_id"])
    with pytest.raises(lr.GateAuthorizationError, match="CONSENT_PENDING_HUMAN_APPROVAL"):
        lr.materialize_gate_authorization_authorized(
            request, current_user=env["actor"], state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"],
        )
    forged = copy.deepcopy(env["request"])
    forged["constraints"].update({"action": "MATERIALIZE", "consent_evidence": {"verified": True}})
    with pytest.raises(lr.GateAuthorizationError, match="SQL_MIGRATION_HUMAN_CONSENT_REQUEST_REQUIRED"):
        lr.materialize_gate_authorization_authorized(
            forged, current_user=env["actor"], state_root=env["qroot"], repo_root=env["repo"], now_utc=env["now"],
        )
    assert not env["auth_path"].exists()


@pytest.mark.parametrize("field,value", [
    ("migration_sha256", "a" * 64), ("migration_path", ROLLBACK_PATH),
    ("preflight_audit_profile", "worker_operations_sql_state_v1"),
    ("post_audit_profile", "worker_operations_sql_state_v1"),
])
def test_execution_must_match_exact_signed_migration_and_profiles(sql_authorization_env, field, value):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    result = sql_revalidate(env, **{field: value})
    assert result == {"authorized": False, "reason": "SQL_MIGRATION_SCOPE_MISMATCH", "production_allowed": False}


@pytest.mark.parametrize("path", [MIGRATION_PATH, ROLLBACK_PATH])
def test_forward_and_rollback_hashes_rechecked_on_every_use(sql_authorization_env, path):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    assert sql_revalidate(env)["authorized"] is True
    (env["repo"] / path).write_text("-- Changed after first verification.\n", encoding="utf-8")
    result = sql_revalidate(env)
    assert result["authorized"] is False
    assert result["reason"] == f"AUTHORIZATION_SOURCE_SHA256_STALE:{path}"


def test_unrelated_head_is_allowed_without_rewriting_signed_head(sql_authorization_env):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    new_head = commit_fixture(env, "docs/unrelated_fixture.md", "Independent change.\n")
    result = sql_revalidate(env)
    assert result["authorized"] is True, result
    assert result["base_head_sha"] == new_head
    assert result["approved_base_head_sha"] == env["head"]
    assert json.loads(env["auth_path"].read_text())["base_head_sha"] == env["head"]
    assert sql_revalidate(env, expected_base_head_sha=new_head)["authorized"] is True
    assert sql_revalidate(env, expected_base_head_sha=env["head"])["reason"] == "AUTHORIZATION_BASE_HEAD_MISMATCH"


def test_scoped_head_change_invalidates_existing_grant(sql_authorization_env):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    commit_fixture(env, ROLLBACK_PATH, "-- Changed committed rollback.\n")
    result = sql_revalidate(env)
    assert result["authorized"] is False
    assert result["reason"] == "AUTHORIZATION_SCOPE_CHANGED_SINCE_APPROVAL"


@pytest.mark.parametrize("mutation,error", [
    (lambda d: d.update({"revoked": True}), "GATE_AUTHORIZATION_REVOKED"),
    (lambda d: d.update({"mutation_authorized": True}), "SQL_MIGRATION_AUTHORIZATION_CLASS_REQUIRED"),
    (lambda d: d.update({"administrative_scope": {}}), "SQL_MIGRATION_AUTHORIZATION_CLASS_REQUIRED"),
    (lambda d: d.update({"production_allowed": True}), "PRODUCTION_AUTHORIZATION_FORBIDDEN"),
    (lambda d: d.update({"target_branch": "Edarsahub_Staging"}), "PRODUCTION_AUTHORIZATION_FORBIDDEN"),
    (lambda d: d.pop("consent_attestation"), "SQL_MIGRATION_HUMAN_CONSENT_REQUEST_REQUIRED"),
    (lambda d: d["consent_evidence"].pop("dual_channel_verified"), "SQL_MIGRATION_HUMAN_CONSENT_REQUEST_REQUIRED"),
    (lambda d: d["consent_attestation"].update({"signature": "a" * 64}), "CONSENT_SIGNATURE_INVALID"),
    (lambda d: d["sql_migration_scope"].update({"post_audit_profile": "worker_operations_sql_state_v1"}), "SQL_MIGRATION_SCOPE_MISMATCH"),
    (lambda d: d.update({"scope_digest": "b" * 64}), "CONSENT_SCOPE_MISMATCH"),
])
def test_tampered_revoked_or_unsigned_grant_is_denied(sql_authorization_env, mutation, error):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    doc = json.loads(env["auth_path"].read_text())
    mutation(doc)
    write_json(env["auth_path"], doc)
    result = sql_revalidate(env)
    assert result["authorized"] is False
    assert result["reason"] == error


def test_expiry_and_approval_revocation_remain_effective(sql_authorization_env):
    env = sql_authorization_env
    _, _, materialized = materialize_sql_authorization(env)
    expired = sql_revalidate(env, now_utc=env["now"] + timedelta(hours=3))
    assert expired["reason"] == "SQL_MIGRATION_AUTHORIZATION_EXPIRED_OR_TTL_INVALID"
    approval_path = lr._approvals_dir(env["qroot"]) / f"{materialized['approval_id']}.json"
    approval = json.loads(approval_path.read_text())
    approval["revoked"] = True
    write_json(approval_path, approval)
    assert sql_revalidate(env)["reason"] == "CONSENT_APPROVAL_REVOKED"


def test_changed_consumed_request_cannot_supply_authority(sql_authorization_env):
    env = sql_authorization_env
    created, _, _ = materialize_sql_authorization(env)
    path = lr._consent_requests_dir(env["qroot"]) / f"{created['consent_request_id']}.json"
    doc = json.loads(path.read_text())
    doc["status"] = "APPROVED"
    write_json(path, doc)
    assert sql_revalidate(env)["reason"] == "CONSENT_REQUEST_BINDING_MISMATCH"


def test_sql_grant_cannot_authorize_code_even_with_forged_code_markers(sql_authorization_env):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    assert lr.verify_gate_authorization(GATE_ID, domain=DOMAIN, state_root=env["qroot"], now_utc=env["now"])["reason"] == "SQL_MIGRATION_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER"
    doc = json.loads(env["auth_path"].read_text())
    doc.update({"authorization_class": "DEVELOPMENT_MUTATION", "authorization_classes": ["DEVELOPMENT_MUTATION"], "mutation_authorized": True})
    write_json(env["auth_path"], doc)
    assert lr.verify_gate_authorization(GATE_ID, domain=DOMAIN, state_root=env["qroot"], now_utc=env["now"])["authorized"] is False
    assert sql_revalidate(env)["reason"] == "SQL_MIGRATION_AUTHORIZATION_CLASS_REQUIRED"


@pytest.mark.parametrize("authorization_class", ["DEVELOPMENT_MUTATION", "ADMINISTRATIVE_MUTATION"])
def test_other_authorization_classes_cannot_carry_sql_scope(sql_authorization_env, authorization_class):
    env = sql_authorization_env
    env["request"]["constraints"]["authorization_class"] = authorization_class
    with pytest.raises(lr.GateAuthorizationError, match="SQL_MIGRATION_SCOPE_REQUIRES_SQL_CLASS"):
        create_sql_consent(env)


def test_legacy_digest_matches_pinned_baseline_and_none_sql_scope():
    # Calculated by the original canonical compute_authorization_scope_digest
    # at c88e00e7075daaff53343fd53b5ae5190794ce6d, before this extension.
    fields = {
        "domain": "WORKER_CONTROL_PLANE", "gate_id": "LEGACY-DIGEST-FIXTURE",
        "objective": "Maintain the existing exact signed scope.",
        "authorized_operations": ["replace_text"], "allowed_paths": ["tools/mirror_sync/example.py"],
        "source_sha256": {"tools/mirror_sync/example.py": "a" * 64}, "base_head_sha": "b" * 40,
        "ttl_hours": 24, "verification_tests": ["backend/tests/test_example.py"],
        "rollback_plan": "Restore the previous version through the canonical worker.",
    }
    expected = "da73184f85f31b921358bbfc5f13f4f534907bb1c242359ee694ba24999be6cc"
    assert lr.compute_authorization_scope_digest(**fields) == expected
    assert lr.compute_authorization_scope_digest(**fields, sql_migration_scope=None) == expected


def test_one_job_identity_per_grant_survives_alias_and_unrelated_head(sql_authorization_env):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    first = sql_revalidate(env)
    assert first["authorized"] is True
    assert first["expected_job_id"].startswith("SQL-AUTH-")
    assert len(first["expected_job_id"]) == 33
    alternate_ref = lr.revalidate_gate_authorization_for_sql_migration(
        GATE_ID, domain=DOMAIN, migration_path=env["scope"]["migration_path"],
        migration_sha256=env["scope"]["migration_sha256"],
        preflight_audit_profile=env["scope"]["preflight_audit_profile"],
        post_audit_profile=env["scope"]["post_audit_profile"],
        repo_root=env["repo"], state_root=env["qroot"], now_utc=env["now"],
    )
    assert alternate_ref["expected_job_id"] == first["expected_job_id"]
    new_head = commit_fixture(env, "docs/another_fixture.md", "Unrelated change.\n")
    after = sql_revalidate(env, expected_base_head_sha=new_head)
    assert after["authorized"] is True
    assert after["expected_job_id"] == first["expected_job_id"]
    assert after["scope_digest"] == first["scope_digest"]


def test_renaming_materialized_authorization_cannot_mint_another_job(sql_authorization_env):
    env = sql_authorization_env
    created, _, _ = materialize_sql_authorization(env)
    original = sql_revalidate(env)
    assert original["authorized"] is True
    renamed_id = "GO-GATE19-RENAMED-MATERIALIZED-ALIAS"
    doc = json.loads(env["auth_path"].read_text())
    doc["authorization_id"] = renamed_id
    doc["authorization_ref"] = renamed_id
    write_json(env["auth_path"], doc)
    consent_path = lr._consent_requests_dir(env["qroot"]) / f"{created['consent_request_id']}.json"
    consent = json.loads(consent_path.read_text())
    consent["materialized_authorization_id"] = renamed_id
    write_json(consent_path, consent)
    result = lr.revalidate_gate_authorization_for_sql_migration(
        renamed_id, domain=DOMAIN, migration_path=env["scope"]["migration_path"],
        migration_sha256=env["scope"]["migration_sha256"],
        preflight_audit_profile=env["scope"]["preflight_audit_profile"],
        post_audit_profile=env["scope"]["post_audit_profile"],
        repo_root=env["repo"], state_root=env["qroot"], now_utc=env["now"],
    )
    assert result["authorized"] is True, result
    assert result["authorization_id"] == renamed_id
    assert result["scope_digest"] == original["scope_digest"]
    assert result["expected_job_id"] == original["expected_job_id"]


@pytest.mark.parametrize("gate_id", [f" {GATE_ID} ", f"{GATE_ID}/"])
def test_noncanonical_stored_gate_id_cannot_change_job_identity(sql_authorization_env, gate_id):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    doc = json.loads(env["auth_path"].read_text())
    doc["gate_id"] = gate_id
    write_json(env["auth_path"], doc)
    result = sql_revalidate(env)
    assert result["authorized"] is False
    assert result["reason"] == "AUTHORIZATION_GATE_ID_INVALID"


@pytest.mark.parametrize("mutation", ["CODE_MUTATION", "SQL_DML", "SQL_DDL"])
def test_generic_controller_rejects_real_sql_grant_with_external_code_class(sql_authorization_env, mutation):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    doc = json.loads(env["auth_path"].read_text())
    gate = {"gate_id": GATE_ID, "mutation_class": mutation,
            "authorization_class": "DEVELOPMENT_MUTATION", "require_traceable_authorization": True,
            "required_scope": {"domain": [DOMAIN]}, "production_allowed": False}
    actual = controller.evaluate_gate_authorization(
        gate, authorization_classes=["DEVELOPMENT_MUTATION"], authorization_context=doc, now_utc=env["now"],
    )
    assert actual == (False, "SQL_MIGRATION_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER")


@pytest.mark.parametrize("marker,value", [
    ("authorization_class", " sql_migration_development "),
    ("authorization_classes", [" sql_migration_development ", "DEVELOPMENT_MUTATION"]),
    ("authorization_classes", " sql_migration_development "),
    ("authorized_operations", [" sql_migration_development ", "write_file"]),
    ("authorized_operations", " sql_migration_development "),
    ("sql_migration_scope", {}), ("sql_migration_authorized", True),
])
def test_controller_rejects_every_remaining_sql_marker_after_class_downgrade(sql_authorization_env, marker, value):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    doc = json.loads(env["auth_path"].read_text())
    for key in ("authorization_class", "authorization_classes", "authorized_operations",
                "sql_migration_scope", "sql_migration_authorized"):
        doc.pop(key)
    doc.update({"authorization_class": "DEVELOPMENT_MUTATION", "authorization_classes": ["DEVELOPMENT_MUTATION"],
                "authorized_operations": ["write_file"], "mutation_authorized": True, marker: value})
    gate = {"gate_id": GATE_ID, "mutation_class": "CODE_MUTATION", "authorization_class": "DEVELOPMENT_MUTATION"}
    assert lr.has_sql_migration_authorization_markers(doc) is True
    assert controller.evaluate_gate_authorization(
        gate, authorization_classes=["DEVELOPMENT_MUTATION"], authorization_context=doc, now_utc=env["now"],
    ) == (False, "SQL_MIGRATION_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER")


def test_controller_readonly_keeps_existing_checks_with_sql_context(sql_authorization_env):
    env = sql_authorization_env
    materialize_sql_authorization(env)
    doc = json.loads(env["auth_path"].read_text())
    gate = {"gate_id": GATE_ID, "mutation_class": "READ_ONLY", "require_traceable_authorization": True,
            "required_scope": {"domain": [DOMAIN]}}
    assert controller.evaluate_gate_authorization(gate, authorization_context=doc, now_utc=env["now"]) == (True, "AUTHORIZED")
    doc["revoked"] = True
    assert controller.evaluate_gate_authorization(gate, authorization_context=doc, now_utc=env["now"]) == (False, "AUTHORIZATION_REVOKED")


def test_controller_legacy_code_retains_rbac_scope_and_expiry_checks(sql_authorization_env):
    env = sql_authorization_env
    doc = lr.materialize_gate_authorization(
        gate_id="GATE19-LEGACY-CODE-FIXTURE", authorization_id="GO-GATE19-LEGACY-CODE-FIXTURE",
        granted_by=env["actor"]["email"], domains=[DOMAIN], state_root=env["qroot"],
        authorization_classes=["DEVELOPMENT_MUTATION"], actor_roles=["SUPERADMIN"],
        actor_permissions=["worker:submit"],
    )
    gate = {"gate_id": doc["gate_id"], "mutation_class": "CODE_MUTATION",
            "authorization_class": "DEVELOPMENT_MUTATION", "require_traceable_authorization": True,
            "required_scope": {"domain": [DOMAIN]}, "required_rbac": {"permissions": ["worker:submit"]}}
    args = {"authorization_classes": ["DEVELOPMENT_MUTATION"], "authorization_context": doc, "now_utc": env["now"]}
    assert controller.evaluate_gate_authorization(gate, **args) == (True, "AUTHORIZED")
    assert controller.evaluate_gate_authorization({**gate, "required_scope": {"domain": ["RH"]}}, **args) == (False, "SCOPE_AUTHORIZATION_DENIED")
    assert controller.evaluate_gate_authorization({**gate, "required_rbac": {"permissions": ["missing"]}}, **args) == (False, "RBAC_AUTHORIZATION_DENIED")
    doc["expires_at_utc"] = (env["now"] - timedelta(seconds=1)).isoformat()
    assert controller.evaluate_gate_authorization(gate, **args) == (False, "AUTHORIZATION_EXPIRED")


def test_controller_cold_import_can_use_canonical_lifecycle_guard():
    # Standalone chain evaluation must remain pure: the shared marker policy
    # cannot import lifecycle or its runtime dependencies as a side effect.
    code = """
import sys
from pathlib import Path
root = Path.cwd()
sys.path[:0] = [str(root), str(root / 'backend'), str(root / 'tools' / 'mirror_sync')]
def deny_io(event, args):
    if event in {'socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.gethostbyaddr', 'subprocess.Popen'}:
        raise RuntimeError('COLD_IMPORT_EXTERNAL_IO_FORBIDDEN')
sys.addaudithook(deny_io)
try:
    import pymssql
except ImportError:
    pass
else:
    def deny_sql(*args, **kwargs):
        raise RuntimeError('COLD_IMPORT_SQL_FORBIDDEN')
    pymssql.connect = deny_sql
from tools.mirror_sync import gate_chain_controller as controller
assert 'tools.mirror_sync.worker_lifecycle_recovery' not in sys.modules
actual = controller.evaluate_gate_authorization(
    {'mutation_class': 'CODE_MUTATION', 'authorization_class': 'DEVELOPMENT_MUTATION'},
    authorization_classes=['DEVELOPMENT_MUTATION'],
    authorization_context={'authorization_class': 'SQL_MIGRATION_DEVELOPMENT'},
)
assert actual == (False, 'SQL_MIGRATION_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER'), actual
assert 'tools.mirror_sync.worker_lifecycle_recovery' not in sys.modules
assert 'tools.mirror_sync.worker_maintenance_runtime' not in sys.modules
"""
    result = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr


def test_lifecycle_alias_uses_the_single_pure_controller_marker_policy():
    assert lr.has_sql_migration_authorization_markers is controller.has_sql_migration_authorization_markers
    assert controller.evaluate_gate_authorization(
        {"mutation_class": "CODE_MUTATION", "authorization_class": "DEVELOPMENT_MUTATION"},
        authorization_classes=["DEVELOPMENT_MUTATION", " sql_migration_development "],
    ) == (False, "SQL_MIGRATION_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER")
