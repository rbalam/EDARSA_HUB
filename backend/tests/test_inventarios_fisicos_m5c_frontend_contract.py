"""Pruebas contractuales herméticas para Inventarios Físicos M5-C Macrolote 3 (Frontend Móvil)."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
OPERATIVO_API = REPO_ROOT / "frontend" / "src" / "services" / "operativoApi.js"
CAPTURA_PANEL = REPO_ROOT / "frontend" / "src" / "components" / "fase2_operativo" / "CapturaMovilPanel.jsx"
DASHBOARD = REPO_ROOT / "frontend" / "src" / "components" / "fase2_operativo" / "OperativoDashboard.jsx"
INDEX_JS = REPO_ROOT / "frontend" / "src" / "components" / "fase2_operativo" / "index.js"


def test_operativo_api_exposes_m5c_endpoints_and_preserves_http_409_payload():
    src = OPERATIVO_API.read_text(encoding="utf-8")
    for fn_name in (
        "getCapturaAlmacenes",
        "getCapturaProductos",
        "getCapturaSesiones",
        "crearRecuperarSesionCaptura",
        "getSesionCapturaDetalle",
        "registrarCapturaItems",
        "registrarReconteoCaptura",
        "cerrarSesionCaptura",
        "conciliarSesionCapturaM4",
        "cancelarSesionCaptura",
    ):
        assert f"export async function {fn_name}" in src
    assert "apiError.status = response.status;" in src
    assert "apiError.payload = errorData;" in src
    assert "/captura-movil/sesiones" in src


def test_captura_movil_panel_covers_warehouse_scan_zero_uom_progress_recovery_and_conflicts():
    src = CAPTURA_PANEL.read_text(encoding="utf-8")
    required_markers = (
        "captura-movil-panel",
        "captura-unidad-select",
        "captura-almacen-select",
        "captura-sesiones-recuperables",
        "captura-scan-input",
        "captura-search-input",
        "BarcodeDetector",
        "captura-cantidad-input",
        "captura-uom-select",
        "captura-normalizada-preview",
        "captura-modo-reconteo",
        "captura-avance-texto",
        "captura-conflictos-panel",
        "ACCEPT_SERVER",
        "SUBMIT_RECOUNT",
        "captura-cierre-form",
        "capturaMovilOffline",
        "syncManager",
    )
    for marker in required_markers:
        assert marker in src, f"Falta elemento requerido en CapturaMovilPanel.jsx: {marker}"
    # No abre una segunda IndexedDB ni usa mocks/hardcodes de servidores
    assert "indexedDB.open" not in src
    assert "mock_user" not in src


def test_operativo_dashboard_integrates_captura_movil_cleanly():
    dash_src = DASHBOARD.read_text(encoding="utf-8")
    idx_src = INDEX_JS.read_text(encoding="utf-8")
    assert "import CapturaMovilPanel from './CapturaMovilPanel';" in dash_src
    assert 'data-testid="toggle-captura-movil"' in dash_src
    assert "<CapturaMovilPanel" in dash_src
    assert "export { default as CapturaMovilPanel } from './CapturaMovilPanel';" in idx_src
