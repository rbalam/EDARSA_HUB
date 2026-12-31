"""M8.2A — Voluntary Granular Consent Contract for Collective Intelligence.

Fail-closed domain contract (no DDL, no parallel RBAC, no raw client data).
Consent MUST be explicit, granular by category, versioned, bound to canonical SQL
identity (`usuario_id` + `unidad_negocio_pk`), and revocable at any time.
RBAC read permissions NEVER imply voluntary participation consent.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Mapping


class CollectiveConsentCategory(str, Enum):
    BENCHMARK_VENTAS_AGREGADO = "BENCHMARK_VENTAS_AGREGADO"
    BENCHMARK_PRECIOS_SECTORIAL = "BENCHMARK_PRECIOS_SECTORIAL"
    INTELIGENCIA_PROACTIVA_JARVIS = "INTELIGENCIA_PROACTIVA_JARVIS"


@dataclass(frozen=True)
class GranularConsentRecord:
    consent_id: str
    usuario_id: int
    unidad_negocio_pk: int
    policy_version: str
    granted_categories: frozenset[CollectiveConsentCategory]
    granted_at_utc: str
    expires_at_utc: str
    revoked: bool = False
    revoked_at_utc: str | None = None
    allow_raw_data_sale: bool = False
    source_authority: str = "SQL_EDARSAHUB"


def _parse_utc(raw: str | None) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def evaluate_collective_consent(
    record: GranularConsentRecord | None,
    *,
    required_category: CollectiveConsentCategory,
    expected_unidad_negocio_pk: int,
    expected_policy_version: str,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Fail-closed evaluation of granular voluntary consent for a single category."""
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    if record is None:
        return {"allowed": False, "reason": "CONSENT_ABSENT", "category": required_category.value, "production_touched": False}
    if record.source_authority != "SQL_EDARSAHUB":
        return {"allowed": False, "reason": "CONSENT_NON_CANONICAL_AUTHORITY", "category": required_category.value, "production_touched": False}
    if record.allow_raw_data_sale is not False:
        return {"allowed": False, "reason": "RAW_DATA_COMMERCIALIZATION_FORBIDDEN", "category": required_category.value, "production_touched": False}
    if record.revoked:
        return {"allowed": False, "reason": "CONSENT_REVOKED", "category": required_category.value, "production_touched": False}
    if record.usuario_id <= 0 or record.unidad_negocio_pk <= 0:
        return {"allowed": False, "reason": "CONSENT_IDENTITY_INVALID", "category": required_category.value, "production_touched": False}
    if record.unidad_negocio_pk != expected_unidad_negocio_pk:
        return {"allowed": False, "reason": "CONSENT_UNIT_SCOPE_MISMATCH", "category": required_category.value, "production_touched": False}
    if record.policy_version != expected_policy_version:
        return {"allowed": False, "reason": "CONSENT_POLICY_VERSION_MISMATCH", "category": required_category.value, "production_touched": False}

    exp_dt = _parse_utc(record.expires_at_utc)
    if exp_dt is None or exp_dt <= now:
        return {"allowed": False, "reason": "CONSENT_EXPIRED", "category": required_category.value, "production_touched": False}
    if required_category not in record.granted_categories:
        return {"allowed": False, "reason": "CONSENT_CATEGORY_NOT_GRANTED", "category": required_category.value, "production_touched": False}

    return {
        "allowed": True,
        "reason": "CONSENT_VERIFIED",
        "consent_id": record.consent_id,
        "category": required_category.value,
        "unidad_negocio_pk": record.unidad_negocio_pk,
        "policy_version": record.policy_version,
        "raw_data_sale_forbidden": True,
        "production_touched": False,
    }


def revoke_collective_consent(
    record: GranularConsentRecord,
    *,
    revoked_at_utc: str | None = None,
) -> GranularConsentRecord:
    """Return an immutable revoked copy of a consent record."""
    ts = revoked_at_utc or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return GranularConsentRecord(
        consent_id=record.consent_id,
        usuario_id=record.usuario_id,
        unidad_negocio_pk=record.unidad_negocio_pk,
        policy_version=record.policy_version,
        granted_categories=record.granted_categories,
        granted_at_utc=record.granted_at_utc,
        expires_at_utc=record.expires_at_utc,
        revoked=True,
        revoked_at_utc=ts,
        allow_raw_data_sale=False,
        source_authority=record.source_authority,
    )
