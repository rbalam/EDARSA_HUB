"""Bloque D — Suite E2E certificable de Nestor V1.0 para el laboratorio existente EDARSAHUB_QA en Codespaces.

Reutiliza exclusivamente la coordinacion existente BOS_QA_STRESS (NO crea otro laboratorio):
- HO-BOSQASTRESS-SQLCONNECTIONS-2F648375C82C7E39
- HO-BOSQASTRESS-BOSCERTIFICATI-C18A88352A3C6BCF

Seguridad fail-closed:
- Reutiliza exclusivamente `core.sql_first.connection_factory` (cero `pymssql.connect`/`pyodbc.connect` directos).
- Verifica en configuracion y en tiempo real (`SELECT DB_NAME()`) que TODAS las conexiones SQL
  abiertas durante la ejecucion E2E (`connection_factory`, `core.sql_first.db`, `core.rbac_helper_sql`,
  `core.security`, y `core.refresh_tokens` si estuviera inicializado) resuelvan exclusivamente a `EDARSAHUB_QA`.
- Bloquea fail-closed conexiones externas (`get_external_sql_connection`), perfiles no `default`
  y lectura compartida (`readonly_sql_connection` / `HRLectura` sobre `EDARSAHUB`).
- Nunca envia notificaciones reales (mantiene cuarentena H1 y solo evalua contrato H2 sandbox).
- Limpia todos los registros sinteticos en finally verificando residue == 0.
"""
from __future__ import annotations

import ast
from contextlib import contextmanager
import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

EXPECTED_QA_DATABASE = "EDARSAHUB_QA"
ALLOWED_QA_SQL_PROFILE = "default"
QA_COORDINATION_HANDOFFS = (
    "HO-BOSQASTRESS-SQLCONNECTIONS-2F648375C82C7E39",
    "HO-BOSQASTRESS-BOSCERTIFICATI-C18A88352A3C6BCF",
)


def assert_isolated_qa_database_name(db_name: str | None) -> str:
    clean = str(db_name or "").strip().upper()
    if clean != EXPECTED_QA_DATABASE:
        raise RuntimeError(f"QA_E2E_FORBIDDEN_TARGET_DATABASE:{clean or 'EMPTY'}:EXPECTED_{EXPECTED_QA_DATABASE}")
    return clean


def assert_isolated_qa_sql_config(profile: str = ALLOWED_QA_SQL_PROFILE):
    normalized_profile = str(profile or ALLOWED_QA_SQL_PROFILE).strip().lower()
    if normalized_profile != ALLOWED_QA_SQL_PROFILE:
        raise RuntimeError(f"QA_E2E_FORBIDDEN_SQL_PROFILE:{normalized_profile}:EXPECTED_{ALLOWED_QA_SQL_PROFILE}")
    from core.config.edarsahub_config import get_edarsahub_sql_config

    cfg = get_edarsahub_sql_config(normalized_profile)
    assert_isolated_qa_database_name(cfg.database)
    return cfg


def _verify_live_connection_database(conn: Any) -> str:
    cur = None
    try:
        cur = conn.cursor()
        cur.execute("SELECT DB_NAME()")
        row = cur.fetchone()
        if isinstance(row, dict):
            raw_db = next(iter(row.values()), None)
        elif isinstance(row, (list, tuple)) and row:
            raw_db = row[0]
        else:
            raw_db = None
        return assert_isolated_qa_database_name(raw_db)
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        raise
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass


