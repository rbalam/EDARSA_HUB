"""RH Asistencia Gate 3A: static contract checks. Never execute SQL."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "database" / "migrations"
FWD = ROOT / "20261207_001_rh_asistencia_validar_rbac_g3a.sql"
RB = ROOT / "20261207_001_rh_asistencia_validar_rbac_g3a_rollback.sql"
MARKER = "RH_ASISTENCIA_VALIDAR_G3A_R1"

def test_forward_migration_is_bounded_atomic_and_idempotent():
    sql = FWD.read_text(encoding="utf-8")
    assert "('SUPERADMIN'), ('DIRECCION')" in sql
    assert "'GERENCIA'" not in sql and "'GERENTE_OPS'" not in sql
    assert "'ADMIN'" not in sql and "'OPERADOR'" not in sql
    assert "recursos_humanos" in sql and "'VALIDAR'" in sql
    assert "dbo.Usuario_PermisosRolModulo" in sql
    assert "WITH (UPDLOCK, HOLDLOCK)" in sql and "NOT EXISTS" in sql
    assert "BEGIN TRANSACTION;" in sql and "ROLLBACK TRANSACTION;" in sql
    assert "RestriccionSucursal" in sql and "THROW" in sql
    assert "ISNULL(p.CreatedBy, '')" in sql
    assert MARKER in sql
    assert "CREATE TABLE" not in sql and "DROP TABLE" not in sql
    assert "BEGIN TRY" in sql and "BEGIN CATCH" in sql

def test_rollback_respects_original_owner_and_external_modifications():
    sql = RB.read_text(encoding="utf-8")
    assert MARKER in sql and "p.CreatedBy = " in sql
    assert "p.ModifiedBy IS NULL" in sql
    assert "p.FechaModificacion IS NULL" in sql
    assert "r.CodigoRol IN ('SUPERADMIN','DIRECCION')" in sql
    assert "LOWER(m.CodigoModulo) = 'recursos_humanos'" in sql
    assert "UPPER(a.CodigoAccion) = 'VALIDAR'" in sql
    assert "BEGIN TRANSACTION;" in sql and "ROLLBACK TRANSACTION;" in sql
    assert "THROW" in sql
    assert "TRUNCATE" not in sql and "DROP TABLE" not in sql
