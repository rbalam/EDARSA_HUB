"""Pruebas herméticas M6 Paquete 2A — Integridad Operativa (SLA, Tareas, Operativo, Auditorías Programadas, Config, Notificaciones)."""
from datetime import datetime, timedelta, timezone
import inspect
import pytest

from modules.fase2_operativo.services.sla_service import SLAService, EstadoSLA
from modules.fase2_operativo.services.operativo_service import OperativoService, FlujoInvalidoError
from modules.fase2_operativo.services.tarea_service import TareaService
from modules.fase2_operativo.services.notification_service import NotificationService
from modules.fase2_operativo.repositories.auditoria_programada_repository import AuditoriaProgramadaRepository
from modules.fase2_operativo.repositories.configuracion_repository import ConfiguracionRepository
from modules.fase2_operativo.routes import notificaciones_routes
from modules.fase2_operativo.schemas.enums import DecisionAuditoria


def test_sla_computes_escalada_at_150_percent_with_uppercase_sql_aliases():
    svc = SLAService(db=None)
    now = datetime.now(timezone.utc)
    tarea = {
        "ID": "t-esc-1",
        "tipo_tarea": "JUSTIFICACION_SIMPLE",
        "estado_tarea": "PENDIENTE",
        "fecha_creacion": (now - timedelta(hours=40)).isoformat(),
        "fecha_limite": (now - timedelta(hours=16)).isoformat(),
        "Vencida": 1,
    }
    calc = svc.calcular_estado_sla(tarea)
    assert calc["estado_sla"] == EstadoSLA.ESCALADA.value
    assert calc["porcentaje_tiempo_consumido"] >= 150


@pytest.mark.asyncio
async def test_sla_service_metrics_and_lists_filter_by_workflow_ids():
    svc = SLAService(db=None)
    now = datetime.now(timezone.utc)
    sample = [
        {
            "ID": "t-1",
            "workflow_id": "wf-A",
            "tipo_tarea": "JUSTIFICACION_SIMPLE",
            "estado_tarea": "PENDIENTE",
            "fecha_creacion": (now - timedelta(hours=30)).isoformat(),
            "fecha_limite": (now - timedelta(hours=6)).isoformat(),
            "Vencida": 1,
        },
        {
            "ID": "t-2",
            "workflow_id": "wf-B",
            "tipo_tarea": "JUSTIFICACION_SIMPLE",
            "estado_tarea": "PENDIENTE",
            "fecha_creacion": (now - timedelta(hours=30)).isoformat(),
            "fecha_limite": (now - timedelta(hours=6)).isoformat(),
            "Vencida": 1,
        },
    ]
    import modules.fase2_operativo.services.sla_service as sla_mod
    orig_act, orig_comp = sla_mod.obtener_tareas_activas, sla_mod.obtener_tareas_completadas

    async def _act():
        return [dict(x) for x in sample]

    async def _comp():
        return []

    sla_mod.obtener_tareas_activas, sla_mod.obtener_tareas_completadas = _act, _comp
    try:
        assert (await svc.obtener_metricas_globales(workflow_ids=[]))["activas"]["total"] == 0
        assert (await svc.obtener_metricas_globales(workflow_ids=["wf-A"]))["activas"]["total"] == 1
        venc_a = await svc.obtener_tareas_vencidas(limite=50, workflow_ids=["wf-A"])
        assert len(venc_a) == 1 and venc_a[0]["workflow_id"] == "wf-A"
    finally:
        sla_mod.obtener_tareas_activas, sla_mod.obtener_tareas_completadas = orig_act, orig_comp


@pytest.mark.asyncio
async def test_tarea_service_exposes_obtener_tarea_por_id_and_scoped_marcar_vencidas():
    svc = TareaService.__new__(TareaService)
    marked = []

    class _Repo:
        async def get_by_id(self, tid):
            return {"id": tid, "workflow_id": "wf-1"}

        async def get_vencidas(self, workflow_ids=None):
            assert workflow_ids == ["wf-1"]
            return [{"id": "t-sql-1", "workflow_id": "wf-1"}]

        async def marcar_vencida(self, tid):
            marked.append(tid)

    svc.tarea_repo = _Repo()
    fetched = await svc.obtener_tarea_por_id("t-sql-1")
    assert fetched["id"] == "t-sql-1"
    assert await svc.marcar_vencidas(workflow_ids=["wf-1"]) == 1
    assert marked == ["t-sql-1"]


@pytest.mark.asyncio
async def test_operativo_service_blocks_cross_workflow_tarea_idor():
    svc = OperativoService.__new__(OperativoService)

    class _TSvc:
        async def obtener_tarea_por_id(self, tid):
            return {"id": tid, "workflow_id": "wf-OTRO", "estado_tarea": "PENDIENTE"}

    svc.tarea_service = _TSvc()
    with pytest.raises(FlujoInvalidoError):
        await svc.procesar_decision_auditoria(
            workflow_id="wf-MIO",
            tarea_id="t-otro",
            decision=DecisionAuditoria.APROBADO,
            comentarios="Comentario valido de auditoria suficientemente largo",
            auditor_id="aud-1",
        )


def test_auditoria_programada_config_and_datetime_notifications():
    assert "SET UltimaEjecucion = %s, Estado = %s" not in inspect.getsource(
        AuditoriaProgramadaRepository.actualizar_ejecucion
    )
    assert "await self.update(clave, data)" in inspect.getsource(ConfiguracionRepository.set_valor)
    assert "isinstance(raw_fl, datetime)" in inspect.getsource(notificaciones_routes)

    svc = NotificationService.__new__(NotificationService)
    html = svc._generar_html_tarea_vencida(
        tarea_id="tarea-123456789012",
        workflow_id="wf-123456789012",
        tipo_tarea="JUSTIFICACION_SIMPLE",
        titulo="Test",
        fecha_limite=datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc),
        dias_vencida=2,
        destinatario_nombre="Operador",
    )
    assert "2026-12-16" in html