@contextmanager
def isolated_qa_sql_connections():
    """Enforce fail-closed EDARSAHUB_QA isolation across ALL canonical SQL connection entrypoints."""
    import core.sql_first.connection_factory as conn_factory
    import core.sql_first.db as sql_first_db

    assert_isolated_qa_sql_config(ALLOWED_QA_SQL_PROFILE)

    # Check already-imported modules that cache SQL config or role state
    refresh_mod = sys.modules.get("core.refresh_tokens")
    if refresh_mod is not None and getattr(refresh_mod, "_sql_config", None) is not None:
        cfg_dict = getattr(refresh_mod, "_sql_config")
        assert_isolated_qa_database_name(cfg_dict.get("database") if isinstance(cfg_dict, dict) else None)

    rbac_mod = sys.modules.get("core.rbac_helper_sql")
    if rbac_mod is not None:
        rbac_cfg = getattr(rbac_mod, "_EDARSAHUB_CONFIG", None)
        if isinstance(rbac_cfg, dict) and rbac_cfg.get("database"):
            assert_isolated_qa_database_name(rbac_cfg.get("database"))
        if hasattr(rbac_mod, "_roles_cache"):
            rbac_mod._roles_cache = {}
        if hasattr(rbac_mod, "_cache_timestamp"):
            rbac_mod._cache_timestamp = None

    security_mod = sys.modules.get("core.security")

    audit: dict[str, Any] = {
        "verified_database": EXPECTED_QA_DATABASE,
        "factory_connections_opened": 0,
        "pymssql_connections_opened": 0,
        "blocked_attempts": [],
        "external_sql_blocked": True,
        "readonly_shared_blocked": True,
        "connection_paths_verified": [],
    }

    orig_get_conn = conn_factory.get_edarsahub_connection
    orig_get_pymssql = conn_factory.get_edarsahub_pymssql_connection
    orig_get_external = conn_factory.get_external_sql_connection
    orig_db_get_conn = sql_first_db.get_edarsahub_connection
    orig_db_readonly = sql_first_db.readonly_sql_connection
    orig_sec_get_conn = getattr(security_mod, "get_edarsahub_connection", None) if security_mod else None
    orig_sec_get_pymssql = getattr(security_mod, "get_edarsahub_pymssql_connection", None) if security_mod else None
    orig_sec_get_external = getattr(security_mod, "get_external_sql_connection", None) if security_mod else None

    def _guarded_get_edarsahub_connection(profile: str = ALLOWED_QA_SQL_PROFILE):
        try:
            assert_isolated_qa_sql_config(profile)
        except Exception as exc:
            audit["blocked_attempts"].append(str(exc))
            raise
        conn = orig_get_conn(profile)
        try:
            _verify_live_connection_database(conn)
        except Exception as exc:
            audit["blocked_attempts"].append(str(exc))
            raise
        audit["factory_connections_opened"] += 1
        return conn

    def _guarded_get_edarsahub_pymssql_connection(
        timeout: int = 30,
        login_timeout: int = 10,
        autocommit: bool = False,
        *,
        profile: str = ALLOWED_QA_SQL_PROFILE,
    ):
        try:
            assert_isolated_qa_sql_config(profile)
        except Exception as exc:
            audit["blocked_attempts"].append(str(exc))
            raise
        conn = orig_get_pymssql(
            timeout=timeout,
            login_timeout=login_timeout,
            autocommit=autocommit,
            profile=profile,
        )
        try:
            _verify_live_connection_database(conn)
        except Exception as exc:
            audit["blocked_attempts"].append(str(exc))
            raise
        audit["pymssql_connections_opened"] += 1
        return conn

    def _forbid_external_sql(config: dict):
        audit["blocked_attempts"].append("QA_E2E_EXTERNAL_SQL_FORBIDDEN")
        raise RuntimeError("QA_E2E_EXTERNAL_SQL_FORBIDDEN")

    @contextmanager
    def _forbid_shared_readonly(profile: str = ALLOWED_QA_SQL_PROFILE):
        audit["blocked_attempts"].append("QA_E2E_SHARED_READONLY_SQL_FORBIDDEN")
        raise RuntimeError("QA_E2E_SHARED_READONLY_SQL_FORBIDDEN")
        yield  # pragma: no cover

    conn_factory.get_edarsahub_connection = _guarded_get_edarsahub_connection
    conn_factory.get_edarsahub_pymssql_connection = _guarded_get_edarsahub_pymssql_connection
    conn_factory.get_external_sql_connection = _forbid_external_sql
    sql_first_db.get_edarsahub_connection = _guarded_get_edarsahub_connection
    sql_first_db.readonly_sql_connection = _forbid_shared_readonly
    if security_mod is not None:
        if orig_sec_get_conn is not None:
            security_mod.get_edarsahub_connection = _guarded_get_edarsahub_connection
        if orig_sec_get_pymssql is not None:
            security_mod.get_edarsahub_pymssql_connection = _guarded_get_edarsahub_pymssql_connection
        if orig_sec_get_external is not None:
            security_mod.get_external_sql_connection = _forbid_external_sql

    try:
        yield audit
    finally:
        conn_factory.get_edarsahub_connection = orig_get_conn
        conn_factory.get_edarsahub_pymssql_connection = orig_get_pymssql
        conn_factory.get_external_sql_connection = orig_get_external
        sql_first_db.get_edarsahub_connection = orig_db_get_conn
        sql_first_db.readonly_sql_connection = orig_db_readonly
        if security_mod is not None:
            if orig_sec_get_conn is not None:
                security_mod.get_edarsahub_connection = orig_sec_get_conn
            if orig_sec_get_pymssql is not None:
                security_mod.get_edarsahub_pymssql_connection = orig_sec_get_pymssql
            if orig_sec_get_external is not None:
                security_mod.get_external_sql_connection = orig_sec_get_external


