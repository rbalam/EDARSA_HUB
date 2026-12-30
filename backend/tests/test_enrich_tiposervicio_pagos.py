"""
Regresión: Enriquecimiento Inteligencia Comercial (tipo de servicio + formas de pago por ticket).
SOLO LECTURA de EDARSAHUB (no conecta al POS). Valida el resultado del piloto cargado.

Ejecutar: cd /app/backend && python3 -m pytest tests/test_enrich_tiposervicio_pagos.py -q
"""
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def pagos_query():
    """La configuración se carga en conftest. No abrir SQL durante la recolección."""
    if not (Path(__file__).resolve().parents[1] / ".env").is_file():
        pytest.skip("Integración SQL pendiente: falta la configuración del backend en este entorno")
    from core.sql_first.db import fetch_all_dict
    return fetch_all_dict


def _cols(table, pagos_query):
    return {r["COLUMN_NAME"] for r in pagos_query(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME=%s", (table,))}


def test_migracion_columnas_sync_sales(pagos_query):
    cols = _cols("Sync_Sales", pagos_query)
    assert {"TipoServicioID", "TipoServicio"}.issubset(cols)


def test_migracion_columnas_detallepagos(pagos_query):
    cols = _cols("Finanzas_CortesCaja_DetallePagos", pagos_query)
    assert {"UnidadNegocio", "NumeroTicket", "FechaHora", "Propina"}.issubset(cols)


def test_detallepagos_corecajaid_nullable(pagos_query):
    rows = pagos_query(
        "SELECT IS_NULLABLE FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_NAME='Finanzas_CortesCaja_DetallePagos' AND COLUMN_NAME='CorteCajaID'")
    assert rows and rows[0]["IS_NULLABLE"] == "YES"


@pytest.mark.parametrize("unidad", ["ESTELAR", "ORIGEN"])
def test_piloto_poblado(unidad, pagos_query):
    """El piloto cargó pagos por ticket y tipo de servicio para las unidades validadas."""
    pagos = pagos_query(
        "SELECT COUNT(*) n, COUNT(DISTINCT NumeroTicket) tk, SUM(Importe) imp "
        "FROM Finanzas_CortesCaja_DetallePagos WHERE UnidadNegocio=%s "
        "AND FechaHora>='2026-05-01' AND FechaHora<'2026-06-01'", (unidad,))[0]
    assert int(pagos["n"]) > 0, f"{unidad} sin pagos por ticket"
    assert float(pagos["imp"] or 0) > 0
    ts = pagos_query(
        "SELECT COUNT(*) n FROM Sync_Sales WHERE UnidadNegocio=%s AND TipoServicioID IS NOT NULL "
        "AND FechaHora>='2026-05-01' AND FechaHora<'2026-06-01'", (unidad,))[0]
    assert int(ts["n"]) > 0, f"{unidad} sin tipo de servicio en Sync_Sales"


def test_no_corte_huerfano_obligatorio(pagos_query):
    """Verifica que ningún pago por ticket quedó sin UnidadNegocio (clave del drill ISCAM)."""
    rows = pagos_query(
        "SELECT COUNT(*) n FROM Finanzas_CortesCaja_DetallePagos "
        "WHERE NumeroTicket IS NOT NULL AND UnidadNegocio IS NULL")
    assert int(rows[0]["n"]) == 0
