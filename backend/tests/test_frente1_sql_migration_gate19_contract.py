import hashlib
from pathlib import Path

from tools.mirror_sync import worker_lifecycle_recovery as lifecycle
from backend.tools import edarsahub_sql_runner as runner

ROOT = Path(__file__).resolve().parents[2]
MIG_REL = "backend/database/migrations/20261204_001_frente1_rbac_centro_control_superadmin_catalogos.sql"
RB_REL = "backend/database/migrations/20261204_001_frente1_rbac_centro_control_superadmin_catalogos_rollback.sql"


def test_frente1_migration_and_rollback_pass_runner_safety_and_schema_contracts(monkeypatch):
    mig_sql = (ROOT / MIG_REL).read_text(encoding="utf-8")
    rb_sql = (ROOT / RB_REL).read_text(encoding="utf-8")

    # Runner safety check (dry-run + migrate with flag)
    runner.validate_sql_safety(mig_sql, "dry-run")
    runner.validate_sql_safety(rb_sql, "dry-run")
    monkeypatch.setenv("EDARSAHUB_ALLOW_MIGRATIONS", "true")
    runner.validate_sql_safety(mig_sql, "migrate")
    runner.validate_sql_safety(rb_sql, "migrate")

    # Schema accuracy: real columns FechaAlta + CreatedBy (never nonexistent FechaCreacion)
    assert "FechaCreacion" not in mig_sql
    assert "FechaAlta" in mig_sql
    assert "FRENTE1_SQL_MIGRATION" in mig_sql

    # Transactional + idempotency + no duplicate Global_Cat_Empresas + admin-sql scope guard
    assert "SET XACT_ABORT ON" in mig_sql
    assert "BEGIN TRY" in mig_sql and "BEGIN CATCH" in mig_sql
    assert "prm_sa.ModifiedBy = 'admin-sql'" in mig_sql
    assert "CREATE TABLE dbo.Global_Cat_Empresas" not in mig_sql
    assert "CREATE TABLE Global_Cat_Empresas" not in mig_sql
    assert "REFERENCES dbo.Sistema_Empresas(EmpresaID)" in mig_sql
    assert "WHERE NOT EXISTS" in mig_sql

    # Rollback is transactional, non-destructive (no DROP TABLE), and symmetric
    assert "BEGIN TRY" in rb_sql and "BEGIN CATCH" in rb_sql
    rb_non_comment = "\n".join(
        line for line in rb_sql.splitlines() if not line.lstrip().startswith("--")
    )
    assert "DROP TABLE" not in rb_non_comment.upper()
    assert "TRUNCATE TABLE" not in rb_non_comment.upper()
    assert "FRENTE1_SQL_MIGRATION" in rb_sql


def test_frente1_migration_scope_passes_gate19_normalization_and_ownership():
    mig_sha = hashlib.sha256((ROOT / MIG_REL).read_bytes()).hexdigest()
    rb_sha = hashlib.sha256((ROOT / RB_REL).read_bytes()).hexdigest()

    scope = {
        "environment": "Development",
        "writer_policy": "DEDICATED_ONLY",
        "migration_path": MIG_REL,
        "migration_sha256": mig_sha,
        "rollback_path": RB_REL,
        "rollback_sha256": rb_sha,
        "preflight_audit_profile": "sql_runtime_principal_permissions_v1",
        "post_audit_profile": "sql_runtime_principal_permissions_v1",
    }
    normalized = lifecycle._normalize_sql_migration_scope(scope)
    assert normalized == scope

    lifecycle._validate_sql_migration_scope_binding(
        normalized,
        allowed_paths=[MIG_REL, RB_REL],
        source_sha256={MIG_REL: mig_sha, RB_REL: rb_sha},
    )
