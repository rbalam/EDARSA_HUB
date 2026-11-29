"""Isolated cargo compare-and-set contract; no runtime imports or SQL."""
import ast
import asyncio
from pathlib import Path
from typing import Dict, Optional
from datetime import datetime, timezone
import uuid

import pytest

_ROOT = Path(__file__).resolve().parents[1] / "modules/fase2_operativo"
_REPO = _ROOT / "repositories/cargos_repository.py"
_SERVICE = _ROOT / "services/cargos_service.py"


def _method(path, cls, name):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    target = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
    return next(n for n in target.body if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef)) and n.name == name)


def _isolated_update():
    method = _method(_REPO, "CargosEconomicosRepository", "actualizar_cargo")
    ns = {"Dict": Dict, "Optional": Optional}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(_REPO), "exec"), ns)
    return ns[method.name]


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rowcount = conn.affected

    def execute(self, sql, params):
        self.conn.events.append("execute")
        self.conn.calls.append((sql, params))
        if sql.lstrip().startswith("INSERT INTO"):
            self.rowcount = self.conn.audit_affected
            if self.conn.fail_audit:
                raise RuntimeError("simulated audit failure")
        elif self.conn.fail_execute:
            raise RuntimeError("simulated execute failure")

    def fetchone(self):
        self.conn.events.append("fetch")
        return self.conn.row

    def close(self):
        self.conn.events.append("cursor_close")


class FakeConnection:
    def __init__(self, affected=1, row=None, fail_execute=False, audit_affected=1, fail_audit=False):
        self.audit_affected = audit_affected
        self.fail_audit = fail_audit
        self.affected = affected
        self.row = row
        self.fail_execute = fail_execute
        self.calls = []
        self.events = []

    def cursor(self, as_dict=False):
        assert as_dict is True
        return FakeCursor(self)

    def commit(self):
        self.events.append("commit")

    def rollback(self):
        self.events.append("rollback")

    def close(self):
        self.events.append("connection_close")


class FakeRepo:
    table_name = "Operativo_CargosResponsabilidad"

    def __init__(self, conn):
        self.conn = conn
        self.opened = False

    def _get_connection(self):
        self.opened = True
        return self.conn

    def _row_to_cargo_dict(self, row):
        return {"estatus_cargo": row["EstatusCargo"]}


class FakeLogRepo:
    table_name = "Operativo_HistorialCargos"

    def _insertar_log(self, cursor, **kwargs):
        method = _method(_REPO, "CargosLogRepository", "_insertar_log")
        ns = {"Optional": Optional, "uuid": uuid, "datetime": datetime, "timezone": timezone}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(_REPO), "exec"), ns)
        return ns["_insertar_log"](self, cursor, **kwargs)


def _audit():
    return {"accion": "APLICAR", "usuario_id": "U1", "usuario_rol": "GERENTE_OPS",
            "comentario": "Test aislado", "monto_al_momento": 1.25}


def _run(conn, cargo_id="C1", estado="AUTORIZADO", datos=None):
    return asyncio.run(_isolated_update()(FakeRepo(conn), cargo_id,
        {"estatus_cargo": "APLICADO"} if datos is None else datos,
        estado_esperado=estado, log_repo=FakeLogRepo(), log_datos=_audit()))


def test_single_transition_is_guarded_and_read_before_commit():
    conn = FakeConnection(row={"EstatusCargo": "APLICADO"})
    result = _run(conn)
    assert result["estatus_cargo"] == "APLICADO"
    assert result["log_id"] == conn.calls[2][1][0]
    assert conn.calls[2][1][1:4] == ("C1", "APLICAR", "U1")
    assert conn.calls[2][1][6:8] == ("AUTORIZADO", "APLICADO")
    assert conn.calls[0] == (
        "UPDATE Operativo_CargosResponsabilidad SET EstatusCargo = %s WHERE CargoID = %s AND EstatusCargo = %s",
        ("APLICADO", "C1", "AUTORIZADO"),
    )
    assert conn.calls[1][1] == ("C1",)
    assert conn.events == ["execute", "execute", "fetch", "execute", "commit", "cursor_close", "connection_close"]


def test_stale_transition_has_no_success_or_read():
    conn = FakeConnection(affected=0)
    assert _run(conn) is None
    assert len(conn.calls) == 1
    assert conn.events == ["execute", "rollback", "cursor_close", "connection_close"]


