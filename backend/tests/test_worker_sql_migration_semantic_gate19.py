"""Gate19 semantic SQL boundary, using real temporary signed authorizations.

Only external I/O (publication, runtime discovery and SQL execution) is replaced
at the test boundary. The canonical consent, scope and authorization validators
run against an isolated local Git repository and temporary approval records.
"""
from __future__ import annotations

import copy
import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for root in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "tools" / "mirror_sync"):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from backend.tests.test_worker_gate19_sql_authorization import (
    materialize_sql_authorization,
    sql_revalidate,
    sql_authorization_env,
)
from modules.worker_ingress import semantic_capabilities as sem_caps
from modules.worker_ingress import service
from tools.mirror_sync import readonly_audit_profiles as profiles
from tools.mirror_sync import sql_migration_development as migration
from tools.mirror_sync import worker_lifecycle_recovery as lifecycle
from tools.mirror_sync import worker_cross_domain_handoff as handoff
from tools.mirror_sync.universal_job_bridge import validate_prepublish_contract


CAPABILITY = "SQL_MIGRATION_DEVELOPMENT"
CONSTRAINT_FIELDS = {
    "authorization_ref", "migration_path", "migration_sha256",
    "preflight_audit_profile", "post_audit_profile",
}


def _forbidden_io(*args, **kwargs):
    pytest.fail("Semantic validation must not publish, run audits or execute SQL")


@pytest.fixture
def env(sql_authorization_env, monkeypatch):  # noqa: F811
    local = sql_authorization_env
    materialize_sql_authorization(local)
    monkeypatch.setattr(service, "REPO_ROOT", local["repo"])
    monkeypatch.setattr(service, "STATE_ROOT", local["qroot"])
    monkeypatch.setattr(service, "_require_mutation_runtime_convergence", lambda: {"overall_converged": True})
    monkeypatch.setattr(service, "_submit_through_canonical_publisher", _forbidden_io)
    monkeypatch.setattr(migration, "execute_migration", _forbidden_io)
    monkeypatch.setattr(profiles, "build_readonly_audit_checks", _forbidden_io)
    monkeypatch.setattr(service, "_find_existing_job_state", lambda job_id: None)
    return local


def _request(env, **overrides):
    consent = env["request"]
    scope = consent["constraints"]["sql_migration_scope"]
    request = {
        "objective": "Ejecutar la migracion SQL exacta aprobada sin ampliar permisos.",
        "bounded_context": consent["bounded_context"],
        "capability": CAPABILITY,
        "mode": "MUTATION",
        "request_key": "gate19-semantic-sql-test-once",
        "constraints": {
            "authorization_ref": consent["constraints"]["authorization_id"],
            **{key: scope[key] for key in CONSTRAINT_FIELDS - {"authorization_ref"}},
        },
    }
    request.update(overrides)
    return request


def _build(env, **overrides):
    return service.build_semantic_job(_request(env, **overrides), current_user=env["actor"])


def _authorization_path(env):
    info = lifecycle.inspect_gate_authorization(
        env["request"]["constraints"]["authorization_id"], state_root=env["qroot"],
    )
    assert info["found"] is True
    return Path(info["authorization_path"])


def _revoke(env):
    return lifecycle.revoke_gate_authorization(
        env["request"]["constraints"]["gate_id"],
        domain=env["request"]["bounded_context"],
        revocation_reason="Revocacion de prueba antes de publicar una migracion SQL.",
        current_user=env["actor"], state_root=env["qroot"],
    )


def test_catalog_exposes_closed_mutation_surface_and_separate_sql_consent():
    catalog = {item["code"]: item for item in sem_caps.capability_catalog()}
    capability = catalog[CAPABILITY]
    assert capability["modes"] == ["MUTATION"]
    assert set(capability["allowed_constraints"]) == CONSTRAINT_FIELDS
    assert set(capability["required_constraints"]) == CONSTRAINT_FIELDS
    assert capability["limits"]["registered_native_audit_profiles"] == sorted(profiles._ALLOWED)
    assert capability["limits"]["dedicated_migration_writer_required"] is True
    assert capability["limits"]["canonical_writer_fallback_allowed"] is False
    authorization = catalog["GATE_AUTHORIZATION_LIFECYCLE"]
    assert "sql_migration_scope" in authorization["allowed_constraints"]
    assert CAPABILITY in authorization["formats"]["authorization_class"].split("|")


