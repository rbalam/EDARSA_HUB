"""Hermetic authorization contract tests for Costos y Margenes price requests.

These tests exercise RBAC guards and scope-denial boundaries. All repository
writers are replaced with sentinels; no SQL or external system is touched.
"""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from modules.costos_margenes import routes_precios as prices
from modules.costos_margenes.schemas_precios import AccionSolicitudRequest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint_name", "permission_name", "payload"),
    [
        ("aprobar_solicitud", "aprobar_cambio_precio", None),
        (
            "rechazar_solicitud",
            "rechazar_cambio_precio",
            AccionSolicitudRequest(comentario="Prueba de denegacion"),
        ),
        ("aplicar_solicitud", "aplicar_cambio_precio", None),
    ],
)
async def test_price_mutation_endpoints_deny_sales_role_before_repository_access(
    monkeypatch, endpoint_name, permission_name, payload
):
    repository_calls = []

    def forbidden_repository_call(*args, **kwargs):
        repository_calls.append((args, kwargs))
        raise AssertionError("A denied user must not reach the repository")

    monkeypatch.setattr(
        prices,
        "_verify_costos_margenes_access",
        lambda user: {"permitido": True},
    )
    monkeypatch.setattr(prices, "obtener_solicitud", forbidden_repository_call)
    monkeypatch.setattr(
        prices, "cambiar_estatus_solicitud", forbidden_repository_call
    )

    kwargs = {
        "solicitud_id": "SOLICITUD-TEST",
        "request": SimpleNamespace(client=None),
        "current_user": {
            "id": 7001,
            "email": "ventas@example.invalid",
            "role": "VENTAS",
        },
    }
    if payload is not None:
        kwargs["data"] = payload

    with pytest.raises(HTTPException) as error:
        await getattr(prices, endpoint_name)(**kwargs)

    assert error.value.status_code == 403
    assert repository_calls == []
    assert prices._get_user_permissions(kwargs["current_user"])[permission_name] is False


@pytest.mark.asyncio
async def test_price_request_scope_mismatch_denied_before_status_writer(monkeypatch):
    writer_calls = []

    async def resolve_different_authorized_server(*args, **kwargs):
        return "SERVER-AUTHORIZED", "11111111-1111-1111-1111-111111111111", False

    def forbidden_writer(*args, **kwargs):
        writer_calls.append((args, kwargs))
        raise AssertionError("An out-of-scope request must not be updated")

    monkeypatch.setattr(
        prices, "_resolve_precio_scope", resolve_different_authorized_server
    )
    monkeypatch.setattr(
        prices, "cambiar_estatus_solicitud", forbidden_writer
    )

    user = {
        "id": 7002,
        "email": "supervisor@example.invalid",
        "role": "SUPERVISOR",
    }
    solicitud = {
        "unidad_negocio_pk": "11111111-1111-1111-1111-111111111111",
        "server_id": "SERVER-OUT-OF-SCOPE",
    }

    with pytest.raises(HTTPException) as error:
        await prices._assert_solicitud_scope(user, solicitud, permission={})

    assert error.value.status_code == 403
    assert writer_calls == []
