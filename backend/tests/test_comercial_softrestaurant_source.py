from datetime import date
from uuid import uuid4

import pytest

from modules.comercial_v2.softrestaurant_source import validate_intraday, _validated_day


def test_zero_requires_complete_response_and_same_date():
    day = date(2026, 1, 2)
    row = dict(fecha=day.isoformat(), ventas_abiertas=0, propinas_abiertas=0,
               tickets_abiertos=0, pax_abiertos=0, ventas_cerradas_dia=0,
               propinas_cerradas_dia=0, tickets_cerrados_dia=0, pax_cerrados_dia=0)
    assert validate_intraday([row], day) == row
    for field in row:
        with pytest.raises(ValueError):
            validate_intraday([{k: v for k, v in row.items() if k != field}], day)
    for rows in ([], [row, row], [dict(row, ventas_abiertas=None)],
                 [dict(row, fecha="2026-01-03")], [dict(row, pax_abiertos=-1)],
                 [dict(row, tickets_abiertos=1.5)], [dict(row, ventas_cerradas_dia="NaN")]):
        with pytest.raises(ValueError):
            validate_intraday(rows, day)


def test_api_day_is_repeatable_and_fails_closed():
    day = date(2026, 1, 2)
    row = dict(fecha_operacion=day.isoformat(), fecha_hora="2026-01-02 00:00:00",
               num_cheques=1, num_personas=2, ventas_total="100.50", alimentos=100,
               bebidas=0, otros=0, cortesias=0, descuentos=0, subtotal=100,
               iva="0.50", propinas=10, total_con_propina="110.50")
    assert _validated_day([row], day) == _validated_day([row], day)
    assert isinstance(row["ventas_total"], str)
    for rows in ([], [row, row], [{}], [dict(row, ventas_total=None)],
                 [dict(row, ventas_total="NaN")], [dict(row, num_cheques=0)],
                 [dict(row, fecha_operacion="2026-01-01")]):
        with pytest.raises(ValueError):
            _validated_day(rows, day)
    empty = {k: v if k.startswith("fecha") else None for k, v in row.items()}
    assert _validated_day([dict(empty, num_cheques=0)], day) is None


def test_select_just_one_pos_independent_of_backoffice():
    from modules.comercial_v2.softrestaurant_source import resolve_sales_source
    unit, pos = uuid4(), uuid4()
    sales = dict(unidad_negocio_id=unit, servidor_id=pos, activo=True,
                 visible_en_operaciones=True, rol_conexion="VENTAS_DIA_API_LOCAL",
                 system_type="SOFTRESTAURANT_PRO", tipo_conexion="API_LOCAL")
    office = dict(sales, servidor_id=uuid4(), rol_conexion="BACKOFFICE", system_type="ENTERPRISE")
    for rows in ([sales, office], [office, sales], [sales, dict(sales, unidad_negocio_id=uuid4())]):
        assert resolve_sales_source(unit, rows) == pos
    assert office["system_type"] == "ENTERPRISE"
    for rows in ([office], [sales, sales], [sales, dict(sales, servidor_id=uuid4())],
                 [dict(sales, activo=False)], [dict(sales, visible_en_operaciones=False)],
                 [dict(sales, system_type="ENTERPRISE")], [dict(sales, tipo_conexion="DATA_SOURCE")]):
        with pytest.raises(ValueError):
            resolve_sales_source(unit, rows)
