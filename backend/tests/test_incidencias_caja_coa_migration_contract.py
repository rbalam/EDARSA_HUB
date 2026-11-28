"""Static, offline contract for Cajas Gate12 SQL artifacts. Never executes DDL."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIG = ROOT / "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia.sql"
ROLL = ROOT / "backend/database/migrations/20261128_001_comercial_pos_cajas_coa_idempotencia_rollback.sql"
TABLE = "Comercial_Cajas_ExpedienteIdempotencia"


def test_ddl_is_bounded_to_edarsahub_and_governance():
    sql = MIG.read_text(encoding="utf-8")
    assert "DB_NAME() <> N'EDARSAHUB'" in sql
    assert "INSERT INTO dbo.Sistema_Gobierno_Tablas" in sql
    assert sql.index("INSERT INTO dbo.Sistema_Gobierno_Tablas") < sql.index("CREATE TABLE dbo." + TABLE)
    assert "OBJECT_ID(N'dbo.COA_Expedientes', N'U')" in sql
    assert "CAJAS_SIMILAR_OBJECT_REQUIRES_REVIEW" in sql
    assert "SET XACT_ABORT ON;" in sql
    assert "BEGIN TRANSACTION;" in sql and "COMMIT TRANSACTION;" in sql
    assert "ROLLBACK TRANSACTION;" in sql and "THROW;" in sql


def test_unique_idempotence_and_canonical_references():
    sql = MIG.read_text(encoding="utf-8")
    assert "UQ_Comercial_Cajas_ExpIdemp_Ambito UNIQUE (IdempotenciaAmbito)" in sql
    assert "UQ_Comercial_Cajas_ExpIdemp_Expediente UNIQUE (ExpedienteID)" in sql
    assert "HuellaSolicitud char(64) NOT NULL" in sql
    assert "REFERENCES dbo.COA_Expedientes(ExpedienteID)" in sql
    for name in ("EmpresaID int", "UnidadNegocioID uniqueidentifier", "SucursalID nvarchar",
                 "SistemaOrigen nvarchar", "ServerID nvarchar", "UsuarioID int"):
        assert name in sql
    assert "GETDATE()" not in sql
    assert "SYSUTCDATETIME()" in sql
    assert "CREATE TABLE dbo.COA_Expedientes" not in sql


def test_rollback_fails_closed_and_refuses_data_loss():
    sql = ROLL.read_text(encoding="utf-8")
    assert "DB_NAME() <> N'EDARSAHUB'" in sql
    assert "CAJAS_ROLLBACK_OWNERSHIP_NOT_VERIFIED" in sql
    assert "WITH (TABLOCKX, HOLDLOCK)" in sql
    assert "CAJAS_ROLLBACK_REFUSED_NONEMPTY_TABLE" in sql
    assert sql.index("CAJAS_ROLLBACK_REFUSED_NONEMPTY_TABLE") < sql.index("DROP TABLE dbo." + TABLE)
    assert "ROLLBACK TRANSACTION;" in sql and "THROW;" in sql
    assert "DELETE FROM dbo.Sistema_Gobierno_Tablas" in sql
