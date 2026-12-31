"""Unit tests of the guardrail mechanism, not a clean-code attestation."""
import importlib.util
from pathlib import Path

import pytest


def _load_guardrail():
    path = Path(__file__).resolve().parents[1] / "tests_guardrails/test_no_hardcode_unidades.py"
    spec = importlib.util.spec_from_file_location("bos_v1_unit_guardrail", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _put(root, path, value):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(value, encoding="utf-8")


def test_guardrail_import_is_inert(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("source traversal during collection")
    monkeypatch.setattr(Path, "rglob", fail)
    assert callable(_load_guardrail().test_no_hardcode_unidades)


def test_guardrail_preserves_detection_and_exact_scope(tmp_path):
    guard = _load_guardrail()
    for path in (
        "backend/modules/ventas/runtime.py",
        "frontend/src/ventas.ts",
        "backend/modules/tests_guardrails_like/runtime.py",
        "backend/modules/auditorias_p4/runtime.py",
    ):
        _put(tmp_path, path, 'UNIT = "130MID"')
    for path in (
        "backend/tests/test_fixture.py",
        "backend/tests_guardrails/test_fixture.py",
        "backend/auditorias_p4/backup.py",
        "frontend/src/node_modules/vendor.js",
    ):
        _put(tmp_path, path, 'UNIT = "130MID"')
    assert guard.scan_unit_literals(tmp_path) == [
        ("backend/modules/auditorias_p4/runtime.py", "130MID"),
        ("backend/modules/tests_guardrails_like/runtime.py", "130MID"),
        ("backend/modules/ventas/runtime.py", "130MID"),
        ("frontend/src/ventas.ts", "130MID"),
    ]


def test_guardrail_missing_root_fails_closed(tmp_path):
    (tmp_path / "backend").mkdir()
    with pytest.raises(FileNotFoundError, match="frontend/src"):
        _load_guardrail().scan_unit_literals(tmp_path)