def test_qa_e2e_guard_refuses_shared_and_production_databases(monkeypatch):
    """Guardia siempre activa (sin BD): impide ejecutar E2E fuera de EDARSAHUB_QA."""
    for forbidden in ("", "EDARSAHUB", "EDARSAHUB_PROD", "EDARSAHUB_LIVE_PRD", "master"):
        with pytest.raises(RuntimeError, match="QA_E2E_FORBIDDEN_TARGET_DATABASE"):
            assert_isolated_qa_database_name(forbidden)
    assert assert_isolated_qa_database_name("EDARSAHUB_QA") == "EDARSAHUB_QA"
    assert len(QA_COORDINATION_HANDOFFS) == 2

    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "qa-lab.local")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "qa_user")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "qa_pass")

    for forbidden in ("EDARSAHUB", "EDARSAHUB_PROD", "master"):
        monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", forbidden)
        with pytest.raises(RuntimeError, match="QA_E2E_FORBIDDEN_TARGET_DATABASE"):
            assert_isolated_qa_sql_config("default")

    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB_QA")
    with pytest.raises(RuntimeError, match="QA_E2E_FORBIDDEN_SQL_PROFILE"):
        assert_isolated_qa_sql_config("writer")
    cfg = assert_isolated_qa_sql_config("default")
    assert cfg.database == "EDARSAHUB_QA"


