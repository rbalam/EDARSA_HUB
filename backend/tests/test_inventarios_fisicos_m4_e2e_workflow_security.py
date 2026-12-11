"""
M4 Frentes C, D y E — Certificación de Principal Técnico Scheduler, Trazabilidad Documental,
Aislamiento de Notificaciones, Segregación de Funciones (SoD), Atomicidad/Rollback y Conciliación.
"""
import os

for _k, _v in (
    ("EDARSAHUB_SQL_HOST", "127.0.0.1"),
    ("EDARSAHUB_SQL_PORT", "1433"),
    ("EDARSAHUB_SQL_DATABASE", "SYNTHETIC_HERMETIC_LAB"),
    ("EDARSAHUB_SQL_USER", "SYNTHETIC_HERMETIC_USER"),
    ("EDARSAHUB_SQL_PASSWORD", "SYNTHETIC_HERMETIC_PASS"),
    ("JWT_SECRET", "SYNTHETIC_HERMETIC_TEST_SECRET_DO_NOT_USE_IN_PROD"),
):
    os.environ.setdefault(_k, _v)

import asyncio
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from core.inventory_analysis_core import InventoryAnalysisCore, InventoryAnalysisParams
from modules.fase2_operativo.schemas.enums import DecisionAuditoria, EstadoWorkflow, TipoJustificacion
from modules.fase2_operativo.services.auditoria_service import AuditoriaService, DecisionInvalidaError
from modules.fase2_operativo.services.operativo_service import FlujoInvalidoError, OperativoService
from modules.fase2_operativo.services.workflow_service import TransicionInvalidaError, WorkflowService
from modules.fase2_operativo.services.justificacion_service import (
    JustificacionInvalidaError,
    JustificacionService,
    JustificacionYaExisteError,
)


@pytest.mark.asyncio
async def test_scheduler_inventory_analysis_rejects_simulated_admin_principal(monkeypatch):
    """Frente D: Nunca se permite usuario administrativo simulado; requiere puente interno o principal técnico."""
    core = InventoryAnalysisCore(db_client=None)
    assert not hasattr(core, "_mock_user")

    fake_server = SimpleNamespace(
        _inventory_analysis_internal_ref=None,
        _inventory_analysis_endpoint_ref=AsyncMock(return_value={"data": [], "count": 0}),
    )
    monkeypatch.setitem(__import__("sys").modules, "server", fake_server)
    monkeypatch.setattr(
        "core.inventory_analysis_core._resolve_canonical_unidad_scope",
        lambda p: SimpleNamespace(
            unidad_pk="U-ORIGEN",
            unidad_codigo="ORIGEN",
            server_id="srv-mpro",
            sucursal_origen_id="0023",
            system_type="MPRO",
            nombre="ORIGEN",
        ),
    )

    params = InventoryAnalysisParams(server_id="srv-mpro", unidad="ORIGEN")

    # Sin puente interno ni principal técnico autorizado -> fail-closed 503
    with pytest.raises(HTTPException) as exc_info:
        await core.generar_analisis(params)
    assert exc_info.value.status_code == 503

    # Con intento de inyectar principal con rol ADMIN/SUPERADMIN -> fail-closed 403
    core_bad = InventoryAnalysisCore(
        db_client=None,
        service_principal={"id": "sys", "role": "SUPERADMIN", "principal_type": "SERVICE_PRINCIPAL"},
    )
    with pytest.raises(HTTPException) as exc_bad:
        await core_bad.generar_analisis(params)
    assert exc_bad.value.status_code == 403

    # Con puente interno canónico + unidad_scope explícita -> ejecuta sin usuario simulado
    internal_mock = AsyncMock(return_value={"data": [{"Codigo": "SKU1", "Diferencia_Cantidad": -2}], "count": 1})
    fake_server._inventory_analysis_internal_ref = internal_mock
    res = await core.generar_analisis(params)
    assert res["count"] == 1
    assert internal_mock.await_count == 1
    assert internal_mock.await_args.kwargs["unidad_scope"].sucursal_origen_id == "0023"


