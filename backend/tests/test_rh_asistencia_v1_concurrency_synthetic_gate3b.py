"""RH Asistencia G3B: deterministic contract and synthetic concurrency checks.

These tests do NOT certify live API idempotency, SQL isolation, or production
throughput. They verify actual repository contract symbols and demonstrate
both failing and successful concurrency oracles against memory-only fakes.
Real API/SQL E2E must run on an independently attested isolated lab.
No network access, credentials, SQL connections, or production mutations.
"""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from threading import Barrier, Lock
from zoneinfo import ZoneInfo

import pytest


ROOT = Path(__file__).resolve().parents[2]
RH = ROOT / "backend" / "modules" / "rh"
EXISTING_CONTRACTS = ROOT / "backend" / "tests" / "test_rh_asistencia_v1_e2e_contract.py"


def _functions(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def test_real_attendance_route_contracts_exist():
    source = (RH / "routes.py").read_text(encoding="utf-8")
    methods = _functions(RH / "routes.py")
    assert "/asistencia" in source
    assert "/asistencia/{check_id}/validar" in source
    assert {"rrhh_registrar_asistencia", "rrhh_validar_asistencia"} <= methods


def test_real_service_and_repository_contracts_exist():
    tree = ast.parse((RH / "service.py").read_text(encoding="utf-8"))
    classes = {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
    service_methods = _functions(RH / "service.py")
    repository_methods = _functions(RH / "repository.py")
    assert "RHAsistenciaService" in classes
    assert {"registrar_asistencia", "validar_asistencia"} <= service_methods
    assert {"query_registrar_asistencia", "query_validar_asistencia"} <= repository_methods


def test_preexisting_security_contract_tests_remain_present():
    tests = _functions(EXISTING_CONTRACTS)
    assert {
        "test_get_asistencia_empty_scope_fails_closed",
        "test_get_asistencia_multiempresa_multisucursal_isolation",
        "test_post_asistencia_validation_and_branch_scope",
        "test_put_validar_asistencia_positive_and_negative_rbac",
    } <= tests


class _InMemoryAttendanceOracle:
    """Test oracle, intentionally NOT the EDARSAHUB repository implementation."""

    def __init__(self):
        self._lock = Lock()
        self._records = set()
        self._validated = set()

    def insert_once(self, key):
        with self._lock:
            if key in self._records:
                return False
            self._records.add(key)
            return True

    def validate_once(self, key):
        with self._lock:
            if key not in self._records or key in self._validated:
                return False
            self._validated.add(key)
            return True


def test_double_post_model_accepts_exactly_one_logical_attendance():
    oracle = _InMemoryAttendanceOracle()
    key = ("E1", "S1", "COL-1", "SHIFT-20261209")
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(oracle.insert_once, [key] * 16))
    assert sum(answers) == 1
    assert len(oracle._records) == 1


def test_concurrent_put_model_has_one_validation_transition():
    oracle = _InMemoryAttendanceOracle()
    key = ("E1", "S1", "ATT-123")
    assert oracle.insert_once(key)
    with ThreadPoolExecutor(max_workers=8) as pool:
        answers = list(pool.map(oracle.validate_once, [key] * 16))
    assert sum(answers) == 1
    assert len(oracle._validated) == 1


def test_concurrency_negative_control_exposes_unprotected_duplicate():
    barrier = Barrier(2)
    existing = []
    def unsafe_insert(key):
        observed_empty = key not in existing
        barrier.wait(timeout=5)
        if observed_empty:
            existing.append(key)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(unsafe_insert, ["ATT-123", "ATT-123"]))
    assert existing == ["ATT-123", "ATT-123"]


@pytest.mark.parametrize(
    ("actor", "resource", "allow"),
    [
        (("E1", "S1"), ("E1", "S1"), True),
        (("E1", "S1"), ("E1", "S2"), False),
        (("E1", "S1"), ("E2", "S1"), False),
        (("E1", None), ("E1", "S1"), False),
        ((None, "S1"), ("E1", "S1"), False),
    ],
)
def test_synthetic_tenant_scope_oracle_fails_closed(actor, resource, allow):
    result = bool(all(actor)) and actor == resource
    assert result is allow


def test_overnight_shift_in_merida_keeps_operational_shift_identity():
    zone = ZoneInfo("America/Merida")
    start = datetime(2026, 12, 9, 22, 0, tzinfo=zone)
    before_midnight = datetime(2026, 12, 9, 23, 55, tzinfo=zone)
    after_midnight = datetime(2026, 12, 10, 0, 10, tzinfo=zone)
    end = datetime(2026, 12, 10, 6, 0, tzinfo=zone)
    assert start <= before_midnight < after_midnight <= end
    assert before_midnight.date() != after_midnight.date()
    assert (after_midnight - before_midnight) == timedelta(minutes=15)
    # A configured shift, not calendar midnight, determines the work period.
    assert all(start <= instant <= end for instant in (before_midnight, after_midnight))


def test_synthetic_failed_transaction_has_no_partial_validation():
    oracle = _InMemoryAttendanceOracle()
    key = ("E1", "S1", "ATT-123")
    assert oracle.insert_once(key)
    staged = set(oracle._validated)
    try:
        staged.add(key)
        raise RuntimeError("synthetic SQL failure before commit")
    except RuntimeError:
        staged = set(oracle._validated)
    assert key not in staged
    assert key not in oracle._validated
