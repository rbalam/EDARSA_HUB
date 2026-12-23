"""Pruebas herméticas del contrato. La exclusión SQL real requiere laboratorio."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Lock
from unittest.mock import MagicMock
import importlib.util
import pytest


def load_guard():
    path = Path(__file__).resolve().parents[1] / "modules/fase2_operativo/repositories/workflow_insert_guard.py"
    spec = importlib.util.spec_from_file_location("inventory_guard_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = load_guard()
folio = dict(scope=("srv", "A", "alm", "f1,f2"))
processed = dict(procesado_id="p1")


@pytest.mark.parametrize("key", [folio, processed])
def test_concurrent_headers_one_insert(key):
    start = Barrier(2, timeout=5)
    lock = Lock()
    rows = set()
    def attempt():
        conn = MagicMock()
        cur = conn.cursor.return_value
        def execute(sql, args):
            if sql.startswith("SELECT"):
                assert "UPDLOCK, HOLDLOCK" in sql
                assert args == key.get("scope", ("p1",))
                assert ("SucursalID" in sql and "AlmacenID" in sql and "FolioFinalKey" in sql) if "scope" in key else "ProcesadoID" in sql
                start.wait()
                assert lock.acquire(timeout=5)
                cur.fetchone.return_value = {"WorkflowID":"w"} if rows else None
            else:
                assert sql == "INSERT" and lock.locked()
                assert not rows
                rows.add("w")
        cur.execute.side_effect = execute
        conn.commit.side_effect = lock.release
        conn.rollback.side_effect = lock.release
        try:
            guard.insert_workflow(lambda: conn, "INSERT", ("w",), **key)
        except guard.WorkflowConflict:
            conn.rollback.assert_called_once()
            conn.commit.assert_not_called()
            return "duplicate"
        finally:
            conn.autocommit.assert_called_once_with(False)
            cur.close.assert_called_once()
            conn.close.assert_called_once()
        conn.commit.assert_called_once()
        return "created"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(attempt) for _ in range(2)]
        assert sorted(f.result(timeout=12) for f in futures) == ["created", "duplicate"]


@pytest.mark.parametrize("step", ["select", "insert", "commit"])
def test_errors_never_report_success(step):
    conn = MagicMock()
    cur = conn.cursor.return_value
    cur.fetchone.return_value = None
    err = RuntimeError("simulated")
    if step == "commit":
        conn.commit.side_effect = err
    else:
        cur.execute.side_effect = [err] if step == "select" else [None, err]
    with pytest.raises(RuntimeError, match="simulated"):
        guard.insert_workflow(lambda: conn, "INSERT", (), **folio)
    conn.rollback.assert_called_once()
    cur.close.assert_called_once()
    conn.close.assert_called_once()


@pytest.mark.parametrize("key", [{}, {"procesado_id": ""}, {"scope": ("s","a","b","")}, {**folio, **processed}])
def test_invalid_scope_never_opens_sql(key):
    connect = MagicMock()
    with pytest.raises(ValueError):
        guard.insert_workflow(connect, "INSERT", (), **key)
    connect.assert_not_called()


def test_scope_distinguishes_branches():
    for branch in ("A", "B"):
        conn = MagicMock()
        cur = conn.cursor.return_value
        cur.fetchone.return_value = None
        guard.insert_workflow(lambda: conn, "INSERT", (), scope=("srv", branch, "alm", "f"))
        query, params = cur.execute.call_args_list[0].args
        assert params == ("srv", branch, "alm", "f")
        assert "completado" in query and "cancelado" in query
        conn.commit.assert_called_once()
