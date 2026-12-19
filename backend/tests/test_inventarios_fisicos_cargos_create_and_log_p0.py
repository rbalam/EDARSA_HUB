"""Regression tests for Gate 1 P0: atomic cargo creation+log, dict cursors, SQL write guards, and workflow concurrency."""
import ast
import asyncio
import json
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest


_BASE = Path(__file__).resolve().parents[1] / "modules/fase2_operativo"
_CARGOS_REPO = _BASE / "repositories/cargos_repository.py"
_SQL_BASE = _BASE / "repositories/sql_base_repository.py"
_WF_REPO = _BASE / "repositories/workflow_repository.py"


def _extract_class_methods(path: Path, class_name: str, method_names: set[str], extra_ns: dict):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == class_name)
    methods = [
        n for n in cls.body
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in method_names
    ]
    assert {n.name for n in methods} == method_names
    isolated = ast.ClassDef(name=f"Isolated_{class_name}", bases=[], keywords=[], body=methods, decorator_list=[])
    ns = dict(
        Any=Any, Dict=Dict, List=List, Optional=Optional, Tuple=Tuple,
        datetime=datetime, timezone=timezone, uuid=uuid, json=json,
        logger=SimpleNamespace(info=lambda *a, **k: None, error=lambda *a, **k: None, warning=lambda *a, **k: None),
        **extra_ns,
    )
    exec(compile(ast.fix_missing_locations(ast.Module(body=[isolated], type_ignores=[])), str(path), "exec"), ns)
    return ns[f"Isolated_{class_name}"]


class _RecordingConn:
    def __init__(self, *, dup_exists=False, rowcount=1, fail_log=False, require_as_dict=True, select_row=None):
        self.events = []
        self.dup_exists = dup_exists
        self.rowcount = rowcount
        self.fail_log = fail_log
        self.require_as_dict = require_as_dict
        self.select_row = select_row
        self._last_sql = ""

    def cursor(self, as_dict=False):
        if self.require_as_dict:
            assert as_dict is True, "Cursor must use as_dict=True for pymssql dict compatibility"
        self.events.append(("cursor", as_dict))
        return self

    def execute(self, sql, params=None):
        self._last_sql = sql
        self.events.append(("exec", sql.strip()))
        if "Operativo_HistorialCargos" in sql and self.fail_log:
            raise RuntimeError("SIMULATED_LOG_FAILURE")

    def fetchone(self):
        if "UPDLOCK, HOLDLOCK" in self._last_sql:
            return {"CargoID": "EXISTING-1"} if self.dup_exists else None
        return self.select_row

    def fetchall(self):
        return self.select_row if isinstance(self.select_row, list) else []

    def commit(self):
        self.events.append(("commit",))

    def rollback(self):
        self.events.append(("rollback",))

    def close(self):
        self.events.append(("close",))


def test_crear_cargo_con_log_atomic_single_commit():
    CargoCls = _extract_class_methods(_CARGOS_REPO, "CargosEconomicosRepository", {"crear_cargo_con_log"}, {})
    LogCls = _extract_class_methods(_CARGOS_REPO, "CargosLogRepository", {"_insertar_log"}, {})
    conn = _RecordingConn(dup_exists=False, rowcount=1)
    repo = CargoCls()
    repo.table_name = "Operativo_CargosResponsabilidad"
    repo._get_connection = lambda: conn
    log_repo = LogCls()
    log_repo.table_name = "Operativo_HistorialCargos"

    res = asyncio.run(repo.crear_cargo_con_log(
        {"id": "CARGO-1", "responsabilidad_id": "RESP-1", "workflow_id": "WF-1", "monto_responsabilidad": 500.0},
        log_repo=log_repo,
        log_datos={"accion": "CREAR", "usuario_id": "U-1", "comentario": "test", "monto_al_momento": 500.0},
    ))
    assert res["cargo_id"] == "CARGO-1"
    assert res["log_id"]
    assert conn.events.count(("commit",)) == 1
    assert ("rollback",) not in conn.events
    assert any("UPDLOCK, HOLDLOCK" in e[1] for e in conn.events if e[0] == "exec")


