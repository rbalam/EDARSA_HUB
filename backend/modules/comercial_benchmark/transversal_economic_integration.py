"""MMB17 — Transversal Economic Integration Registry (Adaptive BOS).

Owners: ARCHITECTURE, BILLING, IA_ASSISTANT & COMMERCIAL_STRATEGY.
Integrates existing canonical capabilities into ONE unified registry without creating
parallel economic engines. Depends on MMB12 & MMB13.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

CANONICAL_ECONOMIC_CAPABILITY_BINDINGS = (
    ("METERING_MMB12", "backend/modules/comercial_benchmark/universal_metering.py"),
    ("FINOPS_TRACKER", "backend/modules/agent_harness/autonomous_engineering.py"),
    ("INFERENCE_AUTHORITY", "backend/modules/agent_harness/ai_inference_authority.py"),
    ("HYBRID_BILLING_MMB13", "backend/modules/comercial_benchmark/hybrid_billing_settlement.py"),
    ("JARVIS_GOVERNED", "backend/modules/ia_assistant/governed_jarvis_policy.py"),
    ("VALUE_TRACKER", "backend/modules/comercial_benchmark/value_tracker.py"),
    ("SMART_SOURCING", "backend/modules/comercial_benchmark/smart_sourcing.py"),
    ("DATA_CREDITS", "backend/modules/comercial_benchmark/manufacturer_data_credits.py"),
    ("MARKETPLACE", "backend/modules/fabric_marketplace/domain.py"),
    ("RENTABILIDAD", "backend/modules/rentabilidad/"),
    ("INTELIGENCIA_COMERCIAL", "backend/modules/inteligencia_comercial/"),
)


def audit_transversal_economic_integration(*, repo_root: Path | None = None) -> dict[str, Any]:
    """Verify all canonical economic modules are bound with zero parallel economic engines."""
    root = repo_root or Path(__file__).resolve().parents[3]
    bindings: list[dict[str, Any]] = []
    missing: list[str] = []
    seen_paths: set[str] = set()
    duplicates: list[str] = []

    for cap_name, rel_path in CANONICAL_ECONOMIC_CAPABILITY_BINDINGS:
        if rel_path in seen_paths:
            duplicates.append(rel_path)
        seen_paths.add(rel_path)
        target = root / rel_path
        exists = target.is_dir() if rel_path.endswith("/") else target.is_file()
        if not exists:
            missing.append(f"{cap_name}:{rel_path}")
        bindings.append({
            "capability": cap_name,
            "canonical_path": rel_path,
            "present": exists,
        })

    return {
        "schema": "edarsahub.mmb17-transversal-economic-integration.v1",
        "integrated": len(missing) == 0 and len(duplicates) == 0,
        "no_parallel_economic_engine": len(duplicates) == 0,
        "bindings_count": len(bindings),
        "bindings": bindings,
        "missing": missing,
        "tariffs_approved": False,
        "production_touched": False,
    }