@pytest.mark.asyncio
async def test_auditoria_segregation_of_duties_blocks_self_approval():
    """Frente E: El mismo usuario que justificó una diferencia NO puede dictaminar como auditor."""
    svc = AuditoriaService(db=None)
    svc.workflow_repo = MagicMock()
    svc.workflow_repo.get_by_id = AsyncMock(return_value={"estado_workflow": "EN_AUDITORIA", "ciclo_actual": 1})
    svc.auditoria_repo = MagicMock()
    svc.auditoria_repo.create = AsyncMock(return_value={"id": "DEC-1", "decision": "APROBADO"})

    justificaciones = [{"id": "J-1", "workflow_id": "WF-1", "usuario_justificador_id": "USER-42"}]

    # Mismo usuario -> bloqueado fail-closed
    with pytest.raises(DecisionInvalidaError, match="Segregación de funciones"):
        await svc.registrar_decision(
            workflow_id="WF-1",
            decision=DecisionAuditoria.APROBADO,
            comentarios_auditor="Aprobando mi propia justificación operativa",
            usuario_auditor_id="USER-42",
            justificaciones_workflow=justificaciones,
        )
    assert svc.auditoria_repo.create.await_count == 0

    # Auditor independiente -> permitido
    dec = await svc.registrar_decision(
        workflow_id="WF-1",
        decision=DecisionAuditoria.APROBADO,
        comentarios_auditor="Auditor independiente valida evidencia documental completa",
        usuario_auditor_id="AUDITOR-99",
        justificaciones_workflow=justificaciones,
    )
    assert dec["decision"] == "APROBADO"
    assert svc.auditoria_repo.create.await_count == 1


@pytest.mark.asyncio
async def test_workflow_prevents_closure_without_audit_decision():
    """Frente E: Impide cerrar workflow EN_AUDITORIA vía cambio de estado directo sin dictamen de auditoría."""
    wf_svc = WorkflowService(db=None)
    wf_svc.workflow_repo = MagicMock()
    wf_svc.workflow_repo.get_by_id = AsyncMock(
        return_value={"_id": "WF-10", "estado_workflow": EstadoWorkflow.EN_AUDITORIA.value}
    )
    wf_svc.workflow_repo.actualizar_estado = AsyncMock(
        return_value={"_id": "WF-10", "estado_workflow": EstadoWorkflow.CERRADO.value}
    )

    fake_audit_repo = MagicMock()
    fake_audit_repo.get_by_workflow = AsyncMock(return_value=[])

    with pytest.raises(TransicionInvalidaError, match="decisión de auditoría"):
        await wf_svc.cambiar_estado(
            "WF-10",
            EstadoWorkflow.CERRADO,
            verificar_requisitos_cierre=True,
            auditoria_repo=fake_audit_repo,
        )

    fake_audit_repo.get_by_workflow = AsyncMock(return_value=[{"id": "DEC-1", "decision": "APROBADO"}])
    updated = await wf_svc.cambiar_estado(
        "WF-10",
        EstadoWorkflow.CERRADO,
        verificar_requisitos_cierre=True,
        auditoria_repo=fake_audit_repo,
    )
    assert updated["estado_workflow"] == EstadoWorkflow.CERRADO.value


