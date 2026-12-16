"""
Pruebas de contrato y reconciliación — P0 STALE SYNC Macrolote B.

Valida sin conectar LIVE a POS ni tocar Producción:
1. Precisión Decimal del motor costeo_receta.py y trazabilidad por ingrediente.
2. Reconciliación A030002 (costos vigentes de insumos vs snapshot histórico intacto).
3. Reglas de negocio:
   - Brotes A400018 con presentación real 40 GR (0.040 KG) sin asumir KG.
   - A100276 NO modificado (0.035 GR intacto + alerta operativa no destructiva).
   - A700023 / A700021 preservando códigos y namespace.
4. Corrección de get_sync_status (parseo ISO string, frescura independiente por proceso,
   umbrales configurables, nunca reportar datos vencidos como EDARSAHUB_SQL).
5. Corrección de r.Cantidad as cantidad + ISNULL(r.Activo, 1) = 1 en get_receta_producto.
6. Contrato RBAC contextual en GET /sync-status y alertas de frescura en CostosMargenes.jsx.
"""

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from modules.costos_margenes import costeo_receta, repository, routes


def test_parse_iso_y_freshness_no_oculta_datos_vencidos(monkeypatch):
    monkeypatch.setenv("COSTOS_STALE_HOURS_RECETAS", "48")
    monkeypatch.setenv("COSTOS_STALE_HOURS_INSUMOS_COSTOS", "24")

    now = datetime(2026, 12, 16, 12, 0, 0)
    ev_recetas = costeo_receta.evaluate_process_freshness(
        proceso="RECETAS",
        ultima_sincronizacion="2026-06-28T19:06:00",
        total_registros=3200,
        fecha_origen_dato=None,
        sync_run_id="SYNC-RECETAS-20260628190600",
        now_mexico=now,
    )
    assert ev_recetas["estado"] == "STALE_EDARSAHUB_SQL"
    assert ev_recetas["desactualizado"] is True
    assert ev_recetas["fecha_origen_dato"] is None
    assert ev_recetas["antiguedad_dias"] > 100

    ev_insumos = costeo_receta.evaluate_process_freshness(
        proceso="INSUMOS_COSTOS",
        ultima_sincronizacion="2026-12-16 08:00:00",
        total_registros=1200,
        now_mexico=now,
    )
    assert ev_insumos["estado"] == "EDARSAHUB_SQL"
    assert ev_insumos["desactualizado"] is False
    assert ev_insumos["antiguedad_horas"] == 4.0


def test_valuacion_decimal_a030002_conserva_snapshot_y_usa_insumo_vigente():
    """Camarón A700023 (0.160 KG): snapshot $210/KG vs insumo vigente $235/KG."""
    row = {
        "cantidad": Decimal("0.160"),
        "unidad_medida": "KG",
        "costo_unitario": Decimal("210.00"),
        "costo_total": Decimal("33.60"),
        "receta_synced_at": datetime(2026, 6, 28, 19, 6, 0),
        "insumo_id": "INS-A700023",
        "insumo_unidad_medida": "KG",
        "insumo_costo": Decimal("235.00"),
        "insumo_costo_promedio": Decimal("230.00"),
        "insumo_ultimo_costo": Decimal("235.00"),
        "insumo_costo_estandar": Decimal("0"),
        "insumo_synced_at": datetime(2026, 12, 15, 7, 55, 0),
    }
    val = costeo_receta.valuar_linea_receta(row, metodo_costo="VIGENTE")
    assert val["costo_unitario_decimal"] == Decimal("235.00")
    assert val["costo_total_decimal"] == Decimal("37.60000")
    # Snapshot histórico nunca se sobrescribe
    assert val["costo_unitario_snapshot_decimal"] == Decimal("210.00")
    assert val["costo_total_snapshot_decimal"] == Decimal("33.60")
    assert val["fuente_costo"] == "SYNC_PRODUCTOS_INSUMOS"
    assert val["factor_conversion"] == 1.0


def test_reglas_negocio_brotes_40gr_y_a100276_no_modificado():
    # Brotes A400018: presentación real 40 GR = 0.040 KG ($145.40 / 0.040 = $3,635/KG)
    brotes = costeo_receta.validar_presentacion_y_anomalias_componente(
        codigo_fuente="A400018",
        nombre="BROTES MICROGREENS KG",
        cantidad=Decimal("0.001"),
        unidad_receta="KG",
        unidad_insumo="KG",
    )
    assert brotes["presentacion_gramos"] == 40.0
    assert brotes["factor_presentacion_kg"] == 0.04
    assert brotes["bloqueado_modificacion_automatica"] is False

    # A100276: NO modificar cantidad 0.035 GR, solo emitir alerta operativa
    aceite = costeo_receta.validar_presentacion_y_anomalias_componente(
        codigo_fuente="A100276",
        nombre="A PD ACEITE DE AJO Y CHILTEPIN 300 GR (35)",
        cantidad=Decimal("0.035"),
        unidad_receta="GR",
        unidad_insumo="GR",
    )
    assert aceite["bloqueado_modificacion_automatica"] is True
    assert any("A100276" in a for a in aceite["alertas"])


