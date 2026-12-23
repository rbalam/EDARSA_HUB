"""Pruebas herméticas M6 Paquete 1 — Seguridad P0 (Dashboard, SLA, Tareas, Auditoría, Fail-Closed)."""
import inspect
import pytest

from modules.fase2_operativo.routes import (
    dashboard_routes,
    sla_routes,
    tarea_routes,
    auditoria_routes,
)
from modules.fase2_operativo.repositories.workflow_repository import WorkflowRepository


def test_dashboard_routes_enforce_explicit_rbac_and_propagate_http_exception():
    src = inspect.getsource(dashboard_routes)
    assert "Depends(get_current_user)" not in src
    assert 'require_explicit_permission("WORKFLOW_VER")' in src
    assert 'require_explicit_permission("TAREAS_VER")' in src
    assert "except HTTPException:" in src
    assert "_resolve_dashboard_workflow_uuids" in src


def test_sla_routes_enforce_explicit_rbac_object_scope_and_config_perm_for_write():
    src = inspect.getsource(sla_routes)
    assert "require_permission(" not in src
    assert 'require_explicit_permission("SLA_VER")' in src
    assert 'require_explicit_permission("SLA_CONFIGURAR")' in src
    assert "require_workflow_object_scope" in src
    assert "_resolve_sla_workflow_ids" in src


def test_tarea_marcar_vencidas_and_auditoria_resumen_are_unit_scoped():
    tarea_src = inspect.getsource(tarea_routes.marcar_tareas_vencidas)
    audit_src = inspect.getsource(auditoria_routes.obtener_resumen_auditoria)
    assert "resolve_unidad_scope" in tarea_src
    assert "workflow_ids=workflow_uuids" in tarea_src
    assert "_filter_decisiones_by_scope" in audit_src


@pytest.mark.asyncio
async def test_workflow_repository_empty_server_ids_fails_closed():
    repo = WorkflowRepository.__new__(WorkflowRepository)

    class _FailIfCalled:
        def find(self, *a, **k):
            raise AssertionError("No debe ejecutar consulta global cuando server_ids=[]")

        def aggregate(self, *a, **k):
            raise AssertionError("No debe ejecutar agregación global cuando server_ids=[]")

    repo._sql_repo = _FailIfCalled()
    assert await repo.get_uuids_by_servers(server_ids=[]) == []
    assert await repo.get_by_estado("PENDIENTE_ASIGNACION", server_ids=[]) == []
    assert await repo.contar_por_estado(server_ids=[]) == {}
