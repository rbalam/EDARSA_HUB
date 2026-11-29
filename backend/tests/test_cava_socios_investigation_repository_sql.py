"""Hermetic SQL repository guards; never opens a real connection."""
from pathlib import Path

from modules.cava_socios.investigation_repository_sql import (
    SQLInvestigationGuardError, SQLInvestigationRepository,
)


def test_absent_sql_and_verifiers_fail_closed():
    repository = SQLInvestigationRepository()
    # No caller may bypass trusted opening type or configure a permissive default.
    try:
        repository.create_or_get(None)
    except SQLInvestigationGuardError as exc:
        assert str(exc) == "TRUSTED_OPENING_REQUIRED"
    else:
        raise AssertionError("Fail-closed guard not enforced")
    assert repository._factory is None
    assert repository._scope is None
    assert repository._evidence is None


def test_fixed_parameterized_sql_and_atomic_triplet():
    source = Path(__file__).resolve().parents[1] / (
        "modules/cava_socios/investigation_repository_sql.py"
    )
    code = source.read_text(encoding="utf-8")
    assert "SET XACT_ABORT ON" in code
    assert "SERIALIZABLE" in code
    assert "ATOMIC_TRANSACTION_REQUIRED" in code
    assert "CANONICAL_SQL_AND_RBAC_NOT_BOUND" in code
    assert "HuellaAuditoria" in code
    assert "UPDLOCK,HOLDLOCK" in code
    assert "IDEMPOTENCY_CONTENT_CONFLICT" in code
    assert "INSERT INTO dbo.COA_Expedientes" in code
    assert "INSERT INTO dbo.CavaSocios_InvestigacionVinculos" in code
    assert "INSERT INTO dbo.COA_ExpedienteEventos" in code
    assert "conn.commit()" in code and "conn.rollback()" in code
    assert "conn.close()" in code
    assert "CavaSocios_Movimientos" not in code
    assert "pyodbc.connect" not in code and "pymssql.connect" not in code


def test_no_live_connection_and_no_inventory_mutation():
    source = Path(__file__).resolve().parents[1] / (
        "modules/cava_socios/investigation_repository_sql.py"
    )
    code = source.read_text(encoding="utf-8")
    assert "CREATE TABLE" not in code
    assert "ALTER TABLE" not in code
    assert "UPDATE dbo.CavaSocios_Botellas" not in code
    assert "DELETE FROM" not in code
    assert "COMMIT TRANSACTION" not in code