def test_qa_e2e_isolated_connection_factory_guard_blocks_shared_db_and_external_egress(monkeypatch):
    """Demuestra offline que TODAS las rutas canonicas de conexion SQL fallan cerrado si desvian de EDARSAHUB_QA."""
    import core.sql_first.connection_factory as conn_factory
    import core.sql_first.db as sql_first_db

    monkeypatch.setenv("EDARSAHUB_SQL_HOST", "qa-lab.local")
    monkeypatch.setenv("EDARSAHUB_SQL_PORT", "1433")
    monkeypatch.setenv("EDARSAHUB_SQL_DATABASE", "EDARSAHUB_QA")
    monkeypatch.setenv("EDARSAHUB_SQL_USER", "qa_user")
    monkeypatch.setenv("EDARSAHUB_SQL_PASSWORD", "qa_pass")

    class _FakeCursor:
        def __init__(self, db_name: str):
            self._db_name = db_name
            self.closed = False

        def execute(self, sql: str, params=None):
            return None

        def fetchone(self):
            return (self._db_name,)

        def close(self):
            self.closed = True

    class _FakeConn:
        def __init__(self, db_name: str):
            self._db_name = db_name
            self.closed = False

        def cursor(self, *args, **kwargs):
            return _FakeCursor(self._db_name)

        def close(self):
            self.closed = True

    created_conns: list[_FakeConn] = []
    db_state = {"name": "EDARSAHUB_QA"}

    def _fake_get_conn(profile: str = "default"):
        c = _FakeConn(db_state["name"])
        created_conns.append(c)
        return c

    def _fake_get_pymssql(timeout: int = 30, login_timeout: int = 10, autocommit: bool = False, *, profile: str = "default"):
        c = _FakeConn(db_state["name"])
        created_conns.append(c)
        return c

    monkeypatch.setattr(conn_factory, "get_edarsahub_connection", _fake_get_conn)
    monkeypatch.setattr(conn_factory, "get_edarsahub_pymssql_connection", _fake_get_pymssql)
    monkeypatch.setattr(sql_first_db, "get_edarsahub_connection", _fake_get_conn)

    # 1. Fail-closed if refresh_tokens holds a cached config pointing to shared EDARSAHUB
    import core.rbac_helper_sql as rbac_helper
    import core.refresh_tokens as refresh_tokens
    import core.security as security_mod

    orig_rt_cfg = refresh_tokens._sql_config
    orig_rbac_cfg = dict(rbac_helper._EDARSAHUB_CONFIG)
    try:
        refresh_tokens._sql_config = {"database": "EDARSAHUB"}
        with pytest.raises(RuntimeError, match="QA_E2E_FORBIDDEN_TARGET_DATABASE:EDARSAHUB"):
            with isolated_qa_sql_connections():
                pass
        refresh_tokens._sql_config = None

        rbac_helper._EDARSAHUB_CONFIG["database"] = "EDARSAHUB"
        with pytest.raises(RuntimeError, match="QA_E2E_FORBIDDEN_TARGET_DATABASE:EDARSAHUB"):
            with isolated_qa_sql_connections():
                pass
        rbac_helper._EDARSAHUB_CONFIG["database"] = "EDARSAHUB_QA"

        monkeypatch.setattr(security_mod, "get_edarsahub_connection", _fake_get_conn)
        monkeypatch.setattr(security_mod, "get_edarsahub_pymssql_connection", _fake_get_pymssql)

        # 2. Inside guard: EDARSAHUB_QA passes across connection_factory + sql_first.db + rbac_helper + security
        with isolated_qa_sql_connections() as audit:
            with sql_first_db.sql_connection() as c1:
                assert c1._db_name == "EDARSAHUB_QA"
            c2 = conn_factory.get_edarsahub_pymssql_connection()
            assert c2._db_name == "EDARSAHUB_QA"
            c2.close()
            c3 = rbac_helper._get_connection()
            assert c3._db_name == "EDARSAHUB_QA"
            c3.close()
            c4 = security_mod.get_edarsahub_pymssql_connection()
            assert c4._db_name == "EDARSAHUB_QA"
            c4.close()
            assert audit["factory_connections_opened"] == 2
            assert audit["pymssql_connections_opened"] == 2

            # External SQL egress forbidden (both connection_factory and core.security binding)
            with pytest.raises(RuntimeError, match="QA_E2E_EXTERNAL_SQL_FORBIDDEN"):
                conn_factory.get_external_sql_connection({"host": "ext", "database": "other", "user": "u", "password": "p"})
            with pytest.raises(RuntimeError, match="QA_E2E_EXTERNAL_SQL_FORBIDDEN"):
                security_mod.get_external_sql_connection({"host": "ext", "database": "other", "user": "u", "password": "p"})

            # Shared HRLectura readonly connection forbidden
            with pytest.raises(RuntimeError, match="QA_E2E_SHARED_READONLY_SQL_FORBIDDEN"):
                with sql_first_db.readonly_sql_connection():
                    pass

            # Profile != default forbidden
            with pytest.raises(RuntimeError, match="QA_E2E_FORBIDDEN_SQL_PROFILE:writer"):
                conn_factory.get_edarsahub_connection(profile="writer")

            # Live server returning DB_NAME()=EDARSAHUB is rejected and immediately closed across all paths
            db_state["name"] = "EDARSAHUB"
            with pytest.raises(RuntimeError, match="QA_E2E_FORBIDDEN_TARGET_DATABASE:EDARSAHUB"):
                sql_first_db.get_sql_connection()
            assert created_conns[-1].closed is True

            with pytest.raises(RuntimeError, match="QA_E2E_FORBIDDEN_TARGET_DATABASE:EDARSAHUB"):
                rbac_helper._get_connection()
            assert created_conns[-1].closed is True

            with pytest.raises(RuntimeError, match="QA_E2E_FORBIDDEN_TARGET_DATABASE:EDARSAHUB"):
                security_mod.get_edarsahub_pymssql_connection()
            assert created_conns[-1].closed is True
    finally:
        refresh_tokens._sql_config = orig_rt_cfg
        rbac_helper._EDARSAHUB_CONFIG.clear()
        rbac_helper._EDARSAHUB_CONFIG.update(orig_rbac_cfg)

    # 3. Wrappers cleanly restored on exit
    assert conn_factory.get_edarsahub_connection is _fake_get_conn
    assert conn_factory.get_edarsahub_pymssql_connection is _fake_get_pymssql
    assert sql_first_db.get_edarsahub_connection is _fake_get_conn
    assert security_mod.get_edarsahub_pymssql_connection is _fake_get_pymssql


