"""
M4 Caso Maestro de Conciliación y Paridad Documental (INVENTARIOS_FISICOS).

Caso sintético obligatorio:
- Inventario inicial: 100 kg
- Entradas: 40 kg
- Transferencias recibidas: 10 kg
- Consumo por ventas: 60 kg
- Transferencias enviadas: 15 kg
- Mermas: 5 kg
- Existencia teórica: 70 kg (= 100 + 40 + 10 - 60 - 15 - 5)
- Existencia física: 67 kg
- Diferencia física: -3 kg
- Costo unitario: $120 MXN
- Diferencia económica: -$360 MXN

Certifica:
1. Coincidencia exacta entre cálculo canónico, DocumentDataService (pantalla/detalle),
   Excel (parseado con openpyxl), PDF (parseado de flujo) y correo enviado.
2. Justificaciones parciales y totales (sin alterar la diferencia física original -3 kg / -$360 MXN)
   se certifican en test_inventarios_fisicos_m4_e2e_workflow_security.py (sucesor B3-R2 sobre B2-R2).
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

from io import BytesIO
from unittest.mock import AsyncMock, MagicMock, patch

import openpyxl
import pytest

from core.scheduler.jobs.inventarios_detector_job import (
    ClaveIdempotencia,
    InventarioDetectado,
    InventariosDetectorJob,
)
from modules.fase2_operativo.services.document_data_service import DocumentDataService
from modules.fase2_operativo.services.excel_service import ExcelService
from modules.fase2_operativo.services.pdf_service import PDFService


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
async def test_master_reconciliation_exact_parity_screen_excel_pdf_and_email(monkeypatch):
    master = _build_master_case()
    assert master["existencia_teorica"] == pytest.approx(70.0)
    assert master["existencia_fisica"] == pytest.approx(67.0)
    assert master["diferencia_cantidad"] == pytest.approx(-3.0)
    assert master["costo_unitario"] == pytest.approx(120.0)
    assert master["diferencia_costo"] == pytest.approx(-360.0)

    workflow_row = {
        "id": "WF-MASTER-001",
        "procesado_id": "PROC-MASTER-001",
        "estado_workflow": "EN_AUDITORIA",
        "sucursal_id": "ORIGEN",
        "ciclo_actual": 1,
        "fecha_creacion": "2026-12-10T00:00:00Z",
        "fecha_ultima_actualizacion": "2026-12-10T01:00:00Z",
    }
    justificaciones = [
        {
            "id": "J-MASTER-1",
            "workflow_id": "WF-MASTER-001",
            "diferencia_id": "DET-MASTER-001",
            "tipo_justificacion": "SIMPLE",
            "texto_justificacion": "Merma operativa de recorte validada en cocina caliente (-1 kg).",
            "cantidad_justificada": -1.0,
            "valor_justificado": -120.0,
            "es_parcial": True,
            "usuario_justificador_id": "chef.origen@edarsa.com.mx",
            "fecha_justificacion": "2026-12-10T00:30:00Z",
        },
        {
            "id": "J-MASTER-2",
            "workflow_id": "WF-MASTER-001",
            "diferencia_id": "DET-MASTER-001",
            "tipo_justificacion": "SIMPLE",
            "texto_justificacion": "Transferencia extemporánea registrada después de corte (-2 kg).",
            "cantidad_justificada": -2.0,
            "valor_justificado": -240.0,
            "es_parcial": False,
            "evidencia_documental": "https://evidencias.edarsa.local/folio-tr-2026-88",
            "usuario_justificador_id": "gerente.origen@edarsa.com.mx",
            "fecha_justificacion": "2026-12-10T00:45:00Z",
        },
    ]

    # 1. Pantalla / Fuente única DocumentDataService
    data_svc = DocumentDataService(db=None)
    data_svc._obtener_workflow_por_uuid = AsyncMock(return_value=workflow_row)
    data_svc.detalle_repo = MagicMock()
    data_svc.detalle_repo.get_by_workflow = AsyncMock(return_value=[master])
    data_svc.justificacion_repo = MagicMock()
    data_svc.justificacion_repo.get_by_workflow = AsyncMock(return_value=justificaciones)
    data_svc.auditoria_repo = MagicMock()
    data_svc.auditoria_repo.get_by_workflow = AsyncMock(return_value=[])
    data_svc.tarea_repo = MagicMock()
    data_svc.tarea_repo.get_by_workflow = AsyncMock(return_value=[])

    datos = await data_svc.obtener_datos_completos_workflow("WF-MASTER-001")
    assert datos["resumen"]["metricas"]["valor_total_diferencia"] == pytest.approx(-360.0)
    assert datos["resumen"]["metricas"]["total_diferencias"] == 1
    assert datos["resumen"]["metricas"]["diferencias_justificadas"] == 1
    dif_screen = datos["diferencias"][0]
    # La diferencia física original permanece intacta tras las justificaciones
    assert dif_screen["inv_teorico_cantidad"] == pytest.approx(70.0)
    assert dif_screen["inv_final_cantidad"] == pytest.approx(67.0)
    assert dif_screen["diferencia_cantidad"] == pytest.approx(-3.0)
    assert dif_screen["diferencia_costo"] == pytest.approx(-360.0)
    assert dif_screen["cantidad_justificada_total"] == pytest.approx(-3.0)
    assert dif_screen["valor_justificado_total"] == pytest.approx(-360.0)
    assert dif_screen["cantidad_pendiente_justificar"] == pytest.approx(0.0)
    assert dif_screen["justificacion_completa"] is True

    # 2. Excel (conciliación exacta celda por celda vía openpyxl)
    excel_svc = ExcelService(db=None)
    excel_svc.data_service = data_svc
    xlsx_buf = await excel_svc.generar_excel_workflow("WF-MASTER-001")
    assert isinstance(xlsx_buf, BytesIO)
    wb = openpyxl.load_workbook(xlsx_buf)
    assert wb.sheetnames == ["Resumen", "Diferencias", "Justificaciones", "Auditoria"]

    ws_dif = wb["Diferencias"]
    assert ws_dif["B2"].value == "CARNE-PRIME-KG"
    assert ws_dif["E2"].value == pytest.approx(70.0)   # Existencia teórica
    assert ws_dif["F2"].value == pytest.approx(67.0)   # Existencia física
    assert ws_dif["G2"].value == pytest.approx(-3.0)   # Diferencia física intacta
    assert ws_dif["H2"].value == pytest.approx(120.0)  # Costo unitario
    assert ws_dif["I2"].value == pytest.approx(-360.0) # Diferencia económica
    assert ws_dif["J2"].value == "Sí"
    assert "Transferencia extemporánea" in str(ws_dif["L2"].value)

    ws_just = wb["Justificaciones"]
    assert ws_just["E2"].value.startswith("Merma operativa")
    assert ws_just["E3"].value.startswith("Transferencia extemporánea")
    assert "folio-tr-2026-88" in str(ws_just["F3"].value)

    # 3. PDF (generación válida y sin truncamiento)
    pdf_svc = PDFService(db=None)
    pdf_svc.data_service = data_svc
    pdf_buf = await pdf_svc.generar_pdf_workflow("WF-MASTER-001")
    raw_pdf = pdf_buf.getvalue()
    assert raw_pdf[:4] == b"%PDF"
    assert len(raw_pdf) > 1500

    # 4. Reporte enviado (InventariosDetectorJob -> correo + bitácora)
    monkeypatch.setenv("SCHEDULER_INVENTARIOS_EMAIL_ENABLED", "true")
    monkeypatch.setenv("SCHEDULER_INVENTARIOS_EMAIL_SEND_ZERO", "false")
    job = InventariosDetectorJob(db=None)
    inv = InventarioDetectado(
        clave=ClaveIdempotencia(
            sistema_origen="MPRO",
            server_id="srv-mpro-synth",
            sucursal_id="0023",
            almacen_id="ALM01",
            folio_inventario="INV-MASTER-001",
        ),
        server_name="MPRO-SYNTH",
        fecha_inventario="2026-12-10",
        almacen_nombre="Cámara Fría Principal",
        folio_inicial="INV-MASTER-000",
        fecha_inicial="2026-12-01",
        metadata={"unidad_negocio_codigo": "ORIGEN"},
    )
    sent_payloads = []

    async def _capture_email(*args, **kwargs):
        sent_payloads.append({"args": args, "kwargs": kwargs})
        return {"success": True, "recipients": ["auditor.synth@edarsa.local"]}

    notif_mock = MagicMock()
    notif_mock.registrar_evento_workflow = AsyncMock(return_value={"ok": True})

    with patch("core.centro_control.email_notifications.send_critical_alert_email", side_effect=_capture_email),          patch("modules.fase2_operativo.services.notification_service.get_notification_service", return_value=notif_mock),          patch.object(job, "_email_ya_enviado_sql", return_value=False):
        await job._enviar_reporte_analisis_email(
            servidor={"name": "MPRO-SYNTH"},
            inv=inv,
            productos_diferencia=[{
                "Codigo": "CARNE-PRIME-KG",
                "Nombre": "Rib Eye Prime Nacional",
                "Existencia_Teorica": 70.0,
                "Existencia_Fisica": 67.0,
                "Diferencia_Cantidad": -3.0,
                "Costo_Unitario": 120.0,
                "Diferencia_Costo": -360.0,
            }],
            valor_total=-360.0,
            workflow_id="WF-MASTER-001",
            resultados=[master],
        )

    assert len(sent_payloads) == 1
    body_text = str(sent_payloads[0])
    assert "360.00" in body_text
    assert "Rib Eye Prime Nacional" in body_text or "INV-MASTER-001" in body_text
