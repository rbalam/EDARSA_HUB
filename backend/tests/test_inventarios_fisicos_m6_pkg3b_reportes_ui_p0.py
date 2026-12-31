"""Pruebas herméticas M6 Paquete 3B — Reportes.js Exports (PDF, Excel costos, Guardar Informe, Color, Tab Sync)."""
from pathlib import Path

REPORTES = Path(__file__).resolve().parents[2] / "frontend" / "src" / "pages" / "Reportes.js"


def test_reportes_js_fixes_pdf_keys_excel_cost_filter_guardar_informe_and_color():
    src = REPORTES.read_text(encoding="utf-8")
    assert "const rowsVistaAnalisis = getAnalisisVistaRows();" in src
    assert "COLUMNAS_COSTO_EXCLUIR_LOWER" in src
    assert "codigo_producto" in src
    assert "['codigo_producto', 'Codigo']" in src
    assert "if (value < 0) return 'text-red-600';" in src
    assert "if (value > 0) return 'text-green-600';" in src
    assert "const tabParam = searchParams.get('tab');" in src
