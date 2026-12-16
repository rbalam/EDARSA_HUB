"""
Pruebas de contrato y regresión — P0 STALE SYNC Macrolote A.

Valida sin conectar LIVE a POS ni tocar Producción:
1. Sincronización independiente por entidad y resolución de SyncType.
2. Consultas POS fail-closed (_execute_pos_query_strict propaga errores de conexión/timeout).
3. Idempotencia y trazabilidad por servidor en Sync_Control_Ejecuciones.
4. Identidad acotada por namespace (INSUMO vs PRESENTACION) para colisión A700023/A700021.
5. Telemetría independiente de frescura en sync_monitor sin romper contrato P3B.
"""

from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch
import pytest

from modules.sync_recetas.models import SyncRecetasConfig, SyncRecetasResult
from modules.sync_recetas import sync_recetas
from modules.sync_monitor import service as sync_monitor_service


def test_sync_type_canonico_por_entidad_independiente():
    assert sync_recetas._resolver_sync_type_canonico(
        SyncRecetasConfig(
            server_ids=["SRV-1"],
            sync_familias=False,
            sync_productos=False,
            sync_insumos=True,
            sync_recetas=False,
            sync_elaborados=False,
        )
    ) == "SYNC_INSUMOS_COSTOS"

    assert sync_recetas._resolver_sync_type_canonico(
        SyncRecetasConfig(
            server_ids=["SRV-1"],
            sync_familias=False,
            sync_productos=False,
            sync_insumos=False,
            sync_recetas=True,
            sync_elaborados=False,
        )
    ) == "SYNC_RECETAS_ESTRUCTURA"

    assert sync_recetas._resolver_sync_type_canonico(
        SyncRecetasConfig(
            server_ids=["SRV-1"],
            sync_familias=True,
            sync_productos=True,
            sync_insumos=False,
            sync_recetas=False,
            sync_elaborados=False,
        )
    ) == "SYNC_PRODUCTOS_PRECIOS"

    assert sync_recetas._resolver_sync_type_canonico(
        SyncRecetasConfig(
            server_ids=["SRV-1"],
            sync_familias=False,
            sync_productos=False,
            sync_insumos=False,
            sync_recetas=False,
            sync_elaborados=True,
        )
    ) == "SYNC_ELABORADOS"


def test_pos_queries_sr_y_mpro_son_fail_closed_en_timeout_o_error():
    """Fallo de conexión o timeout POS debe propagar excepción y nunca devolver [] silencioso."""
    with patch.object(
        sync_recetas,
        "_execute_pos_query_strict",
        side_effect=TimeoutError("POS_TIMEOUT_SIMULATED"),
    ):
        for fn in (
            sync_recetas._obtener_insumos_sr,
            sync_recetas._obtener_productos_sr,
            sync_recetas._obtener_elaborados_sr,
            sync_recetas._obtener_insumos_mpro,
            sync_recetas._obtener_productos_mpro,
        ):
            with pytest.raises(TimeoutError, match="POS_TIMEOUT_SIMULATED"):
                fn("127.0.0.1", 1433, "db", "user", "pass")


