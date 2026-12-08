"""Regression tests for Gate 2 P0-RBAC-01..05: explicit RBAC permissions and fail-closed tenant/unit isolation."""
import ast
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

_BASE = Path(__file__).resolve().parents[1] / "modules/fase2_operativo"
_ROUTES = _BASE / "routes"


def _route_endpoints(filename: str):
    tree = ast.parse((_ROUTES / filename).read_text(encoding="utf-8"))
    out = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in node.decorator_list:
                if ast.unparse(dec).startswith("router."):
                    out.append((node.name, ast.unparse(node.args), ast.unparse(node)))
    return out


@pytest.mark.parametrize("filename", [
    "workflow_routes.py",
    "auditoria_routes.py",
    "justificacion_routes.py",
    "responsabilidad_routes.py",
    "tarea_routes.py",
    "documentos_routes.py",
    "configuracion_routes.py",
    "notificaciones_routes.py",
])
def test_every_endpoint_requires_explicit_or_named_rbac_permission(filename):
    endpoints = _route_endpoints(filename)
    assert endpoints, f"No endpoints found in {filename}"
    for fn_name, arg_src, _ in endpoints:
        assert "get_current_user" not in arg_src, f"{filename}:{fn_name} still uses bare get_current_user"
        assert (
            "require_explicit_permission" in arg_src or "require_permission" in arg_src
        ), f"{filename}:{fn_name} lacks RBAC permission dependency"


def test_auditoria_and_justificacion_do_not_trust_client_actor_body():
    aud_src = (_ROUTES / "auditoria_routes.py").read_text(encoding="utf-8")
    assert "request.usuario_auditor_id" not in aud_src
    assert "get_authenticated_actor_id" in aud_src

    just_src = (_ROUTES / "justificacion_routes.py").read_text(encoding="utf-8")
    assert "request.usuario_justificador_id" not in just_src
    assert "get_authenticated_actor_id" in just_src

    tarea_src = (_ROUTES / "tarea_routes.py").read_text(encoding="utf-8")
    assert "request.asignado_por_id" not in tarea_src
    assert "request.cambiado_por_id" not in tarea_src


def test_require_workflow_object_scope_fail_closed_and_shared_server_isolation():
    from modules.fase2_operativo import access

    units = [
        {"unidad_negocio_pk": "PK-ORIGEN", "codigo": "ORIGEN", "nombre": "ORIGEN", "server_id": "srv-mpro", "sucursal_origen_id": "0023"},
        {"unidad_negocio_pk": "PK-QRO", "codigo": "130QRO", "nombre": "130QRO", "server_id": "srv-mpro", "sucursal_origen_id": "0021"},
        {"unidad_negocio_pk": "PK-ESTELAR", "codigo": "ESTELAR", "nombre": "LA ESTELAR", "server_id": "srv-sr", "sucursal_origen_id": None},
    ]
    wf_qro = {"id": "WF-QRO", "server_id": "srv-mpro", "sucursal_id": "130QRO"}
    wf_origen = {"id": "WF-ORI", "server_id": "srv-mpro", "sucursal_id": "ORIGEN"}
    wf_estelar = {"id": "WF-EST", "server_id": "srv-sr", "sucursal_id": "ESTELAR"}
    user = {"id": "u1", "email": "op@edarsa.local"}

    # 1. Empty allowed_units [] MUST fail closed with 403 (never fail-open!)
    with patch.object(access, "get_allowed_unidad_pks", return_value=[]),          patch.object(access.UnidadesService, "get_all", return_value=units):
        with pytest.raises(HTTPException) as exc:
            asyncio.run(access.require_workflow_object_scope(user, "WORKFLOW_VER", wf_qro))
        assert exc.value.status_code == 403

    # 2. User authorized ONLY for ORIGEN MUST be blocked on 130QRO (same shared MPRO server!) and on ESTELAR
    with patch.object(access, "get_allowed_unidad_pks", return_value=["PK-ORIGEN"]),          patch.object(access.UnidadesService, "get_all", return_value=units):
        assert asyncio.run(access.require_workflow_object_scope(user, "WORKFLOW_VER", wf_origen)) == ["PK-ORIGEN"]
        with pytest.raises(HTTPException) as exc_qro:
            asyncio.run(access.require_workflow_object_scope(user, "WORKFLOW_VER", wf_qro))
        assert exc_qro.value.status_code == 403
        with pytest.raises(HTTPException) as exc_est:
            asyncio.run(access.require_workflow_object_scope(user, "WORKFLOW_VER", wf_estelar))
        assert exc_est.value.status_code == 403

    # 3. Global scope (None, e.g. SUPERADMIN) allowed
    with patch.object(access, "get_allowed_unidad_pks", return_value=None):
        assert asyncio.run(access.require_workflow_object_scope(user, "WORKFLOW_VER", wf_qro)) is None

    # 4. filter_records_by_workflow_scope returns [] on empty allowed_units and filters shared server accurately
    with patch.object(access, "get_allowed_unidad_pks", return_value=[]):
        assert access.filter_records_by_workflow_scope(user, "WORKFLOW_VER", [wf_qro, wf_origen]) == []

    with patch.object(access, "get_allowed_unidad_pks", return_value=["PK-QRO"]),          patch.object(access.UnidadesService, "get_all", return_value=units):
        out = access.filter_records_by_workflow_scope(user, "WORKFLOW_VER", [wf_qro, wf_origen, wf_estelar])
        assert [w["id"] for w in out] == ["WF-QRO"]
