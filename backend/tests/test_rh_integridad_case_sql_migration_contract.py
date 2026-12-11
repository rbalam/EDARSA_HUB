"""Hermetic RH case-access schema contract checks. No SQL connections."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]
UP = (ROOT / "backend/database/migrations/20261128_002_rh_integridad_case_access.sql").read_text(encoding="utf-8")
DOWN = (ROOT / "backend/database/migrations/20261128_002_rh_integridad_case_access_rollback.sql").read_text(encoding="utf-8")
NAMES = ("RH_Integridad_Casos", "RH_Integridad_CasoAsignaciones",
         "RH_Integridad_CasoConflictos", "RH_Integridad_CasoRevocaciones",
         "RH_Integridad_CasoAccesoAuditoria")


def _code(sql):
    return "\n".join(line.split("--", 1)[0] for line in sql.splitlines())


def test_no_operational_sql_or_general_coa_mutation():
    for sql in (UP, DOWN):
        code = _code(sql).upper()
        assert "SET XACT_ABORT ON" in code
        assert "BEGIN TRANSACTION" in code
        assert "ROLLBACK TRANSACTION" in code
        assert "THROW;" in code
        assert not re.search(r"\b(?:GRANT|REVOKE|DENY|TRUNCATE|DELETE)\b", code)
        assert not re.search(r"\b(?:CREATE|ALTER|DROP)\s+TABLE\s+DBO\.COA_", code)
        assert "XP_CMDSHELL" not in code


def test_only_five_domain_tables_and_reversible_order():
    for name in NAMES:
        assert UP.count("CREATE TABLE dbo." + name + "(") == 1
        assert "DROP TABLE dbo." + name + ";" in DOWN
    assert UP.count("CREATE TABLE dbo.") == 5
    assert DOWN.count("DROP TABLE dbo.") == 5
    assert DOWN.index("DROP TABLE dbo.RH_Integridad_CasoAccesoAuditoria") < DOWN.index("DROP TABLE dbo.RH_Integridad_Casos")


def test_fk_types_reuse_canonical_authorities():
    assert "ExpedienteID bigint NOT NULL" in UP
    assert "UsuarioID int NOT NULL" in UP
    assert "REFERENCES dbo.COA_Expedientes(ExpedienteID)" in UP
    assert "REFERENCES dbo.Usuario_Catalogo(UsuarioID)" in UP
    assert "UQ_RH_Integridad_Casos_Expediente" in UP
    assert "UQ_RH_Integridad_CasoAsignaciones_CasoUsuario" in UP


def test_fail_closed_defaults_and_case_gate():
    assert "Confidencial bit NOT NULL" in UP
    assert "Activo bit NOT NULL" in UP
    assert "DEFAULT(0)" in UP
    assert "AsignacionActiva bit NOT NULL" in UP
    assert "Verificado bit NOT NULL" in UP
    assert "TieneConflicto bit NOT NULL" in UP
    assert "DEFAULT(1)" in UP
    assert "RH_INTEGRIDAD_EXISTING_SCHEMA_REQUIRES_INDEPENDENT_RECONCILIATION" in UP
    assert "RH_INTEGRIDAD_ROLLBACK_DATA_PRESENT" in DOWN
    assert re.search(r"\b(?:IF|OR)\s+EXISTS\s*\(SELECT 1 FROM dbo\.RH_Integridad_Casos\)", DOWN, re.I)
    assert "Permitido bit NOT NULL" in UP


def test_no_confidential_narratives_in_shared_tables():
    for phrase in ("Testimonio", "Denunciante", "Narrativa"):
        assert phrase not in UP
    assert "FechaUTC datetime2(3)" in UP

def test_no_parallel_public_uuid():
    assert "PublicUUID uniqueidentifier NOT NULL" not in UP
    assert "UQ_RH_Integridad_Casos_PublicUUID" not in UP
    assert "REFERENCES dbo.COA_Expedientes(ExpedienteID)" in UP


def test_future_cross_table_conflict_control_not_falsely_claimed():
    assert "Cross-table COI reviewer independence requires the future trusted SQL case owner." in UP


def test_fail_closed_rollback_schema_and_foreign_keys():
    assert "RH_INTEGRIDAD_ROLLBACK_SCHEMA_NOT_VERIFIED" in DOWN
    assert "RH_INTEGRIDAD_ROLLBACK_EXTERNAL_DEPENDENCY" in DOWN
    assert "RH_INTEGRIDAD_ROLLBACK_DATA_PRESENT" in DOWN
    assert "sys.foreign_keys" in DOWN and "sys.key_constraints" in DOWN