@pytest.mark.parametrize("affected", [-1, 2])
def test_unexpected_rowcount_rolls_back(affected):
    conn = FakeConnection(affected=affected)
    with pytest.raises(RuntimeError, match="UNEXPECTED_ROWCOUNT"):
        _run(conn)
    assert conn.events == ["execute", "rollback", "cursor_close", "connection_close"]


@pytest.mark.parametrize("row", [None, {"EstatusCargo": "CANCELADO"}])
def test_missing_or_wrong_result_rolls_back(row):
    conn = FakeConnection(row=row)
    with pytest.raises(RuntimeError, match="UPDATED_ROW_MISSING_OR_INVALID"):
        _run(conn)
    assert conn.events == ["execute", "execute", "fetch", "rollback", "cursor_close", "connection_close"]


def test_sql_error_rolls_back():
    conn = FakeConnection(fail_execute=True)
    with pytest.raises(RuntimeError, match="simulated"):
        _run(conn)
    assert conn.events == ["execute", "rollback", "cursor_close", "connection_close"]


@pytest.mark.parametrize("cargo_id,estado,datos", [
    ("", "AUTORIZADO", {"estatus_cargo": "APLICADO"}),
    ("C1", "", {"estatus_cargo": "APLICADO"}),
    ("C1", "AUTORIZADO", {}),
])
def test_invalid_arguments_never_open_connection(cargo_id, estado, datos):
    repo = FakeRepo(FakeConnection())
    with pytest.raises(ValueError):
        asyncio.run(_isolated_update()(repo, cargo_id, datos, estado_esperado=estado, log_repo=FakeLogRepo(), log_datos=_audit()))
    assert repo.opened is False


@pytest.mark.parametrize("name", ["autorizar_cargo", "aplicar_cargo", "rechazar_cargo", "revertir_cargo", "cancelar_cargo"])
def test_service_guards_all_transitions_before_log(name):
    method = _method(_SERVICE, "CargosService", name)
    assignments = [(i, node) for i, node in enumerate(method.body)
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Await)
        and isinstance(node.value.value, ast.Call)
        and isinstance(node.value.value.func, ast.Attribute)
        and node.value.value.func.attr == "actualizar_cargo"]
    assert len(assignments) == 1
    index, assignment = assignments[0]
    call = assignment.value.value
    expected = next(k.value for k in call.keywords if k.arg == "estado_esperado")
    assert isinstance(expected, ast.Name) and expected.id == "estatus_actual"
    guard = method.body[index + 1]
    assert isinstance(guard, ast.If)
    assert ast.unparse(guard.test) == "actualizado is None"
    assert isinstance(guard.body[0], ast.Raise)
    assert guard.body[0].exc.func.id == "TransicionInvalidaError"
    log_calls = [n for n in ast.walk(method) if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute) and n.func.attr == "registrar_log"]
    assert not log_calls
    assert ast.unparse(next(k.value for k in call.keywords if k.arg == "log_repo")) == "self.log_repo"
    audit = next(k.value for k in call.keywords if k.arg == "log_datos")
    assert isinstance(audit, ast.Dict)
    assert {k.value for k in audit.keys} == {"accion", "usuario_id", "usuario_rol", "comentario", "monto_al_momento", "motivo_codigo"}
    assert ast.unparse(method.body[index + 2]) == "log_id = actualizado['log_id']"


@pytest.mark.parametrize("audit_affected", [0, -1, 2])
def test_audit_rowcount_failure_rolls_back_cargo(audit_affected):
    conn = FakeConnection(row={"EstatusCargo": "APLICADO"}, audit_affected=audit_affected)
    with pytest.raises(RuntimeError, match="CARGO_AUDIT_UNEXPECTED_ROWCOUNT"):
        _run(conn)
    assert conn.events == ["execute", "execute", "fetch", "execute", "rollback", "cursor_close", "connection_close"]


def test_audit_exception_rolls_back_cargo():
    conn = FakeConnection(row={"EstatusCargo": "APLICADO"}, fail_audit=True)
    with pytest.raises(RuntimeError, match="simulated audit failure"):
        _run(conn)
    assert "commit" not in conn.events
    assert conn.events[-3:] == ["rollback", "cursor_close", "connection_close"]


def test_audit_required_before_opening_connection():
    repo = FakeRepo(FakeConnection())
    with pytest.raises(ValueError, match="CARGO_AUDIT_REQUIRED"):
        asyncio.run(_isolated_update()(repo, "C1", {"estatus_cargo": "APLICADO"},
            estado_esperado="AUTORIZADO", log_repo=FakeLogRepo(), log_datos={}))
    assert not repo.opened