def test_get_receta_producto_corrige_cantidad_y_filtra_activo():
    captured = {}

    def fake_exec(host, port, db, user, pwd, query, params):
        captured["query"] = query
        captured["params"] = params
        return [
            {
                "componente_id": "COMP-1",
                "codigo_fuente": "A400018",
                "nombre": "BROTES MICROGREENS KG",
                "tipo_componente": "INSUMO_DIRECTO",
                "cantidad": Decimal("0.001"),
                "unidad_medida": "KG",
                "costo_unitario": Decimal("3635.00"),
                "costo_total": Decimal("3.635"),
                "nivel_jerarquico": 1,
                "es_elaborado": False,
                "rendimiento_elaborado": None,
                "receta_synced_at": datetime(2026, 6, 28, 19, 6, 0),
                "insumo_id": "INS-BROTES",
                "insumo_unidad_medida": "KG",
                "insumo_costo": Decimal("3635.00"),
                "insumo_costo_promedio": Decimal("3635.00"),
                "insumo_ultimo_costo": Decimal("3635.00"),
                "insumo_costo_estandar": Decimal("0"),
                "insumo_synced_at": datetime(2026, 12, 15, 7, 55, 0),
            }
        ]

    with (
        patch.object(repository, "_get_edarsahub_connection", return_value=("h", 1433, "d", "u", "p")),
        patch.object(
            repository,
            "get_producto_by_id",
            return_value={
                "producto_id": "PROD-1",
                "CodigoFuente": "A030002",
                "Nombre": "AGUACHILE CIENFUEGOS",
                "ServerID": "6D053C22-523E-48C0-B72B-96081E2D781B",
                "SystemType": "SOFTRESTAURANT",
            },
        ),
        patch.object(repository, "execute_sql_query_params", side_effect=fake_exec),
    ):
        _, comps = repository.get_receta_producto("A030002", "6D053C22-523E-48C0-B72B-96081E2D781B")

    assert "r.Cantidad as cantidad" in captured["query"]
    assert "ISNULL(r.Activo, 1) = 1" in captured["query"]
    assert len(comps) == 1
    assert comps[0]["cantidad"] == 0.001
    assert comps[0]["costo_total"] == 3.635
    assert comps[0]["fuente_costo"] == "SYNC_PRODUCTOS_INSUMOS"


def test_get_sync_status_marca_stale_cuando_recetas_vencidas():
    def fake_exec_params(host, port, db, user, pwd, query, params):
        if "FROM Sync_Productos_Recetas" in query:
            return [{"cnt": 1500, "ultima_sync": "2026-06-28T19:06:00", "sync_run_id": "SYNC-RECETAS-20260628"}]
        if "FROM Sync_Productos_Insumos" in query:
            return [{"cnt": 800, "ultima_sync": datetime.now().isoformat(), "sync_run_id": "SYNC-INS-NOW"}]
        if "FROM Sync_Productos_Elaborados" in query:
            return [{"cnt": 300, "ultima_sync": "2026-06-28T19:06:00", "sync_run_id": "SYNC-RECETAS-20260628"}]
        if "FROM Sync_Productos" in query and "Sync_Productos_" not in query:
            if "GROUP BY SystemType" in query:
                return [{"sistema": "SOFTRESTAURANT", "cnt": 200}]
            if "GROUP BY p.ServerID" in query:
                return [{"servidor_id": "6D053C22-523E-48C0-B72B-96081E2D781B", "sistema": "SOFTRESTAURANT", "cnt": 200}]
            return [{"cnt": 200, "ultima_sync": datetime.now().isoformat(), "sync_run_id": "SYNC-PROD-NOW"}]
        if "Sync_Control_Ejecuciones" in query:
            return []
        return [{"cnt": 10}]

    with (
        patch.object(repository, "_get_edarsahub_connection", return_value=("h", 1433, "d", "u", "p")),
        patch.object(repository, "execute_sql_query_params", side_effect=fake_exec_params),
        patch.object(repository, "execute_sql_query", return_value=[{"cnt": 0, "ultima_sync": None}]),
    ):
        st = repository.get_sync_status(servidor_id="6D053C22-523E-48C0-B72B-96081E2D781B")

    assert st["estado"] == "STALE_EDARSAHUB_SQL"
    assert st["costo_desactualizado"] is True
    assert st["servidor_id_filtro"] == "6D053C22-523E-48C0-B72B-96081E2D781B"
    by_proc = {p["proceso"]: p for p in st["procesos_frescura"]}
    assert by_proc["RECETAS"]["desactualizado"] is True
    assert by_proc["PRESENTACIONES"]["desactualizado"] is True


def test_routes_y_frontend_mantienen_contrato_frescura_y_rbac():
    routes_src = Path(routes.__file__).read_text(encoding="utf-8")
    assert "unidad: Optional[str] = Query" in routes_src
    assert "get_sync_status(servidor_id=servidor_id_filtro)" in routes_src

    jsx_path = Path(routes.__file__).resolve().parents[3] / "frontend/src/pages/comercial/CostosMargenes.jsx"
    jsx_src = jsx_path.read_text(encoding="utf-8")
    assert "procesosFrescura" in jsx_src
    assert "Advertencia de frescura" in jsx_src
    assert "/costos-margenes/sync-status${params}" in jsx_src
