"""Offline producer guards: no SQL connection opened."""
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import Mock
import pytest
from modules.finanzas.payment_executor import producer as p

UNIT = "00000000-0000-0000-0000-000000000001"
HASH = "a" * 64


def decision(**kw):
    return dict(dict(DecisionPagoID=7, HashOrigen=HASH, UnidadNegocioID=UNIT,
                     Activo=1, DecisionPago=1, ImporteAPagar=Decimal("10.00"),
                     EstadoAutorizacion="AUTORIZADO", CxpSyncID=8), **kw)


def queue(**kw):
    return dict(dict(PagoOrigenQueueID=9, DecisionPagoID=7, HashOrigen=HASH,
                     UnidadNegocioID=UNIT, EstadoEnvio="PENDIENTE", Intentos=0,
                     Activo=1), **kw)


@pytest.mark.parametrize("row", [
    queue(Intentos=1, Activo=0, EstadoEnvio="CANCELADO"),
    queue(EstadoEnvio="ERROR"), queue(EstadoEnvio="EN_PROCESO"),
    queue(EstadoEnvio="ENVIADO", Activo=0),
    queue(EstadoEnvio="PENDIENTE", Activo=0),
    queue(DecisionPagoID=99), queue(Intentos=-1),
])
def test_unsafe_history(row):
    with pytest.raises(p.ProducerConflict):
        p._validate_history(p._origin(HASH, UNIT), [decision()], [row])


def test_clean_history_and_duplicate_active():
    origin = p._origin(HASH, UNIT)
    active = queue()
    assert p._validate_history(origin, [decision()], [queue(Activo=0, EstadoEnvio="CANCELADO"), active])[1] == active
    with pytest.raises(p.ProducerConflict):
        p._validate_history(origin, [decision()], [active, queue(PagoOrigenQueueID=10)])


@pytest.fixture
def transaction(monkeypatch):
    conn = Mock()
    cur = conn.cursor.return_value
    cur.rowcount = 1
    @contextmanager
    def factory():
        yield conn
    monkeypatch.setattr(p, "sql_connection", factory)
    return conn, cur


def test_decision_and_cancel_same_transaction(monkeypatch, transaction):
    conn, cur = transaction
    monkeypatch.setattr(p, "_lock_origin", lambda *a: (decision(), queue()))
    monkeypatch.setattr(p, "_lock_balance", lambda *a: None)
    p.save_decision(hash_origen=HASH, unidad=UNIT, sync_id=8,
                    expected_decision_id=7, selected=False,
                    amount=Decimal("0.00"), actor_id=1)
    assert cur.execute.call_count == 2
    assert "Finanzas_CxP_DecisionesPago" in cur.execute.call_args_list[0].args[0]
    assert "Intentos=0" in cur.execute.call_args_list[1].args[0]
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()


def test_second_write_conflict_rolls_back(monkeypatch, transaction):
    conn, cur = transaction
    monkeypatch.setattr(p, "_lock_origin", lambda *a: (decision(), queue()))
    monkeypatch.setattr(p, "_lock_balance", lambda *a: None)
    cur.execute.side_effect = [None, RuntimeError("write failed")]
    with pytest.raises(RuntimeError):
        p.save_decision(hash_origen=HASH, unidad=UNIT, sync_id=8,
                        expected_decision_id=7, selected=False,
                        amount=Decimal("0.00"), actor_id=1)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_stale_authorized_decision_cannot_enqueue(monkeypatch, transaction):
    conn, cur = transaction
    monkeypatch.setattr(p, "_lock_origin", lambda *a: (decision(ImporteAPagar=Decimal("11.00")), None))
    with pytest.raises(p.ProducerConflict):
        p.enqueue_decision(decision=decision(), actor_id=1)
    cur.execute.assert_not_called()
    conn.rollback.assert_called_once()


def test_enqueue_clean_pending_only(monkeypatch, transaction):
    conn, cur = transaction
    monkeypatch.setattr(p, "_lock_origin", lambda *a: (decision(), queue()))
    monkeypatch.setattr(p, "_lock_balance", lambda *a: None)
    p.enqueue_decision(decision=decision(), actor_id=1)
    sql = cur.execute.call_args.args[0]
    assert "EstadoEnvio='PENDIENTE' AND Intentos=0" in sql
    assert "'ERROR'" not in sql
    conn.commit.assert_called_once()


def test_lock_order_and_complete_history(monkeypatch):
    calls = []
    def rows(cursor, sql, params):
        calls.append(sql)
        return []
    monkeypatch.setattr(p, "_rows", rows)
    assert p._lock_origin(Mock(), p._origin(HASH, UNIT)) == (None, None)
    assert "Finanzas_CxP_DecisionesPago" in calls[0]
    assert "Finanzas_CxP_PagosOrigenQueue" in calls[1]
    assert all("UPDLOCK, HOLDLOCK" in sql for sql in calls)
    assert "q.Activo = 1" not in calls[1]
    assert "q.HashOrigen = %s OR EXISTS" in calls[1]