def test_real_signed_scope_builds_only_canonical_native_envelope(env):
    job = _build(env)
    assert job["schema"] == "edarsahub.worker-job.v2"
    assert job["mode"] == CAPABILITY
    assert job["target_repo"] == "rbalam/EDARSA_HUB"
    assert job["target_branch"] == "Edarsahub_Desarrollo"
    assert job["production_allowed"] is False
    assert job["actions"] == [] and job["checks"] == []
    assert job["confirm_sql_migration"] is True
    assert job["confirm_use_existing_sql_writer"] is False
    assert job["base_sha"] == env["head"]
    assert job["job_id"] == sql_revalidate(env)["expected_job_id"]
    assert job["scheduling"]["bounded_context"] == env["request"]["bounded_context"]
    for key, value in _request(env)["constraints"].items():
        assert job[key] == value
    assert not {"sql", "command", "shell", "script", "preflight_checks", "rollback_path"}.intersection(job)
    assert validate_prepublish_contract(job, repo_root=env["repo"]) == []


def test_preflight_uses_real_authorization_without_publishing_or_sql(env):
    result = service.preflight_semantic_objective(_request(env), current_user=env["actor"])
    assert result["ok"] is True
    assert result["status"] == "PREFLIGHT_READY"
    assert result["mode"] == "MUTATION"
    assert result["action_count"] == 0 and result["check_types"] == []


def test_inspection_preserves_sql_scope_and_denied_code_grants(env):
    result = service.submit_objective({
        "objective": "Consultar permiso SQL materializado sin ejecutarlo.",
        "bounded_context": env["request"]["bounded_context"],
        "capability": "GATE_AUTHORIZATION_LIFECYCLE", "mode": "READ_ONLY",
        "constraints": {"action": "INSPECT", "gate_id": env["request"]["constraints"]["gate_id"]},
    }, current_user=env["actor"])
    assert result["status"] == "ACTIVE" and result["active"] is True
    assert result["authorization_class"] == CAPABILITY
    assert result["sql_migration_scope"] == env["scope"]
    assert result["sql_migration_authorized"] is True
    assert result["mutation_authorized"] is False
    assert result["administrative_mutation_authorized"] is False


@pytest.mark.parametrize("mode", ["READ_ONLY", "READ_ONLY_SQL", CAPABILITY])
def test_caller_cannot_select_native_or_readonly_mode(env, mode):
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_CAPABILITY_MODE_MISMATCH"):
        _build(env, mode=mode)


@pytest.mark.parametrize(("key", "value"), [
    ("sql", "SELECT 1"), ("actions", []), ("checks", []), ("preflight_checks", []),
    ("confirm_sql_migration", True), ("confirm_use_existing_sql_writer", False),
    ("rollback_path", "backend/database/migrations/other.sql"),
    ("production_allowed", False), ("base_sha", "a" * 40),
    ("writer_policy", "DEDICATED_ONLY"),
])
def test_extra_constraints_are_rejected_even_with_safe_looking_values(env, key, value):
    constraints = {**_request(env)["constraints"], key: value}
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_CONSTRAINTS_UNSUPPORTED"):
        _build(env, constraints=constraints)


@pytest.mark.parametrize("field", sorted(CONSTRAINT_FIELDS))
def test_every_scope_selector_is_required(env, field):
    constraints = _request(env)["constraints"]
    constraints.pop(field)
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_SQL_MIGRATION_CONSTRAINTS_REQUIRED"):
        _build(env, constraints=constraints)


