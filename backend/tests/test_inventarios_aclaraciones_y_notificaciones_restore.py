import ast
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from modules.fase2_operativo.repositories.sql_base_repository import (
    FIELD_MAPPING,
    SQLBaseRepository,
)
from modules.fase2_operativo.schemas.enums import DecisionAuditoria, TipoJustificacion
from modules.fase2_operativo.services.auditoria_service import AuditoriaService
from modules.fase2_operativo.services.email_service import EmailService
from modules.fase2_operativo.services.justificacion_service import (
    JustificacionService,
    JustificacionYaExisteError,
)


def test_field_mappings_cover_aclaraciones_auditoria_historial_and_notificaciones():
    assert FIELD_MAPPING["Workflow_Justificaciones"]["diferencia_id"] == "DetalleID"
    assert FIELD_MAPPING["Workflow_Justificaciones"]["texto_justificacion"] == "Descripcion"
    assert FIELD_MAPPING["Workflow_Justificaciones"]["usuario_justificador_id"] == "UsuarioID"
    assert FIELD_MAPPING["Workflow_Justificaciones"]["fecha_justificacion"] == "FechaCreacion"
    assert FIELD_MAPPING["Workflow_Justificaciones"]["evidencia_documental"] == "EvidenciaURL"

    assert FIELD_MAPPING["Workflow_DecisionesAuditoria"]["tipo_decision"] == "TipoDecision"
    assert FIELD_MAPPING["Workflow_DecisionesAuditoria"]["comentarios_auditor"] == "Comentario"
    assert FIELD_MAPPING["Workflow_DecisionesAuditoria"]["usuario_auditor_id"] == "UsuarioID"
    assert FIELD_MAPPING["Workflow_DecisionesAuditoria"]["metadatos"] == "MetadatosJSON"

    assert FIELD_MAPPING["Operativo_Notificaciones_Log"]["asunto"] == "Titulo"
    assert FIELD_MAPPING["Operativo_Notificaciones_Log"]["error"] == "ErrorMensaje"
    assert FIELD_MAPPING["Operativo_Notificaciones_Log"]["metadata"] == "MetadatosJSON"
    assert FIELD_MAPPING["Operativo_Notificaciones_Log"]["destinatario_email"] == "DestinatarioEmail"

    assert FIELD_MAPPING["Operativo_HistorialAsignaciones"]["motivo_cambio"] == "Motivo"
    assert FIELD_MAPPING["Operativo_HistorialAsignaciones"]["cambiado_por_id"] == "AsignadoPorID"
    assert FIELD_MAPPING["Operativo_HistorialAsignaciones"]["fecha_cambio"] == "FechaAsignacion"

    assert FIELD_MAPPING["Tareas_Inventario"]["fecha_ultima_actualizacion"] == "FechaActualizacion"
    assert FIELD_MAPPING["Workflow_DetalleDiferencias"]["diferencia_valor"] == "DiferenciaCosto"


@pytest.mark.asyncio
async def test_sql_base_create_filters_nonexistent_timestamps_and_no_double_json():
    repo = SQLBaseRepository("notificaciones_log")
    repo._cached_columns = [
        "ID", "NotificacionID", "TipoEvento", "WorkflowID", "TareaID",
        "Destinatario", "DestinatarioEmail", "Titulo", "Mensaje",
        "Estado", "Canal", "FechaEnvio", "ErrorMensaje", "MetadatosJSON",
    ]
    executed = {}

    class FakeCursor:
        def execute(self, sql, params):
            executed["sql"] = sql
            executed["params"] = params
        def close(self):
            pass

    class FakeConn:
        def cursor(self, as_dict=True):
            return FakeCursor()
        def commit(self):
            executed["committed"] = True
        def close(self):
            pass

    repo._get_connection = lambda: FakeConn()
    await repo.create({
        "tipo_evento": "WORKFLOW_CREADO",
        "workflow_id": "wf-1",
        "destinatario": "ops@edarsa.com.mx",
        "asunto": "Aviso",
        "estado": "enviado",
        "metadata": {"k": 1},
    })

    sql = executed["sql"]
    assert "FechaCreacion" not in sql
    assert "FechaUltimaActualizacion" not in sql
    assert "MetadatosJSON" in sql
    assert "MetadatosJSONJSON" not in sql
    assert executed.get("committed") is True


