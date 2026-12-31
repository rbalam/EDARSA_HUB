"""G4A: reintentos hermeticos del Comandero Edge, sin SQL ni llamadas de red."""
import sqlite3
import uuid

import pytest

from modules.edge.comandero_local_core import ComanderoLocalCore


@pytest.fixture
def core(tmp_path):
    instance = ComanderoLocalCore(db_path=str(tmp_path / "comandero_edge.db"))
    instance.edge_sincronizar_producto({
        "id_producto": "SKU-1",
        "nombre": "Platillo",
        "unidad_negocio": "COCINA_PARRILLA",
        "precio_final": 116.0,
        "precio_neto": 100.0,
        "impuesto_iva": 16.0,
        "categoria_push": "ninguna",
        "stock_local": 10,
        "stock_critico": 2,
    })
    return instance


def _register(core, transaction_uuid, quantity=2):
    return core.registrar_comanda_offline(
        mesa_id="MESA-1",
        empleado_id="EMP-1",
        tipo_comensal="PUBLICO",
        items=[{"id_producto": "SKU-1", "cantidad": quantity}],
        totales={"gran_total": 116.0},
        contabilidad={"cuenta_ingresos": "CANONICAL-FIXTURE"},
        transaction_uuid=transaction_uuid,
    )


def _snapshot(core):
    with sqlite3.connect(core.db_path) as conn:
        queue = conn.execute(
            "SELECT COUNT(*) FROM cola_sincronizacion_offline"
        ).fetchone()[0]
        stock = conn.execute(
            "SELECT stock_local FROM catalogo_menu WHERE id_producto = ?",
            ("SKU-1",)
        ).fetchone()[0]
    return queue, stock


def test_identical_retry_keeps_uuid_and_deducts_stock_once(core):
    transaction_uuid = str(uuid.uuid4())
    assert _register(core, transaction_uuid) == transaction_uuid
    assert _register(core, transaction_uuid) == transaction_uuid
    assert _snapshot(core) == (1, 8)


def test_conflicting_retry_fails_closed_without_stock_change(core):
    transaction_uuid = str(uuid.uuid4())
    _register(core, transaction_uuid)
    with pytest.raises(ValueError, match="CONFLICTING_COMANDA_TRANSACTION_UUID"):
        _register(core, transaction_uuid, quantity=3)
    assert _snapshot(core) == (1, 8)


def test_invalid_uuid_rejected_without_writes(core):
    with pytest.raises(ValueError):
        _register(core, "invalid-uuid")
    assert _snapshot(core) == (0, 10)


def test_legacy_call_without_client_uuid_still_works(core):
    generated = core.registrar_comanda_offline(
        mesa_id="MESA-1",
        empleado_id="EMP-1",
        tipo_comensal="PUBLICO",
        items=[{"id_producto": "SKU-1", "cantidad": 1}],
        totales={"gran_total": 116.0},
        contabilidad={"cuenta_ingresos": "CANONICAL-FIXTURE"},
    )
    assert str(uuid.UUID(generated)) == generated
    assert _snapshot(core) == (1, 9)
