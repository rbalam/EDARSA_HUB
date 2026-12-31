"""Isolated DB-API contract tests; no real SQL connection."""
from dataclasses import replace
from uuid import UUID

import pytest

from core.connections.edarsahub_writer_connection import (
    EXPECTED_DATABASE, EXPECTED_LOGIN, EXPECTED_USER, SQLWriterIdentity,
)
from modules.cava_socios.audit_snapshot import prepare_audit_snapshot
from modules.cava_socios.audit_snapshot_repository import (
    AuditRepositoryError, SqlAuditSnapshotRepository,
)
from modules.cava_socios.investigation_scope import InvestigationScope


UNIT = UUID("11111111-1111-4111-8111-111111111111")
BOTTLE = "22222222-2222-4222-8222-222222222222"
SOCIO = "33333333-3333-4333-8333-333333333333"
SCOPE = InvestigationScope(1, UNIT, 2, 3)
WRITER = SQLWriterIdentity(EXPECTED_DATABASE, EXPECTED_LOGIN, EXPECTED_USER)


def _snapshot(*, scope=SCOPE, level=40):
    return prepare_audit_snapshot(
        scope=scope, request_key="opaque-audit-request", inventory_total=1,
        inventory_rows=[{"BotellaID": BOTTLE, "EmpresaID": UNIT,
                         "SocioID": SOCIO, "NivelActual": 80}],
        observations=[{"observation_id": "O1", "observed_reference": "scan",
                       "observed_quantity": 1, "observed_level_pct": level,
                       "evidence_id": "evidence-1"}],
        observation_to_bottle={"O1": BOTTLE},
        level_tolerance_pct=5, min_recognition_confidence=.9,
    )


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rows = []
        self.closed = False

    def execute(self, sql, args=()):
        sql = " ".join(sql.split())
        self.conn.statements.append((sql, args))
        if sql == "SET XACT_ABORT ON;":
            return
        assert self.conn.manual_commit
        if sql.startswith("SELECT AuditoriaID"):
            assert "WITH (UPDLOCK, HOLDLOCK)" in sql
            assert "WHERE UnidadNegocioID = %s AND ClaveSolicitudHash = %s" in sql
            self.rows = [r for r in self.conn.db + self.conn.pending
                         if (r[2], r[5]) == args]
        elif sql.startswith("INSERT INTO dbo.CavaSocios_AuditoriaCiega"):
            assert len(args) == 10 and sql.count("%s") == 10
            if self.conn.insert_error:
                raise RuntimeError("injected insert failure")
            if not self.conn.omit_insert:
                self.conn.pending.append(args)
        else:
            raise AssertionError("Unexpected SQL statement")

    def fetchall(self):
        return self.rows

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, db, *, commit_error=False, insert_error=False, omit_insert=False):
        self.db = db
        self.pending = []
        self.statements = []
        self.manual_commit = False
        self.commit_error = commit_error
        self.insert_error = insert_error
        self.omit_insert = omit_insert
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.cur = FakeCursor(self)

    def autocommit(self, value):
        self.manual_commit = value is False

    def cursor(self):
        return self.cur

    def commit(self):
        if self.commit_error:
            raise RuntimeError("injected commit failure")
        self.db.extend(self.pending)
        self.pending.clear()
        self.commits += 1

    def rollback(self):
        self.pending.clear()
        self.rollbacks += 1

    def close(self):
        self.closed = True


class Guard:
    def __init__(self, trusted_snapshot, *, authorized_scope=SCOPE):
        self.trusted_snapshot = trusted_snapshot
        self.authorized_scope = authorized_scope
        self.authorized = 0
        self.reconstructed = 0

    def resolve_authorized_scope(self, cursor, requested):
        assert cursor.conn.manual_commit
        self.authorized += 1
        return self.authorized_scope

    def reconstruct_new_snapshot(self, cursor, proposed):
        assert cursor.conn.manual_commit
        self.reconstructed += 1
        return self.trusted_snapshot


def _repo(db, snapshot, *, identity=WRITER, guard=None, **connection_options):
    conn = FakeConnection(db, **connection_options)
    guard = guard if guard is not None else Guard(snapshot, authorized_scope=snapshot.scope)
    repo = SqlAuditSnapshotRepository(open_connection=lambda: (conn, identity), guard=guard)
    return repo, conn, guard


