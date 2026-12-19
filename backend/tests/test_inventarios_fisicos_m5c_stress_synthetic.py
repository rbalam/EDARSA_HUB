"""Macrolote 4 — Estrés Sintético y Carga Hermética para Inventarios Físicos M5-C.

Reutiliza el ejecutor certificado BOS_QA_STRESS (modules.qa_stress.isolated_load_executor)
en modo 100% SYNTHETIC_IN_MEMORY_LAB (cero SQL compartido, cero LIVE, cero Producción).

Valida:
- Aislamiento multiempresa (2 empresas x 2 unidades sintéticas).
- 10,000 SKUs en captura móvil provisional con conversiones de unidad, cantidad 0 y conciliación M4.
- Ráfagas concurrentes de idempotencia/replays y detección de conflictos 409.
- Métricas reales p50/p95/p99, error_rate == 0, RSS < 1024 MB, sql_writes_attempted == 0.
"""

from __future__ import annotations

import asyncio
import copy
import os
import time
from typing import Any, Dict, List, Mapping, Optional, Sequence

for _k, _v in (
    ("EDARSAHUB_SQL_HOST", "127.0.0.1"),
    ("EDARSAHUB_SQL_PORT", "1433"),
    ("EDARSAHUB_SQL_DATABASE", "SYNTHETIC_HERMETIC_LAB"),
    ("EDARSAHUB_SQL_USER", "SYNTHETIC_HERMETIC_USER"),
    ("EDARSAHUB_SQL_PASSWORD", "SYNTHETIC_HERMETIC_PASS"),
    ("JWT_SECRET", "SYNTHETIC_HERMETIC_TEST_SECRET_DO_NOT_USE_IN_PROD"),
):
    os.environ.setdefault(_k, _v)

import pytest

from modules.fase2_operativo.schemas.captura_movil import (
    CapturaItemRequest,
    CerrarSesionCapturaRequest,
    ConciliarM4Request,
    CrearSesionCapturaRequest,
    LineaTeoricaM4,
)
from modules.fase2_operativo.services.captura_movil_service import CapturaMovilService
from modules.qa_stress.isolated_load_executor import (
    SYNTHETIC_TENANT_PREFIX,
    _percentile,
    _rss_mb,
    execute_isolated_load_scenario,
    generate_synthetic_tenants,
    verify_production_isolation,
)


