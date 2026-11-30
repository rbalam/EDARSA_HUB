"""Isolated cargo compare-and-set contract; no runtime imports or SQL."""
import ast
import asyncio
from pathlib import Path
from typing import Dict, Optional
from datetime import datetime, timezone
from decimal import Decimal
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
    ns = {"Dict": Dict, "Optional": Optional, "Decimal": Decimal}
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
    def __init__(self, affected=1, row=None, fail_execute=False, audit_affected=1, fail_audit=False, fail_workflow=False, workflow_cerrado=True):
        self.fail_workflow = fail_workflow
        self.workflow_cerrado = workflow_cerrado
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

    def _cerrar_workflow_por_aplicacion(self, cursor, row):
        self.conn.events.append("workflow_close")
        if self.conn.fail_workflow:
            raise RuntimeError("simulated workflow failure")
        return self.conn.workflow_cerrado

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


def _run(conn, cargo_id="C1", estado="AUTORIZADO", datos=None,
         montos=(Decimal("1.25"), None)):
    return asyncio.run(_isolated_update()(FakeRepo(conn), cargo_id,
        {"estatus_cargo": "APLICADO"} if datos is None else datos,
        estado_esperado=estado, montos_esperados=montos,
        log_repo=FakeLogRepo(), log_datos=_audit()))


def test_single_transition_is_guarded_and_read_before_commit():
    conn = FakeConnection(row={"EstatusCargo": "APLICADO"})
    result = _run(conn)
    assert result["estatus_cargo"] == "APLICADO"
    assert result["workflow_cerrado"] is True
    assert result["log_id"] == conn.calls[2][1][0]
    assert conn.calls[2][1][1:4] == ("C1", "APLICAR", "U1")
    assert conn.calls[2][1][6:8] == ("AUTORIZADO", "APLICADO")
    assert conn.calls[0] == (
        "UPDATE Operativo_CargosResponsabilidad SET EstatusCargo = %s WHERE CargoID = %s AND EstatusCargo = %s "
        "AND MontoPropuesto = CONVERT(decimal(18,2), %s) AND MontoFinal IS NULL",
        ("APLICADO", "C1", "AUTORIZADO", "1.25"),
    )
    assert conn.calls[1][1] == ("C1",)
    assert conn.events == ["execute", "execute", "fetch", "execute", "workflow_close", "commit", "cursor_close", "connection_close"]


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
        asyncio.run(_isolated_update()(repo, cargo_id, datos, estado_esperado=estado, montos_esperados=(Decimal("1.25"), None), log_repo=FakeLogRepo(), log_datos=_audit()))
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
    amounts = next(k.value for k in call.keywords if k.arg == "montos_esperados")
    assert ast.unparse(amounts) == "(cargo['_monto_propuesto_sql'], cargo['_monto_final_sql'])"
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
            estado_esperado="AUTORIZADO", montos_esperados=(Decimal("1.25"), None), log_repo=FakeLogRepo(), log_datos={}))
    assert not repo.opened


def test_workflow_failure_rolls_back_cargo_and_audit():
    conn = FakeConnection(row={"EstatusCargo": "APLICADO"}, fail_workflow=True)
    with pytest.raises(RuntimeError, match="simulated workflow failure"):
        _run(conn)
    assert conn.events == ["execute", "execute", "fetch", "execute", "workflow_close",
                           "rollback", "cursor_close", "connection_close"]


def test_application_can_leave_workflow_open_when_pending():
    conn = FakeConnection(row={"EstatusCargo": "APLICADO"}, workflow_cerrado=False)
    assert _run(conn)["workflow_cerrado"] is False
    assert conn.events[-4:] == ["workflow_close", "commit", "cursor_close", "connection_close"]


def test_non_application_does_not_close_workflow():
    conn = FakeConnection(row={"EstatusCargo": "AUTORIZADO"})
    result = _run(conn, estado="PENDIENTE", datos={"estatus_cargo": "AUTORIZADO"})
    assert "workflow_cerrado" not in result
    assert "workflow_close" not in conn.events


class ClosureCursor:
    def __init__(self, rows, affected=1):
        self.rows = iter(rows)
        self.rowcount = affected
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))

    def fetchone(self):
        return next(self.rows)


def _closure(cursor, row=None):
    method = _method(_REPO, "CargosEconomicosRepository", "_cerrar_workflow_por_aplicacion")
    # Remove only the canonical table-map import so the test remains isolated.
    imports = [n for n in method.body if isinstance(n, ast.ImportFrom)]
    assert len(imports) == 1 and imports[0].module == "sql_base_repository"
    assert imports[0].names[0].name == "COLLECTION_TO_TABLE_MAP"
    method.body.remove(imports[0])
    ns = {"Dict": Dict, "COLLECTION_TO_TABLE_MAP": {
        "workflow_inventarios": "Workflow_Inventarios",
        "responsabilidad_economica": "Operativo_ResponsabilidadEconomica"}}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(_REPO), "exec"), ns)
    from types import SimpleNamespace
    repo = SimpleNamespace(table_name="Operativo_CargosResponsabilidad", _get_timestamp=lambda: "UTC")
    return ns[method.name](repo, cursor, {"WorkflowID": "W1", "ResponsabilidadID": "R1"} if row is None else row)


