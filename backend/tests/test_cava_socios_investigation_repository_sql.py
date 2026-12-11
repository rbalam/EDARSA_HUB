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


# Behavioral DB-API contract tests complement the existing static checks.
from dataclasses import replace
from uuid import UUID

import pytest

from core.connections.edarsahub_writer_connection import (
    EXPECTED_DATABASE, EXPECTED_LOGIN, EXPECTED_USER, SQLWriterIdentity,
)
from modules.cava_socios.blind_audit import BlindAuditStatus
from modules.cava_socios.investigation_application import InvestigationOpening
from modules.cava_socios.investigation_scope import InvestigationScope
from modules.cava_socios.physical_discrepancy_rules import DiscrepancyState

_UNIT = UUID("11111111-1111-4111-8111-111111111111")
_AUDIT = UUID("22222222-2222-4222-8222-222222222222")
_BOTTLE = UUID("33333333-3333-4333-8333-333333333333")
_SOCIO = UUID("44444444-4444-4444-8444-444444444444")
_PUBLIC = UUID("55555555-5555-4555-8555-555555555555")
_WRITER = SQLWriterIdentity(EXPECTED_DATABASE, EXPECTED_LOGIN, EXPECTED_USER)


def _opening():
    return InvestigationOpening(
        scope=InvestigationScope(1, _UNIT, 2, 3), audit_id=_AUDIT,
        bottle_id=_BOTTLE, socio_id=_SOCIO, status=BlindAuditStatus.MISSING,
        expected_quantity=1, observed_quantity=0, expected_level_pct="80",
        observed_level_pct=None, observation_id=None, reason="missing",
        audit_fingerprint="a" * 64, evidence_ids=("evidence-1",),
        evidence_chain_head="b" * 64, idempotency_scope="c" * 64,
        request_fingerprint="d" * 64,
    )


class _Cursor:
    def __init__(self, conn):
        self.conn = conn
        self.row = None
        self.closed = False

    def execute(self, statement, params=()):
        sql = " ".join(statement.split())
        assert self.conn.manual_commit
        assert "?" not in sql and sql.count("%s") == len(params)
        self.conn.log.append(sql)
        self.row = None
        if sql.startswith("SET XACT_ABORT"):
            return
        if sql == "SELECT DB_NAME()":
            self.row = ("EDARSAHUB",)
        elif sql.startswith("SELECT HuellaAuditoria"):
            self.row = (self.conn.opening.audit_fingerprint,)
        elif sql.startswith("SELECT BotellaID"):
            self.row = (str(_BOTTLE),)
        elif sql.startswith("SELECT v.ExpedienteID"):
            self.row = self.conn.existing
        elif sql.startswith("INSERT INTO dbo.COA_Expedientes"):
            assert self.conn.guards == ["scope", "evidence"]
            self.row = (7, str(_PUBLIC))
            self.conn.pending.append("header")
        elif sql.startswith("INSERT INTO dbo.CavaSocios_InvestigacionVinculos"):
            self.conn.pending.append("link")
        elif sql.startswith("INSERT INTO dbo.COA_ExpedienteEventos"):
            if self.conn.fail_event:
                raise RuntimeError("event failure")
            self.conn.pending.append("event")
        else:
            raise AssertionError("Unexpected SQL")

    def fetchone(self):
        return self.row

    def close(self):
        self.closed = True


class _Connection:
    def __init__(self, opening, *, existing=None, fail_event=False, fail_commit=False):
        self.opening = opening
        self.existing = existing
        self.fail_event = fail_event
        self.fail_commit = fail_commit
        self.manual_commit = False
        self.guards = []
        self.pending = []
        self.committed = []
        self.log = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.cur = _Cursor(self)

    def autocommit(self, status):
        assert status is False
        self.manual_commit = True

    def cursor(self):
        return self.cur

    def commit(self):
        if self.fail_commit:
            raise RuntimeError("commit failure")
        self.committed.extend(self.pending)
        self.pending.clear()
        self.commits += 1

    def rollback(self):
        self.pending.clear()
        self.rollbacks += 1

    def close(self):
        self.closed = True


def _repository(opening, *, identity=_WRITER, deny_scope=False, deny_evidence=False, **options):
    conn = _Connection(opening, **options)

    def scope_check(actual_conn, actual_opening):
        assert actual_conn is conn and actual_opening is opening
        assert conn.manual_commit
        conn.guards.append("scope")
        if deny_scope:
            raise PermissionError("scope denied")

    def evidence_check(actual_conn, actual_opening):
        assert actual_conn is conn and actual_opening is opening
        assert conn.manual_commit
        conn.guards.append("evidence")
        if deny_evidence:
            raise PermissionError("evidence denied")

    return SQLInvestigationRepository(
        connection_factory=lambda: (conn, identity),
        verify_scope=scope_check, verify_evidence=evidence_check,
    ), conn


def test_pymssql_contract_atomic_header_link_event():
    opening = _opening()
    repository, conn = _repository(opening)
    result = repository.create_or_get(opening)
    assert result.expediente_id == 7 and result.public_uuid == _PUBLIC
    assert conn.committed == ["header", "link", "event"]
    assert conn.commits == 1 and conn.rollbacks == 0
    assert conn.closed and conn.cur.closed


def test_exact_replay_returns_existing_case_without_writes():
    opening = _opening()
    repository, conn = _repository(opening, existing=(7, opening.request_fingerprint, str(_PUBLIC)))
    result = repository.create_or_get(opening)
    assert result.expediente_id == 7 and result.public_uuid == _PUBLIC
    assert conn.commits == 1 and not conn.committed
    assert not any(sql.startswith("INSERT") for sql in conn.log)


def test_changed_replay_fails_closed():
    opening = _opening()
    repository, conn = _repository(opening, existing=(7, "e" * 64, str(_PUBLIC)))
    with pytest.raises(SQLInvestigationGuardError, match="IDEMPOTENCY_CONTENT_CONFLICT"):
        repository.create_or_get(opening)
    assert conn.rollbacks == 1 and conn.commits == 0 and not conn.committed


@pytest.mark.parametrize("option,message", [
    ("deny_scope", "scope denied"), ("deny_evidence", "evidence denied"),
    ("fail_event", "event failure"), ("fail_commit", "commit failure"),
])
def test_failure_before_commit_rolls_back_entire_triplet(option, message):
    opening = _opening()
    repository, conn = _repository(opening, **{option: True})
    with pytest.raises((RuntimeError, PermissionError), match=message):
        repository.create_or_get(opening)
    assert not conn.pending and not conn.committed
    assert conn.rollbacks == 1 and conn.commits == 0
    assert conn.closed and conn.cur.closed


def test_wrong_writer_rejected_before_sql():
    opening = _opening()
    repository, conn = _repository(opening, identity=replace(_WRITER, database_name="other"))
    with pytest.raises(SQLInvestigationGuardError, match="CANONICAL_WRITER_IDENTITY_REQUIRED"):
        repository.create_or_get(opening)
    assert not conn.log and conn.closed and conn.commits == 0


def test_non_detected_case_rejected_before_opening_connection():
    opening = replace(_opening(), state=DiscrepancyState.APPROVED)
    repository, conn = _repository(opening)
    with pytest.raises(SQLInvestigationGuardError, match="DETECTED_OPENING_REQUIRED"):
        repository.create_or_get(opening)
    assert not conn.log and not conn.manual_commit
