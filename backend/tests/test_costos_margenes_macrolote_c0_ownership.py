"""
Prueba de contrato — P0 STALE SYNC Macrolote C0 (ownership exacto FIN_MARGENES).

Verifica que unicamente los 4 archivos exactos del scheduler y reloj de insumos/recetas
queden autorizados para el bounded_context FIN_MARGENES sin ampliar raices globales.
"""

import pytest
from modules.worker_ingress import semantic_capabilities as sem_caps


EXPECTED_FIN_MARGENES_PATHS = frozenset({
    "backend/core/scheduler/config.py",
    "backend/core/scheduler/scheduler_manager.py",
    "backend/tools/run_soft_insumos_github_owner.py",
    ".github/workflows/softrestaurant-insumos-catalog-clock.yml",
})


def test_fin_margenes_exact_context_ownership():
    owned = sem_caps._dev_context_owned_paths("FIN_MARGENES")
    assert owned == EXPECTED_FIN_MARGENES_PATHS
    for p in EXPECTED_FIN_MARGENES_PATHS:
        assert sem_caps._dev_validate_path(p, context="FIN_MARGENES") == p


def test_fin_margenes_no_global_root_expansion():
    assert "backend/core/" not in sem_caps._G3_ROOTS
    assert ".github/" not in sem_caps._G3_ROOTS
    with pytest.raises(sem_caps.SemanticCapabilityError):
        sem_caps._dev_validate_path("backend/core/db.py", context="FIN_MARGENES")
    with pytest.raises(sem_caps.SemanticCapabilityError):
        sem_caps._dev_validate_path(".github/workflows/otro.yml", context="FIN_MARGENES")
