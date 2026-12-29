"""Pruebas deterministicas para M0 Scheduler Comercial Recovery R2 (MMB2-MMB5).

Sin red, sin escritura SQL, sin tocar Produccion ni DOGHAUS 8018.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from modules.comercial_v2 import sync_comercial_edarsahub as sync_edarsa
from modules.inteligencia_comercial.conciliacion_jarvis import observar_detalle
from scripts import poblar_ventas_detalle_producto_canonico as poblar
from tools.mirror_sync.worker_repair_auto_loop import list_knowledge_lessons


# ---------------------------------------------------------------------------
# 1. Homologacion SR / MPRO en dias inhabiles y dias abiertos sin falsos ceros
# ---------------------------------------------------------------------------

def test_sr_zero_activity_row_is_detected_and_skipped_without_false_zeros():
    empty_sr_row = {
        "fecha_operacion": date(2026, 12, 25),
        "ventas_total": 0,
        "propinas": 0,
        "num_cheques": 0,
        "num_personas": 0,
    }
    assert sync_edarsa._es_fila_cerrada_sin_actividad(empty_sr_row) is True

    real_sr_row = {
        "fecha_operacion": date(2026, 12, 25),
        "ventas_total": 141568.0,
        "propinas": 14814.1,
        "num_cheques": 89,
        "num_personas": 242,
    }
    assert sync_edarsa._es_fila_cerrada_sin_actividad(real_sr_row) is False


def test_sync_softrestaurant_skips_empty_holiday_rows_and_keeps_real_sales():
    upserted = []
    config = SimpleNamespace(
        unidad_negocio_pk="00000000-0000-0000-0000-000000000011",
        unidad_negocio_nombre="UNIT_SR_TEST",
        server_id="SRV-SR-1",
        sucursal_id="DEFAULT",
        sucursal_nombre="UNIT_SR_TEST",
        sistema_origen=sync_edarsa.SistemaOrigen.SOFTRESTAURANT,
        activo=True,
    )
    fake_rows = [
        {
            "fecha_hora": "2026-12-25 00:00:00",
            "fecha_operacion": date(2026, 12, 25),
            "ventas_total": None,
            "propinas": None,
            "num_cheques": 0,
            "num_personas": None,
        },
        {
            "fecha_hora": "2026-12-26 00:00:00",
            "fecha_operacion": date(2026, 12, 26),
            "ventas_total": 12500.0,
            "propinas": 1250.0,
            "num_cheques": 5,
            "num_personas": 12,
        },
    ]

    with patch.object(sync_edarsa, "get_server_connection_config", return_value={"host": "mock"}),             patch.object(
                sync_edarsa,
                "execute_query_on_server",
                return_value=(fake_rows, sync_edarsa.ConnectionStatus.ONLINE),
            ),             patch.object(sync_edarsa, "map_softrestaurant_ventas_cerradas", side_effect=lambda row, *_: row),             patch.object(
                sync_edarsa,
                "upsert_kpi_diario",
                side_effect=lambda kpi: (upserted.append(kpi), {"action": "INSERT"})[1],
            ),             patch.object(sync_edarsa, "insert_sync_log"):
        result = sync_edarsa.sync_softrestaurant_ventas_cerradas(
            config=config,
            fecha_inicio=date(2026, 12, 25),
            fecha_fin=date(2026, 12, 26),
            run_id="TEST-RUN-1",
        )

    assert result.success is True
    assert result.records_inserted == 1
    assert result.records_skipped == 1
    assert len(upserted) == 1
    assert upserted[0]["fecha_operacion"] == date(2026, 12, 26)


# ---------------------------------------------------------------------------
# 2. Corte intradia MPRO vs dias cerrados pasados (fail-closed)
# ---------------------------------------------------------------------------

def test_mpro_open_operating_day_returns_no_probar_abierto_real_while_past_day_stays_fail_closed():
    cfg_mpro = {
        "unidad_pk": "00000000-0000-0000-0000-000000000022",
        "unidad_codigo": "UNIT_MPRO_TEST",
        "unidad_nombre": "UNIT MPRO TEST",
        "system_type": "MANAGEMENTPRO",
        "sucursal_origen_id": "0099",
    }
    runtime_row = {
        "ventas_total": Decimal("41715.00"),
        "ventas_abiertas": Decimal("0.00"),
        "tickets_total": 8,
        "pax_total": 27,
        "es_venta_abierta": False,
    }

    with patch("core.utils.operational_window.get_fecha_operacion", return_value=date(2026, 12, 28)):
        # Dia operativo en curso -> NO_PROBAR_ABIERTO_REAL (evita falso NO_CUADRA_REVISAR por lag CENTRAL2020)
        today_res = poblar.sync_detalle_producto_canonico_dia(
            cfg=cfg_mpro,
            dia=date(2026, 12, 28),
            runtime_row=runtime_row,
            run_id="TEST-RUN-2",
            commit=False,
            excluir_abiertas=True,
        )
        assert today_res["status"] == "NO_PROBAR_ABIERTO_REAL"
        assert today_res["filas_insertadas"] == 0

        # Dia cerrado pasado con POS vacio -> SIEMPRE fail-closed NO_CUADRA_REVISAR
        with patch.object(poblar, "_extract_mpro", return_value=[]):
            past_res = poblar.sync_detalle_producto_canonico_dia(
                cfg=cfg_mpro,
                dia=date(2026, 12, 27),
                runtime_row=runtime_row,
                run_id="TEST-RUN-2",
                commit=False,
                excluir_abiertas=True,
            )
            assert past_res["status"] == "NO_CUADRA_REVISAR"
            assert past_res["filas_insertadas"] == 0


def test_poblar_get_unidades_negocio_pos_excludes_api_local_in_sql():
    source = (ROOT / "backend" / "scripts" / "poblar_ventas_detalle_producto_canonico.py").read_text(encoding="utf-8")
    assert "UPPER(LTRIM(RTRIM(ISNULL(s.tipo_conexion, '')))) <> 'API_LOCAL'" in source


# ---------------------------------------------------------------------------
# 3. sync_comercial_v2_job: SIN_RUNTIME tras header ONLINE es omitido, no fallo
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sync_comercial_v2_treats_sin_runtime_after_online_header_as_omitted_and_completado():
    import core.scheduler.jobs.sync_comercial_v2_job as job

    class FakeRes:
        success = True
        records_processed = 1
        records_inserted = 0
        records_updated = 0
        records_skipped = 1
        records_errored = 0
        duration_seconds = 0.1
        error_message = None

    fake_units = (
        [],
        [{
            "unidad_negocio_pk": "00000000-0000-0000-0000-000000000022",
            "unidad_negocio_id": "UNIT_MPRO_TEST",
            "nombre": "UNIT MPRO TEST",
            "server_id": "SRV-MPRO-1",
            "sucursal_id": "0099",
            "sistema": "MPRO",
        }],
    )

    def fake_backfill(fecha_inicio, fecha_fin, unidades, commit):
        return 0, {
            "unidades": [{
                "unidad": unidades[0],
                "dias": [{"fecha_operacion": fecha_inicio.isoformat(), "status": "SIN_RUNTIME", "filas_insertadas": 0}],
            }]
        }

    with patch.object(job, "_get_unidades_from_edarsahub", return_value=fake_units),             patch.object(job, "SYNC_INCREMENTAL_DAYS", 0),             patch.object(job, "get_fecha_operacion", return_value=date(2026, 12, 25)),             patch("modules.comercial_v2.sync_comercial_edarsahub.sync_mpro_ventas_cerradas", return_value=FakeRes()),             patch("scripts.backfill_detalle_producto_pendientes.ejecutar_backfill", side_effect=fake_backfill),             patch("core.scheduler.jobs.inteligencia_comercial_enrich.resync_pagos_unidad", return_value={"pagos_extraidos": 0, "pagos_insertados": 0}):
        result = await job.execute_sync_comercial_v2(detail_commit=False)

    assert result["estatus_general"] == "COMPLETADO"
    assert result["detalle_producto_fallidos"] == 0
    assert result["detalle_producto_omitidos"] == 1
    assert result["pagos_iscam_fallidos"] == 0


# ---------------------------------------------------------------------------
# 4. JARVIS conciliacion_jarvis: SIN_RUNTIME en dia inhabil no dispara falsa alerta
# ---------------------------------------------------------------------------

def test_jarvis_observar_detalle_accepts_sin_runtime_only_when_header_succeeded():
    sync_cfg = SimpleNamespace(job_id="sync_comercial_v2", enabled=True, interval_seconds=900, timeout_seconds=600)

    def _run(header_status: str):
        trace = [
            {
                "unidad_negocio_id": "UNIT_A",
                "estatus": header_status,
                "detalle_producto_dias": [
                    {"fecha_operacion": "2026-12-25", "status": "SIN_RUNTIME"},
                    {"fecha_operacion": "2026-12-26", "status": "YA_CONCILIADO"},
                ],
            }
        ]
        raw = json.dumps({"metadata": {"result_summary": {"detalles_unidades": trace, "unidades_procesadas": 1}}})
        rows = [{
            "unidad_codigo": "UNIT_A",
            "fecha_operacion": "2026-12-26",
            "tickets_kpi": 10,
            "tickets_detalle": 10,
            "lineas_detalle": 20,
            "delta_tickets": 0,
            "estado": "SINCRONIZADO",
        }]
        replies = iter([[dict(trace=raw, run_id="run-holiday-1", age_seconds=10)], rows])
        return observar_detalle({}, lambda *_: next(replies), sync_cfg)

    ok_res = _run("SUCCESS")
    assert ok_res["estado"] == "CONCILIADO"
    assert ok_res["cobertura_completa"] is True
    assert ok_res["pares_sin_evidencia"] == 0

    with pytest.raises(ValueError, match="SIN_TRAZAS"):
        _run("FAILED")

    mixed_trace = [
        {
            "unidad_negocio_id": "UNIT_A",
            "estatus": "FAILED",
            "detalle_producto_dias": [
                {"fecha_operacion": "2026-12-25", "status": "SIN_RUNTIME"},
            ],
        },
        {
            "unidad_negocio_id": "UNIT_B",
            "estatus": "SUCCESS",
            "detalle_producto_dias": [
                {"fecha_operacion": "2026-12-26", "status": "YA_CONCILIADO"},
            ],
        },
    ]
    raw_mixed = json.dumps({
        "metadata": {"result_summary": {"detalles_unidades": mixed_trace, "unidades_procesadas": 2}}
    })
    rows_mixed = [{
        "unidad_codigo": "UNIT_B",
        "fecha_operacion": "2026-12-26",
        "tickets_kpi": 10,
        "tickets_detalle": 10,
        "lineas_detalle": 20,
        "delta_tickets": 0,
        "estado": "SINCRONIZADO",
    }]
    replies_mixed = iter([[dict(trace=raw_mixed, run_id="run-holiday-mixed", age_seconds=10)], rows_mixed])
    mixed_res = observar_detalle({}, lambda *_: next(replies_mixed), sync_cfg)
    assert mixed_res["cobertura_completa"] is False
    assert mixed_res["estado"] == "SIN_VERIFICAR"


# ---------------------------------------------------------------------------
# 5. Knowledge Loop + Paquete Aislado Produccion + Checkpoint Persistente
# ---------------------------------------------------------------------------

def test_knowledge_loop_lesson_and_isolated_production_package_registered():
    lessons = {item["lesson_id"]: item for item in list_knowledge_lessons()}
    lesson = lessons.get("LESSON-P0-COMERCIAL-SCHEDULER-DUAL-OWNER-AND-HOLIDAY-HOMOLOGATION-20261229")
    assert lesson is not None
    assert lesson["production_touched"] is False
    assert lesson["doghaus_8018_touched"] is False
    assert lesson["grants_permissions"] is False

    pkg = ROOT / "docs" / "operacion" / "PAQUETE_RESOLUCION_DOBLE_PROPIETARIO_SCHEDULER_COMERCIAL_20261229.md"
    assert pkg.is_file()
    pkg_text = pkg.read_text(encoding="utf-8")
    assert "production_touched=false" in pkg_text
    assert "Plan de Rollback" in pkg_text
    assert "AUTORIZACIÓN SOLICITADA" in pkg_text

    ckpt = ROOT / "docs" / "agent-governance" / "checkpoints" / "M0_SCHEDULER_COMERCIAL_RECOVERY_R2.md"
    assert ckpt.is_file()
    assert "HO-COMERCIALANALY-SCHEDULER-52156032A88F195A" in ckpt.read_text(encoding="utf-8")