def test_atomic_insert_and_exact_replay_reuse_same_audit():
    db = []
    snapshot = _snapshot()
    repo, conn, guard = _repo(db, snapshot)
    first = repo.create_or_get(snapshot)
    assert first.snapshot == snapshot and first.audit_id.int != 0
    assert len(db) == 1 and conn.commits == 1 and conn.rollbacks == 0
    assert guard.authorized == guard.reconstructed == 1
    assert conn.closed and conn.cur.closed
    replay, conn2, guard2 = _repo(db, snapshot)
    second = replay.create_or_get(snapshot)
    assert second == first and len(db) == 1 and conn2.commits == 1
    assert guard2.authorized == 1 and guard2.reconstructed == 0
    assert all(not sql.startswith("INSERT") for sql, _ in conn2.statements)


def test_changed_request_or_context_cannot_reuse_existing_key():
    db = []
    original = _snapshot()
    _repo(db, original)[0].create_or_get(original)
    for changed in (_snapshot(level=30), _snapshot(scope=replace(SCOPE, usuario_id=4)),
                    _snapshot(scope=replace(SCOPE, sucursal_id=5))):
        repo, conn, guard = _repo(db, changed)
        with pytest.raises(AuditRepositoryError, match="AUDIT_IDEMPOTENCY_CONFLICT"):
            repo.create_or_get(changed)
        assert len(db) == 1 and conn.rollbacks == 1 and conn.commits == 0
        assert guard.reconstructed == 0 and conn.closed


def test_authorization_required_before_lookup_and_insert():
    snapshot = _snapshot()
    guard = Guard(snapshot, authorized_scope=replace(SCOPE, usuario_id=4))
    repo, conn, _ = _repo([], snapshot, guard=guard)
    with pytest.raises(AuditRepositoryError, match="AUDIT_SCOPE_NOT_AUTHORIZED"):
        repo.create_or_get(snapshot)
    assert [sql for sql, _ in conn.statements] == ["SET XACT_ABORT ON;"]
    assert conn.rollbacks == 1 and conn.closed


def test_new_snapshot_requires_independent_trusted_reconstruction():
    snapshot = _snapshot()
    guard = Guard(_snapshot(level=30))
    repo, conn, _ = _repo([], snapshot, guard=guard)
    with pytest.raises(AuditRepositoryError, match="AUDIT_CAPTURE_NOT_VERIFIED"):
        repo.create_or_get(snapshot)
    assert conn.rollbacks == 1 and not conn.db
    assert all(not sql.startswith("INSERT") for sql, _ in conn.statements)


def test_wrong_writer_never_uses_cursor():
    snapshot = _snapshot()
    repo, conn, _ = _repo([], snapshot, identity=replace(WRITER, database_name="other"))
    with pytest.raises(AuditRepositoryError, match="CANONICAL_WRITER_IDENTITY_REQUIRED"):
        repo.create_or_get(snapshot)
    assert not conn.statements and conn.closed


@pytest.mark.parametrize("option,exception,message", [
    ("commit_error", RuntimeError, "injected commit failure"),
    ("insert_error", RuntimeError, "injected insert failure"),
    ("omit_insert", AuditRepositoryError, "AUDIT_INSERT_NOT_CONFIRMED"),
])
def test_failure_never_reports_success_and_rolls_back(option, exception, message):
    snapshot = _snapshot()
    db = []
    repo, conn, _ = _repo(db, snapshot, **{option: True})
    with pytest.raises(exception, match=message):
        repo.create_or_get(snapshot)
    assert not db and conn.rollbacks == 1 and conn.commits == 0
    assert conn.closed and conn.cur.closed


def test_ambiguous_duplicate_rows_fail_closed():
    snapshot = _snapshot()
    db = []
    _repo(db, snapshot)[0].create_or_get(snapshot)
    db.append(db[0])
    repo, conn, _ = _repo(db, snapshot)
    with pytest.raises(AuditRepositoryError, match="AUDIT_UNIQUENESS_NOT_CONFIRMED"):
        repo.create_or_get(snapshot)
    assert conn.rollbacks == 1 and conn.commits == 0


def test_no_implicit_connection_or_guard():
    with pytest.raises(TypeError):
        SqlAuditSnapshotRepository()
    with pytest.raises(AuditRepositoryError, match="TRUSTED_TRANSACTION_DEPENDENCIES_REQUIRED"):
        SqlAuditSnapshotRepository(open_connection=lambda: None, guard=None)