def test_workflow_close_uses_only_physical_columns_and_expected_state():
    cursor = ClosureCursor([{"EstadoWorkflow": "EN_REVISION_FINANCIERA"}, {"Estado": "APROBADO"}, None, None])
    assert _closure(cursor) is True
    assert len(cursor.calls) == 5
    assert "UPDLOCK, HOLDLOCK" in cursor.calls[0][0]
    assert "NOT EXISTS" in cursor.calls[3][0]
    sql, params = cursor.calls[4]
    assert sql == ("UPDATE Workflow_Inventarios SET EstadoWorkflow = %s, FechaUltimaActualizacion = %s "
                   "WHERE WorkflowID = %s AND EstadoWorkflow = %s")
    assert params == ("CERRADO", "UTC", "W1", "EN_REVISION_FINANCIERA")


@pytest.mark.parametrize("pending", [
    [{"CargoID": "C2"}],
    [None, {"ResponsabilidadID": "R2"}],
])
def test_pending_items_leave_workflow_open(pending):
    cursor = ClosureCursor([{"EstadoWorkflow": "EN_REVISION_FINANCIERA"}, {"Estado": "APROBADO"}, *pending])
    assert _closure(cursor) is False
    assert not any(sql.startswith("UPDATE") for sql, _ in cursor.calls)


@pytest.mark.parametrize("workflow", [None, {"EstadoWorkflow": "CERRADO"}, {"EstadoWorkflow": None}])
def test_missing_or_wrong_workflow_fails_closed(workflow):
    cursor = ClosureCursor([workflow])
    with pytest.raises(RuntimeError, match="CARGO_WORKFLOW_NOT_IN_FINANCIAL_REVIEW"):
        _closure(cursor)


@pytest.mark.parametrize("responsabilidad", [None, {"Estado": "EN_DISPUTA"}, {"Estado": None}])
def test_missing_or_unapproved_responsibility_fails_closed(responsabilidad):
    cursor = ClosureCursor([{"EstadoWorkflow": "EN_REVISION_FINANCIERA"}, responsabilidad])
    with pytest.raises(RuntimeError, match="CARGO_RESPONSIBILITY_NOT_APPROVED"):
        _closure(cursor)


@pytest.mark.parametrize("affected", [0, -1, 2])
def test_unexpected_workflow_update_rolls_back(affected):
    cursor = ClosureCursor([{"EstadoWorkflow": "EN_REVISION_FINANCIERA"}, {"Estado": "APROBADO"}, None, None], affected)
    with pytest.raises(RuntimeError, match="CARGO_WORKFLOW_CLOSE_UNEXPECTED_ROWCOUNT"):
        _closure(cursor)


def test_missing_references_prevent_sql():
    cursor = ClosureCursor([])
    with pytest.raises(RuntimeError, match="CARGO_WORKFLOW_REFERENCE_REQUIRED"):
        _closure(cursor, {})
    assert not cursor.calls


def test_no_second_workflow_commit_or_notification_before_result():
    method = _method(_SERVICE, "CargosService", "aplicar_cargo")
    attrs = [n.attr for n in ast.walk(method) if isinstance(n, ast.Attribute)]
    assert "_cerrar_workflow_si_corresponde" not in attrs
    assert ast.unparse(method).index("actualizado['workflow_cerrado']") < ast.unparse(method).index("_notificar_cargo_aplicado")


def _identity_mapping(row):
    method = _method(_REPO, "CargosEconomicosRepository", "_row_to_cargo_dict")
    ns = {"Dict": Dict, "Optional": Optional}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(_REPO), "exec"), ns)
    return ns[method.name](None, row)


def test_approval_and_application_are_distinct_history_events():
    approval = datetime(2026, 1, 1, tzinfo=timezone.utc)
    application = datetime(2026, 1, 2, tzinfo=timezone.utc)
    result = _identity_mapping({
        "CargoID": "C1", "EstatusCargo": "APLICADO",
        "AprobadoPorID": "LEGACY_OVERWRITTEN", "FechaAprobacion": application,
        "AutorizadorHistorial": "U1", "FechaAutorizacionHistorial": approval,
        "AplicadorHistorial": "U2", "FechaAplicacionHistorial": application,
    })
    assert result["autorizado_por"] == "U1"
    assert result["aplicado_por"] == "U2"
    assert result["fecha_autorizacion"] == approval.isoformat()
    assert result["fecha_aplicacion"] == application.isoformat()


def test_legacy_alias_never_fabricates_missing_history():
    result = _identity_mapping({"AprobadoPorID": "U_UNKNOWN",
                                "FechaAprobacion": datetime.now(timezone.utc)})
    assert all(result[key] is None for key in (
        "autorizado_por", "aplicado_por", "fecha_autorizacion", "fecha_aplicacion"))