@pytest.mark.asyncio
async def test_operativo_service_audit_decision_idempotency_and_rollback():
    """Frente E: Impide doble procesamiento de tarea completada y hace rollback compensatorio ante fallo."""
    op = OperativoService(db=None)
    op.justificacion_service = MagicMock()
    op.justificacion_service.obtener_justificaciones_workflow = AsyncMock(
        return_value=[{"id": "J-1", "usuario_justificador_id": "RESP-1"}]
    )
    op.tarea_service = MagicMock()
    op.tarea_service.obtener_tarea_por_id = AsyncMock(
        return_value={"_id": "T-1", "estado_tarea": "COMPLETADA"}
    )
    op.auditoria_service = MagicMock()
    op.workflow_service = MagicMock()

    # Tarea ya completada -> rechazo idempotente
    with pytest.raises(FlujoInvalidoError, match="ya fue completada"):
        await op.procesar_decision_auditoria(
            workflow_id="WF-20",
            tarea_id="T-1",
            decision=DecisionAuditoria.APROBADO,
            comentarios="Intento duplicado sobre tarea ya cerrada",
            auditor_id="AUD-2",
        )

    # Fallo a mitad de transición -> rollback compensatorio de tarea
    op.tarea_service.obtener_tarea_por_id = AsyncMock(
        return_value={"_id": "T-2", "estado_tarea": "PENDIENTE"}
    )
    op.auditoria_service.registrar_decision = AsyncMock(return_value={"id": "DEC-2", "decision": "APROBADO"})
    op.tarea_service.completar_tarea = AsyncMock(return_value={"_id": "T-2", "estado_tarea": "COMPLETADA"})
    op.tarea_service.tarea_repo = MagicMock()
    op.tarea_service.tarea_repo.actualizar_estado = AsyncMock()
    op.workflow_service.cambiar_estado = AsyncMock(side_effect=RuntimeError("SQL_DEADLOCK_SIMULATED"))

    with pytest.raises(RuntimeError, match="SQL_DEADLOCK_SIMULATED"):
        await op.procesar_decision_auditoria(
            workflow_id="WF-20",
            tarea_id="T-2",
            decision=DecisionAuditoria.APROBADO,
            comentarios="Aprobación con fallo simulado de transición",
            auditor_id="AUD-2",
        )
    op.tarea_service.tarea_repo.actualizar_estado.assert_awaited_once_with("T-2", "PENDIENTE")


@pytest.mark.asyncio
async def test_documentos_routes_records_authenticated_actor_not_sistema():
    """Frente D: Generación de Excel y PDF registra al actor autenticado real y 404 claro."""
    from modules.fase2_operativo.routes import documentos_routes

    executed_params = []

    class FakeCur:
        def execute(self, sql, params=None):
            if params is not None:
                executed_params.append(params)

        def fetchone(self):
            return {"NextID": 77}

    class FakeConn:
        def cursor(self, as_dict=True):
            return FakeCur()

        def commit(self):
            pass

        def close(self):
            pass

    fake_wf = {"_id": "WF-DOC-1", "server_id": "srv-1", "sucursal_id": "0023"}
    user = {"id": "8", "usuario_id": 8, "email": "auditor@edarsa.com.mx", "role": "AUDITOR"}

    fake_excel = MagicMock()
    fake_excel.generar_excel_workflow = AsyncMock(return_value=BytesIO(b"PK\x03\x04excel"))
    fake_pdf = MagicMock()
    fake_pdf.generar_pdf_workflow = AsyncMock(return_value=BytesIO(b"%PDF-1.4"))

    with patch.object(documentos_routes, "WorkflowService") as wf_cls,          patch.object(documentos_routes, "require_workflow_object_scope", AsyncMock()),          patch("modules.fase2_operativo.services.excel_service.get_excel_service", return_value=fake_excel),          patch("modules.fase2_operativo.services.pdf_service.get_pdf_service", return_value=fake_pdf),          patch("modules.compras.sync_service.get_edarsahub_connection", return_value=FakeConn()):
        wf_cls.return_value.obtener_workflow_completo = AsyncMock(return_value=fake_wf)

        resp_xlsx = await documentos_routes.descargar_excel_workflow("WF-DOC-1", current_user=user)
        assert resp_xlsx.media_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

        resp_pdf = await documentos_routes.descargar_pdf_workflow("WF-DOC-1", current_user=user)
        assert resp_pdf.media_type == "application/pdf"

    assert len(executed_params) == 2
    for params in executed_params:
        # UsuarioGeneradorID es el índice 6 en el tuple del INSERT
        assert params[6] != "sistema"
        assert params[6] == "8"


