"""
EDARSAHUB BOS — P0 Verification Suite (MB-P0-01, MB-P0-02, MB-P0-03, MB-P0-04)
===============================================================================
Pruebas herméticas sin escrituras SQL operativas ni cambios a Producción.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"


def test_mb_p0_01_lockout_repository_closes_connections_and_blocks_runtime_ddl(monkeypatch):
    from modules.auth import lockout_repository

    executed_sql = []
    closed_flags = []

    class FakeCursor:
        rowcount = 1

        def execute(self, sql, params=None):
            executed_sql.append(str(sql))

        def fetchone(self):
            return (1,)

        def close(self):
            pass

    class FakeConn:
        def cursor(self):
            return FakeCursor()

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            closed_flags.append(True)

    monkeypatch.setattr(lockout_repository, "_table_verified", False)
    monkeypatch.setattr(lockout_repository, "get_sql_connection", lambda: FakeConn())
    monkeypatch.setattr(lockout_repository, "is_runtime_ddl_allowed", lambda: False)

    res = lockout_repository.check_lockout("usuario@edarsa.test")
    assert res == 1
    assert len(closed_flags) == 1
    assert all("CREATE TABLE" not in q.upper() for q in executed_sql)

    lockout_repository.register_failed_attempt("usuario@edarsa.test")
    lockout_repository.clear_attempts("usuario@edarsa.test")
    assert len(closed_flags) == 3


def test_mb_p0_01_create_session_skips_redundant_delete_on_new_uuid(monkeypatch):
    from core import refresh_tokens

    queries = []

    async def fake_exec(query, params=None, fetch_one=False, fetch_all=False):
        queries.append(query.strip())
        return None

    async def fake_log(**kwargs):
        return None

    monkeypatch.setattr(refresh_tokens, "_execute_sql_async", fake_exec)
    monkeypatch.setattr(refresh_tokens, "_log_session_action", fake_log)

    out = asyncio.run(
        refresh_tokens.create_session(
            user_id=8,
            refresh_token="sample-token-value",
            ip_address="127.0.0.1",
            user_agent="pytest",
        )
    )
    assert out["session_id"]
    assert len(queries) == 1
    assert queries[0].upper().startswith("INSERT INTO SESIONES")
    assert all("DELETE FROM SESIONES" not in q.upper() for q in queries)


def test_mb_p0_01_seed_roles_uses_single_query_fast_path(monkeypatch):
    from core.rbac.repository_sql import RBACRepositorySQL

    repo = RBACRepositorySQL.__new__(RBACRepositorySQL)
    conn_opens = []

    class FakeCursor:
        def execute(self, sql, params=None):
            assert "SELECT CodigoRol FROM Usuario_Roles" in sql

        def fetchall(self):
            return [("SUPERADMIN",), ("ADMIN",), ("DIRECTOR",)]

    class FakeConn:
        def cursor(self):
            return FakeCursor()

        def close(self):
            pass

    def fake_get_conn():
        conn_opens.append(1)
        return FakeConn()

    monkeypatch.setattr(repo, "_get_connection", fake_get_conn)
    monkeypatch.setattr(
        repo,
        "get_rol_by_nombre",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("No debe hacer N+1")),
    )
    created = repo.seed_roles(
        [
            {"nombre": "SUPERADMIN", "descripcion": "SA", "permisos": [], "nivel_jerarquia": 100},
            {"nombre": "ADMIN", "descripcion": "AD", "permisos": [], "nivel_jerarquia": 90},
            {"nombre": "DIRECTOR", "descripcion": "DI", "permisos": [], "nivel_jerarquia": 85},
        ]
    )
    assert created == 0
    assert len(conn_opens) == 1


def test_mb_p0_01_server_and_auth_hotpaths_nonblocking_contract():
    server_src = (BACKEND_ROOT / "server.py").read_text(encoding="utf-8")
    assert server_src.count("app.include_router(tablajeria_router)") == 1
    assert "import asyncio\n    await asyncio.to_thread(_initialize_rbac_runtime)" in server_src
    assert "await asyncio.to_thread(_initialize_rbac_runtime)" in server_src
    assert '"build_sha": _RUNTIME_BUILD_SHA' in server_src
    assert '"release_manifest_schema": "edarsahub.release-manifest.v1"' in server_src

    auth_service_src = (BACKEND_ROOT / "modules/auth/service.py").read_text(encoding="utf-8")
    assert "await asyncio.to_thread(lockout.check_lockout, email)" in auth_service_src
    assert "await asyncio.to_thread(verify_password, password, user['password'])" in auth_service_src

    security_src = (BACKEND_ROOT / "core/security.py").read_text(encoding="utf-8")
    assert "await asyncio.to_thread(AuthRepository.get_user_by_id" in security_src
    assert "await asyncio.to_thread(AuthRepository.get_user_by_email" in security_src

    rbac_mw_src = (BACKEND_ROOT / "core/rbac/middleware.py").read_text(encoding="utf-8")
    assert "await asyncio.to_thread(\n            rbac_service.check_permission" in rbac_mw_src
    assert "await asyncio.to_thread(_check_explicit_permission_sync)" in rbac_mw_src

    conn_factory_src = (BACKEND_ROOT / "core/sql_first/connection_factory.py").read_text(encoding="utf-8")
    assert "_PYODBC_DRIVERS_CACHE" in conn_factory_src
    assert "timeout=15" in conn_factory_src


def test_mb_p0_02_ticket_snapshot_projects_ticket_subtotal_impuesto_total():
    from modules.comercial_v2.ticket_snapshot import QUERY_MPRO_DETALLE_CERRADAS_CANONICAS

    q = QUERY_MPRO_DETALLE_CERRADAS_CANONICAS
    assert "l.ticket_subtotal AS ticket_subtotal" in q
    assert "l.ticket_impuesto AS ticket_impuesto" in q
    assert "l.ticket_total AS ticket_total" in q
    assert "MAX(h.ticket_subtotal) AS ticket_subtotal" in q
    assert "MAX(h.ticket_impuesto) AS ticket_impuesto" in q
    assert "MAX(h.ticket_total) AS ticket_total" in q
    assert "ve.Vn_Precio_Descontado_Importe" in q
    assert "ve.Vn_Impuesto_Importe" in q
    assert "ve.Vn_Precio_Neto_Importe" in q


def test_mb_p0_02_sync_comercial_abiertas_v2_job_immutability_preserved():
    job_path = BACKEND_ROOT / "core/scheduler/jobs/sync_comercial_abiertas_v2_job.py"
    raw = job_path.read_bytes()
    git_blob = hashlib.sha1(f"blob {len(raw)}\0".encode("utf-8") + raw).hexdigest()
    assert git_blob == "47e7e005cf3c382c546ffc017a28a5c6d87796bc"


def test_mb_p0_02_scheduler_nonblocking_heartbeat_pause_and_lock_route(monkeypatch):
    from core.scheduler.scheduler_manager import SchedulerManager
    from core.scheduler import scheduler_manager as sm_mod

    job_logger_src = (BACKEND_ROOT / "core/scheduler/job_logger.py").read_text(encoding="utf-8")
    assert "await asyncio.to_thread(\n            self._insert_bitacora" in job_logger_src
    assert "await asyncio.to_thread(_fetch_logs_sync)" in job_logger_src
    assert "await asyncio.to_thread(_fetch_stats_sync)" in job_logger_src

    sql_repo_src = (BACKEND_ROOT / "core/scheduler/sql_repository.py").read_text(encoding="utf-8")
    assert "return await asyncio.to_thread(_execute_sql, query, params, fetch)" in sql_repo_src
    assert "with ThreadPoolExecutor()" not in sql_repo_src

    routes_src = (BACKEND_ROOT / "core/scheduler/routes.py").read_text(encoding="utf-8")
    assert "get_lock_manager().get_lock(job_name)" in routes_src
    assert "DistributedLock(db, job_name)" not in routes_src

    mgr = SchedulerManager.__new__(SchedulerManager)
    mgr.db = None
    mgr.config = SimpleNamespace(jobs={"sync_comercial_abiertas_v2": SimpleNamespace(enabled=True)})
    mgr._run_now_semaphores = {}
    mgr._max_concurrent_run_now = 2

    monkeypatch.setattr(
        sm_mod.SchedulerPersistentStateRepository,
        "get_paused_job_ids",
        classmethod(lambda cls: ["sync_comercial_abiertas_v2"]),
    )
    paused_res = asyncio.run(mgr.run_job_now("sync_comercial_abiertas_v2"))
    assert paused_res["status"] == "paused"

    monkeypatch.setattr(
        sm_mod.SchedulerPersistentStateRepository,
        "get_paused_job_ids",
        classmethod(lambda cls: []),
    )
    busy_lock = SimpleNamespace(
        acquire=AsyncMock(return_value=False),
        release=AsyncMock(),
    )
    monkeypatch.setattr(
        sm_mod,
        "get_lock_manager",
        lambda _db=None: SimpleNamespace(get_lock=lambda _name: busy_lock),
    )
    skipped_res = asyncio.run(mgr.run_job_now("sync_comercial_abiertas_v2"))
    assert skipped_res["status"] == "skipped_locked"

    heartbeat_calls = []

    class FakeAcquiredLock:
        async def acquire(self, timeout_seconds=300):
            return True

        async def start_heartbeat_loop(self, interval_seconds=30, extend_seconds=300):
            heartbeat_calls.append((interval_seconds, extend_seconds))

        async def release(self):
            return None

    fake_logger = SimpleNamespace(
        start_execution=AsyncMock(return_value=SimpleNamespace(run_id="r1")),
        finish_execution=AsyncMock(),
    )
    monkeypatch.setattr(
        sm_mod,
        "get_lock_manager",
        lambda _db=None: SimpleNamespace(get_lock=lambda _name: FakeAcquiredLock()),
    )
    monkeypatch.setattr(sm_mod, "get_job_logger", lambda: fake_logger)
    monkeypatch.setattr(
        sm_mod,
        "run_sync_comercial_abiertas_v2_manual",
        lambda: {
            "status": "OK",
            "unidades_procesadas": 5,
            "unidades_exitosas": 5,
            "unidades_fallidas": 0,
            "total_ventas_abiertas": 1000.0,
            "total_estimado_dia": 5000.0,
            "duracion_segundos": 1.2,
        },
    )
    ok_res = asyncio.run(mgr.run_job_now("sync_comercial_abiertas_v2"))
    assert ok_res["status"] == "executed"
    assert ok_res["execution_status"] == "success"
    assert heartbeat_calls == [(30, 300)]


def test_mb_p0_03_no_uncalled_dual_dependency_factory_across_comercial_routers():
    from core.security import get_current_user_dual_dependency
    from modules.comercial_v2.routes import get_comercial_v2_router
    from modules.comercial_enriquecido.inteligencia_productos_routes import (
        router as productos_router,
    )
    from modules.comercial.inteligencia_operativa_routes import (
        router as operativa_router,
    )

    routers = [get_comercial_v2_router(), productos_router, operativa_router]
    checked = 0
    for router in routers:
        for route in router.routes:
            dependant = getattr(route, "dependant", None)
            if not dependant:
                continue
            for dep in dependant.dependencies:
                checked += 1
                assert dep.call is not get_current_user_dual_dependency, (
                    f"Uncalled Depends(get_current_user_dual_dependency) on {route.path}"
                )
    assert checked >= 20


def test_mb_p0_03_function_object_fails_loudly_not_attribute_error_or_403(caplog):
    from core.rbac_helper_sql import has_full_access
    from modules.comercial_v2.routes import get_unidades_permitidas_v2

    def fake_uncalled_dependency():
        return None

    with pytest.raises(TypeError):
        has_full_access(fake_uncalled_dependency)

    with pytest.raises(HTTPException) as exc:
        asyncio.run(get_unidades_permitidas_v2(fake_uncalled_dependency))
    assert exc.value.status_code == 500
    assert "'function' object has no attribute 'get'" not in caplog.text


def test_mb_p0_03_unit_pk_normalization_and_shared_server_fail_closed(monkeypatch):
    from modules.comercial_v2.routes import (
        _normalizar_unidad_solicitada_v2,
        _resolver_unidades_desde_contexto_rbac,
    )
    from core.unidades_service import UnidadesService

    monkeypatch.setattr(
        UnidadesService,
        "resolver_codigo",
        classmethod(lambda cls, val: "130QRO" if val == "guid-qro-1" else None),
    )
    assert _normalizar_unidad_solicitada_v2("guid-qro-1", ["130QRO", "130MID"]) == "130QRO"
    assert _normalizar_unidad_solicitada_v2("guid-unknown", ["130QRO"]) == "guid-unknown"

    ctx = SimpleNamespace(servers_ids=["srv-mpro"], sucursales_por_server={"srv-mpro": []})
    catalog = [
        {"activo": True, "codigo": "130QRO", "server_id": "srv-mpro", "sucursal_origen_id": "0021"},
        {"activo": True, "codigo": "ORIGEN", "server_id": "srv-mpro", "sucursal_origen_id": "0023"},
    ]
    assert _resolver_unidades_desde_contexto_rbac(ctx, catalog) == []

    ctx_scoped = SimpleNamespace(
        servers_ids=["srv-mpro"],
        sucursales_por_server={"srv-mpro": ["0021"]},
    )
    assert _resolver_unidades_desde_contexto_rbac(ctx_scoped, catalog) == ["130QRO"]


def test_mb_p0_04_runtime_ddl_blocked_by_default_and_on_shared_edarsahub(monkeypatch):
    from modules.agent_harness.sql_environment_isolation import (
        describe_sql_lab_isolation_posture,
        is_runtime_ddl_allowed,
    )

    monkeypatch.delenv("EDARSAHUB_ALLOW_RUNTIME_DDL", raising=False)
    monkeypatch.setenv("EDARSA_ENV", "DEVELOPMENT")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
    assert is_runtime_ddl_allowed() is False

    monkeypatch.setenv("EDARSAHUB_ALLOW_RUNTIME_DDL", "true")
    posture = describe_sql_lab_isolation_posture()
    assert posture["shared_database_risk"] is True
    assert posture["runtime_ddl_allowed"] is False
    assert is_runtime_ddl_allowed() is False

    monkeypatch.setenv("EDARSA_ENV", "PRODUCTION")
    assert is_runtime_ddl_allowed() is False


def test_mb_p0_04_no_import_time_or_get_path_ddl():
    listas_src = (
        BACKEND_ROOT / "modules/comercial/services/listas_competidores_service.py"
    ).read_text(encoding="utf-8")
    assert "\n_ensure_tablas_listas_existen()\n" not in listas_src
    assert "is_runtime_ddl_allowed()" in listas_src

    cc_src = (BACKEND_ROOT / "core/centro_control/routes.py").read_text(encoding="utf-8")
    assert "is_runtime_ddl_allowed()" in cc_src
    get_jobs_start = cc_src.index("async def obtener_estado_jobs")
    get_jobs_end = cc_src.index('@router.post("/jobs"', get_jobs_start)
    get_jobs_block = cc_src[get_jobs_start:get_jobs_end]
    assert "_ensure_scheduler_job_config_table()" not in get_jobs_block