def test_registrar_ejecucion_escribe_global_y_por_servidor_idempotente():
    """Debe registrar fila global y fila por cada servidor usando IF NOT EXISTS IdempotencyKey."""
    now = datetime(2026, 12, 16, 10, 0, 0)
    res = SyncRecetasResult(
        sync_run_id="SYNC-INSUMOS-COSTOS-20261216100000-ABCD1234",
        success=False,
        is_dry_run=False,
        total_servidores=2,
        servidores_exitosos=1,
        servidores_con_error=1,
        total_insumos=250,
        registros_actualizados=250,
        registros_error=1,
        duration_seconds=4.5,
        started_at=now,
        finished_at=now + timedelta(seconds=5),
        sync_type="SYNC_INSUMOS_COSTOS",
        resultados_por_servidor={
            "6D053C22-523E-48C0-B72B-96081E2D781B": {
                "system_type": "SOFTRESTAURANT",
                "insumos": 250,
                "actualizados": 250,
                "errores_count": 0,
                "errores": [],
            },
            "11111111-2222-3333-4444-555555555555": {
                "system_type": "MPRO",
                "error": "Timeout POS MPRO",
            },
        },
        errores=["[MPRO] Error: Timeout POS MPRO"],
    )

    executed_sql = []
    with patch.object(
        sync_recetas,
        "execute_sql_query",
        side_effect=lambda *args, **kwargs: executed_sql.append(args[5]),
    ):
        sync_recetas._registrar_ejecucion(res)

    assert len(executed_sql) == 3  # 1 global + 2 servidores
    assert "IF NOT EXISTS" in executed_sql[0]
    assert "'PARTIAL'" in executed_sql[0]
    assert "'SYNC_INSUMOS_COSTOS'" in executed_sql[0]
    assert "6D053C22-523E-48C0-B72B-96081E2D781B" in executed_sql[1]
    assert "'SUCCESS'" in executed_sql[1]
    assert "11111111-2222-3333-4444-555555555555" in executed_sql[2]
    assert "'FAILED'" in executed_sql[2]


def test_llave_identidad_namespace_separa_colision_a700023_sin_reasignar_codigo():
    srv = "6D053C22-523E-48C0-B72B-96081E2D781B"
    k_insumo = sync_recetas.construir_llave_identidad_namespace(
        server_id=srv,
        codigo_fuente="A700023",
        namespace="INSUMO",
        almacen_tipo="100",
    )
    k_presentacion = sync_recetas.construir_llave_identidad_namespace(
        server_id=srv,
        codigo_fuente="A700023",
        namespace="PRESENTACION",
        almacen_tipo="002",
    )
    k_camaron_bodega = sync_recetas.construir_llave_identidad_namespace(
        server_id=srv,
        codigo_fuente="A700021",
        namespace="PRESENTACION",
        almacen_tipo="004",
    )
    assert k_insumo != k_presentacion
    assert k_insumo.endswith(":A700023")
    assert k_presentacion.endswith(":A700023")
    assert k_camaron_bodega.endswith(":A700021")


def test_sync_monitor_recetas_insumos_freshness_configurable(monkeypatch):
    monkeypatch.setenv("COSTOS_STALE_HOURS_INSUMOS_COSTOS", "12")
    monkeypatch.setenv("COSTOS_STALE_HOURS_RECETAS", "48")

    now = datetime(2026, 12, 16, 12, 0, 0)
    fake_cursor = MagicMock()
    fake_cursor.fetchone.side_effect = [
        {"last_sync": datetime(2026, 12, 16, 10, 0, 0), "total_rows": 400},   # PRODUCTOS (2h -> FRESH)
        {"last_sync": datetime(2026, 12, 16, 8, 0, 0), "total_rows": 1200},   # INSUMOS (4h -> FRESH)
        {"last_sync": datetime(2026, 6, 28, 19, 6, 0), "total_rows": 3200},   # RECETAS (4100h -> STALE)
        {"last_sync": datetime(2026, 6, 28, 19, 6, 0), "total_rows": 900},    # ELABORADOS (STALE)
    ]
    fake_cursor.fetchall.return_value = []

    tel = sync_monitor_service.get_recetas_insumos_freshness_telemetry(fake_cursor, now)
    assert tel["any_stale"] is True
    by_ent = {e["entidad"]: e for e in tel["entidades"]}
    assert by_ent["PRODUCTOS"]["status"] == "FRESH"
    assert by_ent["INSUMOS_COSTOS"]["status"] == "FRESH"
    assert by_ent["INSUMOS_COSTOS"]["threshold_hours"] == 12
    assert by_ent["RECETAS"]["status"] == "STALE"
    assert by_ent["ELABORADOS"]["status"] == "STALE"
