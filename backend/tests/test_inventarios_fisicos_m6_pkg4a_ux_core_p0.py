"""Pruebas herméticas M6 Paquete 4A — UX Core (AlertasBanner, SLACard, KPICards, WorkflowDetailDrawer, TareaList)."""
from pathlib import Path

FRONTEND = Path(__file__).resolve().parents[2] / "frontend" / "src"


def _read(rel: str) -> str:
    return (FRONTEND / rel).read_text(encoding="utf-8")


def test_alertas_banner_severity_case_and_deterministic_dismiss_key():
    src = _read("components/fase2_operativo/AlertasBanner.jsx")
    assert "getAlertKey" in src
    assert "toLowerCase()" in src
    assert "onDismiss(alertKey)" in src
    assert 'aria-label="Descartar alerta"' in src


def test_sla_card_renders_numeric_counter_with_icon():
    src = _read("components/fase2_operativo/SLACard.jsx")
    assert "{!Icon &&" not in src
    assert "text-sm font-bold leading-tight" in src


def test_kpi_cards_reads_canonical_cerrado_and_retry():
    src = _read("components/fase2_operativo/KPICards.jsx")
    assert "CERRADO" in src
    assert "onRefresh" in src
    assert "Reintentar" in src


def test_workflow_detail_drawer_no_reload_loop_escape_and_guardian_intact():
    src = _read("components/fase2_operativo/WorkflowDetailDrawer.jsx")
    assert 'data-enterprise-tab-id="operaciones.workflow-detail.pasos"' in src
    assert "}, [workflowId]);" in src
    assert "d.codigo_producto || d.producto_id" in src
    assert "e.key === 'Escape'" in src
    assert "overflow-x-auto" in src


def test_tarea_list_normalizes_uppercase_backend_estados():
    src = _read("components/fase2_operativo/TareaList.jsx")
    assert "normalizeTareaEstado(a.estado_tarea || a.estado)" in src
    assert "normalizeTareaEstado(t.estado_tarea || t.estado)" in src