@pytest.mark.asyncio
async def test_justificacion_service_handles_sql_detalle_id_and_prevents_duplicates():
    svc = JustificacionService(db=None)
    svc.justificacion_repo = MagicMock()
    svc.justificacion_repo.existe_justificacion = AsyncMock(side_effect=[False, True])
    svc.justificacion_repo.create = AsyncMock(side_effect=lambda d: {**d, "id": "J-1", "_id": "J-1"})
    svc.justificacion_repo.get_by_workflow = AsyncMock(return_value=[{"detalle_id": "DET-1"}])
    svc.config_repo = MagicMock()
    svc.config_repo.get_umbral_justificacion = AsyncMock(return_value=500.0)
    svc.detalle_repo = MagicMock()
    svc.detalle_repo.get_by_workflow = AsyncMock(return_value=[
        {"detalle_id": "DET-1", "codigo_producto": "P001", "diferencia_costo": 120.0, "diferencia_cantidad": -2}
    ])

    created = await svc.registrar_justificacion(
        workflow_id="WF-1",
        diferencia_id="DET-1",
        texto_justificacion="Merma operativa documentada en cierre de turno",
        usuario_justificador_id="8",
    )
    assert created["tipo_justificacion"] == TipoJustificacion.SIMPLE.value
    assert created["codigo_producto"] == "P001"

    estado = await svc.verificar_workflow_completamente_justificado("WF-1")
    assert estado["completamente_justificado"] is True
    assert estado["pendientes"] == 0

    with pytest.raises(JustificacionYaExisteError):
        await svc.registrar_justificacion(
            workflow_id="WF-1",
            diferencia_id="DET-1",
            texto_justificacion="Intento duplicado de justificacion operativa",
            usuario_justificador_id="8",
        )


@pytest.mark.asyncio
async def test_auditoria_service_populates_not_null_tipo_decision():
    svc = AuditoriaService(db=None)
    svc.workflow_repo = MagicMock()
    svc.workflow_repo.get_by_id = AsyncMock(return_value={"estado_workflow": "EN_AUDITORIA", "ciclo_actual": 2})
    captured = {}

    async def fake_create(data):
        captured.update(data)
        return {**data, "id": "DEC-1"}

    svc.auditoria_repo = MagicMock()
    svc.auditoria_repo.create = AsyncMock(side_effect=fake_create)

    doc = await svc.registrar_decision(
        workflow_id="WF-1",
        decision=DecisionAuditoria.APROBADO,
        comentarios_auditor="Justificacion validada con evidencia completa",
        usuario_auditor_id="8",
    )
    assert doc["tipo_decision"] == "AUDITORIA"
    assert captured["ciclo_auditoria"] == 2
    assert captured["accion_siguiente"] == "CERRAR"


@pytest.mark.asyncio
async def test_email_service_awaits_provider_initialize_in_async_loop():
    svc = EmailService()
    svc.enabled = True
    svc.smtp_host = "mail.test.local"
    svc.smtp_user = "noreply@test.local"
    svc.smtp_password = "configured"

    fake_provider = MagicMock()
    fake_provider._initialized = False
    fake_provider._available = False

    async def fake_init():
        await asyncio.sleep(0)
        fake_provider._initialized = True
        fake_provider._available = True
        return True

    fake_provider.initialize = AsyncMock(side_effect=fake_init)
    fake_provider.is_available = lambda: fake_provider._available
    fake_provider.send_email = AsyncMock(return_value=MagicMock(success=True, message_id="msg-1", error_message=None, error_code=None))
    svc._provider = fake_provider

    res = await svc.enviar_email("ops@edarsa.com.mx", "Prueba", "<p>Hola</p>")
    assert res["success"] is True
    fake_provider.initialize.assert_awaited_once()


def test_sql_repository_queries_usuario_catalogo_not_legacy_usuarios():
    repo_src = (
        Path(__file__).resolve().parents[1]
        / "modules" / "fase2_operativo" / "sql_repository.py"
    ).read_text(encoding="utf-8")
    assert "FROM dbo.Usuario_Catalogo" in repo_src
    assert "FROM Usuarios" not in repo_src


def test_notificaciones_routes_has_no_db_none_short_circuit_or_api_key_attr():
    routes_src = (
        Path(__file__).resolve().parents[1]
        / "modules" / "fase2_operativo" / "routes" / "notificaciones_routes.py"
    ).read_text(encoding="utf-8")
    assert "if db is None:" not in routes_src
    assert "email_service.api_key" not in routes_src