def test_crear_cargo_con_log_rolls_back_on_log_failure():
    CargoCls = _extract_class_methods(_CARGOS_REPO, "CargosEconomicosRepository", {"crear_cargo_con_log"}, {})
    LogCls = _extract_class_methods(_CARGOS_REPO, "CargosLogRepository", {"_insertar_log"}, {})
    conn = _RecordingConn(fail_log=True)
    repo = CargoCls()
    repo.table_name = "Operativo_CargosResponsabilidad"
    repo._get_connection = lambda: conn
    log_repo = LogCls()
    log_repo.table_name = "Operativo_HistorialCargos"

    with pytest.raises(RuntimeError, match="SIMULATED_LOG_FAILURE"):
        asyncio.run(repo.crear_cargo_con_log(
            {"id": "CARGO-2", "responsabilidad_id": "RESP-2", "workflow_id": "WF-2"},
            log_repo=log_repo,
            log_datos={"accion": "CREAR", "usuario_id": "U-1", "comentario": "test", "monto_al_momento": 100.0},
        ))
    assert ("commit",) not in conn.events
    assert ("rollback",) in conn.events


def test_crear_cargo_con_log_blocks_duplicate_active_cargo():
    CargoCls = _extract_class_methods(_CARGOS_REPO, "CargosEconomicosRepository", {"crear_cargo_con_log"}, {})
    LogCls = _extract_class_methods(_CARGOS_REPO, "CargosLogRepository", {"_insertar_log"}, {})
    conn = _RecordingConn(dup_exists=True)
    repo = CargoCls()
    repo.table_name = "Operativo_CargosResponsabilidad"
    repo._get_connection = lambda: conn
    log_repo = LogCls()
    log_repo.table_name = "Operativo_HistorialCargos"

    with pytest.raises(ValueError, match="CARGO_ACTIVE_ALREADY_EXISTS"):
        asyncio.run(repo.crear_cargo_con_log(
            {"id": "CARGO-3", "responsabilidad_id": "RESP-DUP", "workflow_id": "WF-3"},
            log_repo=log_repo,
            log_datos={"accion": "CREAR", "usuario_id": "U-1", "comentario": "test", "monto_al_momento": 100.0},
        ))
    assert ("commit",) not in conn.events
    assert ("rollback",) in conn.events


def test_cargos_log_reads_require_as_dict_true():
    LogCls = _extract_class_methods(
        _CARGOS_REPO, "CargosLogRepository",
        {"get_by_cargo", "get_ultimos_logs", "contar_acciones_por_usuario", "_row_to_log_dict"},
        {},
    )
    sample_row = {
        "HistorialID": "H-1", "CargoID": "C-1", "Accion": "CREAR",
        "EstadoAnterior": "N/A", "EstadoNuevo": "PENDIENTE",
        "UsuarioID": "U-1", "UsuarioNombre": "ADMIN",
        "Detalle": json.dumps({"comentario": "ok", "monto_al_momento": 250.0}),
        "Fecha": datetime(2026, 12, 8, tzinfo=timezone.utc),
    }
    log_repo = LogCls()
    log_repo.table_name = "Operativo_HistorialCargos"

    conn1 = _RecordingConn(require_as_dict=True, select_row=[sample_row])
    log_repo._get_connection = lambda: conn1
    rows1 = asyncio.run(log_repo.get_by_cargo("C-1"))
    assert len(rows1) == 1 and rows1[0]["id"] == "H-1" and rows1[0]["accion"] == "CREAR"

    conn2 = _RecordingConn(require_as_dict=True, select_row=[sample_row])
    log_repo._get_connection = lambda: conn2
    rows2 = asyncio.run(log_repo.get_ultimos_logs(10))
    assert len(rows2) == 1 and rows2[0]["cargo_id"] == "C-1"

    conn3 = _RecordingConn(require_as_dict=True, select_row=[{"Accion": "CREAR", "count": 3}])
    log_repo._get_connection = lambda: conn3
    counts = asyncio.run(log_repo.contar_acciones_por_usuario("U-1"))
    assert counts == {"CREAR": 3}