@pytest.mark.parametrize("field", ["fecha_aplicacion", "aplicado_por"])
def test_application_alias_rejected_before_sql(field):
    repo = FakeRepo(FakeConnection())
    with pytest.raises(ValueError, match="CARGO_APPLICATION_IDENTITY_IN_HISTORY_ONLY"):
        asyncio.run(_isolated_update()(repo, "C1", {"estatus_cargo": "APLICADO", field: "X"},
            estado_esperado="AUTORIZADO", montos_esperados=(Decimal("1.25"), None), log_repo=FakeLogRepo(), log_datos=_audit()))
    assert not repo.opened


def test_application_service_does_not_overwrite_approval_columns():
    method = _method(_SERVICE, "CargosService", "aplicar_cargo")
    calls = [n for n in ast.walk(method) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "actualizar_cargo"]
    assert len(calls) == 1
    assert {k.value for k in calls[0].args[1].keys} == {"estatus_cargo", "monto_aplicado"}


def test_history_projection_is_single_query_and_ambiguity_safe():
    method = _method(_REPO, "CargosEconomicosRepository", "_select_cargo_con_historial")
    imports = [n for n in method.body if isinstance(n, ast.ImportFrom)]
    assert len(imports) == 1 and imports[0].names[0].name == "COLLECTION_TO_TABLE_MAP"
    method.body.remove(imports[0])
    ns = {"COLLECTION_TO_TABLE_MAP": {"cargos_economicos_log": "Operativo_HistorialCargos"}}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(_REPO), "exec"), ns)
    sql = ns[method.name](FakeRepo(FakeConnection()), top_one=True)
    assert "SELECT TOP 1 c.*" in sql
    assert sql.count("OUTER APPLY") == 2
    assert sql.count("CASE WHEN COUNT(*) = 1") == 4
    assert sql.count("h.CargoID = c.CargoID") == 2
    assert "h.Accion = 'AUTORIZAR'" in sql and "h.Accion = 'APLICAR'" in sql
    assert "h.EstadoAnterior = 'PENDIENTE' AND h.EstadoNuevo = 'AUTORIZADO'" in sql
    assert "h.EstadoAnterior = 'AUTORIZADO' AND h.EstadoNuevo = 'APLICADO'" in sql


@pytest.mark.parametrize("name", ["get_by_id", "get_by_responsabilidad",
                                  "get_cargo_activo_por_responsabilidad", "listar_con_filtros"])
def test_all_cargo_reads_use_canonical_projection(name):
    method = _method(_REPO, "CargosEconomicosRepository", name)
    attrs = [n.attr for n in ast.walk(method) if isinstance(n, ast.Attribute)]
    assert "_select_cargo_con_historial" in attrs

def test_cas_guards_both_amounts_and_preserves_decimal_cents():
    conn = FakeConnection(affected=0)
    assert _run(conn, montos=(Decimal("1200.01"), Decimal("0.00"))) is None
    sql, params = conn.calls[0]
    assert "MontoPropuesto = CONVERT(decimal(18,2), %s)" in sql
    assert "MontoFinal = CONVERT(decimal(18,2), %s)" in sql
    assert params[-2:] == ("1200.01", "0.00")
    assert "commit" not in conn.events and len(conn.calls) == 1


@pytest.mark.parametrize("montos", [None, (), (None, None), (1.25, None),
    (Decimal("NaN"), None), (Decimal("1.234"), None),
    (Decimal("9999999999999999.99"), None), (Decimal("1.25"), 0.0)])
def test_invalid_or_lossy_expected_amounts_fail_before_connection(montos):
    repo = FakeRepo(FakeConnection())
    with pytest.raises(ValueError, match="CARGO_EXPECTED_AMOUNT"):
        asyncio.run(_isolated_update()(repo, "C1", {"estatus_cargo": "APLICADO"},
            estado_esperado="AUTORIZADO", montos_esperados=montos,
            log_repo=FakeLogRepo(), log_datos=_audit()))
    assert not repo.opened


@pytest.mark.parametrize("datos", [
    {"estatus_cargo": "APLICADO", "monto_aplicado": Decimal("2.00")},
    {"estatus_cargo": "AUTORIZADO", "monto_aplicado": Decimal("1.25")},
    {"estatus_cargo": "AUTORIZADO", "monto_responsabilidad": Decimal("2.00")},
])
def test_transition_cannot_change_authorized_amount(datos):
    repo = FakeRepo(FakeConnection())
    with pytest.raises(ValueError, match="CARGO_(APPLICATION_AMOUNT|PROPOSED_AMOUNT)"):
        asyncio.run(_isolated_update()(repo, "C1", datos,
            estado_esperado="AUTORIZADO", montos_esperados=(Decimal("1.25"), None),
            log_repo=FakeLogRepo(), log_datos=_audit()))
    assert not repo.opened


def test_raw_sql_amounts_are_not_reconstructed_from_float():
    proposed = Decimal("90071992547409.91")
    mapped = _identity_mapping({"MontoPropuesto": proposed, "MontoFinal": None})
    assert mapped["_monto_propuesto_sql"] is proposed
    assert mapped["_monto_final_sql"] is None