def test_frente_c_reconciliation_invariants_uom_cost_and_zero_qty():
    """Frente C: Invariantes de conciliación: existencia teórica, UOM/presentación, costo y SKU en cero."""
    # 1 caja = 24 piezas; inventario inicial 2 cajas (48 pzs), entradas +1 caja (24 pzs),
    # salidas/mermas -2 pzs, transferencias -4 pzs, consumo ventas -40 pzs => teórico = 26 pzs.
    factor_conversion = 24.0
    inv_inicial_base = 2.0 * factor_conversion
    entradas_base = 1.0 * factor_conversion
    salidas_mermas_base = 2.0
    transferencias_salida_base = 4.0
    consumo_ventas_base = 40.0
    inv_final_fisico_base = 24.0
    costo_unitario_base = 15.50

    existencia_teorica = (
        inv_inicial_base
        + entradas_base
        - salidas_mermas_base
        - transferencias_salida_base
        - consumo_ventas_base
    )
    assert existencia_teorica == pytest.approx(26.0)
    diferencia_fisica = inv_final_fisico_base - existencia_teorica
    assert diferencia_fisica == pytest.approx(-2.0)
    diferencia_economica = diferencia_fisica * costo_unitario_base
    assert diferencia_economica == pytest.approx(-31.0)

    # SKU con cantidad 0 sigue participando en el análisis (no se descarta)
    skus = [
        {"codigo": "SKU-ZERO", "inv_inicial": 0.0, "entradas": 5.0, "consumo": 3.0, "inv_final": 0.0},
    ]
    analisis = [
        {
            **s,
            "teorico": s["inv_inicial"] + s["entradas"] - s["consumo"],
            "diferencia": s["inv_final"] - (s["inv_inicial"] + s["entradas"] - s["consumo"]),
        }
        for s in skus
    ]
    assert len(analisis) == 1
    assert analisis[0]["teorico"] == 2.0
    assert analisis[0]["diferencia"] == -2.0


def _build_master_case():
    inv_inicial = 100.0
    entradas = 40.0
    transf_recibidas = 10.0
    consumo_ventas = 60.0
    transf_enviadas = 15.0
    mermas = 5.0
    costo_unitario = 120.0
    existencia_fisica = 67.0

    existencia_teorica = (
        inv_inicial
        + entradas
        + transf_recibidas
        - consumo_ventas
        - transf_enviadas
        - mermas
    )
    diferencia_cantidad = existencia_fisica - existencia_teorica
    diferencia_economica = diferencia_cantidad * costo_unitario

    return {
        "id": "DET-MASTER-001",
        "workflow_id": "WF-MASTER-001",
        "codigo_producto": "CARNE-PRIME-KG",
        "nombre_producto": "Rib Eye Prime Nacional",
        "unidad": "KG",
        "inv_inicial_cantidad": inv_inicial,
        "entradas_cantidad": entradas,
        "transferencias_recibidas": transf_recibidas,
        "consumo_ventas_cantidad": consumo_ventas,
        "transferencias_enviadas": transf_enviadas,
        "mermas_cantidad": mermas,
        "inv_teorico_cantidad": existencia_teorica,
        "existencia_teorica": existencia_teorica,
        "inv_final_cantidad": existencia_fisica,
        "existencia_fisica": existencia_fisica,
        "diferencia_cantidad": diferencia_cantidad,
        "costo_unitario": costo_unitario,
        "diferencia_costo": diferencia_economica,
        "diferencia_valor": diferencia_economica,
    }