def test_sql_base_update_guards_and_top1():
    SqlCls = _extract_class_methods(
        _SQL_BASE, "SQLBaseRepository",
        {"_build_where_clause", "_require_mutation_where", "update", "update_one", "find_one_and_update"},
        {},
    )
    repo = SqlCls()
    repo.table_name = "Workflow_Inventarios"
    repo._map_field = lambda f: {"id": "WorkflowID", "estado": "EstadoWorkflow", "fecha_ultima_actualizacion": "FechaUltimaActualizacion"}.get(f, f)
    repo._get_table_columns = lambda: ["WorkflowID", "EstadoWorkflow", "FechaUltimaActualizacion"]
    repo._get_id_field_name = lambda: "WorkflowID"
    repo._get_timestamp = lambda: "now-utc"
    repo._row_to_dict = lambda r: r

    repo._get_connection = lambda: pytest.fail("Should not open connection")
    with pytest.raises(ValueError, match="SQL_REPOSITORY_UPDATE_ID_REQUIRED"):
        asyncio.run(repo.update("   ", {"estado": "CERRADO"}))
    with pytest.raises(ValueError, match="SQL_REPOSITORY_UPDATE_DATA_REQUIRED"):
        asyncio.run(repo.update("WF-1", {}))

    bad_conn = _RecordingConn(rowcount=2)
    repo._get_connection = lambda: bad_conn
    with pytest.raises(RuntimeError, match="SQL_REPOSITORY_UPDATE_ONE_UNEXPECTED_ROWCOUNT"):
        repo.update_one({"id": "WF-1"}, {"$set": {"estado": "CERRADO"}})
    assert any("UPDATE TOP (1)" in e[1] for e in bad_conn.events if e[0] == "exec")
    assert ("commit",) not in bad_conn.events and ("rollback",) in bad_conn.events

    ok_conn = _RecordingConn(rowcount=1, select_row={"WorkflowID": "WF-1", "EstadoWorkflow": "CERRADO"})
    repo._get_connection = lambda: ok_conn
    res = repo.find_one_and_update({"id": "WF-1"}, {"$set": {"estado": "CERRADO"}}, return_document=True)
    assert res == {"WorkflowID": "WF-1", "EstadoWorkflow": "CERRADO"}
    exec_indices = [i for i, e in enumerate(ok_conn.events) if e[0] == "exec"]
    commit_idx = ok_conn.events.index(("commit",))
    assert max(exec_indices) < commit_idx


def test_workflow_incrementar_ciclo_multithread_concurrency():
    tree = ast.parse(_WF_REPO.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "WorkflowRepository")
    method = next(n for n in cls.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "incrementar_ciclo")
    ns = dict(Optional=Optional, Dict=Dict)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(_WF_REPO), "exec"), ns)
    inc = ns["incrementar_ciclo"]

    lock = threading.Lock()
    state = {"WorkflowID": "WF-C", "CicloActual": 0}

    class SafeConn:
        def __init__(self):
            self.rowcount = 0
            self._row = None
            self._held = False
        def cursor(self, as_dict=False):
            assert as_dict is True
            return self
        def execute(self, sql, params):
            if sql.startswith("UPDATE "):
                lock.acquire()
                self._held = True
                state["CicloActual"] += 1
                self.rowcount = 1
            elif sql.startswith("SELECT "):
                self._row = dict(state)
        def fetchone(self):
            return self._row
        def commit(self):
            if self._held:
                self._held = False
                lock.release()
        def rollback(self):
            if self._held:
                self._held = False
                lock.release()
        def close(self):
            if self._held:
                self._held = False
                lock.release()

    repo = SimpleNamespace(
        table_name="Workflow_Inventarios",
        _get_id_field_name=lambda: "WorkflowID",
        _map_field=lambda k: {"ciclo_actual": "CicloActual", "fecha_ultima_actualizacion": "FechaUltimaActualizacion"}[k],
        _get_timestamp=lambda: "now",
        _get_connection=lambda: SafeConn(),
        _row_to_dict=lambda r: {"ciclo_actual": r["CicloActual"]},
    )
    seen = []
    def run_one():
        seen.append(asyncio.run(inc(SimpleNamespace(_sql_repo=repo), "WF-C"))["ciclo_actual"])

    threads = [threading.Thread(target=run_one) for _ in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert state["CicloActual"] == 20
    assert sorted(seen) == list(range(1, 21))
