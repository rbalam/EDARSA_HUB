"""Offline migration contract tests; never connect to a database."""
from pathlib import Path
import re

MIGRATIONS = Path(__file__).resolve().parents[1] / "database" / "migrations"
FORWARD = (MIGRATIONS / "20261027_001_finanzas_cxp_payment_idempotency_guard.sql").read_text(encoding="utf-8")
ROLLBACK = (MIGRATIONS / "20261027_001_finanzas_cxp_payment_idempotency_guard_rollback.sql").read_text(encoding="utf-8")


def test_scope_atomicity_and_no_business_dml():
    for sql in (FORWARD, ROLLBACK):
        upper = sql.upper()
        for required in (
            "DB_NAME() <> N'EDARSAHUB'",
            "SET XACT_ABORT ON",
            "IF @@TRANCOUNT <> 0",
            "BEGIN TRANSACTION",
            "COMMIT TRANSACTION",
            "IF XACT_STATE() <> 0 ROLLBACK TRANSACTION",
            "BEGIN CATCH",
            "THROW;",
            "IF @ARTIFACTS NOT IN (0,4)",
        ):
            assert required in upper
        assert not re.search(r"(?im)^\s*(INSERT\s+INTO|UPDATE\s+DBO\.|DELETE\s+FROM|MERGE\s|TRUNCATE\s|DROP\s+TABLE|CREATE\s+TABLE|USE\s)", sql)
        assert "OPENROWSET" not in upper and "OPENQUERY" not in upper


def test_forward_protects_queue_and_payment_provenance():
    assert "IF @artifacts = 0" in FORWARD
    assert "HAVING COUNT_BIG(*)>1" in FORWARD
    assert "WITH (TABLOCKX,HOLDLOCK)" in FORWARD
    assert "CREATE UNIQUE INDEX UX_Finanzas_CxP_Queue_Decision_Activo" in FORWARD
    assert "ON dbo.Finanzas_CxP_PagosOrigenQueue(DecisionPagoID)" in FORWARD
    assert "WHERE Activo = 1;" in FORWARD
    assert "ADD PagoOrigenQueueID BIGINT NULL;" in FORWARD
    assert "WITH CHECK" in FORWARD
    assert "FOREIGN KEY (PagoOrigenQueueID)" in FORWARD
    assert "REFERENCES dbo.Finanzas_CxP_PagosOrigenQueue(PagoOrigenQueueID)" in FORWARD
    assert "CREATE UNIQUE INDEX UX_Finanzas_Pagos_PagoOrigenQueueID" in FORWARD
    assert "WHERE PagoOrigenQueueID IS NOT NULL;" in FORWARD


def test_reexecution_and_rollback_reject_incompatible_artifacts():
    for sql in (FORWARD, ROLLBACK):
        for required in (
            "sys.index_columns",
            "i.is_unique=1",
            "i.has_filter=1",
            "i.is_disabled=0",
            "i.ignore_dup_key=0",
            "N'ACTIVO=1'",
            "N'PAGOORIGENQUEUEIDISNOTNULL'",
            "f.is_not_trusted=0",
            "f.delete_referential_action=0",
            "f.update_referential_action=0",
            "sys.foreign_key_columns",
        ):
            assert required in sql
    assert "IF @artifacts = 4" in ROLLBACK
    guard = ROLLBACK.index("THROW 51110")
    assert ROLLBACK.index("WITH (TABLOCKX,HOLDLOCK)") < guard
    assert ROLLBACK.index("WHERE PagoOrigenQueueID IS NOT NULL", ROLLBACK.index("WITH (TABLOCKX,HOLDLOCK)")) < guard
    for ddl in (
        "DROP INDEX UX_Finanzas_Pagos_PagoOrigenQueueID",
        "DROP CONSTRAINT FK_Finanzas_Pagos_PagoOrigenQueue",
        "DROP COLUMN PagoOrigenQueueID",
        "DROP INDEX UX_Finanzas_CxP_Queue_Decision_Activo",
    ):
        assert guard < ROLLBACK.index(ddl)
