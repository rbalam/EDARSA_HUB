"""Isolated contract tests for atomic workflow cycle increments."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, Optional

import pytest


_SOURCE = Path(__file__).resolve().parents[1] / "modules/fase2_operativo/repositories/workflow_repository.py"


def _method():
    tree = ast.parse(_SOURCE.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "WorkflowRepository")
    method = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "incrementar_ciclo")
    ns = dict(Optional=Optional, Dict=Dict)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(_SOURCE), "exec"), ns)
    return ns["incrementar_ciclo"]


class FakeConnection:
    def __init__(self, affected=1, row=None, fail_select=False):
        self.events = []
        self.rowcount = affected
        self.row = row
        self.fail_select = fail_select

    def cursor(self, as_dict=False):
        assert as_dict is True
        self.events.append("cursor")
        return self

    def execute(self, sql, params):
        self.events.append((sql, params))
        if sql.startswith("SELECT") and self.fail_select:
            raise RuntimeError("select failed")

    def fetchone(self):
        self.events.append("fetch")
        return self.row

    def commit(self):
        self.events.append("commit")

    def rollback(self):
        self.events.append("rollback")

    def close(self):
        self.events.append("close")


def _run(conn, workflow_id="wf-1"):
    repo = SimpleNamespace(
        table_name="Workflow_Inventarios",
        _get_id_field_name=lambda: "WorkflowID",
        _map_field=lambda key: {
            "ciclo_actual": "CicloActual",
            "fecha_ultima_actualizacion": "FechaUltimaActualizacion",
        }[key],
        _get_timestamp=lambda: "utc-now",
        _get_connection=lambda: conn,
        _row_to_dict=lambda row: {"ciclo_actual": row["CicloActual"]},
    )
    return asyncio.run(_method()(SimpleNamespace(_sql_repo=repo), workflow_id))


def test_atomic_update_then_read_then_commit():
    conn = FakeConnection(row={"CicloActual": 8})
    assert _run(conn) == {"ciclo_actual": 8}
    assert conn.events == [
        "cursor",
        ("UPDATE Workflow_Inventarios SET CicloActual = COALESCE(CicloActual, 0) + 1, FechaUltimaActualizacion = %s WHERE WorkflowID = %s", ("utc-now", "wf-1")),
        ("SELECT * FROM Workflow_Inventarios WHERE WorkflowID = %s", ("wf-1",)),
        "fetch", "commit", "close", "close",
    ]


def test_missing_workflow_returns_none():
    conn = FakeConnection(affected=0)
    assert _run(conn) is None
    assert conn.events[-3:] == ["commit", "close", "close"]
    assert len([e for e in conn.events if isinstance(e, tuple)]) == 1


@pytest.mark.parametrize("conn", [
    FakeConnection(affected=2),
    FakeConnection(affected=-1),
    FakeConnection(row=None),
    FakeConnection(fail_select=True),
])
def test_unexpected_result_rolls_back(conn):
    with pytest.raises(RuntimeError):
        _run(conn)
    assert "commit" not in conn.events
    assert conn.events[-3:] == ["rollback", "close", "close"]


@pytest.mark.parametrize("workflow_id", ["", " ", None])
def test_invalid_id_never_opens_connection(workflow_id):
    conn = FakeConnection()
    with pytest.raises(ValueError):
        _run(conn, workflow_id)
    assert conn.events == []