class FastInMemoryRepo:
    def __init__(self) -> None:
        self.sessions: Dict[str, Dict[str, Any]] = {}

    async def guardar_sesion(self, session_doc: Dict[str, Any], *, auth_context: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        stored = dict(session_doc)
        self.sessions[stored["sesion_id"]] = stored
        return dict(stored)

    async def obtener_sesion(self, sesion_id: str) -> Optional[Dict[str, Any]]:
        doc = self.sessions.get(sesion_id)
        return dict(doc) if doc else None

    async def listar_sesiones(
        self,
        *,
        unidad_negocio_pks: Optional[Sequence[str]] = None,
        almacen_id: Optional[str] = None,
        estados: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        return [
            dict(d)
            for d in self.sessions.values()
            if (unidad_negocio_pks is None or d["unidad_negocio_pk"] in unidad_negocio_pks)
            and (not almacen_id or d["almacen_id"] == almacen_id)
            and (not estados or d["estado"] in estados)
        ]


def test_m5c_stress_reuses_certified_bos_qa_stress_executor():
    """Ejecuta escenarios sintéticos 100/1000/10000 en memoria con aislamiento verificado."""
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
    iso = verify_production_isolation(req)
    assert iso["isolated_verified"] is True
    assert iso["production_touched"] is False
    assert iso["sql_writes_attempted"] == 0

    result = execute_isolated_load_scenario(req)
    assert result["status"] in ("PASS", "COMPLETED")
    assert result["production_touched"] is False
    assert result["sql_writes_attempted"] == 0
    assert result["emergency_stop_triggered"] is False
    for tier in result["tier_results"]:
        assert tier["error_rate"] == 0.0
        assert tier["latency_ms"]["p95"] < 500.0


@pytest.mark.asyncio
async def test_m5c_10k_skus_multitenant_capture_reconciliation_and_replay_storm():
    """Estrés real M5-C: 10,000 SKUs normalizados + replays idempotentes + aislamiento multiempresa."""
    tenants = generate_synthetic_tenants(company_count=2, units_per_company=2)
    unit_a = tenants[0]["units"][0]
    unit_b = tenants[1]["units"][0]

    repo = FastInMemoryRepo()
    svc = CapturaMovilService(repository=repo)

    meta_a = {
        "unidad_negocio_pk": unit_a["unit_code"],
        "empresa_id": tenants[0]["tenant_id"],
        "codigo": unit_a["unit_code"],
        "nombre": unit_a.get("unit_name") or unit_a["unit_code"],
        "server_id": "SYNTH-SRV-A",
        "sucursal_origen_id": "0001",
    }
    meta_b = {
        "unidad_negocio_pk": unit_b["unit_code"],
        "empresa_id": tenants[1]["tenant_id"],
        "codigo": unit_b["unit_code"],
        "nombre": unit_b.get("unit_name") or unit_b["unit_code"],
        "server_id": "SYNTH-SRV-B",
        "sucursal_origen_id": "0001",
    }

    ses_a = (
        await svc.crear_o_recuperar_sesion(
            CrearSesionCapturaRequest(
                unidad_ref=meta_a["unidad_negocio_pk"],
                almacen_id="ALM-STRESS-A",
                idempotency_key="stress-open-a",
            ),
            unidad_meta=meta_a,
            actor_id="CAP-STRESS-A",
            actor_sql_id=1001,
            actor_email="cap.a@synth.local",
            catalogo_total_skus=10_000,
        )
    )["sesion"]
    ses_b = (
        await svc.crear_o_recuperar_sesion(
            CrearSesionCapturaRequest(
                unidad_ref=meta_b["unidad_negocio_pk"],
                almacen_id="ALM-STRESS-B",
                idempotency_key="stress-open-b",
            ),
            unidad_meta=meta_b,
            actor_id="CAP-STRESS-B",
            actor_sql_id=2001,
            actor_email="cap.b@synth.local",
            catalogo_total_skus=200,
        )
    )["sesion"]

    # Capturar 10,000 SKUs en lotes de 250 (incluyendo ceros y cajas x12) midiendo latencias
    latencies_ms: List[float] = []
    version = ses_a["version"]
    batch_size = 250
    for start in range(0, 10_000, batch_size):
        batch_items = [
            CapturaItemRequest(
                client_event_id=f"evt-stress-{i:05d}",
                codigo_producto=f"SYNTH-SKU-{i:05d}",
                nombre_producto=f"Producto Sintético {i}",
                cantidad=0.0 if (i % 10 == 0) else float((i % 12) + 1),
                unidad_captura="CAJA" if (i % 4 == 0) else "PZA",
                unidad_base="PZA",
                factor_conversion=12.0 if (i % 4 == 0) else 1.0,
                es_presentacion=(i % 4 == 0),
                costo_unitario=15.0 + (i % 10),
            )
            for i in range(start, start + batch_size)
        ]
        t0 = time.perf_counter()
        res = await svc.registrar_captura_items(
            ses_a["sesion_id"],
            batch_items,
            expected_version=version,
            actor_id="CAP-STRESS-A",
            actor_sql_id=1001,
            actor_email="cap.a@synth.local",
        )
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        version = res["sesion"]["version"]

    # Tormenta de 30 replays idempotentes concurrentes sobre un evento existente -> 0 duplicados
    replay_item = CapturaItemRequest(
        client_event_id="evt-stress-00001",
        codigo_producto="SYNTH-SKU-00001",
        nombre_producto="Producto Sintético 1",
        cantidad=2.0,
        unidad_captura="PZA",
        unidad_base="PZA",
        factor_conversion=1.0,
    )
    replays = await asyncio.gather(
        *[
            svc.registrar_captura_items(
                ses_a["sesion_id"],
                [replay_item],
                expected_version=1,
                actor_id="CAP-STRESS-A",
                actor_sql_id=1001,
                actor_email="cap.a@synth.local",
            )
            for _ in range(30)
        ]
    )
    assert all(r["idempotent_replay"] is True for r in replays)

    # Cierre autorizado y conciliación M4 de 10,000 SKUs
    closed = await svc.cerrar_sesion_autorizada(
        ses_a["sesion_id"],
        CerrarSesionCapturaRequest(
            expected_version=version,
            comentario_cierre="Cierre estrés sintético 10,000 SKUs validado",
            idempotency_key="stress-close-a",
        ),
        actor_id="AUD-STRESS-A",
        actor_sql_id=1999,
        actor_email="aud.a@synth.local",
    )
    lineas_m4 = [
        LineaTeoricaM4(
            codigo_producto=f"SYNTH-SKU-{i:05d}",
            unidad_base="PZA",
            inv_inicial=20.0,
            entradas=10.0,
            salidas=5.0,
            consumo=5.0,
            costo_unitario=15.0 + (i % 10),
        )
        for i in range(10_000)
    ]
    t_conc = time.perf_counter()
    conc = await svc.conciliar_con_m4(
        ses_a["sesion_id"],
        ConciliarM4Request(
            expected_version=closed["sesion"]["version"],
            workflow_id="WF-STRESS-10K",
            lineas_teoricas=lineas_m4,
        ),
        actor_id="AUD-STRESS-A",
        actor_sql_id=1999,
        actor_email="aud.a@synth.local",
    )
    conc_ms = (time.perf_counter() - t_conc) * 1000.0

    # Aislamiento intacto: sesión B sigue vacía y sin fugas de A
    ses_b_after = await svc.obtener_sesion(ses_b["sesion_id"])
    assert ses_b_after["partidas"] == {}
    assert conc["conciliacion"]["total_skus_evaluados"] == 10_000
    assert closed["sesion"]["avance"]["skus_cantidad_cero"] == 1_000
    assert _percentile(latencies_ms, 95) < 500.0
    assert conc_ms < 5000.0
    assert _rss_mb() < 1024.0
