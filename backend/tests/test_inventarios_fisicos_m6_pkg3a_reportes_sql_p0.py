"""Pruebas herméticas M6 Paquete 3A — Reportes y Conciliación Backend (>100 SKUs, SQL Aliases, XML Escape, Limit Cap)."""
from io import BytesIO
import inspect
import openpyxl
import pytest

from modules.fase2_operativo.repositories.sql_base_repository import SQLBaseRepository
from modules.fase2_operativo.services.document_data_service import DocumentDataService
from modules.fase2_operativo.services.excel_service import ExcelService
from modules.fase2_operativo.services.pdf_service import PDFService
from modules.fase2_operativo.routes import documentos_routes


def test_sql_base_repository_unbounded_when_limit_is_none():
    repo = SQLBaseRepository("detalle_diferencias")
    captured = {}

    class _Cur:
        def execute(self, sql, params):
            captured["sql"] = sql

        def fetchall(self):
            return []

        def close(self):
            pass

    class _Conn:
        def cursor(self, as_dict=True):
            return _Cur()

        def close(self):
            pass

    repo._get_connection = lambda: _Conn()
    repo._get_table_columns = lambda: {"DetalleID", "WorkflowID"}
    repo._find_internal({"workflow_id": "wf-125"}, limit=None)
    assert "FETCH NEXT" not in captured["sql"]


def test_documentos_routes_bounds_limit_and_clean_404():
    src = inspect.getsource(documentos_routes)
    assert "Query(50, ge=1, le=200)" in src
    assert 'detail="Workflow no encontrado"' in src


@pytest.mark.asyncio
async def test_screen_excel_pdf_parity_125_skus_live_aliases_and_xml_escape():
    svc = DocumentDataService.__new__(DocumentDataService)
    workflow = {
        "id": "wf-125",
        "procesado_id": "PROC-125",
        "estado": "EN_AUDITORIA",
        "sucursal_id": "ORIGEN",
        "ciclo_actual": 1,
        "fecha_creacion": "2026-12-16T01:00:00Z",
        "fecha_actualizacion": "2026-12-16T02:00:00Z",
    }
    diferencias = [
        {
            "id": f"dif-{i}",
            "producto_id": f"SKU-{i:03d}",
            "nombre_producto": f"Insumo {i} <A&B>",
            "unidad_medida": "KG",
            "diferencia_cantidad": -2.0,
            "diferencia_costo": -100.0,
            "costo_unitario": 50.0,
        }
        for i in range(125)
    ]
    justificaciones = [
        {
            "id": "j-0",
            "diferencia_id": "dif-0",
            "tipo_justificacion": "COMPLETA",
            "texto_justificacion": "Merma parcial comprobada",
            "cantidad_justificada": -1.0,
            "valor_justificado": -50.0,
            "evidencia_url": "https://cdn.edarsa/evidencia-0.pdf",
            "usuario_justificador_id": "usr-1",
            "fecha_creacion": "2026-12-16T01:30:00Z",
        }
    ]
    auditoria = [
        {
            "id": "aud-1",
            "decision": "DEVUELTO_PARA_CORRECCION",
            "comentarios_auditor": "Revisar <SKU-000> & evidencia > 50%",
            "usuario_auditor_id": "aud-1",
            "fecha_decision": "2026-12-16T01:45:00Z",
        }
    ]
    tareas = [
        {"id": "t-1", "estado": "COMPLETADA"},
        {"id": "t-2", "estado": "PENDIENTE"},
    ]

    enriquecidas = svc._enriquecer_diferencias(diferencias, justificaciones)
    resumen = svc._construir_resumen(workflow, enriquecidas, justificaciones, auditoria, tareas)
    assert resumen["estado_workflow"] == "EN_AUDITORIA"
    assert resumen["fecha_ultima_actualizacion"] == "2026-12-16T02:00:00Z"
    assert resumen["metricas"]["total_diferencias"] == 125
    assert resumen["metricas"]["diferencias_justificadas"] == 0
    assert resumen["metricas"]["diferencias_parciales"] == 1
    assert resumen["metricas"]["tareas_completadas"] == 1
    assert resumen["metricas"]["tareas_pendientes"] == 1

    datos = {
        "resumen": resumen,
        "diferencias": enriquecidas,
        "justificaciones": justificaciones,
        "auditoria": auditoria,
        "tareas": tareas,
        "metadata": {"fecha_generacion": "2026-12-16T02:00:00Z"},
    }

    class _FakeDataSvc:
        async def obtener_datos_completos_workflow(self, wid):
            return datos

    excel_svc = ExcelService(db=None)
    excel_svc.data_service = _FakeDataSvc()
    wb_bytes = await excel_svc.generar_excel_workflow("wf-125")
    wb = openpyxl.load_workbook(BytesIO(wb_bytes.getvalue()))
    assert wb["Diferencias"].max_row == 126
    assert wb["Diferencias"].cell(row=2, column=10).value == "Parcial"
    assert wb["Justificaciones"].cell(row=2, column=6).value == "https://cdn.edarsa/evidencia-0.pdf"
    assert wb["Justificaciones"].cell(row=2, column=8).value != "N/A"
    assert "Revisar <SKU-000>" in wb["Auditoria"].cell(row=2, column=3).value

    pdf_svc = PDFService(db=None)
    pdf_svc.data_service = _FakeDataSvc()
    pdf_buf = await pdf_svc.generar_pdf_workflow("wf-125")
    assert pdf_buf.getvalue().startswith(b"%PDF")