@pytest.mark.parametrize("field", ["actions", "checks", "production_allowed", "requester", "base_sha", "sql"])
def test_raw_top_level_fields_cannot_bypass_public_schema_in_internal_calls(env, field):
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_SQL_MIGRATION_RAW_FIELDS_FORBIDDEN"):
        _build(env, **{field: None})


@pytest.mark.parametrize("path", [
    "/app/backend/database/migrations/test.sql",
    "backend/database/migrations/../test.sql",
    "backend/modules/example/test.sql",
    "backend/database/migrations/test.py",
    "backend/database/migrations/test.sql;command",
])
def test_only_relative_canonical_sql_file_paths_are_accepted(env, path):
    constraints = {**_request(env)["constraints"], "migration_path": path}
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_(DEV_PATH|SQL_MIGRATION_PATH)"):
        _build(env, constraints=constraints)


@pytest.mark.parametrize("value", [None, {}, "", "a" * 63, "A" * 64])
def test_hash_must_be_canonical_lowercase_sha256(env, value):
    constraints = {**_request(env)["constraints"], "migration_sha256": value}
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_SQL_MIGRATION_(CONSTRAINT_INVALID|SHA256_INVALID)"):
        _build(env, constraints=constraints)


@pytest.mark.parametrize("field", ["preflight_audit_profile", "post_audit_profile"])
def test_semantic_readonly_profiles_cannot_replace_native_allowlisted_profiles(env, field):
    constraints = {**_request(env)["constraints"], field: "CATALOGO_NOTIFICATION_SCHEMA_METADATA"}
    with pytest.raises(service.WorkerIngressError, match="SEMANTIC_SQL_MIGRATION_PROFILE_FORBIDDEN"):
        _build(env, constraints=constraints)


def test_existing_mutation_rbac_is_still_required(env):
    user = {"id": env["actor"]["id"], "email": env["actor"]["email"], "role": "Viewer"}
    with pytest.raises(service.WorkerIngressError, match="RBAC_MUTATION_FORBIDDEN"):
        service.build_semantic_job(_request(env), current_user=user)


def test_sql_authorization_resolves_canonical_usuario_id_when_ingress_id_is_public(env, monkeypatch):
    resolved = {**env["actor"], "id": "8", "usuario_id": 8}
    calls = []

    def resolve(email):
        calls.append(email)
        assert email == env["actor"]["email"]
        return resolved

    monkeypatch.setattr(handoff, "_resolve_canonical_sql_service_identity", resolve)
    public_user = {key: value for key, value in env["actor"].items() if key != "usuario_id"}
    public_user["id"] = "public-user-identifier"
    job = service.build_semantic_job(_request(env), current_user=public_user)
    assert calls == [env["actor"]["email"]]
    assert job["requester"]["email"] == env["actor"]["email"]


@pytest.mark.parametrize("change", [
    {"email": "another-admin@example.test"},
    {"id": "99999", "usuario_id": 99999},
    {"usuario_id": True},
    {"usuario_id": 8.5},
])
def test_sql_authorization_is_not_transferable_to_another_requester(env, change):
    with pytest.raises(service.WorkerIngressError, match="SQL_MIGRATION_AUTHORIZATION_IDENTITY_MISMATCH"):
        service.build_semantic_job(_request(env), current_user={**env["actor"], **change})


def test_missing_authorization_cannot_skip_scope_validation(env):
    constraints = {**_request(env)["constraints"], "authorization_ref": "GO-ABSENT-SQL-AUTHORIZATION"}
    with pytest.raises(service.WorkerIngressError, match="SQL_MIGRATION_AUTHORIZATION_DENIED"):
        _build(env, constraints=constraints)


def test_revoked_authorization_blocks_preflight(env):
    _revoke(env)
    result = service.preflight_semantic_objective(_request(env), current_user=env["actor"])
    assert result["ok"] is False
    assert result["error_code"] == "SQL_MIGRATION_AUTHORIZATION_DENIED"


