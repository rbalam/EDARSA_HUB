"""Gate19 dispatcher guards with real signed grants and intercepted external I/O.

The migration process and SQL audit executors are spies, never real connections.
Consent, authorization, expiry, class, scope and file hashes use production code.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "backend", ROOT / "tools" / "mirror_sync"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from tools.mirror_sync import sql_migration_development as migration
from tools.mirror_sync import universal_job_dispatcher as dispatcher
from tools.mirror_sync import worker_lifecycle_recovery as lifecycle
from tools.mirror_sync import readonly_audit_profiles as profiles
from .test_worker_gate19_sql_authorization import (
    materialize_sql_authorization,
    sql_authorization_env,
    sql_revalidate,
)


def _write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")


@pytest.fixture
def dispatch_env(sql_authorization_env, monkeypatch):  # noqa: F811
    env = sql_authorization_env
    materialize_sql_authorization(env)
    repo, qroot = env["repo"], env["qroot"]
    matches = []
    for path in (qroot / "maintenance" / "authorizations").glob("*.json"):
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("schema") == lifecycle.SCHEMA_GATE_AUTHORIZATION:
            matches.append((path, doc))
    assert len(matches) == 1
    auth_path, doc = matches[0]
    scope = doc["sql_migration_scope"]
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    verified = sql_revalidate(env, expected_base_head_sha=head)
    assert verified["authorized"] is True, verified
    job = {
        "schema": "edarsahub.worker-job.v2", "job_id": verified["expected_job_id"],
        "objective": "Verify isolated SQL dispatch authorization without executing SQL.",
        "mode": "SQL_MIGRATION_DEVELOPMENT", "production_allowed": False,
        "base_sha": head, "actions": [], "checks": [],
        "authorization_ref": doc["authorization_id"],
        "migration_path": scope["migration_path"],
        "migration_sha256": scope["migration_sha256"],
        "preflight_audit_profile": scope["preflight_audit_profile"],
        "post_audit_profile": scope["post_audit_profile"],
        "confirm_sql_migration": True, "confirm_use_existing_sql_writer": False,
        "requester": {"email": env["actor"]["email"], "project": "EDARSAHUB"},
        "scheduling": {"project_id": "EDARSAHUB", "bounded_context": doc["scope"]["domains"][0]},
    }
    for name, path in {
        "ROOT": repo, "STATE": qroot, "PENDING": qroot / "pending",
        "PROCESSING": qroot / "processing", "DONE": qroot / "done",
        "REJECTED": qroot / "rejected", "RESULTS": qroot / "results",
        "RUNTIME": qroot / "runtime",
    }.items():
        monkeypatch.setattr(dispatcher, name, path)
        path.mkdir(parents=True, exist_ok=True)
    # Only the child-process boundary is exercised; this sentinel cannot run SQL.
    helper = repo / "tools" / "mirror_sync" / "sql_migration_development.py"
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text("raise AssertionError('SQL executor must be intercepted')\n", encoding="utf-8")
    monkeypatch.setattr(dispatcher, "requires_writer_lock", lambda _mode: False)
    monkeypatch.setattr(dispatcher, "reclaim_stale_slot", lambda *a, **k: {})
    monkeypatch.setattr(dispatcher, "LOCK_FILE", qroot / "runtime" / "slots.lock")
    monkeypatch.setattr(
        dispatcher,
        "create_slot",
        lambda *a, **k: {"slot_id": "gate19-fixture-slot", "owner_job_id": job["job_id"]},
    )
    monkeypatch.setattr(dispatcher, "_owned_slot", lambda _claim: True)
    for name in ("update_slot_state", "release_slot"):
        monkeypatch.setattr(dispatcher, name, lambda *a, **k: None)
    monkeypatch.setattr(dispatcher, "load_backend_runtime_env", lambda: {})

    def local_git(*args, **kwargs):
        if args[0] == "fetch":
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[0] == "rev-parse":
            return subprocess.CompletedProcess(args, 0, head + "\n", "")
        raise AssertionError(f"Unexpected dispatcher Git operation: {args[0]}")

    monkeypatch.setattr(dispatcher, "git", local_git)
    audit_calls, migration_calls = [], []
    before_execute = {"callback": None}

    def audit_spy(_root, check, **kwargs):
        audit_calls.append(check)
        callback = before_execute.pop("callback", None)
        if callback is not None:
            callback()
        return {"type": "sql_readonly_audit", "status": "PASS"}

    def migration_spy(command, **kwargs):
        assert Path(command[1]).name == "sql_migration_development.py"
        assert "--allow-canonical-sql-writer" not in command
        migration_calls.append(command)
        return subprocess.CompletedProcess(command, 0, json.dumps({"status": "PASS", "credential_source": "dedicated"}), "")

    monkeypatch.setattr(dispatcher, "run_check", audit_spy)
    monkeypatch.setattr(dispatcher, "run", migration_spy)
    return {"repo": repo, "qroot": qroot, "job": job, "auth_path": auth_path,
            "scope": scope, "audit_calls": audit_calls, "migration_calls": migration_calls,
            "before_execute": before_execute}


def _dispatch(env):
    pending = env["qroot"] / "pending" / (env["job"]["job_id"] + ".json")
    _write_json(pending, {"job": env["job"]})
    dispatcher.process_one(pending)
    return json.loads((env["qroot"] / "results" / pending.name).read_text(encoding="utf-8"))


def _change_grant(env, **changes):
    doc = json.loads(env["auth_path"].read_text(encoding="utf-8"))
    doc.update(changes)
    _write_json(env["auth_path"], doc)


@pytest.mark.parametrize("failure", [
    "missing_ref", "unknown_ref", "revoked", "expired", "migration_hash",
    "profile", "code_class", "administrative_class", "rollback_hash",
])
def test_native_sql_denial_never_reaches_audit_or_migration(dispatch_env, failure):
    env = dispatch_env
    if failure == "missing_ref":
        env["job"].pop("authorization_ref")
    elif failure == "unknown_ref":
        env["job"]["authorization_ref"] = "GO-UNKNOWN-SQL-GRANT"
    elif failure == "revoked":
        _change_grant(env, revoked=True)
    elif failure == "expired":
        _change_grant(env, expires_at_utc=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    elif failure == "migration_hash":
        env["job"]["migration_sha256"] = "f" * 64
    elif failure == "profile":
        env["job"]["preflight_audit_profile"] = next(
            p for p in sorted(profiles._ALLOWED) if p != env["job"]["preflight_audit_profile"])
    elif failure in {"code_class", "administrative_class"}:
        changed_class = "DEVELOPMENT_MUTATION" if failure == "code_class" else "ADMINISTRATIVE_MUTATION"
        _change_grant(env, authorization_class=changed_class, authorization_classes=[changed_class])
    elif failure == "rollback_hash":
        rollback = env["repo"] / env["scope"]["rollback_path"]
        rollback.write_text(rollback.read_text(encoding="utf-8") + "\n-- changed fixture\n", encoding="utf-8")
    result = _dispatch(env)
    assert result["quality_gate"] == "FAIL"
    assert result["certification"] == "NOT_CERTIFIED"
    assert env["audit_calls"] == []
    assert env["migration_calls"] == []
    assert any("SQL_MIGRATION_AUTHORIZATION" in reason for reason in result["blockers"])


@pytest.mark.parametrize("value", [True, 1, "false", None, "missing"])
def test_native_sql_forbids_canonical_writer_fallback(dispatch_env, value):
    env = dispatch_env
    if value == "missing":
        env["job"].pop("confirm_use_existing_sql_writer")
    else:
        env["job"]["confirm_use_existing_sql_writer"] = value
    result = _dispatch(env)
    assert result["quality_gate"] == "FAIL"
    assert env["audit_calls"] == [] and env["migration_calls"] == []
    assert any("SQL_MIGRATION_CANONICAL_WRITER_FORBIDDEN" in reason for reason in result["blockers"])


@pytest.mark.parametrize("change", ["job_id", "missing_email", "different_email"])
def test_native_sql_binds_canonical_job_and_actor_before_audit(dispatch_env, change):
    env = dispatch_env
    if change == "job_id":
        env["job"]["job_id"] = "GATE19-ALTERNATE-SQL-JOB"
        expected = "SQL_MIGRATION_AUTHORIZATION_JOB_ID_MISMATCH"
    else:
        if change == "missing_email":
            env["job"]["requester"].pop("email")
        else:
            env["job"]["requester"]["email"] = "other-admin@example.test"
        expected = "SQL_MIGRATION_AUTHORIZATION_IDENTITY_MISMATCH"
    result = _dispatch(env)
    assert result["quality_gate"] == "FAIL"
    assert env["audit_calls"] == [] and env["migration_calls"] == []
    assert any(expected in reason for reason in result["blockers"])


@pytest.mark.parametrize("field", ["job_id", "requester"])
def test_native_sql_rechecks_job_binding_after_preaudit(dispatch_env, monkeypatch, field):
    env = dispatch_env
    revalidate = dispatcher._revalidate_sql_migration_authorization
    captured = {}

    def capture_verified_job(job, **kwargs):
        verified = revalidate(job, **kwargs)
        if kwargs["stage"] == "before_preflight":
            captured["job"] = job
        return verified

    monkeypatch.setattr(dispatcher, "_revalidate_sql_migration_authorization", capture_verified_job)
    replacement = "GATE19-SECOND-SQL-JOB" if field == "job_id" else {"email": "other-admin@example.test"}
    env["before_execute"]["callback"] = lambda: captured["job"].__setitem__(field, replacement)
    result = _dispatch(env)
    assert env["audit_calls"] and env["migration_calls"] == []
    assert result["quality_gate"] == "FAIL"
    assert any("MISMATCH:before_execute" in reason for reason in result["blockers"])


@pytest.mark.parametrize("change", ["revoked", "rollback_source"])
def test_native_sql_rechecks_real_grant_after_preaudit(dispatch_env, change):
    env = dispatch_env
    if change == "revoked":
        env["before_execute"]["callback"] = lambda: _change_grant(env, revoked=True)
    else:
        def change_rollback():
            path = env["repo"] / env["scope"]["rollback_path"]
            path.write_text(path.read_text(encoding="utf-8") + "\n-- changed after audit\n", encoding="utf-8")
        env["before_execute"]["callback"] = change_rollback
    result = _dispatch(env)
    assert env["audit_calls"]
    assert env["migration_calls"] == []
    assert result["quality_gate"] == "FAIL"
    assert any("before_execute" in reason for reason in result["blockers"])


def test_native_sql_records_two_validations_and_only_calls_intercepted_executor(dispatch_env):
    env = dispatch_env
    result = _dispatch(env)
    assert result["quality_gate"] == "PASS"
    assert len(env["migration_calls"]) == 1
    assert result["use_existing_sql_writer"] is False
    assert set(result["sql_migration_authorization"]) == {"before_preflight", "before_execute"}
    for checked in result["sql_migration_authorization"].values():
        assert checked["authorized"] is True
        assert checked["sql_migration_scope"]["rollback_sha256"] == env["scope"]["rollback_sha256"]


def _dedicated_env(**overrides):
    return {
        "EDARSAHUB_SQL_HOST": "offline-dev-fixture.invalid",
        "EDARSAHUB_SQL_DATABASE": migration.EXPECTED_DATABASE,
        "EDARSAHUB_MIGRATION_USER": "gate19-fixture-writer",
        "EDARSAHUB_MIGRATION_EXPECTED_USER": "gate19-fixture-writer",
        "EDARSAHUB_MIGRATION_PASSWORD": "not-a-live-credential",
        "EDARSAHUB_PRODUCTION_SQL_HOST": "offline-prod-fixture.invalid",
        "EDARSAHUB_PRODUCTION_SQL_DATABASE": migration.EXPECTED_DATABASE,
        "EDARSAHUB_MIGRATION_ISOLATION_EVIDENCE_REF": "OFFLINE-FIXTURE-ISOLATION-ATTESTATION",
        **overrides,
    }


@pytest.mark.parametrize("database", ["master", "OtherDB", "edarsahub"])
def test_migration_helper_requires_canonical_database_without_connecting(database):
    with pytest.raises(migration.MigrationContractError, match="MIGRATION_DATABASE_NOT_CANONICAL"):
        migration.build_child_env(_dedicated_env(EDARSAHUB_SQL_DATABASE=database))


def test_migration_helper_preserves_dedicated_identity_and_source_environment():
    source = _dedicated_env()
    before = dict(source)
    child = migration.build_child_env(source)
    assert source == before
    assert child["EDARSAHUB_SQL_DATABASE"] == migration.EXPECTED_DATABASE
    assert child["EDARSAHUB_MIGRATION_CREDENTIAL_SOURCE"] == "dedicated"
    assert child["EDARSAHUB_SQL_USER"] == source["EDARSAHUB_MIGRATION_USER"]
    with pytest.raises(migration.MigrationContractError, match="HRLECTURA_CANNOT_BE_MIGRATION_WRITER"):
        migration.build_child_env(_dedicated_env(EDARSAHUB_MIGRATION_USER="HRLectura"))


def test_migration_helper_rejects_shared_production_target_and_missing_guards():
    with pytest.raises(migration.MigrationContractError, match="MIGRATION_SHARED_PRODUCTION_TARGET_FORBIDDEN"):
        migration.build_child_env(
            _dedicated_env(EDARSAHUB_PRODUCTION_SQL_HOST="offline-dev-fixture.invalid")
        )
    with pytest.raises(migration.MigrationContractError, match="MIGRATION_EXPECTED_USER_REQUIRED"):
        migration.build_child_env(_dedicated_env(EDARSAHUB_MIGRATION_EXPECTED_USER=""))
    with pytest.raises(migration.MigrationContractError, match="MIGRATION_PRODUCTION_ENDPOINT_REFERENCE_REQUIRED"):
        migration.build_child_env(_dedicated_env(EDARSAHUB_PRODUCTION_SQL_HOST=""))
    with pytest.raises(migration.MigrationContractError, match="MIGRATION_ISOLATION_EVIDENCE_REQUIRED"):
        migration.build_child_env(_dedicated_env(EDARSAHUB_MIGRATION_ISOLATION_EVIDENCE_REF=""))
