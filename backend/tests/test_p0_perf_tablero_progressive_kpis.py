"""Pruebas P0 Rendimiento Macrolote C — Carga progresiva de KPIs en TableroEjecutivo.

Valida que:
1. Primeros KPIs se pintan inmediatamente sin bloquearse esperando cargarContratosPeriodo.
2. Contratos comparativos/proyecciones se hidratan de forma asíncrona con guarda de requestId
   (stale-request safe).
3. Se conserva intacta la reubicación KPI-First y la propiedad de solicitudes existente.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TABLERO_PATH = ROOT / "frontend/src/pages/TableroEjecutivo.js"


def test_tablero_ejecutivo_pinta_primeros_kpis_antes_de_hidratar_contratos():
    src = TABLERO_PATH.read_text(encoding="utf-8")

    assert "let deferredContractTask = null;" in src
    idx_set_data = src.index("setData(responseData);")
    idx_set_loading_false = src.index("setLoading(false);", idx_set_data)
    idx_deferred_exec = src.index("if (deferredContractTask) {")

    assert idx_set_data < idx_set_loading_false < idx_deferred_exec
    # Guarda contra respuestas obsoletas al hidratar contratos progresivamente
    assert "IGNORED_STALE_CONTRACTS" in src
    assert src.index("if (currentRequestId !== latestRequestIdRef.current) {", idx_deferred_exec) > idx_deferred_exec
    # Conserva KPI-First: TOTALES -> Unidades -> PresupuestoVentasPanel
    assert src.index("{/* TOTALES - Vista Ejecutiva Grande */}") < src.index("{/* Grid de Unidades - Clickeables */}") < src.index("<PresupuestoVentasPanel")
    assert "deferLoad={loading && !data}" in src
