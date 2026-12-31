"""Pruebas herméticas P0 para resolución SQL RBAC en get_unidades_permitidas_v2.

Valida que:
1. Un usuario SQL_USUARIO_CATALOGO (ej. GERENCIA sin empresas_permitidas legacy)
   recibe exactamente las unidades asignadas en UserAccessContext y desbloquea
   /v2/comercial/periodos/disponibles sin elevar privilegios.
2. En servidores compartidos (ej. MPRO 0021=130QRO y 0023=ORIGEN), un usuario
   asignado sólo a una sucursal (0023) NO ve la otra unidad (130QRO).
3. Un usuario sin permiso funcional comercial_VER / tablero_ejecutivo_VER falla
   cerrado ([] -> HTTP 403), aunque tenga servidores asignados para otros módulos.
4. Un usuario sin servidores ni acceso global falla cerrado ([] -> HTTP 403).
"""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
import os

import pytest
from fastapi import HTTPException

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-only-not-production")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "test.invalid")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "test_readonly")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test_only_not_a_secret")

from modules.comercial_v2 import periodos_routes, routes as v2_routes


CATALOGO_DEMO = [
    {
        "codigo": "130MID",
        "nombre": "130° MERIDA",
        "server_id": "a5547321-1139-4d2b-9d53-182ca737b6b6",
        "sucursal_origen_id": None,
        "activo": True,
    },
    {
        "codigo": "130QRO",
        "nombre": "130° QUERETARO",
        "server_id": "1b230a06-ffaf-4c70-bd27-b1be3579dea6",
        "sucursal_origen_id": "0021",
        "activo": True,
    },
    {
        "codigo": "CIENFUEGOS",
        "nombre": "CIENFUEGOS",
        "server_id": "6d053c22-523e-48c0-b72b-96081e2d781b",
        "sucursal_origen_id": None,
        "activo": True,
    },
    {
        "codigo": "ESTELAR",
        "nombre": "LA ESTELAR",
        "server_id": "a5ff0e25-f029-43db-b634-d4ac814c904f",
        "sucursal_origen_id": None,
        "activo": True,
    },
    {
        "codigo": "ORIGEN",
        "nombre": "ORIGEN",
        "server_id": "1b230a06-ffaf-4c70-bd27-b1be3579dea6",
        "sucursal_origen_id": "0023",
        "activo": True,
    },
]


@pytest.mark.asyncio
async def test_sql_user_gerencia_resolves_assigned_units_without_legacy_empresas_permitidas(monkeypatch):
    import core.rbac_helper_sql as rbac_helper
    import core.unidades_service as unidades_mod
    import core.user_access_context as ctx_mod

    monkeypatch.setattr(rbac_helper, "has_full_access", lambda user: False)
    monkeypatch.setattr(v2_routes, "get_user_unidades_negocio", AsyncMock(return_value=[]))
    monkeypatch.setattr(unidades_mod.UnidadesService, "get_codigos_set", staticmethod(lambda: {u["codigo"] for u in CATALOGO_DEMO}))
    monkeypatch.setattr(unidades_mod.UnidadesService, "get_all", staticmethod(lambda: CATALOGO_DEMO))

    ctx = SimpleNamespace(
        tiene_acceso_global=False,
        fuente_acceso="RBAC",
        permisos=["comercial_VER", "tablero_ejecutivo_VER"],
        servers_ids=[
            "a5547321-1139-4d2b-9d53-182ca737b6b6",
            "6d053c22-523e-48c0-b72b-96081e2d781b",
            "1b230a06-ffaf-4c70-bd27-b1be3579dea6",
            "a5ff0e25-f029-43db-b634-d4ac814c904f",
        ],
        sucursales_por_server={
            "a5547321-1139-4d2b-9d53-182ca737b6b6": ["130_MERIDA"],
            "6d053c22-523e-48c0-b72b-96081e2d781b": ["CIENFUEGOS"],
            "1b230a06-ffaf-4c70-bd27-b1be3579dea6": ["0021", "0023"],
            "a5ff0e25-f029-43db-b634-d4ac814c904f": ["default", "LA_ESTELAR"],
        },
    )
    monkeypatch.setattr(ctx_mod, "resolve_user_access_context", AsyncMock(return_value=ctx))

    unidades = await v2_routes.get_unidades_permitidas_v2({
        "_sql_usuario_id": 9,
        "email": "david.ricardez@cienfuegos.mx",
        "role": "Gerencia",
        "auth_source": "SQL_USUARIO_CATALOGO",
    })
    assert unidades == ["130MID", "130QRO", "CIENFUEGOS", "ESTELAR", "ORIGEN"]


def test_shared_mpro_server_strictly_isolates_branch_units_without_privilege_escalation():
    ctx_only_origen = SimpleNamespace(
        tiene_acceso_global=False,
        permisos=["tablero_ejecutivo_VER"],
        servers_ids=["1b230a06-ffaf-4c70-bd27-b1be3579dea6"],
        sucursales_por_server={"1b230a06-ffaf-4c70-bd27-b1be3579dea6": ["0023"]},
    )
    assert v2_routes._resolver_unidades_desde_contexto_rbac(
        ctx_only_origen, CATALOGO_DEMO
    ) == ["ORIGEN"]


def test_user_without_comercial_or_executive_permission_fails_closed():
    ctx_compras_only = SimpleNamespace(
        tiene_acceso_global=False,
        permisos=["COMPRAS_VER", "INVENTARIOS_VER"],
        servers_ids=["6d053c22-523e-48c0-b72b-96081e2d781b"],
        sucursales_por_server={"6d053c22-523e-48c0-b72b-96081e2d781b": ["CIENFUEGOS"]},
    )
    assert v2_routes._resolver_unidades_desde_contexto_rbac(
        ctx_compras_only, CATALOGO_DEMO
    ) == []


@pytest.mark.asyncio
async def test_user_with_no_assigned_servers_fails_closed_403(monkeypatch):
    import core.rbac_helper_sql as rbac_helper
    import core.unidades_service as unidades_mod
    import core.user_access_context as ctx_mod

    monkeypatch.setattr(rbac_helper, "has_full_access", lambda user: False)
    monkeypatch.setattr(v2_routes, "get_user_unidades_negocio", AsyncMock(return_value=[]))
    monkeypatch.setattr(unidades_mod.UnidadesService, "get_codigos_set", staticmethod(lambda: {u["codigo"] for u in CATALOGO_DEMO}))
    monkeypatch.setattr(unidades_mod.UnidadesService, "get_all", staticmethod(lambda: CATALOGO_DEMO))
    monkeypatch.setattr(
        ctx_mod,
        "resolve_user_access_context",
        AsyncMock(return_value=SimpleNamespace(
            tiene_acceso_global=False,
            permisos=["tablero_ejecutivo_VER"],
            servers_ids=[],
            sucursales_por_server={},
        )),
    )

    with pytest.raises(HTTPException) as exc:
        await periodos_routes.obtener_periodos_disponibles(
            unidad_negocio_pk=None,
            current_user={"_sql_usuario_id": 999, "email": "sin.unidades@edarsa.mx"},
        )
    assert exc.value.status_code == 403