@pytest.mark.parametrize("authorization_class", ["DEVELOPMENT_MUTATION", "ADMINISTRATIVE_MUTATION"])
def test_code_and_administrative_classes_cannot_execute_sql(env, authorization_class):
    path = _authorization_path(env)
    document = json.loads(path.read_text())
    document["authorization_class"] = authorization_class
    document["authorization_classes"] = [authorization_class]
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(service.WorkerIngressError, match="SQL_MIGRATION_AUTHORIZATION_DENIED"):
        _build(env)


@pytest.mark.parametrize(("retained_marker", "normalize_variant"), [
    ("authorization_class", False), ("authorization_classes", False),
    ("sql_migration_scope", False), ("sql_migration_authorized", False),
    ("authorized_operations", False), ("authorization_classes", True),
    ("authorized_operations", True),
])
def test_signed_sql_grant_cannot_be_downgraded_into_legacy_code_authority(env, retained_marker, normalize_variant):
    path = _authorization_path(env)
    original = json.loads(path.read_text())
    downgraded = copy.deepcopy(original)
    downgraded.update({
        "authorization_class": "DEVELOPMENT_MUTATION",
        "authorization_classes": ["DEVELOPMENT_MUTATION"],
        "mutation_authorized": True,
        "authorized_operations": ["write_file"],
    })
    downgraded.pop("sql_migration_scope")
    downgraded.pop("sql_migration_authorized")
    downgraded[retained_marker] = original[retained_marker]
    if normalize_variant:
        downgraded[retained_marker] = [f" {value.lower()} " for value in original[retained_marker]]
        downgraded[retained_marker].append(
            "DEVELOPMENT_MUTATION" if retained_marker == "authorization_classes" else "write_file"
        )
    # Retain the real signed proof and persisted record. Only the attempted
    # downgrade changes; the legacy verifiers must reject every SQL marker.
    assert downgraded["consent_attestation"] == original["consent_attestation"]
    assert downgraded["scope_digest"] == original["scope_digest"]
    path.write_text(json.dumps(downgraded), encoding="utf-8")
    allowed, reason, reference = service._evaluate_explicit_mutation_authorization(
        domain_upper=env["request"]["bounded_context"],
        authorization_context=downgraded, now_utc=env["now"],
    )
    assert allowed is False
    assert reason == "SQL_MIGRATION_AUTHORIZATION_NOT_VALID_FOR_CODE"
    assert reference == env["authorization_ref"]
    with pytest.raises(handoff.HandoffSecurityError, match="SQL_MIGRATION_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER"):
        handoff._verify_authorization_ref(
            env["authorization_ref"],
            source_domain=env["request"]["bounded_context"],
            target_domain=env["request"]["bounded_context"],
            handoff_mode="MUTATION", state_root=env["qroot"], now_utc=env["now"],
        )


@pytest.mark.parametrize("field", ["migration_path", "rollback_path"])
def test_changed_forward_or_rollback_file_blocks_ingress(env, field):
    scope = env["request"]["constraints"]["sql_migration_scope"]
    path = env["repo"] / scope[field]
    path.write_text(path.read_text() + "\n-- local test drift\n", encoding="utf-8")
    with pytest.raises(service.WorkerIngressError, match="SQL_MIGRATION_AUTHORIZATION_DENIED"):
        _build(env)


def test_allowlisted_profile_still_must_match_the_signed_scope(env):
    constraints = _request(env)["constraints"]
    constraints["post_audit_profile"] = next(
        profile for profile in sorted(profiles._ALLOWED) if profile != constraints["post_audit_profile"]
    )
    with pytest.raises(service.WorkerIngressError, match="SQL_MIGRATION_AUTHORIZATION_DENIED"):
        _build(env, constraints=constraints)


