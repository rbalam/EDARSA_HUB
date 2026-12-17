"""
Pruebas herméticas de contrato — GATE 2: Cloudflare, Rendimiento y UX (P0).
Valida reconciliación sobre Macrolote B certificado + Gate 1 + R5 preservado.
"""
from pathlib import Path
from unittest.mock import patch
import pytest

from modules.costos_margenes import repository, routes


def test_sql_optimizado_sin_correladas_ni_option_recompile_innecesario():
    src = Path(repository.__file__).read_text(encoding="utf-8")
    assert "WITH receta_activa AS" in src
    assert "OUTER APPLY (" in src
    assert "familia_exacta" in src
    assert "OPTION (RECOMPILE)" not in src  # Medido HRLectura: 92.2ms sin RECOMPILE vs 95.5ms con RECOMPILE


def test_routes_usa_run_in_threadpool_y_acepta_page_size_hasta_500():
    src = Path(routes.__file__).read_text(encoding="utf-8")
    assert "from fastapi.concurrency import run_in_threadpool" in src
    assert "await run_in_threadpool(" in src
    assert "le=500" in src
    assert "COSTOS_MARGENES_EXPORTAR" in src  # Gate 1 preservado
    assert "get_sync_status(servidor_id=servidor_id_filtro)" in src  # Macrolote B preservado


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("solo_con_receta", "agrupar"),
    [(True, True), (True, False), (False, True), (False, False)],
)
async def test_cuatro_combinaciones_solo_con_receta_y_agrupar(monkeypatch, solo_con_receta, agrupar):
    captured = {}

    async def ok_scope(*args, **kwargs):
        return "6d053c22-523e-48c0-b72b-96081e2d781b", None, False, "B06EE652-0370-4267-B0A8-DA6FC39B590A"

    monkeypatch.setattr(routes, "_verify_costos_margenes_access", lambda u, *a, **k: {"permitido": True})
    monkeypatch.setattr(routes, "_resolve_servidor_filtro", ok_scope)
    monkeypatch.setattr(routes, "_resolve_configuracion_efectiva", lambda *a, **k: None)
    monkeypatch.setattr(routes, "_resolver_margen_efectivo_productos", lambda prods, **k: prods)

    def fake_get_productos(**kw):
        captured.update(kw)
        return ([], 0)

    monkeypatch.setattr(routes, "get_productos_con_costos", fake_get_productos)
    res = await routes.listar_productos(
        current_user={"id": 8, "_sql_usuario_id": 8, "email": "ricardo@edarsa.com.mx"},
        unidad="CIENFUEGOS",
        familia="ENTRADAS" if agrupar else None,
        familia_exacta=agrupar,
        solo_con_receta=solo_con_receta,
        page=1,
        page_size=500 if agrupar else 20,
    )
    assert res.page == 1
    assert captured["solo_con_receta"] is solo_con_receta
    assert captured["familia_exacta"] is agrupar


def test_frontend_costos_margenes_preserva_r5_macrolote_b_y_aplica_gate2():
    jsx = (Path(routes.__file__).resolve().parents[3] / "frontend/src/pages/comercial/CostosMargenes.jsx").read_text(encoding="utf-8")
    # Gate 2 defaults & resilience
    assert "const [soloConReceta, setSoloConReceta] = useState(true);" in jsx
    assert "const [vistaAgrupada, setVistaAgrupada] = useState(true);" in jsx
    assert jsx.count("new AbortController()") >= 6
    assert "usarAcordeonLazyFamilias" in jsx
    # Macrolote B freshness preserved
    assert "procesosFrescura" in jsx
    assert "Advertencia de frescura" in jsx
    assert "/costos-margenes/sync-status${params}" in jsx
    # R5 preserved
    assert "TabConfiguracionMargenPersonal" in jsx
    assert "const getMarginStatus = (actual, efectivo)" in jsx


def test_contrato_de_aislamiento_por_unidad_y_respuestas_obsoletas():
    """Contrato estático. La validación de red y renderizado se realiza en Preview."""
    jsx = (Path(routes.__file__).resolve().parents[3] / "frontend/src/pages/comercial/CostosMargenes.jsx").read_text(encoding="utf-8")
    wrapper = jsx.split("const TabProductos =", 1)[1].split("const ProductosPorUnidad =", 1)[0]
    assert "<ProductosPorUnidad" in wrapper and "key={unidadNegocio}" in wrapper
    assert "setSoloConReceta" in wrapper and "setVistaAgrupada" in wrapper
    body = jsx.split("const ProductosPorUnidad =", 1)[1].split("const handleSearch", 1)[0]
    for ref in ("familiasAbortRef.current", "subfamiliasAbortRef.current",
                "resumenAbortRef.current", "syncAbortRef.current",
                "gruposAbortRef.current[famName]", "productosAbortRef.current"):
        assert f"if (controller.signal.aborted || {ref} !== controller) return;" in body
    listado = body.split("const loadProductos =", 1)[1]
    assert listado.index("setProductos([])") < listado.index("await api.get")
    assert listado.index("productosAbortRef.current !== controller") < listado.index("setProductos(res.data")
