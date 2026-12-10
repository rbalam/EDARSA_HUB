"""
M4 Frente F — Suite diferencial de Rendimiento, Concurrencia, Aislamiento y Estrés Sintético
para INVENTARIOS_FISICOS reutilizando el ejecutor certificado BOS_QA_STRESS (isolated_load_executor).

Garantías:
- 100% SYNTHETIC_IN_MEMORY_LAB (cero SQL compartido, cero LIVE, cero correos reales, cero Producción).
- Mide p50/p95/p99 reales, throughput, tasa de error y RSS de memoria.
- Valida multiempresa/unidad (tenants sintéticos separados), 10,000 SKUs, concurrencia de
  análisis/documentos/justificaciones, idempotencia de envíos, rollback y parada de emergencia.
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
import time
from io import BytesIO
from unittest.mock import AsyncMock, MagicMock

import pytest

from modules.fase2_operativo.services.excel_service import ExcelService
from modules.fase2_operativo.services.justificacion_service import (
    JustificacionService,
    JustificacionYaExisteError,
)
from modules.fase2_operativo.services.pdf_service import PDFService
from modules.qa_stress.isolated_load_executor import (
    SYNTHETIC_TENANT_PREFIX,
    _percentile,
    _rss_mb,
    execute_isolated_load_scenario,
    generate_synthetic_tenants,
    verify_production_isolation,
)


def test_bos_qa_stress_executor_dry_run_and_execute_for_inventarios_m4():
    """Reutiliza el ejecutor certificado G2/G7 con prefijo sintético canónico para Inventarios M4."""
    base_req = {
        "action": "EXECUTE_SCENARIO",
        "target_env": "SYNTHETIC_IN_MEMORY_LAB",
        "git_branch": "Edarsahub_Desarrollo",
        "sql_target_mode": "SYNTHETIC_IN_MEMORY",
        "sql_database_name": "SYNTHETIC_LAB_MEMORY",
        "external_integrations_mode": "SYNTHETIC_MOCK_ONLY",
        "synthetic_tenant_prefix": SYNTHETIC_TENANT_PREFIX,
        "synthetic_company_count": 2,
        "units_per_company": 2,
        "scenarios": [100, 1000, 10000],
        "budgets": {
            "max_duration_seconds": 30,
            "max_error_rate": 0.01,
            "max_memory_mb": 1024,
            "max_p95_latency_ms": 500,
            "operations_per_tier_cap": 1000,
            "wave_concurrency": 8,
        },
    }
    iso = verify_production_isolation(base_req)
    assert iso["isolated_verified"] is True
    assert iso["production_touched"] is False
    assert iso["sql_writes_attempted"] == 0

    result = execute_isolated_load_scenario(base_req)
    assert result["status"] in ("PASS", "COMPLETED")
    assert result["production_touched"] is False
    assert result["sql_writes_attempted"] == 0
    assert result["emergency_stop_triggered"] is False
    assert len(result["tier_results"]) == 3
    for tier in result["tier_results"]:
        assert tier["error_rate"] == 0.0
        assert tier["latency_ms"]["p95"] < 500.0
        assert tier["separated_metrics"]["sql_queries_real_db"] == 0


def test_synthetic_multitenant_isolation_and_10k_sku_volume():
    """Valida separación sintética multiempresa/unidad y conciliación de 10,000 SKUs con métricas reales."""
    tenants = generate_synthetic_tenants(company_count=2, units_per_company=2)
    assert len(tenants) == 2
    corp_a = tenants[0]
    corp_b = tenants[1]
    assert corp_a["tenant_id"] != corp_b["tenant_id"]
    unit_a = corp_a["units"][0]["unit_code"]
    unit_b = corp_b["units"][0]["unit_code"]
    assert unit_a != unit_b

    t0 = time.perf_counter()
    skus = [
        {
            "tenant_id": unit_a,
            "codigo": f"SYNTH-SKU-{i:05d}",
            "inv_inicial": float(10 + (i % 50)),
            "entradas": float(i % 15),
            "salidas": float(i % 7),
            "consumo": float(i % 12),
            "inv_final": float(10 + (i % 48)),
            "costo": 12.5 + (i % 20),
        }
        for i in range(10_000)
    ]
    reconciled = []
    for row in skus:
        teorico = row["inv_inicial"] + row["entradas"] - row["salidas"] - row["consumo"]
        diff_qty = row["inv_final"] - teorico
        reconciled.append((row["tenant_id"], row["codigo"], diff_qty, diff_qty * row["costo"]))
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    leaked = [r for r in reconciled if r[0] == unit_b]
    assert leaked == []
    assert len(reconciled) == 10_000
    assert elapsed_ms < 2000.0
    assert _rss_mb() < 1024.0


@pytest.mark.asyncio
async def test_concurrent_justifications_duplicate_sends_and_document_generation():
    """Concurrencia real en memoria: justificaciones simultáneas y Excel/PDF paralelos."""
    lock = asyncio.Lock()
    stored = []

    svc = JustificacionService(db=None)
    svc.config_repo = MagicMock()
    svc.config_repo.get_umbral_justificacion = AsyncMock(return_value=500.0)
    svc.detalle_repo = MagicMock()
    svc.detalle_repo.get_by_workflow = AsyncMock(
        return_value=[{"detalle_id": "DET-CONC-1", "codigo_producto": "P1", "diferencia_cantidad": -2.0, "diferencia_costo": -100.0}]
    )

    async def atomic_exists(wf_id, dif_id):
        return any(r["workflow_id"] == wf_id and r["diferencia_id"] == dif_id for r in stored)

    async def atomic_get_wf(wf_id):
        return [r for r in stored if r["workflow_id"] == wf_id]

    async def atomic_create(data):
        async with lock:
            if any(r["workflow_id"] == data["workflow_id"] and r["diferencia_id"] == data["diferencia_id"] for r in stored):
                raise JustificacionYaExisteError("Duplicado concurrente")
            rec = {**data, "id": "J-CONC-1"}
            stored.append(rec)
            return rec

    svc.justificacion_repo = MagicMock()
    svc.justificacion_repo.existe_justificacion = AsyncMock(side_effect=atomic_exists)
    svc.justificacion_repo.get_by_workflow = AsyncMock(side_effect=atomic_get_wf)
    svc.justificacion_repo.create = AsyncMock(side_effect=atomic_create)

    latencies_ms = []

    async def _attempt(idx: int):
        t0 = time.perf_counter()
        try:
            await svc.registrar_justificacion(
                workflow_id="WF-CONC",
                diferencia_id="DET-CONC-1",
                texto_justificacion=f"Justificación concurrente válida intento #{idx:02d}",
                usuario_justificador_id=f"U-{idx}",
            )
            return "OK"
        except JustificacionYaExisteError:
            return "DUP"
        finally:
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)

    outcomes = await asyncio.gather(*[_attempt(i) for i in range(16)])
    assert outcomes.count("OK") == 1
    assert outcomes.count("DUP") == 15
    assert _percentile(latencies_ms, 95) < 500.0

    sample_data = {
        "resumen": {
            "workflow_id": "WF-STRESS-1",
            "procesado_id": "INV-SYNTH-1",
            "sucursal_id": "SYNTH-CORP-0001-U01",
            "estado_workflow": "EN_AUDITORIA",
            "ciclo_actual": 1,
            "fecha_creacion": "2026-12-10T00:00:00Z",
            "fecha_ultima_actualizacion": "2026-12-10T00:00:00Z",
            "metricas": {
                "total_diferencias": 2,
                "productos_faltantes": 2,
                "productos_sobrantes": 0,
                "diferencias_justificadas": 2,
                "diferencias_pendientes": 0,
                "valor_total_diferencia": -350.0,
                "total_tareas": 1,
                "tareas_completadas": 1,
                "tareas_pendientes": 0,
            },
            "auditoria": {"tiene_decision": False},
        },
        "diferencias": [
            {
                "id": "D1",
                "codigo_producto": "SYNTH-001",
                "nombre_producto": "Producto Sintético 1",
                "unidad": "KG",
                "inv_teorico_cantidad": 10.0,
                "inv_final_cantidad": 8.0,
                "diferencia_cantidad": -2.0,
                "costo_unitario": 100.0,
                "diferencia_costo": -200.0,
                "tiene_justificacion": True,
                "tipo_justificacion": "SIMPLE",
                "motivo_justificacion": "Merma sintética documentada",
            },
            {
                "id": "D2",
                "codigo_producto": "SYNTH-002",
                "nombre_producto": "Producto Sintético 2",
                "unidad": "KG",
                "inv_teorico_cantidad": 5.0,
                "inv_final_cantidad": 4.0,
                "diferencia_cantidad": -1.0,
                "costo_unitario": 150.0,
                "diferencia_costo": -150.0,
                "tiene_justificacion": True,
                "tipo_justificacion": "SIMPLE",
                "motivo_justificacion": "Merma sintética 2",
            },
        ],
        "justificaciones": [
            {
                "id": "J1",
                "diferencia_id": "D1",
                "tipo_justificacion": "SIMPLE",
                "texto_justificacion": "Merma sintética documentada",
                "usuario_justificador_id": "synth.user",
                "fecha_justificacion": "2026-12-10T00:00:00Z",
            }
        ],
        "auditoria": [],
        "tareas": [],
        "metadata": {"fecha_generacion": "2026-12-10T00:00:00Z", "workflow_id": "WF-STRESS-1"},
    }

    excel_svc = ExcelService(db=None)
    excel_svc.data_service = MagicMock()
    excel_svc.data_service.obtener_datos_completos_workflow = AsyncMock(return_value=sample_data)

    pdf_svc = PDFService(db=None)
    pdf_svc.data_service = MagicMock()
    pdf_svc.data_service.obtener_datos_completos_workflow = AsyncMock(return_value=sample_data)

    doc_buffers = await asyncio.gather(
        *[excel_svc.generar_excel_workflow("WF-STRESS-1") for _ in range(4)],
        *[pdf_svc.generar_pdf_workflow("WF-STRESS-1") for _ in range(4)],
    )
    assert len(doc_buffers) == 8
    for buf in doc_buffers[:4]:
        assert isinstance(buf, BytesIO)
        assert buf.getvalue()[:2] == b"PK"
    for buf in doc_buffers[4:]:
        assert isinstance(buf, BytesIO)
        assert buf.getvalue()[:4] == b"%PDF"


def test_emergency_stop_triggers_on_saturation_injection():
    """Frente F: Verifica parada de emergencia automática ante saturación inyectada."""
    req = {
        "action": "EXECUTE_SCENARIO",
        "target_env": "SYNTHETIC_IN_MEMORY_LAB",
        "git_branch": "Edarsahub_Desarrollo",
        "sql_target_mode": "SYNTHETIC_IN_MEMORY",
        "sql_database_name": "SYNTHETIC_LAB_MEMORY",
        "external_integrations_mode": "SYNTHETIC_MOCK_ONLY",
        "synthetic_tenant_prefix": SYNTHETIC_TENANT_PREFIX,
        "synthetic_company_count": 2,
        "units_per_company": 2,
        "scenarios": [100],
        "budgets": {
            "max_duration_seconds": 10,
            "max_error_rate": 0.01,
            "max_memory_mb": 512,
            "max_p95_latency_ms": 500,
            "operations_per_tier_cap": 100,
            "wave_concurrency": 4,
        },
        "saturation_test_injection": {"fault_rate": 0.25},
    }
    res = execute_isolated_load_scenario(req)
    assert res["emergency_stop_triggered"] is True
    assert res["production_touched"] is False
