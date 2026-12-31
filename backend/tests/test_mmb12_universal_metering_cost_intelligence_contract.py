"""MMB12 contract tests — Universal Metering & Real Cost Intelligence."""
from __future__ import annotations

from decimal import Decimal
import pytest

from modules.comercial_benchmark.universal_metering import (
    ALLOWED_RESOURCE_DIMENSIONS,
    MeteringEvent,
    UniversalMeteringLedger,
)


def test_mmb12_idempotency_non_billable_metering_and_tenant_isolation():
    ledger = UniversalMeteringLedger()
    e1 = MeteringEvent(
        idempotency_key="M12-EVT-001",
        tenant_id="TENANT-A",
        empresa_id="EMP-1",
        service_code="JARVIS_ADVISOR",
        operation_code="INFERENCE_CALL",
        resource_dimension="AI_INFERENCE",
        cost_class="DIRECT",
        quantity=Decimal("10"),
        unit_cost_usd=Decimal("0.0250"),
        billable=True,
        revenue_usd=Decimal("0.6000"),
    )
    e2_non_billable = MeteringEvent(
        idempotency_key="M12-EVT-002",
        tenant_id="TENANT-A",
        empresa_id="EMP-1",
        service_code="JARVIS_ADVISOR",
        operation_code="SQL_CACHE_SYNC",
        resource_dimension="SYNC_PIPELINE",
        cost_class="INDIRECT",
        quantity=Decimal("2"),
        unit_cost_usd=Decimal("0.0500"),
        billable=False,
    )
    e3_other_tenant = MeteringEvent(
        idempotency_key="M12-EVT-001",
        tenant_id="TENANT-B",
        empresa_id="EMP-9",
        service_code="JARVIS_ADVISOR",
        operation_code="INFERENCE_CALL",
        resource_dimension="SQL_COMPUTE",
        cost_class="DIRECT",
        quantity=Decimal("100"),
        unit_cost_usd=Decimal("1.0000"),
        billable=True,
    )
    r1 = ledger.record(e1)
    r1_dup = ledger.record(e1)
    ledger.record(e2_non_billable)
    ledger.record(e3_other_tenant)

    assert r1["duplicate_prevented"] is False
    assert r1_dup["duplicate_prevented"] is True

    rep = ledger.reconcile_profitability(tenant_id="TENANT-A", empresa_id="EMP-1")
    assert rep["events_count"] == 2
    assert rep["direct_cost_usd"] == "0.2500"
    assert rep["indirect_cost_usd"] == "0.1000"
    assert rep["total_cost_usd"] == "0.3500"
    assert rep["billable_cost_usd"] == "0.2500"
    assert rep["non_billable_cost_usd"] == "0.1000"
    assert rep["gross_margin_usd"] == "0.2500"
    assert rep["reconciled"] is True
    assert rep["tariffs_approved"] is False
    assert rep["production_touched"] is False
    assert "TariffVersion" in rep["reused_canonical_components"]
    assert "FinOpsTracker" in rep["reused_canonical_components"]
    assert "RAAS_OUTCOME" in ALLOWED_RESOURCE_DIMENSIONS


def test_mmb12_fail_closed_on_missing_isolation_or_negative_cost():
    with pytest.raises(ValueError, match="METERING_TENANT_EMPRESA_ISOLATION_REQUIRED"):
        MeteringEvent(
            idempotency_key="K1",
            tenant_id="",
            empresa_id="EMP-1",
            service_code="S",
            operation_code="O",
            resource_dimension="SQL_COMPUTE",
            cost_class="DIRECT",
            quantity=Decimal("1"),
            unit_cost_usd=Decimal("1"),
        )
    with pytest.raises(ValueError, match="METERING_NEGATIVE_VALUE_FORBIDDEN"):
        MeteringEvent(
            idempotency_key="K2",
            tenant_id="T1",
            empresa_id="E1",
            service_code="S",
            operation_code="O",
            resource_dimension="STORAGE",
            cost_class="DIRECT",
            quantity=Decimal("-1"),
            unit_cost_usd=Decimal("1"),
        )
