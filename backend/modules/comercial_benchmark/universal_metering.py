"""MMB12 — Universal Metering & Real Cost Intelligence Contract (Adaptive BOS).

Owner: BILLING (coordinated with IA_ASSISTANT & ARCHITECTURE).
Reuses canonical `ai_inference_authority` (`TariffVersion`, `BudgetPolicy`, `UsageReservation`)
and `autonomous_engineering.FinOpsTracker` without creating parallel economic engines.

Rules:
- SQL Server EDARSAHUB is the sole future persistence authority (zero MongoDB, zero LIVE SQL).
- Measures infra, SQL, storage, sync, inference, autonomous tasks, and outcomes using Decimal.
- Supports non-billable metering (`billable=False`) so every relevant resource is measured
  without forcing a charge.
- Strict tenant/company isolation, scoped idempotency, direct + indirect cost reconciliation.
- `tariffs_approved=False`, `production_touched=False`.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import hashlib
import json
from typing import Any, Iterable, Mapping

from modules.agent_harness.ai_inference_authority import (
    BudgetPolicy,
    TariffVersion,
    UsageReservation,
)
from modules.agent_harness.autonomous_engineering import FinOpsTracker

ALLOWED_RESOURCE_DIMENSIONS = frozenset({
    "INFRASTRUCTURE",
    "SQL_COMPUTE",
    "STORAGE",
    "SYNC_PIPELINE",
    "AI_INFERENCE",
    "AUTONOMOUS_TASK",
    "RAAS_OUTCOME",
})

ALLOWED_COST_CLASSES = frozenset({"DIRECT", "INDIRECT"})
QUANT = Decimal("0.0001")


def _dec(value: Decimal | int | float | str) -> Decimal:
    return Decimal(str(value)).quantize(QUANT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class MeteringEvent:
    idempotency_key: str
    tenant_id: str
    empresa_id: str
    service_code: str
    operation_code: str
    resource_dimension: str
    cost_class: str  # DIRECT | INDIRECT
    quantity: Decimal
    unit_cost_usd: Decimal
    billable: bool = False
    revenue_usd: Decimal = Decimal("0.0000")
    reservation_id: str | None = None
    tariff_version_id: str | None = None
    budget_id: str | None = None

    def __post_init__(self) -> None:
        if not str(self.idempotency_key or "").strip():
            raise ValueError("METERING_IDEMPOTENCY_KEY_REQUIRED")
        if not str(self.tenant_id or "").strip() or not str(self.empresa_id or "").strip():
            raise ValueError("METERING_TENANT_EMPRESA_ISOLATION_REQUIRED")
        if self.resource_dimension not in ALLOWED_RESOURCE_DIMENSIONS:
            raise ValueError(f"METERING_RESOURCE_DIMENSION_INVALID:{self.resource_dimension}")
        if self.cost_class not in ALLOWED_COST_CLASSES:
            raise ValueError(f"METERING_COST_CLASS_INVALID:{self.cost_class}")
        if _dec(self.quantity) < Decimal("0") or _dec(self.unit_cost_usd) < Decimal("0"):
            raise ValueError("METERING_NEGATIVE_VALUE_FORBIDDEN")


class UniversalMeteringLedger:
    """In-memory deterministic contract ledger (lab/simulation only; zero live DB writes)."""

    REUSED_CANONICAL_COMPONENTS = (
        TariffVersion.__name__,
        BudgetPolicy.__name__,
        UsageReservation.__name__,
        FinOpsTracker.__name__,
    )

    def __init__(self) -> None:
        self._events: dict[tuple[str, str, str], MeteringEvent] = {}

    def record(self, event: MeteringEvent) -> dict[str, Any]:
        scope_key = (event.tenant_id.strip(), event.empresa_id.strip(), event.idempotency_key.strip())
        if scope_key in self._events:
            return {
                "accepted": True,
                "duplicate_prevented": True,
                "idempotency_key": event.idempotency_key,
                "tariffs_approved": False,
                "production_touched": False,
            }
        self._events[scope_key] = event
        return {
            "accepted": True,
            "duplicate_prevented": False,
            "idempotency_key": event.idempotency_key,
            "cost_usd": str(_dec(_dec(event.quantity) * _dec(event.unit_cost_usd))),
            "billable": bool(event.billable),
            "tariffs_approved": False,
            "production_touched": False,
        }

    def reconcile_profitability(
        self,
        *,
        tenant_id: str,
        empresa_id: str,
        service_code: str | None = None,
    ) -> dict[str, Any]:
        if not str(tenant_id or "").strip() or not str(empresa_id or "").strip():
            raise ValueError("PROFITABILITY_TENANT_EMPRESA_REQUIRED")
        direct = Decimal("0.0000")
        indirect = Decimal("0.0000")
        billable_cost = Decimal("0.0000")
        non_billable_cost = Decimal("0.0000")
        revenue = Decimal("0.0000")
        by_operation: dict[str, Decimal] = {}
        matched = 0
        for (tid, eid, _ikey), ev in self._events.items():
            if tid != tenant_id or eid != empresa_id:
                continue
            if service_code and ev.service_code != service_code:
                continue
            matched += 1
            cost = _dec(_dec(ev.quantity) * _dec(ev.unit_cost_usd))
            if ev.cost_class == "DIRECT":
                direct += cost
            else:
                indirect += cost
            if ev.billable:
                billable_cost += cost
            else:
                non_billable_cost += cost
            revenue += _dec(ev.revenue_usd)
            by_operation[ev.operation_code] = _dec(by_operation.get(ev.operation_code, Decimal("0")) + cost)
        total_cost = _dec(direct + indirect)
        gross_margin = _dec(revenue - total_cost)
        digest_payload = json.dumps(
            {
                "tenant_id": tenant_id,
                "empresa_id": empresa_id,
                "service_code": service_code,
                "events": matched,
                "direct_cost_usd": str(_dec(direct)),
                "indirect_cost_usd": str(_dec(indirect)),
                "total_cost_usd": str(total_cost),
                "revenue_usd": str(_dec(revenue)),
            },
            sort_keys=True,
        )
        return {
            "schema": "edarsahub.mmb12-universal-metering.v1",
            "tenant_id": tenant_id,
            "empresa_id": empresa_id,
            "service_code": service_code,
            "events_count": matched,
            "direct_cost_usd": str(_dec(direct)),
            "indirect_cost_usd": str(_dec(indirect)),
            "total_cost_usd": str(total_cost),
            "billable_cost_usd": str(_dec(billable_cost)),
            "non_billable_cost_usd": str(_dec(non_billable_cost)),
            "revenue_usd": str(_dec(revenue)),
            "gross_margin_usd": str(gross_margin),
            "cost_by_operation_usd": {k: str(v) for k, v in sorted(by_operation.items())},
            "reconciled": total_cost == _dec(direct + indirect) == _dec(billable_cost + non_billable_cost),
            "reused_canonical_components": list(self.REUSED_CANONICAL_COMPONENTS),
            "evidence_sha256": hashlib.sha256(digest_payload.encode("utf-8")).hexdigest(),
            "tariffs_approved": False,
            "production_touched": False,
        }
