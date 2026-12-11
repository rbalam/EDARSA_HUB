"""RH Registro de Asistencia V1.0 — pruebas herméticas E2E de contrato, RBAC y paridad frontend.

Sin conexiones SQL reales ni efectos secundarios en Producción.
"""

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

# Ensure hermetic execution inside clean worktrees without backend/.env (never connects to SQL).
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB_HERMETIC_TEST")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "hermetic-test-placeholder")
os.environ.setdefault("JWT_SECRET", "hermetic-test-jwt-secret-placeholder-32chars")

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from core.security import get_current_user
from modules.rh import routes as rh_routes
from modules.rh import service as rh_service

REPO_ROOT = Path(__file__).resolve().parents[2]
RH_ASISTENCIA_JSX = REPO_ROOT / "frontend" / "src" / "components" / "recursos-humanos" / "RhAsistencia.jsx"
RH_PAGE_JS = REPO_ROOT / "frontend" / "src" / "pages" / "RecursosHumanos.js"


def _make_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    user: Dict[str, Any],
    context: SimpleNamespace,
    allow_validar: bool,
) -> TestClient:
    app = FastAPI()
    app.include_router(rh_routes.router, prefix="/api")

    async def _fake_user():
        return user

    async def _fake_resolve_context(_current_user):
        return context

    app.dependency_overrides[get_current_user] = _fake_user

    # Override the exact explicit RBAC dependency declared on PUT /asistencia/{check_id}/validar
    for route in app.routes:
        if getattr(route, "path", "") == "/api/rrhh/asistencia/{check_id}/validar":
            for dep in route.dependant.dependencies:
                if dep.call is not get_current_user:
                    async def _fake_rbac():
                        if not allow_validar:
                            raise HTTPException(
                                status_code=403,
                                detail="Permiso requerido: recursos_humanos.VALIDAR",
                            )
                        return user

                    app.dependency_overrides[dep.call] = _fake_rbac

    monkeypatch.setattr(rh_routes, "resolve_user_access_context", _fake_resolve_context)
    monkeypatch.setattr(
        rh_service.rh_asistencia_service,
        "_get_server",
        lambda: _async_return({"id": "edarsa-hub"}),
    )
    return TestClient(app)


async def _async_return(value: Any) -> Any:
    return value


def test_get_asistencia_multiempresa_multisucursal_isolation(monkeypatch: pytest.MonkeyPatch):
    captured: Dict[str, Any] = {}

    def _fake_query(server, **kwargs):
        captured.clear()
        captured.update(kwargs)
        return {
            "datos": [
                {
                    "CheckID": 10,
                    "ColaboradorID": 101,
                    "Nombre_Completo": "Ana Perez",
                    "SucursalID": 2,
                    "Nombre_Sucursal": "Sucursal Sur",
                    "Puesto": "Cajera",
                    "Tipo_Registro": "Entrada",
                    "FechaHora": "2026-12-08T08:00:00",
                    "Geolocalizacion": "20.96, -89.59",
                    "Validado_Gerencia": False,
                }
            ],
            "total": 1,
            "page": kwargs.get("page", 1),
            "limit": kwargs.get("limit", 50),
        }

    monkeypatch.setattr(rh_service, "query_listar_asistencias", _fake_query)

    ctx = SimpleNamespace(
        tiene_acceso_global=False,
        sucursales_por_server={"srv1": [2]},
        empresas_ids=["EMP-1"],
    )
    client = _make_client(
        monkeypatch,
        user={"id": "u-1", "email": "gerente@edarsa.com.mx", "role": "Supervisor"},
        context=ctx,
        allow_validar=False,
    )

    # Allowed branch succeeds and passes allowed_sucursal_ids=[2]
    resp_ok = client.get("/api/rrhh/asistencia?sucursal_id=2&fecha_desde=2026-12-01&fecha_hasta=2026-12-08")
    assert resp_ok.status_code == 200
    body = resp_ok.json()
    assert len(body["asistencias"]) == 1
    assert captured["allowed_sucursal_ids"] == [2]
    assert captured["sucursal_id"] == 2

    # Out-of-scope branch fails closed with HTTP 403
    resp_forbidden = client.get("/api/rrhh/asistencia?sucursal_id=99")
    assert resp_forbidden.status_code == 403


def test_get_asistencia_empty_scope_fails_closed(monkeypatch: pytest.MonkeyPatch):
    ctx = SimpleNamespace(
        tiene_acceso_global=False,
        sucursales_por_server={},
        empresas_ids=[],
    )
    client = _make_client(
        monkeypatch,
        user={"id": "u-2", "email": "sinalcance@edarsa.com.mx", "role": "Usuario"},
        context=ctx,
        allow_validar=False,
    )
    resp = client.get("/api/rrhh/asistencia")
    assert resp.status_code == 403


