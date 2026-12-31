"""Pruebas P0 Rendimiento Macrolote A — Menú y Contexto RBAC no bloqueantes y con pool SQL web."""

from __future__ import annotations

import os
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("JWT_SECRET", "test-jwt-secret-only-not-production")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test-only")

from modules.rbac_context_sql import context_routes
from modules.sistema import menu_routes
from modules.sistema.menu_service import MenuService


@pytest.mark.asyncio
async def test_menu_routes_offload_to_threadpool(monkeypatch):
    calls = []
    orig_to_thread = menu_routes.asyncio.to_thread

    async def _spy_to_thread(fn, *args, **kwargs):
        calls.append(getattr(fn, "__name__", str(fn)))
        return await orig_to_thread(fn, *args, **kwargs)

    fake_svc = MagicMock()
    fake_svc.obtener_menus_current_user.return_value = {
        "menus": [{"codigo": "COMERCIAL"}],
        "es_superadmin": False,
        "resolved_unidad_negocio_id": "unit-1",
        "context_resolution_mode": "UNIT_CONTEXT",
        "inconsistency_detected": False,
        "inconsistency_code": None,
    }
    fake_svc.obtener_favoritos_current_user.return_value = {"rutas": ["/tablero-ejecutivo"], "total": 1}

    monkeypatch.setattr(menu_routes.asyncio, "to_thread", _spy_to_thread)
    monkeypatch.setattr(menu_routes, "get_menu_service", lambda: fake_svc)

    res_menu = await menu_routes.obtener_menus_usuario(
        unidad_negocio_id="unit-1",
        current_user={"UsuarioID": 10},
    )
    assert res_menu["total"] == 1
    assert res_menu["resolved_unidad_negocio_id"] == "unit-1"

    res_fav = await menu_routes.obtener_menu_favoritos(current_user={"UsuarioID": 10})
    assert res_fav["rutas"] == ["/tablero-ejecutivo"]
    assert len(calls) == 2
    assert any("obtener_menus_current_user" in c for c in calls)
    assert any("obtener_favoritos_current_user" in c for c in calls)


@pytest.mark.asyncio
async def test_context_routes_offload_to_threadpool(monkeypatch):
    calls = []
    orig_to_thread = context_routes.asyncio.to_thread

    async def _spy_to_thread(fn, *args, **kwargs):
        calls.append(getattr(fn, "__name__", str(fn)))
        return await orig_to_thread(fn, *args, **kwargs)

    monkeypatch.setattr(context_routes.asyncio, "to_thread", _spy_to_thread)
    def _fake_enrich(u):
        return {**u, "usuario_id": 10}

    def _fake_get_user_context(*a, **kw):
        return {"usuario_id": 10, "unidad_activa": "unit-1", "unidades_permitidas": ["unit-1"]}

    monkeypatch.setattr(context_routes, "enrich_current_user_with_sql_id", _fake_enrich)
    monkeypatch.setattr(context_routes.service, "get_user_context", _fake_get_user_context)

    ctx = await context_routes.get_access_context(
        unidad_negocio_id="unit-1",
        current_user={"email": "u10@synth.local"},
    )
    assert ctx["unidad_activa"] == "unit-1"
    assert "_fake_enrich" in calls
    assert "_fake_get_user_context" in calls


def test_menu_service_readonly_connection_uses_web_pool_and_respects_monkeypatch(monkeypatch):
    svc = MenuService()
    pooled_sentinel = object()
    called_pool = {}

    import core.config.edarsahub_config as cfg_mod
    import core.pool as pool_mod

    monkeypatch.setattr(
        cfg_mod,
        "get_edarsahub_sql_config",
        lambda profile="default": type(
            "Cfg", (), {"host": "127.0.0.1", "port": 1433, "database": "EDARSAHUB", "user": "HRLectura", "password": "x"}
        )(),
    )

    def _fake_pool_get(host, port, db, user, pwd, context="web"):
        called_pool["context"] = context
        called_pool["db"] = db
        return pooled_sentinel

    monkeypatch.setattr(pool_mod, "get_connection", _fake_pool_get)
    assert svc._get_readonly_connection() is pooled_sentinel
    assert called_pool == {"context": "web", "db": "EDARSAHUB"}

    # Monkeypatch de _get_connection en instancia debe seguir funcionando en tests herméticos
    custom_conn = object()
    monkeypatch.setattr(svc, "_get_connection", lambda: custom_conn)
    assert svc._get_readonly_connection() is custom_conn