def test_qa_e2e_module_reuses_canonical_connection_factory_without_direct_pymssql():
    """Contrato estatico: esta suite E2E reutiliza core.sql_first.connection_factory sin pymssql/pyodbc directo."""
    src = Path(__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    assert "core.sql_first.connection_factory" in src
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "connect" and isinstance(node.func.value, ast.Name):
                assert node.func.value.id not in {"pymssql", "pyodbc"}, (
                    f"Direct {node.func.value.id}.connect() forbidden in QA E2E suite"
                )


@pytest.mark.skipif(
    os.environ.get("EDARSAHUB_QA_E2E") != "1",
    reason="Ejecucion exclusiva dentro del laboratorio acreditado EDARSAHUB_QA en Codespaces (EDARSAHUB_QA_E2E=1)",
)
def test_nestor_v1_e2e_on_accredited_edarsahub_qa_lab():
    """E2E real sobre EDARSAHUB_QA: 4 areas, aislamiento SQL total, multiempresa, SHA-256, concurrencia, alertas y cleanup."""
    # 1. Fail-closed BEFORE importing modules that read SQL config at import time
    assert_isolated_qa_sql_config(ALLOWED_QA_SQL_PROFILE)

    import core.rbac_helper_sql as rbac_helper
    import core.sql_first.connection_factory as conn_factory
    import core.sql_first.db as sql_first_db
    from core.rbac_helper_sql import NIVEL_ACCESO_TOTAL
    from core.security import create_token
    from modules.catalogo_ampliado import alert_service, document_service as doc_svc, h2_sandbox_contract
    from modules.catalogo_ampliado.routes import router

    mark = f"NESTOR_QA_E2E_{os.environ.get('GITHUB_RUN_ID', 'local')}"
    evidence_path = Path(os.environ.get("NESTOR_QA_E2E_EVIDENCE_FILE", "/tmp/nestor_qa_e2e_evidence.json"))
    evidence: dict[str, Any] = {
        "schema": "edarsahub.nestor-v1.qa-e2e.v1",
        "database": EXPECTED_QA_DATABASE,
        "reused_handoffs": list(QA_COORDINATION_HANDOFFS),
        "status": "FAIL",
        "checks": {},
        "sql_isolation": {},
        "cleanup": {},
        "production_touched": False,
        "real_notifications_sent": False,
    }
    created = {"tipos": [], "roles": [], "personas": [], "rels": [], "docs": [], "reglas": []}
    before_cfgs: dict[int, dict | None] = {}
    failure: Exception | None = None

    with isolated_qa_sql_connections() as sql_audit:
        # 2. Prove EVERY canonical SQL entrypoint resolves to EDARSAHUB_QA
        conn = conn_factory.get_edarsahub_pymssql_connection(timeout=60, login_timeout=15)
        cur = conn.cursor(as_dict=True)
        cur.execute("SELECT DB_NAME() AS db_name")
        actual_db = assert_isolated_qa_database_name((cur.fetchone() or {}).get("db_name"))
        sql_audit["connection_paths_verified"].append("core.sql_first.connection_factory.get_edarsahub_pymssql_connection")

        with sql_first_db.sql_connection() as probe_db_conn:
            assert _verify_live_connection_database(probe_db_conn) == EXPECTED_QA_DATABASE
        sql_audit["connection_paths_verified"].append("core.sql_first.db.sql_connection")

        probe_rbac_conn = rbac_helper._get_connection()
        try:
            assert _verify_live_connection_database(probe_rbac_conn) == EXPECTED_QA_DATABASE
        finally:
            probe_rbac_conn.close()
        sql_audit["connection_paths_verified"].append("core.rbac_helper_sql._get_connection")

        evidence["database"] = actual_db
        evidence["checks"]["all_sql_connections_isolated_to_edarsahub_qa"] = True

        # Storage en memoria aislado para pruebas QA sin tocar almacenamiento compartido externo
        qa_blobs: dict[str, tuple[bytes, str]] = {}
        orig_put = doc_svc.object_storage.put_object
        orig_get = doc_svc.object_storage.get_object

        def _qa_put(k: str, raw: bytes, mime: str):
            qa_blobs[k] = (raw, mime)
            return {"path": k, "size": len(raw)}

        def _qa_get(k: str):
            return qa_blobs[k]

        doc_svc.object_storage.put_object = _qa_put
        doc_svc.object_storage.get_object = _qa_get

        try:
            cur.execute(
                """
                SELECT TOP 1 uc.UsuarioID, uc.Email, ur.CodigoRol
                FROM dbo.Usuario_Catalogo uc
                JOIN dbo.Usuario_RolesAsignacion a ON a.UsuarioID=uc.UsuarioID AND ISNULL(a.Activo,1)=1 AND ISNULL(a.EsPrincipal,0)=1
                JOIN dbo.Usuario_Roles ur ON ur.RolID=a.RolID AND ISNULL(ur.Activo,1)=1
                WHERE ISNULL(uc.Activo,1)=1 AND ur.NivelJerarquia >= %s AND uc.Email IS NOT NULL
                ORDER BY ur.NivelJerarquia DESC, uc.UsuarioID
                """,
                (NIVEL_ACCESO_TOTAL,),
            )
            admin_user = cur.fetchone()
            cur.execute(
                """
                SELECT TOP 1 uc.UsuarioID, uc.Email, ur.CodigoRol
                FROM dbo.Usuario_Catalogo uc
                JOIN dbo.Usuario_RolesAsignacion a ON a.UsuarioID=uc.UsuarioID AND ISNULL(a.Activo,1)=1 AND ISNULL(a.EsPrincipal,0)=1
                JOIN dbo.Usuario_Roles ur ON ur.RolID=a.RolID AND ISNULL(ur.Activo,1)=1
                WHERE ISNULL(uc.Activo,1)=1 AND ur.NivelJerarquia < %s AND uc.Email IS NOT NULL
                ORDER BY ur.NivelJerarquia ASC, uc.UsuarioID
                """,
                (NIVEL_ACCESO_TOTAL,),
            )
            low_user = cur.fetchone()
            cur.execute("SELECT TOP 2 EmpresaID FROM dbo.Sistema_Empresas WHERE ISNULL(Activo,1)=1 ORDER BY EmpresaID")
            emp_rows = cur.fetchall() or []
            assert admin_user and low_user and len(emp_rows) >= 2, "QA_CANONICAL_FIXTURES_REQUIRED"
            e1, e2 = int(emp_rows[0]["EmpresaID"]), int(emp_rows[1]["EmpresaID"])
            for eid in (e1, e2):
                cur.execute("SELECT * FROM dbo.Gobierno_EmpresaConfiguracion WHERE EmpresaID=%s", (eid,))
                before_cfgs[eid] = cur.fetchone()

            app = FastAPI()
            app.include_router(router, prefix="/api")
            client = TestClient(app)
            hi = {"Authorization": "Bearer " + create_token(str(admin_user["UsuarioID"]), admin_user["Email"], admin_user["CodigoRol"])}
            lo = {"Authorization": "Bearer " + create_token(str(low_user["UsuarioID"]), low_user["Email"], low_user["CodigoRol"])}
            base = "/api/catalogo-ampliado"

            # 1. RBAC fail-closed
            evidence["checks"]["rbac_unauth"] = client.get(f"{base}/empresas").status_code in (401, 403)
            evidence["checks"]["rbac_low_403"] = client.get(f"{base}/empresas", headers=lo).status_code == 403
            evidence["checks"]["rbac_admin_200"] = client.get(f"{base}/empresas", headers=hi).status_code == 200

            # 2. Activacion controlada de 2 empresas
            for eid in (e1, e2):
                assert client.put(f"{base}/empresas/{eid}/configuracion", headers=hi, json={"catalogo_legal_ampliado_activo": True, "dias_alerta_default": 30}).status_code == 200

            # 3. Catalogos + Persona + Relaciones en 2 empresas + concurrencia duplicado
            rol_id = client.post(f"{base}/roles-corporativos", headers=hi, json={"codigo": f"ROL_{mark[:18]}", "nombre": f"Socio {mark}", "requiere_participacion": True}).json()["data"]["RolCorporativoID"]
            created["roles"].append(rol_id)
            td_emp = client.post(f"{base}/tipos-documento", headers=hi, json={"codigo": f"TE_{mark[:18]}", "nombre": f"Acta {mark}", "propietario_permitido": "EMPRESA", "requiere_vigencia": True, "sensibilidad": "RESTRINGIDO"}).json()["data"]["TipoDocumentoID"]
            td_pers = client.post(f"{base}/tipos-documento", headers=hi, json={"codigo": f"TP_{mark[:18]}", "nombre": f"INE {mark}", "propietario_permitido": "PERSONA", "requiere_vigencia": True, "sensibilidad": "CONFIDENCIAL"}).json()["data"]["TipoDocumentoID"]
            td_rel = client.post(f"{base}/tipos-documento", headers=hi, json={"codigo": f"TR_{mark[:18]}", "nombre": f"Poder {mark}", "propietario_permitido": "RELACION", "requiere_vigencia": False, "sensibilidad": "RESTRINGIDO"}).json()["data"]["TipoDocumentoID"]
            created["tipos"].extend([td_emp, td_pers, td_rel])

            pers_id = client.post(f"{base}/personas", headers=hi, json={"nombre": mark, "rfc": f"QA{str(abs(hash(mark)))[:11]}"}).json()["data"]["PersonaID"]
            created["personas"].append(pers_id)

            def _assign_e1(_):
                return client.post(f"{base}/empresas/{e1}/roles", headers=hi, json={"persona_id": pers_id, "rol_corporativo_id": rol_id, "participacion_pct": 50.0})

            with ThreadPoolExecutor(max_workers=4) as ex:
                resps = list(ex.map(_assign_e1, range(4)))
            ok_resps = [r for r in resps if r.status_code == 201]
            conflict_resps = [r for r in resps if r.status_code == 409]
            evidence["checks"]["concurrent_duplicate_role_blocked"] = (len(ok_resps) == 1 and len(conflict_resps) == 3)
            rel_e1 = ok_resps[0].json()["data"]["PersonaEmpresaRolID"]
            rel_e2 = client.post(f"{base}/empresas/{e2}/roles", headers=hi, json={"persona_id": pers_id, "rol_corporativo_id": rol_id, "participacion_pct": 25.0}).json()["data"]["PersonaEmpresaRolID"]
            created["rels"].extend([rel_e1, rel_e2])

            # 4. Aislamiento multiempresa + PropietarioPermitido
            evidence["checks"]["propietario_mismatch_422"] = client.post(f"{base}/empresas/{e1}/documentos", headers=hi, json={"tipo_documento_id": td_emp, "propietario_tipo": "RELACION", "persona_empresa_rol_id": rel_e1, "titulo": mark}).status_code == 422
            evidence["checks"]["cross_empresa_rel_403"] = client.post(f"{base}/empresas/{e1}/documentos", headers=hi, json={"tipo_documento_id": td_rel, "propietario_tipo": "RELACION", "persona_empresa_rol_id": rel_e2, "titulo": mark}).status_code == 403

            # 5. Documento PERSONA compartido entre e1 y e2 + upload + SHA-256 + tamper + validacion + alertas sin duplicados
            doc_pers = client.post(f"{base}/empresas/{e1}/documentos", headers=hi, json={"tipo_documento_id": td_pers, "propietario_tipo": "PERSONA", "persona_id": pers_id, "titulo": f"INE {mark}"}).json()["data"]["DocumentoID"]
            created["docs"].append(doc_pers)
            raw_pdf = f"%PDF-1.4 {mark}".encode()
            exp_date = str(date.today() + timedelta(days=15))
            r_up = client.post(
                f"{base}/documentos/{doc_pers}/versiones/upload",
                headers=hi,
                params={"empresa_id": e1},
                files={"archivo": ("ine.pdf", raw_pdf, "application/pdf")},
                data={"fecha_emision": str(date.today()), "fecha_vencimiento": exp_date},
            )
            assert r_up.status_code == 201
            ver = r_up.json()["data"]
            evidence["checks"]["download_sha256_ok"] = client.get(f"{base}/documentos/{doc_pers}/versiones/{ver['DocumentoVersionID']}/archivo", headers=hi, params={"empresa_id": e1}).headers.get("X-Content-SHA256") == hashlib.sha256(raw_pdf).hexdigest()
            qa_blobs[ver["StorageKey"]] = (b"TAMPERED", "application/pdf")
            evidence["checks"]["download_tamper_blocked_409"] = client.get(f"{base}/documentos/{doc_pers}/versiones/{ver['DocumentoVersionID']}/archivo", headers=hi, params={"empresa_id": e1}).status_code == 409
            qa_blobs[ver["StorageKey"]] = (raw_pdf, "application/pdf")

            assert client.post(f"{base}/documentos/{doc_pers}/versiones/{ver['DocumentoVersionID']}/revision", headers=hi, params={"empresa_id": e1}, json={"estado_revision": "VALIDADO", "motivo": "QA E2E"}).status_code == 200

            regla_e1 = client.post(f"{base}/empresas/{e1}/alertas/reglas", headers=hi, json={"tipo_documento_id": td_pers, "usuario_objetivo_id": int(admin_user["UsuarioID"]), "dias_antes": 30, "canal": "TAREA"}).json()["data"]["AlertaReglaID"]
            created["reglas"].append(regla_e1)
            p1 = alert_service.planificar_alertas()
            p2 = alert_service.planificar_alertas()
            evidence["checks"]["persona_doc_alert_planned_idempotent"] = (p1["planned"] >= 1 and p2["planned"] == 0)

            # Cumplimiento resumen incluye Vigentes
            res_e1 = client.get(f"{base}/empresas/{e1}/cumplimiento/resumen", headers=hi, params={"dias": 30}).json()["data"]
            evidence["checks"]["cumplimiento_has_vigentes_key"] = "Vigentes" in res_e1

            # Canary fail-closed y H2 sandbox seguro
            evidence["checks"]["canary_quarantined_503"] = client.post(f"{base}/notifications/canary", headers=hi, json={"email": "qa@edarsa.invalid", "whatsapp": "+529991112233", "canary_key": mark, "confirm_real_send": True}).status_code == 503
            sb = h2_sandbox_contract.build_sandbox_preview(environment="DEVELOPMENT", tenant_id=f"EMPRESA:{e1}", event="DOCUMENTO_VENCIMIENTO", channel="email", recipient="qa@edarsa.invalid", allowed_recipients=("qa@edarsa.invalid",), sandbox_key=mark, operator_opt_in=True, event_registered=True)
            evidence["checks"]["h2_sandbox_safe"] = (sb.send_enabled is False and sb.queue_write_enabled is False)

            assert all(evidence["checks"].values()), evidence["checks"]
            evidence["status"] = "PASS"
        except Exception as exc:
            failure = exc
            evidence["error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
        finally:
            doc_svc.object_storage.put_object = orig_put
            doc_svc.object_storage.get_object = orig_get
            try:
                for rid in created["reglas"]:
                    cur.execute("DELETE FROM dbo.Gobierno_AlertaEvento WHERE AlertaReglaID=%s", (rid,))
                    cur.execute("DELETE FROM dbo.Gobierno_AlertaRegla WHERE AlertaReglaID=%s", (rid,))
                for did in created["docs"]:
                    cur.execute("DELETE FROM dbo.Gobierno_AlertaEvento WHERE DocumentoVersionID IN (SELECT DocumentoVersionID FROM dbo.Gobierno_DocumentoVersion WHERE DocumentoID=%s)", (did,))
                    cur.execute("DELETE FROM dbo.Gobierno_DocumentoMovimiento WHERE DocumentoID=%s", (did,))
                    cur.execute("DELETE FROM dbo.Gobierno_DocumentoVersion WHERE DocumentoID=%s", (did,))
                    cur.execute("DELETE FROM dbo.Gobierno_Documento WHERE DocumentoID=%s", (did,))
                for relid in created["rels"]:
                    cur.execute("DELETE FROM dbo.Gobierno_PersonaEmpresaRol WHERE PersonaEmpresaRolID=%s", (relid,))
                for pid in created["personas"]:
                    cur.execute("DELETE FROM dbo.Gobierno_PersonaVinculo WHERE PersonaID=%s", (pid,))
                    cur.execute("DELETE FROM dbo.Gobierno_Persona WHERE PersonaID=%s", (pid,))
                for tid in created["tipos"]:
                    cur.execute("DELETE FROM dbo.Gobierno_TipoDocumento WHERE TipoDocumentoID=%s", (tid,))
                for rcid in created["roles"]:
                    cur.execute("DELETE FROM dbo.Gobierno_RolCorporativoCatalogo WHERE RolCorporativoID=%s", (rcid,))
                for eid, prev in before_cfgs.items():
                    if prev:
                        cur.execute(
                            "UPDATE dbo.Gobierno_EmpresaConfiguracion SET CatalogoLegalAmpliadoActivo=%s,DiasAlertaDefault=%s,Activo=%s,FechaActualizacion=%s,UsuarioActualizacionID=%s WHERE EmpresaID=%s",
                            (prev["CatalogoLegalAmpliadoActivo"], prev["DiasAlertaDefault"], prev["Activo"], prev["FechaActualizacion"], prev["UsuarioActualizacionID"], eid),
                        )
                    else:
                        cur.execute("DELETE FROM dbo.Gobierno_EmpresaConfiguracion WHERE EmpresaID=%s", (eid,))
                conn.commit()
                cur.execute("SELECT (SELECT COUNT_BIG(*) FROM dbo.Gobierno_Persona WHERE Nombre=%s)+(SELECT COUNT_BIG(*) FROM dbo.Gobierno_Documento WHERE Titulo LIKE %s) AS residue", (mark, f"%{mark}%"))
                residue = int(cur.fetchone()["residue"])
                evidence["cleanup"] = {"complete": residue == 0, "residue": residue}
                if residue != 0:
                    evidence["status"] = "FAIL"
            except Exception as clean_exc:
                conn.rollback()
                evidence["cleanup"] = {"complete": False, "error": str(clean_exc)[:500]}
                evidence["status"] = "FAIL"
            evidence["sql_isolation"] = dict(sql_audit)
            evidence_path.parent.mkdir(parents=True, exist_ok=True)
            evidence_path.write_text(json.dumps(evidence, indent=2, sort_keys=True, default=str), encoding="utf-8")
            cur.close()
            conn.close()

    if failure:
        raise failure
    assert evidence["status"] == "PASS" and evidence["cleanup"]["complete"] and evidence["cleanup"]["residue"] == 0