def test_post_asistencia_validation_and_branch_scope(monkeypatch: pytest.MonkeyPatch):
    def _fake_register(server, colaborador_id, tipo_registro, geolocalizacion=None, allowed_sucursal_ids=None):
        if allowed_sucursal_ids is not None and colaborador_id == 999:
            return {"success": False, "check_id": None, "error_code": "COLABORADOR_NO_AUTORIZADO"}
        return {"success": True, "check_id": 777}

    monkeypatch.setattr(rh_service, "query_registrar_asistencia", _fake_register)

    ctx = SimpleNamespace(
        tiene_acceso_global=False,
        sucursales_por_server={"srv1": [2]},
        empresas_ids=["EMP-1"],
    )
    client = _make_client(
        monkeypatch,
        user={"id": "u-1", "email": "gerente@edarsa.com.mx", "role": "Supervisor"},
        context=ctx,
        allow_validar=False,
    )

    # Valid registration inside branch scope
    ok = client.post(
        "/api/rrhh/asistencia",
        json={"colaborador_id": 101, "tipo_registro": "Entrada", "geolocalizacion": "20.96, -89.59"},
    )
    assert ok.status_code == 200
    assert ok.json()["check_id"] == 777

    # Out-of-scope / inactive collaborator rejected with 403
    denied = client.post(
        "/api/rrhh/asistencia",
        json={"colaborador_id": 999, "tipo_registro": "Salida"},
    )
    assert denied.status_code == 403

    # Invalid tipo_registro rejected with 422
    invalid = client.post(
        "/api/rrhh/asistencia",
        json={"colaborador_id": 101, "tipo_registro": "Comida"},
    )
    assert invalid.status_code == 422


def test_put_validar_asistencia_positive_and_negative_rbac(monkeypatch: pytest.MonkeyPatch):
    def _fake_validate(server, check_id, allowed_sucursal_ids=None):
        if check_id == 404:
            return {"success": False, "error": "Registro inexistente o fuera de alcance"}
        return {"success": True}

    monkeypatch.setattr(rh_service, "query_validar_asistencia", _fake_validate)

    ctx_global = SimpleNamespace(
        tiene_acceso_global=True,
        sucursales_por_server={},
        empresas_ids=[],
    )

    # Without explicit recursos_humanos.VALIDAR -> HTTP 403
    client_denied = _make_client(
        monkeypatch,
        user={"id": "u-3", "email": "supervisor@edarsa.com.mx", "role": "Administrador"},
        context=ctx_global,
        allow_validar=False,
    )
    assert client_denied.put("/api/rrhh/asistencia/501/validar").status_code == 403

    # With explicit recursos_humanos.VALIDAR -> HTTP 200 for in-scope record, 403 for out-of-scope/missing
    client_allowed = _make_client(
        monkeypatch,
        user={"id": "u-8", "email": "direccion@edarsa.com.mx", "role": "DIRECCION"},
        context=ctx_global,
        allow_validar=True,
    )
    resp_ok = client_allowed.put("/api/rrhh/asistencia/501/validar")
    assert resp_ok.status_code == 200
    assert resp_ok.json()["success"] is True

    assert client_allowed.put("/api/rrhh/asistencia/404/validar").status_code == 403


def test_frontend_asistencia_contract_and_navigation_parity():
    jsx_text = RH_ASISTENCIA_JSX.read_text(encoding="utf-8")
    page_text = RH_PAGE_JS.read_text(encoding="utf-8")

    # RhAsistencia is no longer a placeholder and uses canonical relative API routes (no /api/rrhh/ double prefix)
    assert "Módulo de reloj checador en desarrollo" not in jsx_text
    assert "'/rrhh/asistencia'" in jsx_text
    assert "`/rrhh/asistencia/${checkId}/validar`" in jsx_text
    assert "'/auth/me/effective-permissions'" in jsx_text
    assert "recursos_humanos.VALIDAR" in jsx_text
    assert "'/api/rrhh/" not in jsx_text
    assert '"/api/rrhh/' not in jsx_text
    assert "`/api/rrhh/" not in jsx_text

    # RecursosHumanos.js fixes double /api/rrhh/ prefixes, passes sucursales, and syncs ?tab= URL parameter
    assert "'/api/rrhh/" not in page_text
    assert '"/api/rrhh/' not in page_text
    assert "`/api/rrhh/" not in page_text
    assert "useSearchParams" in page_text
    assert "<RhAsistencia sucursales={sucursales} />" in page_text
