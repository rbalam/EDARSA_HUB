"""Pruebas herméticas M6 Paquete 4B — UX Modal Responsabilidad, Panel Pendientes y Auditorías Programadas."""
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"


def _read(rel: str) -> str:
    return (FRONTEND / rel).read_text(encoding="utf-8")


def test_responsabilidad_modal_removes_manual_user_role_and_panel_has_retry():
    modal = _read("components/fase2_operativo/ResponsabilidadAccionesModal.jsx")
    panel = _read("components/fase2_operativo/ResponsabilidadPendientesPanel.jsx")
    assert 'data-testid="input-usuario-id"' not in modal
    assert 'data-testid="select-usuario-rol"' not in modal
    assert "response.json().catch(() => ({}))" in modal
    assert 'role="dialog"' in modal
    assert 'aria-modal="true"' in modal
    assert "onClick={cargarDatos}" in panel


def test_auditorias_programadas_preserves_tabs_error_state_and_no_alert():
    page = _read("pages/AuditoriasProgramadas.jsx")
    hook = _read("components/auditorias/useAuditoriasData.js")
    assert "alert(`Error:" not in page
    assert "toast.error(" in page
    assert "Number.isNaN" in page
    assert "value={topTab}" in page
    assert "value={subTab}" in page
    assert "setError(" in hook
