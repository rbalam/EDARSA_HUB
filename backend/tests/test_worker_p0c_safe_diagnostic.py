"""Safe actionable diagnostic for the canonical prepublish rejection."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for candidate in (ROOT, ROOT / "backend"):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

from modules.worker_ingress import service


def test_prepublish_rejection_has_actionable_safe_guidance():
    result = service.build_semantic_diagnostic(
        "PREPUBLISH_CONTRACT_INVALID",
        request_payload={
            "capability": "DEVELOPMENT_MUTATION_BOUNDED",
            "bounded_context": "WORKER_CONTROL_PLANE",
            "mode": "MUTATION",
        },
    )
    assert result["error_code"] == "PREPUBLISH_CONTRACT_INVALID"
    assert result["rejected_field"] == "constraints.change_spec"
    assert "SHA-256" in result["allowed_correction"]
    assert "do not bypass" in result["allowed_correction"]
    assert result["production_touched"] is False
