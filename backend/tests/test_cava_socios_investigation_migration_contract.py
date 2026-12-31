"""Offline migration artifact contract. No SQL connection or DDL execution."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIG = ROOT / "backend/database/migrations/20261129_001_cava_socios_physical_discrepancy_cases.sql"
ROLL = ROOT / "backend/database/migrations/20261129_001_cava_socios_physical_discrepancy_cases_rollback.sql"
AUDIT = "CavaSocios_AuditoriaCiega"
LINK = "CavaSocios_InvestigacionVinculos"


def test_governance_and_collision_guard_before_ddl():
    sql = MIG.read_text(encoding="utf-8")
    assert "DB_NAME() <> N'EDARSAHUB'" in sql
    assert "CAVA_METADATA_VISIBILITY_REQUIRED" in sql
    assert "CAVA_SIMILAR_OBJECT_REQUIRES_REVIEW" in sql
    assert sql.index("INSERT INTO dbo.Sistema_Gobierno_Tablas") < sql.index("CREATE TABLE")
    assert set(re.findall(r"CREATE TABLE dbo\.(\w+)", sql)) == {AUDIT, LINK}
    assert not re.search(r"\b(?:ALTER TABLE|GRANT|DENY|REVOKE|DROP TABLE)\b", sql)
    assert "SET XACT_ABORT ON;" in sql and "ROLLBACK TRANSACTION;" in sql
    assert "SYSUTCDATETIME()" in sql


def test_canonical_context_and_idempotent_links():
    sql = MIG.read_text(encoding="utf-8")
    assert "UNIQUE(UnidadNegocioID,ClaveSolicitudHash)" in sql
    assert "UNIQUE(AuditoriaID,BotellaID)" in sql
    assert "UNIQUE(IdempotenciaAmbito)" in sql
    assert "PRIMARY KEY(ExpedienteID)" in sql
    assert "FOREIGN KEY(AuditoriaID,EmpresaID,UnidadNegocioID,SucursalID)" in sql
    assert "REFERENCES dbo.COA_Expedientes(ExpedienteID)" in sql
    assert "REFERENCES dbo.CavaSocios_Botellas(BotellaID)" in sql
    assert "REFERENCES dbo.CavaSocios_Socios(SocioID)" in sql
    assert "EmpresaID int NOT NULL" in sql
    assert "UnidadNegocioID uniqueidentifier NOT NULL" in sql
    assert "ISJSON(SnapshotJson)=1" in sql
    assert "ISJSON(EvidenciasJson)=1" in sql
    assert "SnapshotSHA256" in sql and "CadenaEvidenciaSHA256" in sql


def test_rollback_only_empty_owned_tables_in_reverse_order():
    sql = ROLL.read_text(encoding="utf-8")
    assert "CAVA_ROLLBACK_OWNERSHIP_NOT_VERIFIED" in sql
    assert "CAVA_ROLLBACK_REFUSED_NONEMPTY_TABLE" in sql
    assert sql.count("WITH(TABLOCKX,HOLDLOCK)") == 2
    assert sql.index("CAVA_ROLLBACK_REFUSED_NONEMPTY_TABLE") < sql.index("DROP TABLE")
    assert re.findall(r"DROP TABLE dbo\.(\w+)", sql) == [LINK, AUDIT]
    assert "ROLLBACK TRANSACTION;" in sql and "THROW;" in sql