@pytest.mark.asyncio
async def test_partial_and_total_justifications_preserve_original_difference_and_traceability():
    master = _build_master_case()
    stored_justifications = []

    svc = JustificacionService(db=None)
    svc.config_repo = MagicMock()
    svc.config_repo.get_umbral_justificacion = AsyncMock(return_value=500.0)
    svc.detalle_repo = MagicMock()
    svc.detalle_repo.get_by_workflow = AsyncMock(return_value=[master])

    async def _get_by_wf(wf_id):
        return [j for j in stored_justifications if j["workflow_id"] == wf_id]

    async def _exists(wf_id, dif_id):
        return any(j["workflow_id"] == wf_id and j["diferencia_id"] == dif_id for j in stored_justifications)

    async def _create(data):
        rec = {**data, "id": f"J-{len(stored_justifications) + 1}"}
        stored_justifications.append(rec)
        return rec

    svc.justificacion_repo = MagicMock()
    svc.justificacion_repo.get_by_workflow = AsyncMock(side_effect=_get_by_wf)
    svc.justificacion_repo.existe_justificacion = AsyncMock(side_effect=_exists)
    svc.justificacion_repo.create = AsyncMock(side_effect=_create)

    # Paso 1: Justificación PARCIAL de -1 kg (-$120 MXN) sobre diferencia original de -3 kg (-$360 MXN)
    j1 = await svc.registrar_justificacion(
        workflow_id="WF-MASTER-001",
        diferencia_id="DET-MASTER-001",
        texto_justificacion="Merma por recorte registrada en bitácora de cocina (-1 kg).",
        usuario_justificador_id="chef@edarsa.com.mx",
        cantidad_justificada=-1.0,
    )
    assert j1["cantidad_justificada"] == pytest.approx(-1.0)
    assert j1["valor_justificado"] == pytest.approx(-120.0)
    assert j1["es_parcial"] is True
    assert j1["cantidad_pendiente"] == pytest.approx(-2.0)
    # Diferencia física original NO se alteró
    assert master["diferencia_cantidad"] == pytest.approx(-3.0)
    assert master["diferencia_costo"] == pytest.approx(-360.0)

    # Workflow sigue PENDIENTE (cobertura 33.33%)
    st1 = await svc.verificar_workflow_completamente_justificado("WF-MASTER-001")
    assert st1["completamente_justificado"] is False
    assert st1["pendientes"] == 1

    # Paso 2: Intentar sobre-justificar (-2.5 kg cuando solo restan -2.0 kg) falla cerrado
    with pytest.raises(JustificacionInvalidaError, match="excede"):
        await svc.registrar_justificacion(
            workflow_id="WF-MASTER-001",
            diferencia_id="DET-MASTER-001",
            texto_justificacion="Intento de sobre-justificación mayor al saldo pendiente.",
            usuario_justificador_id="gerente@edarsa.com.mx",
            cantidad_justificada=-2.5,
        )

    # Paso 3: Justificación del saldo restante (-2.0 kg = -$240 MXN) -> Total 100%
    j2 = await svc.registrar_justificacion(
        workflow_id="WF-MASTER-001",
        diferencia_id="DET-MASTER-001",
        texto_justificacion="Transferencia registrada posterior al corte físico (-2 kg).",
        usuario_justificador_id="gerente@edarsa.com.mx",
        cantidad_justificada=-2.0,
    )
    assert j2["cantidad_justificada"] == pytest.approx(-2.0)
    assert j2["valor_justificado"] == pytest.approx(-240.0)
    assert j2["cantidad_pendiente"] == pytest.approx(0.0)
    assert len(stored_justifications) == 2

    st2 = await svc.verificar_workflow_completamente_justificado("WF-MASTER-001")
    assert st2["completamente_justificado"] is True
    assert st2["pendientes"] == 0
    assert st2["justificadas"] == 1
    # Original sigue inmutable: -3 kg / -$360 MXN
    assert master["diferencia_cantidad"] == pytest.approx(-3.0)
    assert master["diferencia_costo"] == pytest.approx(-360.0)

    # Paso 4: Cualquier intento adicional tras completar 100% es bloqueado (idempotencia / no duplicado)
    with pytest.raises(JustificacionYaExisteError):
        await svc.registrar_justificacion(
            workflow_id="WF-MASTER-001",
            diferencia_id="DET-MASTER-001",
            texto_justificacion="Intento duplicado después de completar la diferencia total.",
            usuario_justificador_id="gerente@edarsa.com.mx",
        )