@pytest.mark.parametrize(("field", "value"), [
    ("authorization_ref", "GO-OTHER-SQL-GRANT"),
    ("migration_path", "backend/database/migrations/other.sql"),
    ("migration_sha256", "f" * 64),
    ("preflight_audit_profile", "worker_operations_sql_state_v1"),
    ("post_audit_profile", "worker_operations_sql_state_v1"),
    ("base_sha", "f" * 40),
    ("confirm_sql_migration", False),
    ("confirm_use_existing_sql_writer", True),
])
def test_request_key_binding_covers_native_operational_fields(env, monkeypatch, field, value):
    original = _build(env)
    changed = copy.deepcopy(original)
    if original[field] == value:
        value = "chapur_connection_discovery_v1"
    changed[field] = value
    monkeypatch.setattr(service, "_read_existing_request_job", lambda job_id: original)
    with pytest.raises(service.WorkerIngressError, match="IDEMPOTENCY_CONFLICT"):
        service._assert_idempotent_request_binding(changed, request_key="same-key")


def test_non_sql_request_fingerprints_remain_byte_compatible():
    job = {"mode": "MUTATION", "actions": [{"type": "write_file", "path": "backend/tests/a.py"}]}
    basis = {key: job.get(key) for key in service._IDEMPOTENCY_COMPARE_FIELDS}
    previous = hashlib.sha256(json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    assert service._canonical_request_fingerprint(job) == previous


def test_submit_publishes_once_and_exact_retry_returns_existing(env, monkeypatch):
    published = []

    def publish(job):
        published.append(copy.deepcopy(job))
        return {"status": "SUBMITTED", "job_id": job["job_id"], "production_touched": False}

    monkeypatch.setattr(service, "_submit_through_canonical_publisher", publish)
    monkeypatch.setattr(service, "_find_existing_job_state", lambda job_id: "PENDING" if published else None)
    monkeypatch.setattr(service, "_read_existing_request_job", lambda job_id: published[0] if published else None)
    first = service.submit_objective(_request(env), current_user=env["actor"])
    second = service.submit_objective(_request(env), current_user=env["actor"])
    assert first["status"] == "SUBMITTED"
    assert second["status"] == "EXISTS" and second["duplicate_prevented"] is True
    assert len(published) == 1


@pytest.mark.parametrize("change", ["request_key", "no_request_key", "objective", "authorization_alias"])
def test_one_signed_grant_never_publishes_a_second_job(env, monkeypatch, change):
    published = []

    def publish(job):
        published.append(copy.deepcopy(job))
        return {"status": "SUBMITTED", "job_id": job["job_id"], "production_touched": False}

    monkeypatch.setattr(service, "_submit_through_canonical_publisher", publish)
    monkeypatch.setattr(service, "_find_existing_job_state", lambda job_id: "PENDING" if published else None)
    monkeypatch.setattr(service, "_read_existing_request_job", lambda job_id: published[0] if published else None)
    request = _request(env)
    first = service.submit_objective(request, current_user=env["actor"])
    changed = copy.deepcopy(request)
    if change == "request_key":
        changed["request_key"] = "another-key-for-the-same-sql-grant"
    elif change == "no_request_key":
        changed.pop("request_key")
    elif change == "objective":
        changed["objective"] = "Otra descripcion para intentar reutilizar la misma autorizacion SQL."
    else:
        changed["constraints"]["authorization_ref"] = env["request"]["constraints"]["gate_id"]
    rebuilt = service.build_semantic_job(changed, current_user=env["actor"])
    assert rebuilt["job_id"] == first["job_id"]
    try:
        repeated = service.submit_objective(changed, current_user=env["actor"])
    except service.WorkerIngressError as exc:
        assert str(exc) == "IDEMPOTENCY_CONFLICT"
    else:
        assert repeated["status"] == "EXISTS"
        assert repeated["job_id"] == first["job_id"]
    assert len(published) == 1


def test_revocation_after_preflight_is_rechecked_before_publisher(env, monkeypatch):
    original = service._check_unpublished_draft_idempotency
    calls = 0

    def inspect_draft(job):
        nonlocal calls
        calls += 1
        if calls == 2:
            _revoke(env)
        return original(job)

    monkeypatch.setattr(service, "_check_unpublished_draft_idempotency", inspect_draft)
    with pytest.raises(service.WorkerIngressError, match="SQL_MIGRATION_AUTHORIZATION_DENIED"):
        service.submit_objective(_request(env), current_user=env["actor"])
    assert calls == 2
