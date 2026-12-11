"""Run the existing full guardrail in the fixed V1 quality suite."""
import importlib.util
from pathlib import Path


def test_bos_v1_full_unit_guardrail():
    path = Path(__file__).resolve().parents[1] / "tests_guardrails/test_no_hardcode_unidades.py"
    spec = importlib.util.spec_from_file_location("bos_v1_full_guardrail", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.test_no_hardcode_unidades()
