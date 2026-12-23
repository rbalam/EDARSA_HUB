"""Guardrails estáticos para precios sugeridos y KPIs comerciales UI."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend" / "src" / "pages"


def _source(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_precios_sugeridos_routes_exigen_usuario_y_permiso_rbac():
    source = _source(BACKEND / "modules/comercial/routes_precios_sugeridos.py")

    assert "from core.security import get_current_user" in source
    assert "from core.rbac.middleware import require_permission" in source
    assert "Depends(get_current_user)" in source
    assert "require_permission(_PERMISO_PRECIOS_SUGERIDOS)" in source
    assert "usuario: str = Query(..." not in source


def test_precios_sugeridos_service_parametriza_inputs_y_no_regresa_bug_orden():
    source = _source(BACKEND / "modules/comercial/services/precios_sugeridos_consolidado_service.py")

    assert "{Orden}" not in source
    assert "{Descripcion}" not in source
    assert "execute_sql_query_params" in source
    assert "p.ServerID = %s" in source
    assert "p.FamiliaNombre = %s" in source
    assert "p.Nombre LIKE %s OR p.CodigoFuente LIKE %s" in source
    assert "Descripcion = %s" in source
    assert "UsuarioModificacion = %s" in source


def test_dashboard_ejecutivo_ui_usa_consumo_pax_y_ventas_totales():
    source = _source(FRONTEND / "DashboardEjecutivo.js")

    assert "Ventas (neto)" not in source
    assert "Ventas Totales" in source
    assert "data.kpis?.ticket_promedio ?? data.kpis?.consumo_promedio_pax" not in source
    assert "data.kpis?.consumo_promedio_pax ?? data.kpis?.pax_promedio" in source


def test_comercial_ui_no_pinta_ticket_como_pax_promedio():
    source = _source(FRONTEND / "Comercial.js")

    assert "formatCurrency(datosUnidad.pax_promedio ?? 0)" in source
    assert "data.resumen.pax_promedio ?? data.resumen.consumo_promedio_global" in source
    assert "data.resumen.pax_total ?? data.resumen.total_comensales" in source
    assert "data.resumen.ventas_total ?? data.resumen.venta_total" in source


def test_costos_margenes_ui_uses_effective_margin_and_has_no_fixed_margin_thresholds():
    source = _source(FRONTEND / "comercial/CostosMargenes.jsx")

    for token in (
        "margenSimuladoPct < 20",
        "margen_porcentaje < 20",
        "margen_porcentaje < 35",
        "margenObjetivo: 0.35",
        "value={filters.margenObjetivo}",
        '<option value="0.25">25%</option>',
        '<option value="0.30">30%</option>',
        '<option value="0.35">35%</option>',
        '<option value="0.40">40%</option>',
        '<option value="0.45">45%</option>',
        "margen_simulado_porcentaje < 20",
    ):
        assert token not in source

    assert "const getMarginStatus = (actual, efectivo)" in source
    assert "producto.margen_efectivo" in source
    assert "p.margen_efectivo" in source
    assert "SIN_CONFIGURAR" in source
    assert "SIN_DATOS" in source
    assert "producto.precio_sin_impuestos" in source
    assert "producto.tasa_impuesto" in source


def test_costos_margenes_configuracion_personal_ui_usa_contratos_canonicos():
    source = _source(FRONTEND / "comercial/CostosMargenes.jsx")

    assert "TabConfiguracionMargenPersonal" in source
    assert "'/costos-margenes/productos?'" in source
    assert "'/costos-margenes/configuracion/usuario?unidad='" in source
    assert "configuracion_efectiva" in source
    assert "configuracion?.fuentes" in source
    assert "USUARIO" in source
    assert "UNIDAD" in source
    assert "EMPRESA" in source
    assert "{ [campo]: null }" in source
    assert "err.response?.status === 403" in source
    assert "Acceso denegado" in source
    assert "Guardar mi configuración" in source
    assert "Restaurar herencia" in source


def test_costos_margenes_configuracion_personal_ui_selector_unidad_y_errores_seguros():
    source = _source(FRONTEND / "comercial/CostosMargenes.jsx")
    tab_block = source.split("const TabConfiguracionMargenPersonal", 1)[1].split(
        "// ==================== COMPONENTE PRINCIPAL", 1
    )[0]

    assert 'CorporateFilterSelect filterKey="unidades_negocio"' in tab_block
    assert "extraerMensajeError" in source
    assert "Array.isArray(detail)" in source
    assert "UNIDADES_SENTINEL" in source
    assert "unidadCanonValida" in tab_block
