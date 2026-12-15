"""Canonical AI Inference Authority, FinOps Accounting & Policy-Governed Routing (ML-02 / P1C–P4).

Implements the logical contract defined in AI_INFERENCE_AUTHORITY_CONTRACT.md:
- P1C: Immutable authority records with Decimal arithmetic, strict validation,
  repository protocol, fail-closed SQL default repository (absent physical migration),
  and concurrency-safe in-memory test double.
- P2: Server-side principal/tenant verification, full outbound payload classification
  (PUBLIC-only egress), immutable versioned/expiring snapshots, and direct reuse of
  core.agent_execution_gate.authorize_ai_inference_execution and
  core.ai_gateway_policy_adapter.authorize_model_route (zero duplicate selection logic).
- P3: Interchangeable policy-governed ProviderAdapter registry (openai, gemini, claude,
  local, antigravity) with pre-dispatch revalidation and zero live network calls.
- P4: Atomic FinOps usage reservations, idempotency + payload fingerprint conflict
  rejection, trusted-meter settlement, AMBIGUOUS state for timeouts/unknown usage
  with explicit reconciliation workflow, and bounded policy-revalidated fallback
  (never falling back after policy, RBAC, PII, or budget denial).

Hard invariants:
- SQL Server EDARSAHUB is the sole business authority; absent migration fails closed.
- Zero MongoDB, zero live external API calls, zero hardcoded credentials, production_touched=False.
- Never log prompts, secrets, private payloads, or raw provider responses in audit/accounting.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from enum import Enum
from typing import Any, FrozenSet, Iterable, Mapping, Protocol, runtime_checkable

from core.agent_capability_policy import (
    BudgetRequest,
    DataClassification,
    PolicyContext,
    PolicyRequest,
    RiskLevel,
)
from core.agent_execution_gate import (
    ExecutionGateDecision,
    authorize_ai_inference_execution,
)
from core.ai_gateway_policy_adapter import (
    AI_GATEWAY_PROCEDURE,
    ModelCandidate,
    ModelRouteDecision,
    ModelRouteRequest,
    PreparedModelRoute,
)


SUPPORTED_PROVIDER_ADAPTERS: FrozenSet[str] = frozenset({
    "openai",
    "gemini",
    "claude",
    "local",
    "antigravity",
})

ALLOWED_PROVIDER_STATUSES: FrozenSet[str] = frozenset({
    "ACTIVE",
    "DISABLED",
    "DEPRECATED",
    "SUSPENDED",
})

ALLOWED_BUDGET_STATUSES: FrozenSet[str] = frozenset({
    "ACTIVE",
    "SUSPENDED",
    "EXHAUSTED",
    "EXPIRED",
})

ALLOWED_CREDENTIAL_PREFIXES: tuple[str, ...] = (
    "secret://",
    "vault://",
    "sm://",
)

_RAW_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{12,}\b"),
    re.compile(r"\bghp_[0-9A-Za-z]{12,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY", re.IGNORECASE),
    re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{12,}\b", re.IGNORECASE),
    re.compile(r"(?:password|passwd|pwd|api_key|apikey|secret_key|access_token)\s*[:=]\s*\S+", re.IGNORECASE),
    re.compile(r"Driver=\{?ODBC|Server=[^;]+;.*(?:Uid|Pwd)=", re.IGNORECASE),
)

_PII_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("PII_EMAIL", re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")),
    ("PII_CURP", re.compile(r"\b[A-Z]{4}\d{6}[HM][A-Z]{5}[A-Z0-9]\d\b")),
    ("PII_RFC", re.compile(r"\b[A-Z&Ñ]{3,4}\d{6}[A-Z0-9]{3}\b")),
    ("PII_CARD_NUMBER", re.compile(r"\b(?:\d[ \-]?){13,16}\b")),
    ("PII_PHONE", re.compile(r"(?:\+?52[\s\-]?)?(?:\(?\d{2,3}\)?[\s\-]?\d{3,4}[\s\-]?\d{4})\b")),
    ("PII_HR_KEYWORD", re.compile(r"\b(?:nomina|salario|sueldo|empleado_id|nss|curp|rfc|expediente_rh)\b", re.IGNORECASE)),
)

_FINANCIAL_PRIVATE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "FINANCIAL_PRIVATE_MARKER",
        re.compile(
            r"\b(?:cuadre_z|ventas_total|cuenta_bancaria|clabe|saldo_bancario|"
            r"poliza_contable|facturacion_interna|costo_unitario|margen_neto|utilidad_neta)\b",
            re.IGNORECASE,
        ),
    ),
)

_INTERNAL_RBAC_SQL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "RBAC_INTERNAL_LEAK",
        re.compile(
            r"\b(?:RBAC_SQL|UsuarioID|RolID|PermisoCodigo|permission_codes|"
            r"_sql_usuario_id|HRLectura|IA_ASSISTANT_VER|SUPERADMIN)\b",
        ),
    ),
    (
        "SQL_ROW_OR_SCHEMA_LEAK",
        re.compile(
            r"(?:\bdbo\.[A-Za-z_][A-Za-z0-9_]*|\bSELECT\s+.+\s+FROM\b|\bINSERT\s+INTO\b|"
            r"\bUPDATE\s+\S+\s+SET\b|\bDELETE\s+FROM\b|\bEDARSAHUB\b|\bServidorID\b|"
            r"\bUnidadNegocioID\b|\bunidad_negocio_pk\b|\bEmpresaID\b|\bSucursalCodigo\b)",
            re.IGNORECASE,
        ),
    ),
    (
        "REAL_TENANT_MARKER",
        re.compile(r"\b(?:130MID|130QRO|CIENFUEGOS|ESTELAR|ORIGEN|CHAPUR)\b", re.IGNORECASE),
    ),
)

_UNKNOWN_CONTENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\[(?:UNKNOWN|UNCLASSIFIED)\]", re.IGNORECASE),
    re.compile(r"\bbinary://", re.IGNORECASE),
)

_FORBIDDEN_AUDIT_KEYS: FrozenSet[str] = frozenset({
    "prompt",
    "user_prompt",
    "system_instructions",
    "context_text",
    "attachments",
    "tool_results",
    "conversation_history",
    "raw_response",
    "output_text",
    "response_text",
    "api_key",
    "apikey",
    "secret",
    "secret_key",
    "token",
    "access_token",
    "password",
    "passwd",
    "pwd",
    "authorization",
    "credential",
    "credentials",
})

_USD_QUANT = Decimal("0.000001")
_ZERO = Decimal("0")
_ONE = Decimal("1")
_THOUSAND = Decimal("1000")


# ---------------------------------------------------------------------------
# Domain Exceptions (fail-closed)
# ---------------------------------------------------------------------------


class InferenceAuthorityError(ValueError):
    """Base fail-closed error for the AI Inference Authority subsystem."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


class AuthorityValidationError(InferenceAuthorityError):
    """Raised when an authority record or input violates strict validation."""


class AuthorityUnavailableError(InferenceAuthorityError):
    """Raised when the canonical SQL inference authority is unavailable or unmigrated."""


class TariffOverlapError(AuthorityValidationError):
    """Raised when two tariff versions for the same model revision overlap."""


class TariffGapError(AuthorityValidationError):
    """Raised when no tariff version covers the requested instant."""


class IdempotencyConflictError(InferenceAuthorityError):
    """Raised when an idempotency key is replayed with a conflicting payload fingerprint."""


class BudgetExceededError(InferenceAuthorityError):
    """Raised when atomic reservation exceeds any applicable budget policy."""


class ReservationStateError(InferenceAuthorityError):
    """Raised on an invalid usage reservation state transition or settlement mismatch."""


class RevalidationError(InferenceAuthorityError):
    """Raised when pre-transport revalidation detects binding or validity mismatch."""


# ---------------------------------------------------------------------------
# Strict Validation Helpers
# ---------------------------------------------------------------------------


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _require_non_empty_str(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AuthorityValidationError(f"{field_name.upper()}_REQUIRED")
    return value.strip()


def _require_utc_datetime(value: Any, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise AuthorityValidationError(f"{field_name.upper()}_TZ_AWARE_UTC_REQUIRED")
    return value.astimezone(timezone.utc)


def _require_decimal(
    value: Any,
    field_name: str,
    *,
    allow_zero: bool = True,
) -> Decimal:
    if isinstance(value, bool):
        raise AuthorityValidationError(f"{field_name.upper()}_NON_NUMERIC_BOOL")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise AuthorityValidationError(f"{field_name.upper()}_NONFINITE")
        dec = Decimal(str(value))
    elif isinstance(value, str):
        try:
            dec = Decimal(value.strip())
        except InvalidOperation as exc:
            raise AuthorityValidationError(f"{field_name.upper()}_INVALID_DECIMAL") from exc
    else:
        raise AuthorityValidationError(f"{field_name.upper()}_DECIMAL_REQUIRED")

    if not dec.is_finite():
        raise AuthorityValidationError(f"{field_name.upper()}_NONFINITE")
    if dec < _ZERO:
        raise AuthorityValidationError(f"{field_name.upper()}_NEGATIVE_FORBIDDEN")
    if not allow_zero and dec == _ZERO:
        raise AuthorityValidationError(f"{field_name.upper()}_MUST_BE_POSITIVE")
    return dec


def _require_int(value: Any, field_name: str, *, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise AuthorityValidationError(f"{field_name.upper()}_INVALID_INT")
    return value


def _decimal_to_safe_gateway_float(value: Decimal, field_name: str) -> float:
    dec = _require_decimal(value, field_name, allow_zero=True)
    # Round upward at 6 decimals so float conversion never underestimates cost
    quantized = dec.quantize(_USD_QUANT, rounding=ROUND_CEILING)
    result = float(quantized)
    if not math.isfinite(result) or result < 0.0:
        raise AuthorityValidationError(f"{field_name.upper()}_FLOAT_CONVERSION_INVALID")
    return result


def _validate_credential_ref(credential_ref: str) -> str:
    cleaned = _require_non_empty_str(credential_ref, "credential_ref")
    if not any(cleaned.startswith(prefix) for prefix in ALLOWED_CREDENTIAL_PREFIXES):
        raise AuthorityValidationError("CREDENTIAL_REF_MUST_USE_SECRET_MANAGER")
    for pattern in _RAW_SECRET_PATTERNS:
        if pattern.search(cleaned):
            raise AuthorityValidationError("RAW_CREDENTIAL_IN_CATALOG_FORBIDDEN")
    return cleaned


def _sanitize_provider_request_id(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = re.sub(r"[^A-Za-z0-9._:\-]", "", str(raw).strip())[:96]
    return cleaned or None


def _interval_overlaps(
    start_a: datetime,
    end_a: datetime | None,
    start_b: datetime,
    end_b: datetime | None,
) -> bool:
    """Half-open interval [start, end) overlap check (None means unbounded)."""
    a_before_b_end = True if end_b is None else start_a < end_b
    b_before_a_end = True if end_a is None else start_b < end_a
    return a_before_b_end and b_before_a_end


# ---------------------------------------------------------------------------
# Immutable Logical Authority Dataclasses (P1C)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CurrencyRateRecord:
    currency: str
    usd_per_unit: Decimal
    effective_from_utc: datetime
    effective_to_utc: datetime | None
    rate_source: str
    rate_date: str
    approved_by: str

    def __post_init__(self) -> None:
        cur = _require_non_empty_str(self.currency, "currency").upper()
        if len(cur) != 3 or not cur.isalpha():
            raise AuthorityValidationError("CURRENCY_ISO_CODE_INVALID")
        object.__setattr__(self, "currency", cur)

        rate = _require_decimal(self.usd_per_unit, "usd_per_unit", allow_zero=False)
        if cur == "USD" and rate != _ONE:
            raise AuthorityValidationError("USD_RATE_MUST_BE_ONE")
        object.__setattr__(self, "usd_per_unit", rate)

        start = _require_utc_datetime(self.effective_from_utc, "effective_from_utc")
        object.__setattr__(self, "effective_from_utc", start)
        if self.effective_to_utc is not None:
            end = _require_utc_datetime(self.effective_to_utc, "effective_to_utc")
            if end <= start:
                raise AuthorityValidationError("CURRENCY_RATE_WINDOW_INVALID")
            object.__setattr__(self, "effective_to_utc", end)

        object.__setattr__(self, "rate_source", _require_non_empty_str(self.rate_source, "rate_source"))
        object.__setattr__(self, "rate_date", _require_non_empty_str(self.rate_date, "rate_date"))
        object.__setattr__(self, "approved_by", _require_non_empty_str(self.approved_by, "approved_by"))

    def is_effective_at(self, now_utc: datetime) -> bool:
        now = _require_utc_datetime(now_utc, "now_utc")
        if now < self.effective_from_utc:
            return False
        if self.effective_to_utc is not None and now >= self.effective_to_utc:
            return False
        return True


@dataclass(frozen=True)
class ProviderRecord:
    provider_id: str
    display_name: str
    status: str
    allowed_adapter: str
    credential_ref: str
    egress_region: str
    egress_policy: str
    effective_from_utc: datetime
    effective_to_utc: datetime | None = None
    supplier_master_id: str | None = None

    def __post_init__(self) -> None:
        pid = _require_non_empty_str(self.provider_id, "provider_id").lower()
        object.__setattr__(self, "provider_id", pid)
        object.__setattr__(self, "display_name", _require_non_empty_str(self.display_name, "display_name"))

        status = _require_non_empty_str(self.status, "status").upper()
        if status not in ALLOWED_PROVIDER_STATUSES:
            raise AuthorityValidationError(f"PROVIDER_STATUS_UNSUPPORTED:{status}")
        object.__setattr__(self, "status", status)

        adapter = _require_non_empty_str(self.allowed_adapter, "allowed_adapter").lower()
        if adapter not in SUPPORTED_PROVIDER_ADAPTERS:
            raise AuthorityValidationError(f"PROVIDER_ADAPTER_UNSUPPORTED:{adapter}")
        object.__setattr__(self, "allowed_adapter", adapter)

        object.__setattr__(self, "credential_ref", _validate_credential_ref(self.credential_ref))
        object.__setattr__(self, "egress_region", _require_non_empty_str(self.egress_region, "egress_region"))

        ep = _require_non_empty_str(self.egress_policy, "egress_policy").upper()
        if ep not in {"PUBLIC_ONLY", "LOCAL_ONLY"}:
            raise AuthorityValidationError(f"PROVIDER_EGRESS_POLICY_UNSUPPORTED:{ep}")
        object.__setattr__(self, "egress_policy", ep)

        start = _require_utc_datetime(self.effective_from_utc, "effective_from_utc")
        object.__setattr__(self, "effective_from_utc", start)
        if self.effective_to_utc is not None:
            end = _require_utc_datetime(self.effective_to_utc, "effective_to_utc")
            if end <= start:
                raise AuthorityValidationError("PROVIDER_WINDOW_INVALID")
            object.__setattr__(self, "effective_to_utc", end)

    def is_active_at(self, now_utc: datetime) -> bool:
        now = _require_utc_datetime(now_utc, "now_utc")
        if self.status != "ACTIVE":
            return False
        if now < self.effective_from_utc:
            return False
        if self.effective_to_utc is not None and now >= self.effective_to_utc:
            return False
        return True


@dataclass(frozen=True)
class ModelRecord:
    provider_id: str
    model_id: str
    revision: str
    capabilities: FrozenSet[str]
    allowed_data_classifications: FrozenSet[DataClassification]
    max_risk: RiskLevel
    max_input_tokens: int
    max_output_tokens: int
    effective_from_utc: datetime
    effective_to_utc: datetime | None = None
    enabled: bool = True

    def __post_init__(self) -> None:
        pid = _require_non_empty_str(self.provider_id, "provider_id").lower()
        mid = _require_non_empty_str(self.model_id, "model_id")
        rev = _require_non_empty_str(self.revision, "revision")
        if "latest" in mid.lower() or "latest" in rev.lower():
            raise AuthorityValidationError("IMPLICIT_LATEST_MODEL_FORBIDDEN")
        object.__setattr__(self, "provider_id", pid)
        object.__setattr__(self, "model_id", mid)
        object.__setattr__(self, "revision", rev)

        caps = frozenset(_require_non_empty_str(c, "capability").upper() for c in self.capabilities)
        if not caps:
            raise AuthorityValidationError("MODEL_CAPABILITIES_REQUIRED")
        object.__setattr__(self, "capabilities", caps)

        classes = frozenset(self.allowed_data_classifications)
        if not classes or not all(isinstance(c, DataClassification) for c in classes):
            raise AuthorityValidationError("MODEL_DATA_CLASSIFICATIONS_INVALID")
        object.__setattr__(self, "allowed_data_classifications", classes)

        if not isinstance(self.max_risk, RiskLevel):
            raise AuthorityValidationError("MODEL_MAX_RISK_INVALID")

        _require_int(self.max_input_tokens, "max_input_tokens", minimum=1)
        _require_int(self.max_output_tokens, "max_output_tokens", minimum=1)
        if type(self.enabled) is not bool:
            raise AuthorityValidationError("MODEL_ENABLED_BOOL_REQUIRED")

        start = _require_utc_datetime(self.effective_from_utc, "effective_from_utc")
        object.__setattr__(self, "effective_from_utc", start)
        if self.effective_to_utc is not None:
            end = _require_utc_datetime(self.effective_to_utc, "effective_to_utc")
            if end <= start:
                raise AuthorityValidationError("MODEL_WINDOW_INVALID")
            object.__setattr__(self, "effective_to_utc", end)

    def is_active_at(self, now_utc: datetime) -> bool:
        now = _require_utc_datetime(now_utc, "now_utc")
        if not self.enabled:
            return False
        if now < self.effective_from_utc:
            return False
        if self.effective_to_utc is not None and now >= self.effective_to_utc:
            return False
        return True


@dataclass(frozen=True)
class TariffVersion:
    tariff_id: str
    version: str
    provider_id: str
    model_id: str
    revision: str
    currency: str
    unit_tokens: int
    input_price_per_unit: Decimal
    output_price_per_unit: Decimal
    effective_from_utc: datetime
    approval_ref: str
    currency_rate_provenance: CurrencyRateRecord
    effective_to_utc: datetime | None = None
    cache_read_price_per_unit: Decimal | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "tariff_id", _require_non_empty_str(self.tariff_id, "tariff_id"))
        object.__setattr__(self, "version", _require_non_empty_str(self.version, "version"))
        object.__setattr__(self, "provider_id", _require_non_empty_str(self.provider_id, "provider_id").lower())
        object.__setattr__(self, "model_id", _require_non_empty_str(self.model_id, "model_id"))
        object.__setattr__(self, "revision", _require_non_empty_str(self.revision, "revision"))

        cur = _require_non_empty_str(self.currency, "currency").upper()
        if len(cur) != 3 or not cur.isalpha():
            raise AuthorityValidationError("TARIFF_CURRENCY_INVALID")
        object.__setattr__(self, "currency", cur)

        _require_int(self.unit_tokens, "unit_tokens", minimum=1)
        object.__setattr__(
            self,
            "input_price_per_unit",
            _require_decimal(self.input_price_per_unit, "input_price_per_unit", allow_zero=True),
        )
        object.__setattr__(
            self,
            "output_price_per_unit",
            _require_decimal(self.output_price_per_unit, "output_price_per_unit", allow_zero=True),
        )
        if self.cache_read_price_per_unit is not None:
            object.__setattr__(
                self,
                "cache_read_price_per_unit",
                _require_decimal(self.cache_read_price_per_unit, "cache_read_price_per_unit", allow_zero=True),
            )

        start = _require_utc_datetime(self.effective_from_utc, "effective_from_utc")
        object.__setattr__(self, "effective_from_utc", start)
        if self.effective_to_utc is not None:
            end = _require_utc_datetime(self.effective_to_utc, "effective_to_utc")
            if end <= start:
                raise AuthorityValidationError("TARIFF_WINDOW_INVALID")
            object.__setattr__(self, "effective_to_utc", end)

        object.__setattr__(self, "approval_ref", _require_non_empty_str(self.approval_ref, "approval_ref"))

        if not isinstance(self.currency_rate_provenance, CurrencyRateRecord):
            raise AuthorityValidationError("TARIFF_CURRENCY_RATE_PROVENANCE_REQUIRED")
        if self.currency_rate_provenance.currency != cur:
            raise AuthorityValidationError("TARIFF_CURRENCY_RATE_MISMATCH")

    def is_effective_at(self, now_utc: datetime) -> bool:
        now = _require_utc_datetime(now_utc, "now_utc")
        if now < self.effective_from_utc:
            return False
        if self.effective_to_utc is not None and now >= self.effective_to_utc:
            return False
        return True

    def usd_prices_per_1k(self, now_utc: datetime) -> tuple[Decimal, Decimal]:
        """Convert tariff prices to USD per 1k tokens using verified rate provenance."""
        if not self.currency_rate_provenance.is_effective_at(now_utc):
            raise AuthorityValidationError("CURRENCY_RATE_STALE_OR_NOT_EFFECTIVE")
        scale = _THOUSAND / Decimal(self.unit_tokens)
        rate = self.currency_rate_provenance.usd_per_unit
        in_usd = (self.input_price_per_unit * scale * rate).quantize(_USD_QUANT, rounding=ROUND_CEILING)
        out_usd = (self.output_price_per_unit * scale * rate).quantize(_USD_QUANT, rounding=ROUND_CEILING)
        return in_usd, out_usd

    def estimate_cost_usd(
        self,
        input_tokens: int,
        output_tokens: int,
        *,
        now_utc: datetime,
    ) -> Decimal:
        in_tok = _require_int(input_tokens, "input_tokens", minimum=0)
        out_tok = _require_int(output_tokens, "output_tokens", minimum=0)
        if not self.currency_rate_provenance.is_effective_at(now_utc):
            raise AuthorityValidationError("CURRENCY_RATE_STALE_OR_NOT_EFFECTIVE")
        unit = Decimal(self.unit_tokens)
        rate = self.currency_rate_provenance.usd_per_unit
        raw_cost = (
            (Decimal(in_tok) / unit) * self.input_price_per_unit
            + (Decimal(out_tok) / unit) * self.output_price_per_unit
        ) * rate
        return raw_cost.quantize(_USD_QUANT, rounding=ROUND_CEILING)


def validate_tariff_windows(tariffs: Iterable[TariffVersion]) -> None:
    """Reject overlapping effective intervals for any (provider_id, model_id, revision)."""
    grouped: dict[tuple[str, str, str], list[TariffVersion]] = {}
    for tariff in tariffs:
        if not isinstance(tariff, TariffVersion):
            raise AuthorityValidationError("TARIFF_RECORD_INVALID")
        key = (tariff.provider_id, tariff.model_id, tariff.revision)
        grouped.setdefault(key, []).append(tariff)

    for key, items in grouped.items():
        ordered = sorted(items, key=lambda item: item.effective_from_utc)
        for idx in range(len(ordered)):
            for jdx in range(idx + 1, len(ordered)):
                if _interval_overlaps(
                    ordered[idx].effective_from_utc,
                    ordered[idx].effective_to_utc,
                    ordered[jdx].effective_from_utc,
                    ordered[jdx].effective_to_utc,
                ):
                    raise TariffOverlapError(
                        "TARIFF_WINDOW_OVERLAP",
                        f"{key[0]}/{key[1]}@{key[2]}: {ordered[idx].tariff_id} overlaps {ordered[jdx].tariff_id}",
                    )


def resolve_effective_tariff(
    tariffs: Iterable[TariffVersion],
    *,
    provider_id: str,
    model_id: str,
    revision: str,
    now_utc: datetime,
) -> TariffVersion:
    """Resolve the unique effective tariff at now_utc; reject overlaps and gaps."""
    tariff_list = tuple(tariffs)
    validate_tariff_windows(tariff_list)
    pid = provider_id.strip().lower()
    matches = [
        t
        for t in tariff_list
        if t.provider_id == pid
        and t.model_id == model_id
        and t.revision == revision
        and t.is_effective_at(now_utc)
    ]
    if not matches:
        raise TariffGapError("TARIFF_GAP_NO_EFFECTIVE_VERSION", f"{pid}/{model_id}@{revision}")
    if len(matches) > 1:
        raise TariffOverlapError("TARIFF_WINDOW_OVERLAP", f"{pid}/{model_id}@{revision}")
    return matches[0]


@dataclass(frozen=True)
class InferenceGrant:
    grant_id: str
    usuario_id: str
    role_code: str
    empresa_id: str
    unidad_negocio_pk: str
    capabilities: FrozenSet[str]
    allowed_providers: FrozenSet[str]
    allowed_models: FrozenSet[str]
    allowed_model_capabilities: FrozenSet[str]
    max_risk: RiskLevel
    effective_from_utc: datetime
    approval_ref: str
    effective_to_utc: datetime | None = None
    servidor_id: str | None = None
    max_data_classification: DataClassification = DataClassification.PUBLIC
    revoked: bool = False
    revoked_at_utc: datetime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "grant_id", _require_non_empty_str(self.grant_id, "grant_id"))
        object.__setattr__(self, "usuario_id", _require_non_empty_str(self.usuario_id, "usuario_id"))
        object.__setattr__(self, "role_code", _require_non_empty_str(self.role_code, "role_code").upper())
        object.__setattr__(self, "empresa_id", _require_non_empty_str(self.empresa_id, "empresa_id"))
        object.__setattr__(
            self,
            "unidad_negocio_pk",
            _require_non_empty_str(self.unidad_negocio_pk, "unidad_negocio_pk"),
        )
        if self.servidor_id is not None:
            object.__setattr__(self, "servidor_id", _require_non_empty_str(self.servidor_id, "servidor_id"))

        caps = frozenset(_require_non_empty_str(c, "capability").upper() for c in self.capabilities)
        object.__setattr__(self, "capabilities", caps)

        providers = frozenset(_require_non_empty_str(p, "allowed_provider").lower() for p in self.allowed_providers)
        object.__setattr__(self, "allowed_providers", providers)

        models = frozenset(_require_non_empty_str(m, "allowed_model") for m in self.allowed_models)
        object.__setattr__(self, "allowed_models", models)

        mcaps = frozenset(_require_non_empty_str(c, "allowed_model_capability").upper() for c in self.allowed_model_capabilities)
        object.__setattr__(self, "allowed_model_capabilities", mcaps)

        if not isinstance(self.max_risk, RiskLevel):
            raise AuthorityValidationError("GRANT_MAX_RISK_INVALID")
        if not isinstance(self.max_data_classification, DataClassification):
            raise AuthorityValidationError("GRANT_MAX_DATA_CLASSIFICATION_INVALID")

        start = _require_utc_datetime(self.effective_from_utc, "effective_from_utc")
        object.__setattr__(self, "effective_from_utc", start)
        if self.effective_to_utc is not None:
            end = _require_utc_datetime(self.effective_to_utc, "effective_to_utc")
            if end <= start:
                raise AuthorityValidationError("GRANT_WINDOW_INVALID")
            object.__setattr__(self, "effective_to_utc", end)

        object.__setattr__(self, "approval_ref", _require_non_empty_str(self.approval_ref, "approval_ref"))
        if type(self.revoked) is not bool:
            raise AuthorityValidationError("GRANT_REVOKED_BOOL_REQUIRED")
        if self.revoked_at_utc is not None:
            object.__setattr__(self, "revoked_at_utc", _require_utc_datetime(self.revoked_at_utc, "revoked_at_utc"))

    def evaluate_validity(self, now_utc: datetime) -> tuple[bool, tuple[str, ...]]:
        now = _require_utc_datetime(now_utc, "now_utc")
        reasons: list[str] = []
        if self.revoked or (self.revoked_at_utc is not None and now >= self.revoked_at_utc):
            reasons.append("GRANT_REVOKED")
        if now < self.effective_from_utc:
            reasons.append("GRANT_NOT_YET_EFFECTIVE")
        if self.effective_to_utc is not None and now >= self.effective_to_utc:
            reasons.append("GRANT_EXPIRED")
        if "AI_INFERENCE" not in self.capabilities:
            reasons.append("GRANT_AI_INFERENCE_MISSING")
        if not self.allowed_providers:
            reasons.append("GRANT_PROVIDER_SCOPE_EMPTY")
        if not self.allowed_models:
            reasons.append("GRANT_MODEL_SCOPE_EMPTY")
        return (not reasons, tuple(reasons))

    def to_gateway_scopes(self) -> FrozenSet[str]:
        scopes: set[str] = set()
        for p in self.allowed_providers:
            scopes.add(f"ai:provider:{p}")
        for m in self.allowed_models:
            if "/" in m:
                provider_part, model_part = m.split("/", 1)
                scopes.add(f"ai:model:{provider_part.lower()}/{model_part}")
        return frozenset(scopes)


@dataclass(frozen=True)
class BudgetPolicy:
    budget_id: str
    version: str
    owner_id: str
    empresa_id: str
    unidad_negocio_pk: str
    period_code: str
    period_start_utc: datetime
    period_end_utc: datetime
    currency: str
    limit_amount: Decimal
    max_request_cost_usd: Decimal
    approval_ref: str
    currency_rate_provenance: CurrencyRateRecord
    usuario_id: str | None = None
    capability: str = "AI_INFERENCE"
    timezone_name: str = "America/Mexico_City"
    spent_amount: Decimal = _ZERO
    reserved_amount: Decimal = _ZERO
    max_external_calls: int = 1
    status: str = "ACTIVE"

    def __post_init__(self) -> None:
        object.__setattr__(self, "budget_id", _require_non_empty_str(self.budget_id, "budget_id"))
        object.__setattr__(self, "version", _require_non_empty_str(self.version, "version"))
        object.__setattr__(self, "owner_id", _require_non_empty_str(self.owner_id, "owner_id"))
        object.__setattr__(self, "empresa_id", _require_non_empty_str(self.empresa_id, "empresa_id"))
        object.__setattr__(
            self,
            "unidad_negocio_pk",
            _require_non_empty_str(self.unidad_negocio_pk, "unidad_negocio_pk"),
        )
        if self.usuario_id is not None:
            object.__setattr__(self, "usuario_id", _require_non_empty_str(self.usuario_id, "usuario_id"))
        object.__setattr__(self, "capability", _require_non_empty_str(self.capability, "capability").upper())
        object.__setattr__(self, "period_code", _require_non_empty_str(self.period_code, "period_code"))
        object.__setattr__(self, "timezone_name", _require_non_empty_str(self.timezone_name, "timezone_name"))

        start = _require_utc_datetime(self.period_start_utc, "period_start_utc")
        end = _require_utc_datetime(self.period_end_utc, "period_end_utc")
        if end <= start:
            raise AuthorityValidationError("BUDGET_PERIOD_INVALID")
        object.__setattr__(self, "period_start_utc", start)
        object.__setattr__(self, "period_end_utc", end)

        cur = _require_non_empty_str(self.currency, "currency").upper()
        if len(cur) != 3 or not cur.isalpha():
            raise AuthorityValidationError("BUDGET_CURRENCY_INVALID")
        object.__setattr__(self, "currency", cur)

        object.__setattr__(self, "limit_amount", _require_decimal(self.limit_amount, "limit_amount", allow_zero=True))
        object.__setattr__(self, "spent_amount", _require_decimal(self.spent_amount, "spent_amount", allow_zero=True))
        object.__setattr__(
            self,
            "reserved_amount",
            _require_decimal(self.reserved_amount, "reserved_amount", allow_zero=True),
        )
        object.__setattr__(
            self,
            "max_request_cost_usd",
            _require_decimal(self.max_request_cost_usd, "max_request_cost_usd", allow_zero=True),
        )
        _require_int(self.max_external_calls, "max_external_calls", minimum=1)

        status = _require_non_empty_str(self.status, "status").upper()
        if status not in ALLOWED_BUDGET_STATUSES:
            raise AuthorityValidationError(f"BUDGET_STATUS_UNSUPPORTED:{status}")
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "approval_ref", _require_non_empty_str(self.approval_ref, "approval_ref"))

        if not isinstance(self.currency_rate_provenance, CurrencyRateRecord):
            raise AuthorityValidationError("BUDGET_CURRENCY_RATE_PROVENANCE_REQUIRED")
        if self.currency_rate_provenance.currency != cur:
            raise AuthorityValidationError("BUDGET_CURRENCY_RATE_MISMATCH")

    def is_effective_at(self, now_utc: datetime) -> bool:
        now = _require_utc_datetime(now_utc, "now_utc")
        return self.status == "ACTIVE" and self.period_start_utc <= now < self.period_end_utc

    def remaining_amount_local(self) -> Decimal:
        rem = self.limit_amount - self.spent_amount - self.reserved_amount
        return rem if rem > _ZERO else _ZERO

    def remaining_amount_usd(self, now_utc: datetime) -> Decimal:
        if not self.currency_rate_provenance.is_effective_at(now_utc):
            raise AuthorityValidationError("BUDGET_CURRENCY_RATE_STALE")
        rem_local = self.remaining_amount_local()
        usd = (rem_local * self.currency_rate_provenance.usd_per_unit).quantize(_USD_QUANT)
        return usd if usd > _ZERO else _ZERO

    def usd_to_local_amount(self, usd_amount: Decimal, now_utc: datetime) -> Decimal:
        amount = _require_decimal(usd_amount, "usd_amount", allow_zero=True)
        if not self.currency_rate_provenance.is_effective_at(now_utc):
            raise AuthorityValidationError("BUDGET_CURRENCY_RATE_STALE")
        if self.currency == "USD":
            return amount.quantize(_USD_QUANT, rounding=ROUND_CEILING)
        return (amount / self.currency_rate_provenance.usd_per_unit).quantize(_USD_QUANT, rounding=ROUND_CEILING)


@dataclass(frozen=True)
class AuthoritySnapshot:
    snapshot_id: str
    policy_revision: str
    created_at_utc: datetime
    expires_at_utc: datetime
    usuario_id: str
    empresa_id: str
    unidad_negocio_pk: str
    providers: tuple[ProviderRecord, ...]
    models: tuple[ModelRecord, ...]
    tariffs: tuple[TariffVersion, ...]
    grants: tuple[InferenceGrant, ...]
    budgets: tuple[BudgetPolicy, ...]
    servidor_id: str | None = None
    snapshot_sha256: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "snapshot_id", _require_non_empty_str(self.snapshot_id, "snapshot_id"))
        object.__setattr__(self, "policy_revision", _require_non_empty_str(self.policy_revision, "policy_revision"))
        created = _require_utc_datetime(self.created_at_utc, "created_at_utc")
        expires = _require_utc_datetime(self.expires_at_utc, "expires_at_utc")
        if expires <= created:
            raise AuthorityValidationError("SNAPSHOT_EXPIRY_INVALID")
        object.__setattr__(self, "created_at_utc", created)
        object.__setattr__(self, "expires_at_utc", expires)

        uid = _require_non_empty_str(self.usuario_id, "usuario_id")
        eid = _require_non_empty_str(self.empresa_id, "empresa_id")
        upk = _require_non_empty_str(self.unidad_negocio_pk, "unidad_negocio_pk")
        object.__setattr__(self, "usuario_id", uid)
        object.__setattr__(self, "empresa_id", eid)
        object.__setattr__(self, "unidad_negocio_pk", upk)
        if self.servidor_id is not None:
            object.__setattr__(self, "servidor_id", _require_non_empty_str(self.servidor_id, "servidor_id"))

        # Strict tenant & principal homogeneity — reject mixed-tenant snapshots fail-closed
        for g in self.grants:
            if not isinstance(g, InferenceGrant):
                raise AuthorityValidationError("SNAPSHOT_GRANT_INVALID")
            if g.usuario_id != uid or g.empresa_id != eid or g.unidad_negocio_pk != upk:
                raise AuthorityValidationError("SNAPSHOT_MIXED_TENANT_OR_PRINCIPAL_FORBIDDEN")
            if self.servidor_id is not None and g.servidor_id is not None and g.servidor_id != self.servidor_id:
                raise AuthorityValidationError("SNAPSHOT_MIXED_SERVER_FORBIDDEN")

        for b in self.budgets:
            if not isinstance(b, BudgetPolicy):
                raise AuthorityValidationError("SNAPSHOT_BUDGET_INVALID")
            if b.empresa_id != eid or b.unidad_negocio_pk != upk:
                raise AuthorityValidationError("SNAPSHOT_MIXED_TENANT_BUDGET_FORBIDDEN")
            if b.usuario_id is not None and b.usuario_id != uid:
                raise AuthorityValidationError("SNAPSHOT_MIXED_PRINCIPAL_BUDGET_FORBIDDEN")

        validate_tariff_windows(self.tariffs)

        digest = self._compute_digest()
        if self.snapshot_sha256:
            if self.snapshot_sha256 != digest:
                raise AuthorityValidationError("SNAPSHOT_DIGEST_MISMATCH")
        else:
            object.__setattr__(self, "snapshot_sha256", digest)

    def _compute_digest(self) -> str:
        material = {
            "snapshot_id": self.snapshot_id,
            "policy_revision": self.policy_revision,
            "created_at_utc": self.created_at_utc.isoformat(),
            "expires_at_utc": self.expires_at_utc.isoformat(),
            "usuario_id": self.usuario_id,
            "empresa_id": self.empresa_id,
            "unidad_negocio_pk": self.unidad_negocio_pk,
            "servidor_id": self.servidor_id,
            "providers": [p.provider_id for p in self.providers],
            "models": [f"{m.provider_id}/{m.model_id}@{m.revision}" for m in self.models],
            "tariffs": [f"{t.tariff_id}:{t.version}" for t in self.tariffs],
            "grants": [g.grant_id for g in self.grants],
            "budgets": [f"{b.budget_id}:{b.version}" for b in self.budgets],
        }
        return hashlib.sha256(
            json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def is_expired(self, now_utc: datetime) -> bool:
        return _require_utc_datetime(now_utc, "now_utc") >= self.expires_at_utc


class ReservationState(str, Enum):
    RESERVED = "RESERVED"
    DISPATCHED = "DISPATCHED"
    SETTLED = "SETTLED"
    RELEASED = "RELEASED"
    AMBIGUOUS = "AMBIGUOUS"
    EXPIRED = "EXPIRED"


@dataclass(frozen=True)
class UsageReservation:
    reservation_id: str
    correlation_id: str
    idempotency_key: str
    payload_fingerprint: str
    usuario_id: str
    empresa_id: str
    unidad_negocio_pk: str
    policy_revision: str
    snapshot_id: str
    provider_id: str
    model_id: str
    model_revision: str
    tariff_id: str
    tariff_version: str
    budget_ids: tuple[str, ...]
    estimated_input_tokens: int
    estimated_output_tokens: int
    reserved_cost_usd: Decimal
    currency: str
    state: ReservationState
    created_at_utc: datetime
    expires_at_utc: datetime
    dispatched_at_utc: datetime | None = None
    settled_at_utc: datetime | None = None
    actual_input_tokens: int | None = None
    actual_output_tokens: int | None = None
    actual_cost_usd: Decimal | None = None
    usage_known: bool = False
    provider_request_id: str | None = None
    outcome: str | None = None
    reconciliation_ref: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "reservation_id", _require_non_empty_str(self.reservation_id, "reservation_id"))
        object.__setattr__(self, "correlation_id", _require_non_empty_str(self.correlation_id, "correlation_id"))
        object.__setattr__(self, "idempotency_key", _require_non_empty_str(self.idempotency_key, "idempotency_key"))
        object.__setattr__(
            self,
            "payload_fingerprint",
            _require_non_empty_str(self.payload_fingerprint, "payload_fingerprint"),
        )
        object.__setattr__(self, "reserved_cost_usd", _require_decimal(self.reserved_cost_usd, "reserved_cost_usd"))
        if self.actual_cost_usd is not None:
            object.__setattr__(self, "actual_cost_usd", _require_decimal(self.actual_cost_usd, "actual_cost_usd"))
        if not isinstance(self.state, ReservationState):
            raise AuthorityValidationError("RESERVATION_STATE_INVALID")
        if self.usage_known and (
            self.actual_input_tokens is None
            or self.actual_output_tokens is None
            or self.actual_cost_usd is None
        ):
            raise AuthorityValidationError("USAGE_KNOWN_REQUIRES_TRUSTED_METERS")
        if not self.usage_known and self.state == ReservationState.SETTLED:
            raise AuthorityValidationError("CANNOT_SETTLE_WITHOUT_KNOWN_USAGE")


@dataclass(frozen=True)
class ReservationRequest:
    correlation_id: str
    idempotency_key: str
    payload_fingerprint: str
    usuario_id: str
    empresa_id: str
    unidad_negocio_pk: str
    policy_revision: str
    snapshot_id: str
    provider_id: str
    model_id: str
    model_revision: str
    tariff_id: str
    tariff_version: str
    budget_ids: tuple[str, ...]
    estimated_input_tokens: int
    estimated_output_tokens: int
    reserved_cost_usd: Decimal
    currency: str = "USD"
    ttl_seconds: int = 120

    def __post_init__(self) -> None:
        object.__setattr__(self, "correlation_id", _require_non_empty_str(self.correlation_id, "correlation_id"))
        object.__setattr__(self, "idempotency_key", _require_non_empty_str(self.idempotency_key, "idempotency_key"))
        object.__setattr__(
            self,
            "payload_fingerprint",
            _require_non_empty_str(self.payload_fingerprint, "payload_fingerprint"),
        )
        object.__setattr__(self, "reserved_cost_usd", _require_decimal(self.reserved_cost_usd, "reserved_cost_usd"))
        _require_int(self.estimated_input_tokens, "estimated_input_tokens", minimum=0)
        _require_int(self.estimated_output_tokens, "estimated_output_tokens", minimum=0)
        _require_int(self.ttl_seconds, "ttl_seconds", minimum=1)
        if not self.budget_ids:
            raise AuthorityValidationError("RESERVATION_BUDGET_IDS_REQUIRED")


# ---------------------------------------------------------------------------
# Server-side Principal Context & Outbound Payload Classification Guard (P2)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ServerPrincipalContext:
    """Trusted server-side identity & corporate unit scope resolved from RBAC SQL."""

    usuario_id: str
    empresa_id: str
    unidad_negocio_pk: str
    authorized: bool
    auth_source: str
    source_policy: str
    permission_codes: FrozenSet[str]
    empresa_ids_allowed: FrozenSet[str]
    unidad_pks_allowed: FrozenSet[str]
    active: bool = True
    servidor_id: str | None = None
    available_servidor_ids: tuple[str, ...] = ()
    scope_truncated: bool = False


@dataclass(frozen=True)
class OutboundInferencePayload:
    user_prompt: str
    system_instructions: str = ""
    context_text: str = ""
    attachments: tuple[str, ...] = ()
    tool_results: tuple[str, ...] = ()
    conversation_history: tuple[Mapping[str, Any], ...] = ()
    provider_history_id: str | None = None
    provider_history_verified_public: bool = False
    provider_history_owner_usuario_id: str | None = None
    declared_classification: Any = None


@dataclass(frozen=True)
class ClassificationResult:
    classification: DataClassification | None
    allowed_for_public_egress: bool
    findings: tuple[str, ...]
    redacted_summary: str


class PayloadClassificationGuard:
    """Classifies the COMPLETE outbound payload and enforces PUBLIC-only egress."""

    @classmethod
    def classify(
        cls,
        payload: OutboundInferencePayload,
        *,
        principal_usuario_id: str,
    ) -> ClassificationResult:
        if not isinstance(payload, OutboundInferencePayload):
            return ClassificationResult(
                classification=None,
                allowed_for_public_egress=False,
                findings=("PAYLOAD_INVALID_TYPE",),
                redacted_summary="denied:invalid_payload",
            )

        findings: list[str] = []
        highest: DataClassification | None = DataClassification.PUBLIC

        def escalate(level: DataClassification, reason: str) -> None:
            nonlocal highest
            findings.append(reason)
            order = {
                DataClassification.PUBLIC: 0,
                DataClassification.INTERNAL: 1,
                DataClassification.CONFIDENTIAL: 2,
                DataClassification.PII: 3,
                DataClassification.FINANCIAL_PRIVATE: 4,
                DataClassification.SECRET: 5,
            }
            if highest is None or order[level] > order[highest]:
                highest = level

        if not isinstance(payload.user_prompt, str) or not payload.user_prompt.strip():
            return ClassificationResult(
                classification=None,
                allowed_for_public_egress=False,
                findings=("PAYLOAD_PROMPT_EMPTY_OR_UNKNOWN",),
                redacted_summary="denied:empty_prompt",
            )

        # Caller-declared classification can ONLY make policy stricter or fail on invalid type;
        # it can NEVER downgrade server-detected sensitivity.
        if payload.declared_classification is not None:
            if not isinstance(payload.declared_classification, DataClassification):
                return ClassificationResult(
                    classification=None,
                    allowed_for_public_egress=False,
                    findings=("PAYLOAD_CLASSIFICATION_UNTYPED_OR_UNKNOWN",),
                    redacted_summary="denied:untyped_classification",
                )
            if payload.declared_classification != DataClassification.PUBLIC:
                escalate(payload.declared_classification, f"DECLARED_NON_PUBLIC:{payload.declared_classification.value}")

        # Provider-side history reuse requires verified PUBLIC classification + exact principal ownership
        if payload.provider_history_id is not None:
            if (
                not payload.provider_history_verified_public
                or str(payload.provider_history_owner_usuario_id or "").strip() != str(principal_usuario_id).strip()
            ):
                escalate(DataClassification.CONFIDENTIAL, "PROVIDER_HISTORY_UNVERIFIED_OR_OWNERSHIP_MISMATCH")

        segments: list[tuple[str, str]] = [
            ("user_prompt", payload.user_prompt),
            ("system_instructions", payload.system_instructions or ""),
            ("context_text", payload.context_text or ""),
        ]
        for idx, att in enumerate(payload.attachments or ()):
            segments.append((f"attachment[{idx}]", str(att)))
        for idx, tr in enumerate(payload.tool_results or ()):
            segments.append((f"tool_result[{idx}]", str(tr)))
        for idx, msg in enumerate(payload.conversation_history or ()):
            if not isinstance(msg, Mapping):
                return ClassificationResult(
                    classification=None,
                    allowed_for_public_egress=False,
                    findings=(f"HISTORY_ITEM_UNCLASSIFIABLE:{idx}",),
                    redacted_summary="denied:unclassifiable_history",
                )
            for k, v in msg.items():
                segments.append((f"history[{idx}].{k}", str(v)))

        unknown_detected = False
        for seg_name, text in segments:
            if not text:
                continue
            for pat in _UNKNOWN_CONTENT_PATTERNS:
                if pat.search(text):
                    unknown_detected = True
                    findings.append(f"UNKNOWN_CONTENT:{seg_name}")
            for pat in _RAW_SECRET_PATTERNS:
                if pat.search(text):
                    escalate(DataClassification.SECRET, f"SECRET_PATTERN:{seg_name}")
            for tag, pat in _PII_PATTERNS:
                if pat.search(text):
                    escalate(DataClassification.PII, f"{tag}:{seg_name}")
            for tag, pat in _FINANCIAL_PRIVATE_PATTERNS:
                if pat.search(text):
                    escalate(DataClassification.FINANCIAL_PRIVATE, f"{tag}:{seg_name}")
            for tag, pat in _INTERNAL_RBAC_SQL_PATTERNS:
                if pat.search(text):
                    escalate(DataClassification.CONFIDENTIAL, f"{tag}:{seg_name}")

        if unknown_detected and highest == DataClassification.PUBLIC:
            return ClassificationResult(
                classification=None,
                allowed_for_public_egress=False,
                findings=tuple(dict.fromkeys(findings)),
                redacted_summary="denied:unknown_classification",
            )

        unique_findings = tuple(dict.fromkeys(findings))
        allowed = (highest is DataClassification.PUBLIC) and not unique_findings
        return ClassificationResult(
            classification=None if unknown_detected and not allowed else highest,
            allowed_for_public_egress=allowed,
            findings=unique_findings,
            redacted_summary=f"classification={highest.value if highest else 'UNKNOWN'};findings={len(unique_findings)}",
        )

    @classmethod
    def redact_for_audit(cls, record: Mapping[str, Any]) -> dict[str, Any]:
        """Recursively strip prompts, private payloads, raw responses, and secrets from logs."""
        sanitized: dict[str, Any] = {}
        for key, value in record.items():
            low_key = str(key).strip().lower()
            if low_key in _FORBIDDEN_AUDIT_KEYS:
                sanitized[key] = "[REDACTED]"
                continue
            if isinstance(value, Mapping):
                sanitized[key] = cls.redact_for_audit(value)
            elif isinstance(value, (list, tuple)):
                sanitized[key] = [
                    cls.redact_for_audit(item)
                    if isinstance(item, Mapping)
                    else cls._scrub_string(item)
                    for item in value
                ]
            else:
                sanitized[key] = cls._scrub_string(value)
        return sanitized

    @staticmethod
    def _scrub_string(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        out = value
        for pat in _RAW_SECRET_PATTERNS:
            out = pat.sub("[REDACTED_SECRET]", out)
        for _tag, pat in _PII_PATTERNS:
            if _tag in {"PII_EMAIL", "PII_CURP", "PII_RFC", "PII_CARD_NUMBER"}:
                out = pat.sub("[REDACTED_PII]", out)
        return out


# ---------------------------------------------------------------------------
# Repository Protocol, Fail-Closed SQL Default & In-Memory Test Double (P1C)
# ---------------------------------------------------------------------------


@runtime_checkable
class InferenceAuthorityRepository(Protocol):
    def load_snapshot(
        self,
        principal: ServerPrincipalContext,
        *,
        now_utc: datetime,
    ) -> AuthoritySnapshot: ...

    def reserve_usage(
        self,
        request: ReservationRequest,
        *,
        now_utc: datetime,
    ) -> tuple[UsageReservation, bool]: ...

    def mark_dispatched(
        self,
        reservation_id: str,
        *,
        now_utc: datetime,
    ) -> UsageReservation: ...

    def settle_usage(
        self,
        reservation_id: str,
        *,
        actual_input_tokens: int | None,
        actual_output_tokens: int | None,
        actual_cost_usd: Decimal | None,
        usage_known: bool,
        provider_request_id: str | None,
        outcome: str,
        now_utc: datetime,
    ) -> UsageReservation: ...

    def release_reservation(
        self,
        reservation_id: str,
        *,
        reason: str,
        now_utc: datetime,
    ) -> UsageReservation: ...

    def reconcile_ambiguous(
        self,
        reservation_id: str,
        *,
        actual_input_tokens: int,
        actual_output_tokens: int,
        actual_cost_usd: Decimal,
        reconciliation_ref: str,
        provider_request_id: str | None,
        now_utc: datetime,
    ) -> UsageReservation: ...

    def get_reservation(self, reservation_id: str) -> UsageReservation | None: ...

    def get_budget_state(self, budget_id: str) -> BudgetPolicy | None: ...

    def append_audit_event(self, event: Mapping[str, Any]) -> None: ...

    def get_audit_events(self) -> tuple[dict[str, Any], ...]: ...


class FailClosedSQLInferenceAuthorityRepository:
    """Default SQL repository that fails closed until physical authority tables are migrated.

    Performs zero network calls, zero DDL, and never touches Production.
    """

    production_touched: bool = False

    def _fail(self) -> Any:
        raise AuthorityUnavailableError(
            "SQL_INFERENCE_AUTHORITY_NOT_MIGRATED_FAIL_CLOSED",
            "Physical SQL authority tables are not yet migrated/authorized; denying inference.",
        )

    def load_snapshot(self, principal: ServerPrincipalContext, *, now_utc: datetime) -> AuthoritySnapshot:
        return self._fail()

    def reserve_usage(self, request: ReservationRequest, *, now_utc: datetime) -> tuple[UsageReservation, bool]:
        return self._fail()

    def mark_dispatched(self, reservation_id: str, *, now_utc: datetime) -> UsageReservation:
        return self._fail()

    def settle_usage(
        self,
        reservation_id: str,
        *,
        actual_input_tokens: int | None,
        actual_output_tokens: int | None,
        actual_cost_usd: Decimal | None,
        usage_known: bool,
        provider_request_id: str | None,
        outcome: str,
        now_utc: datetime,
    ) -> UsageReservation:
        return self._fail()

    def release_reservation(self, reservation_id: str, *, reason: str, now_utc: datetime) -> UsageReservation:
        return self._fail()

    def reconcile_ambiguous(
        self,
        reservation_id: str,
        *,
        actual_input_tokens: int,
        actual_output_tokens: int,
        actual_cost_usd: Decimal,
        reconciliation_ref: str,
        provider_request_id: str | None,
        now_utc: datetime,
    ) -> UsageReservation:
        return self._fail()

    def get_reservation(self, reservation_id: str) -> UsageReservation | None:
        return self._fail()

    def get_budget_state(self, budget_id: str) -> BudgetPolicy | None:
        return self._fail()

    def append_audit_event(self, event: Mapping[str, Any]) -> None:
        return self._fail()

    def get_audit_events(self) -> tuple[dict[str, Any], ...]:
        return ()


class InMemoryInferenceAuthorityRepository:
    """Concurrency-safe hermetic test double for AI Inference Authority & FinOps accounting."""

    production_touched: bool = False

    def __init__(
        self,
        *,
        providers: Iterable[ProviderRecord] = (),
        models: Iterable[ModelRecord] = (),
        tariffs: Iterable[TariffVersion] = (),
        grants: Iterable[InferenceGrant] = (),
        budgets: Iterable[BudgetPolicy] = (),
        policy_revision: str = "pol-rev-1",
        snapshot_ttl_seconds: int = 300,
        forced_snapshot: AuthoritySnapshot | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._providers: tuple[ProviderRecord, ...] = tuple(providers)
        self._models: tuple[ModelRecord, ...] = tuple(models)
        self._tariffs: tuple[TariffVersion, ...] = tuple(tariffs)
        validate_tariff_windows(self._tariffs)
        self._grants: tuple[InferenceGrant, ...] = tuple(grants)
        self._budgets: dict[str, BudgetPolicy] = {b.budget_id: b for b in budgets}
        self._policy_revision = _require_non_empty_str(policy_revision, "policy_revision")
        self._snapshot_ttl_seconds = _require_int(snapshot_ttl_seconds, "snapshot_ttl_seconds", minimum=1)
        self._forced_snapshot = forced_snapshot
        self._reservations: dict[str, UsageReservation] = {}
        self._idempotency_index: dict[tuple[str, str, str, str], str] = {}
        self._audit_events: list[dict[str, Any]] = []

    def load_snapshot(
        self,
        principal: ServerPrincipalContext,
        *,
        now_utc: datetime,
    ) -> AuthoritySnapshot:
        now = _require_utc_datetime(now_utc, "now_utc")
        with self._lock:
            if self._forced_snapshot is not None:
                return self._forced_snapshot

            scoped_grants = tuple(
                g
                for g in self._grants
                if g.usuario_id == principal.usuario_id
                and g.empresa_id == principal.empresa_id
                and g.unidad_negocio_pk == principal.unidad_negocio_pk
                and (
                    principal.servidor_id is None
                    or g.servidor_id is None
                    or g.servidor_id == principal.servidor_id
                )
            )
            scoped_budgets = tuple(
                b
                for b in self._budgets.values()
                if b.empresa_id == principal.empresa_id
                and b.unidad_negocio_pk == principal.unidad_negocio_pk
                and (b.usuario_id is None or b.usuario_id == principal.usuario_id)
            )
            return AuthoritySnapshot(
                snapshot_id=f"snap-{uuid.uuid4().hex[:12]}",
                policy_revision=self._policy_revision,
                created_at_utc=now,
                expires_at_utc=now + timedelta(seconds=self._snapshot_ttl_seconds),
                usuario_id=principal.usuario_id,
                empresa_id=principal.empresa_id,
                unidad_negocio_pk=principal.unidad_negocio_pk,
                servidor_id=principal.servidor_id,
                providers=self._providers,
                models=self._models,
                tariffs=self._tariffs,
                grants=scoped_grants,
                budgets=scoped_budgets,
            )

    def reserve_usage(
        self,
        request: ReservationRequest,
        *,
        now_utc: datetime,
    ) -> tuple[UsageReservation, bool]:
        now = _require_utc_datetime(now_utc, "now_utc")
        idem_scope = (
            request.empresa_id,
            request.unidad_negocio_pk,
            request.usuario_id,
            request.idempotency_key,
        )
        with self._lock:
            existing_id = self._idempotency_index.get(idem_scope)
            if existing_id is not None:
                existing = self._reservations[existing_id]
                if existing.payload_fingerprint != request.payload_fingerprint:
                    raise IdempotencyConflictError(
                        "IDEMPOTENCY_PAYLOAD_CONFLICT",
                        f"Key {request.idempotency_key} already bound to different payload fingerprint.",
                    )
                return existing, True

            # Atomic capacity check across ALL charged budgets before mutating any of them
            budget_deltas: list[tuple[str, BudgetPolicy, Decimal]] = []
            for bid in request.budget_ids:
                policy = self._budgets.get(bid)
                if policy is None:
                    raise BudgetExceededError("BUDGET_NOT_FOUND_ON_RESERVE", bid)
                if not policy.is_effective_at(now):
                    raise BudgetExceededError("BUDGET_NOT_EFFECTIVE_ON_RESERVE", bid)
                if (
                    policy.empresa_id != request.empresa_id
                    or policy.unidad_negocio_pk != request.unidad_negocio_pk
                    or (policy.usuario_id is not None and policy.usuario_id != request.usuario_id)
                ):
                    raise BudgetExceededError("BUDGET_CROSS_TENANT_FORBIDDEN", bid)
                if request.reserved_cost_usd > policy.max_request_cost_usd:
                    raise BudgetExceededError("BUDGET_PER_REQUEST_LIMIT_EXCEEDED", bid)
                local_cost = policy.usd_to_local_amount(request.reserved_cost_usd, now)
                if policy.spent_amount + policy.reserved_amount + local_cost > policy.limit_amount:
                    raise BudgetExceededError("BUDGET_CAPACITY_EXHAUSTED", bid)
                budget_deltas.append((bid, policy, local_cost))

            # Commit budget reserve updates atomically
            for bid, policy, local_cost in budget_deltas:
                self._budgets[bid] = replace(
                    policy,
                    reserved_amount=(policy.reserved_amount + local_cost).quantize(_USD_QUANT),
                )

            reservation = UsageReservation(
                reservation_id=f"res-{uuid.uuid4().hex[:14]}",
                correlation_id=request.correlation_id,
                idempotency_key=request.idempotency_key,
                payload_fingerprint=request.payload_fingerprint,
                usuario_id=request.usuario_id,
                empresa_id=request.empresa_id,
                unidad_negocio_pk=request.unidad_negocio_pk,
                policy_revision=request.policy_revision,
                snapshot_id=request.snapshot_id,
                provider_id=request.provider_id,
                model_id=request.model_id,
                model_revision=request.model_revision,
                tariff_id=request.tariff_id,
                tariff_version=request.tariff_version,
                budget_ids=tuple(request.budget_ids),
                estimated_input_tokens=request.estimated_input_tokens,
                estimated_output_tokens=request.estimated_output_tokens,
                reserved_cost_usd=request.reserved_cost_usd,
                currency=request.currency,
                state=ReservationState.RESERVED,
                created_at_utc=now,
                expires_at_utc=now + timedelta(seconds=request.ttl_seconds),
            )
            self._reservations[reservation.reservation_id] = reservation
            self._idempotency_index[idem_scope] = reservation.reservation_id
            return reservation, False

    def mark_dispatched(
        self,
        reservation_id: str,
        *,
        now_utc: datetime,
    ) -> UsageReservation:
        now = _require_utc_datetime(now_utc, "now_utc")
        with self._lock:
            res = self._reservations.get(reservation_id)
            if res is None:
                raise ReservationStateError("RESERVATION_NOT_FOUND", reservation_id)
            if now >= res.expires_at_utc and res.state == ReservationState.RESERVED:
                expired = replace(res, state=ReservationState.EXPIRED, outcome="RESERVATION_EXPIRED")
                self._release_budget_holds_locked(res, now)
                self._reservations[reservation_id] = expired
                raise ReservationStateError("RESERVATION_EXPIRED", reservation_id)
            if res.state != ReservationState.RESERVED:
                raise ReservationStateError("RESERVATION_INVALID_TRANSITION_TO_DISPATCHED", res.state.value)
            updated = replace(res, state=ReservationState.DISPATCHED, dispatched_at_utc=now)
            self._reservations[reservation_id] = updated
            return updated

    def settle_usage(
        self,
        reservation_id: str,
        *,
        actual_input_tokens: int | None,
        actual_output_tokens: int | None,
        actual_cost_usd: Decimal | None,
        usage_known: bool,
        provider_request_id: str | None,
        outcome: str,
        now_utc: datetime,
    ) -> UsageReservation:
        now = _require_utc_datetime(now_utc, "now_utc")
        sanitized_req_id = _sanitize_provider_request_id(provider_request_id)
        with self._lock:
            res = self._reservations.get(reservation_id)
            if res is None:
                raise ReservationStateError("RESERVATION_NOT_FOUND", reservation_id)

            # Idempotent settlement when already SETTLED with identical trusted meters
            if res.state == ReservationState.SETTLED:
                if (
                    usage_known
                    and res.actual_input_tokens == actual_input_tokens
                    and res.actual_output_tokens == actual_output_tokens
                    and res.actual_cost_usd == actual_cost_usd
                ):
                    return res
                raise ReservationStateError("SETTLEMENT_CONFLICT_ALREADY_SETTLED", reservation_id)

            if res.state == ReservationState.AMBIGUOUS and not usage_known:
                return res

            if res.state not in {ReservationState.DISPATCHED, ReservationState.RESERVED}:
                raise ReservationStateError("RESERVATION_INVALID_TRANSITION_TO_SETTLE", res.state.value)

            # Unknown usage (e.g. timeout or missing trusted SDK usage) -> AMBIGUOUS.
            # NEVER silently free disputed spend or fabricate zero usage!
            if not usage_known:
                ambiguous = replace(
                    res,
                    state=ReservationState.AMBIGUOUS,
                    actual_input_tokens=None,
                    actual_output_tokens=None,
                    actual_cost_usd=None,
                    usage_known=False,
                    provider_request_id=sanitized_req_id,
                    outcome=outcome or "USAGE_UNKNOWN_RECONCILIATION_REQUIRED",
                )
                self._reservations[reservation_id] = ambiguous
                return ambiguous

            in_tok = _require_int(actual_input_tokens, "actual_input_tokens", minimum=0)
            out_tok = _require_int(actual_output_tokens, "actual_output_tokens", minimum=0)
            cost_usd = _require_decimal(actual_cost_usd, "actual_cost_usd", allow_zero=True)

            self._finalize_budget_settlement_locked(res, cost_usd, now)
            settled = replace(
                res,
                state=ReservationState.SETTLED,
                settled_at_utc=now,
                actual_input_tokens=in_tok,
                actual_output_tokens=out_tok,
                actual_cost_usd=cost_usd,
                usage_known=True,
                provider_request_id=sanitized_req_id,
                outcome=outcome or "SETTLED",
            )
            self._reservations[reservation_id] = settled
            return settled

    def release_reservation(
        self,
        reservation_id: str,
        *,
        reason: str,
        now_utc: datetime,
    ) -> UsageReservation:
        now = _require_utc_datetime(now_utc, "now_utc")
        with self._lock:
            res = self._reservations.get(reservation_id)
            if res is None:
                raise ReservationStateError("RESERVATION_NOT_FOUND", reservation_id)
            if res.state == ReservationState.RELEASED:
                return res
            if res.state != ReservationState.RESERVED:
                raise ReservationStateError(
                    "CANNOT_RELEASE_DISPATCHED_OR_AMBIGUOUS_RESERVATION",
                    res.state.value,
                )
            self._release_budget_holds_locked(res, now)
            released = replace(
                res,
                state=ReservationState.RELEASED,
                settled_at_utc=now,
                outcome=reason or "RELEASED_BEFORE_DISPATCH",
            )
            self._reservations[reservation_id] = released
            return released

    def reconcile_ambiguous(
        self,
        reservation_id: str,
        *,
        actual_input_tokens: int,
        actual_output_tokens: int,
        actual_cost_usd: Decimal,
        reconciliation_ref: str,
        provider_request_id: str | None,
        now_utc: datetime,
    ) -> UsageReservation:
        now = _require_utc_datetime(now_utc, "now_utc")
        ref = _require_non_empty_str(reconciliation_ref, "reconciliation_ref")
        in_tok = _require_int(actual_input_tokens, "actual_input_tokens", minimum=0)
        out_tok = _require_int(actual_output_tokens, "actual_output_tokens", minimum=0)
        cost_usd = _require_decimal(actual_cost_usd, "actual_cost_usd", allow_zero=True)
        sanitized_req_id = _sanitize_provider_request_id(provider_request_id)

        with self._lock:
            res = self._reservations.get(reservation_id)
            if res is None:
                raise ReservationStateError("RESERVATION_NOT_FOUND", reservation_id)
            if res.state == ReservationState.SETTLED and res.reconciliation_ref == ref:
                if (
                    res.actual_input_tokens == in_tok
                    and res.actual_output_tokens == out_tok
                    and res.actual_cost_usd == cost_usd
                ):
                    return res
                raise ReservationStateError("RECONCILIATION_CONFLICT", reservation_id)
            if res.state != ReservationState.AMBIGUOUS:
                raise ReservationStateError("RECONCILIATION_REQUIRES_AMBIGUOUS_STATE", res.state.value)

            self._finalize_budget_settlement_locked(res, cost_usd, now)
            reconciled = replace(
                res,
                state=ReservationState.SETTLED,
                settled_at_utc=now,
                actual_input_tokens=in_tok,
                actual_output_tokens=out_tok,
                actual_cost_usd=cost_usd,
                usage_known=True,
                provider_request_id=sanitized_req_id or res.provider_request_id,
                outcome="RECONCILED_SETTLED",
                reconciliation_ref=ref,
            )
            self._reservations[reservation_id] = reconciled
            return reconciled

    def _release_budget_holds_locked(self, res: UsageReservation, now: datetime) -> None:
        for bid in res.budget_ids:
            policy = self._budgets.get(bid)
            if policy is None:
                continue
            local_reserved = policy.usd_to_local_amount(res.reserved_cost_usd, now)
            new_reserved = policy.reserved_amount - local_reserved
            if new_reserved < _ZERO:
                new_reserved = _ZERO
            self._budgets[bid] = replace(policy, reserved_amount=new_reserved.quantize(_USD_QUANT))

    def _finalize_budget_settlement_locked(
        self,
        res: UsageReservation,
        actual_cost_usd: Decimal,
        now: datetime,
    ) -> None:
        for bid in res.budget_ids:
            policy = self._budgets.get(bid)
            if policy is None:
                continue
            local_reserved = policy.usd_to_local_amount(res.reserved_cost_usd, now)
            local_actual = policy.usd_to_local_amount(actual_cost_usd, now)
            new_reserved = policy.reserved_amount - local_reserved
            if new_reserved < _ZERO:
                new_reserved = _ZERO
            new_spent = (policy.spent_amount + local_actual).quantize(_USD_QUANT)
            self._budgets[bid] = replace(
                policy,
                reserved_amount=new_reserved.quantize(_USD_QUANT),
                spent_amount=new_spent,
            )

    def get_reservation(self, reservation_id: str) -> UsageReservation | None:
        with self._lock:
            return self._reservations.get(reservation_id)

    def get_budget_state(self, budget_id: str) -> BudgetPolicy | None:
        with self._lock:
            return self._budgets.get(budget_id)

    def append_audit_event(self, event: Mapping[str, Any]) -> None:
        redacted = PayloadClassificationGuard.redact_for_audit(event)
        with self._lock:
            self._audit_events.append(redacted)

    def get_audit_events(self) -> tuple[dict[str, Any], ...]:
        with self._lock:
            return tuple(self._audit_events)


# ---------------------------------------------------------------------------
# Provider Adapter Protocol, Pre-Dispatch Revalidation & Registry (P3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderDispatchContext:
    correlation_id: str
    usuario_id: str
    empresa_id: str
    unidad_negocio_pk: str
    policy_revision: str
    snapshot_id: str
    prepared_route: PreparedModelRoute
    reservation: UsageReservation
    provider_record: ProviderRecord
    model_record: ModelRecord
    tariff_version: TariffVersion
    payload: OutboundInferencePayload
    now_utc: datetime


@dataclass(frozen=True)
class ProviderDispatchResult:
    ok: bool
    provider_id: str
    model_id: str
    provider_request_id: str
    output_text: str | None
    trusted_input_tokens: int | None
    trusted_output_tokens: int | None
    usage_known: bool
    timed_out: bool = False
    retryable_transport_error: bool = False
    error_code: str | None = None


def revalidate_before_transport(ctx: ProviderDispatchContext) -> None:
    """Revalidate all bindings right before provider dispatch; PreparedModelRoute is NOT bearer auth."""
    now = _require_utc_datetime(ctx.now_utc, "now_utc")
    res = ctx.reservation
    route = ctx.prepared_route
    provider = ctx.provider_record
    model = ctx.model_record
    tariff = ctx.tariff_version

    if res.state != ReservationState.DISPATCHED:
        raise RevalidationError("RESERVATION_NOT_DISPATCHED", res.state.value)
    if now >= res.expires_at_utc:
        raise RevalidationError("RESERVATION_EXPIRED_BEFORE_TRANSPORT", res.reservation_id)
    if (
        res.usuario_id != ctx.usuario_id
        or res.empresa_id != ctx.empresa_id
        or res.unidad_negocio_pk != ctx.unidad_negocio_pk
    ):
        raise RevalidationError("RESERVATION_PRINCIPAL_OR_TENANT_MISMATCH")
    if res.correlation_id != ctx.correlation_id:
        raise RevalidationError("RESERVATION_CORRELATION_MISMATCH")
    if res.policy_revision != ctx.policy_revision or res.snapshot_id != ctx.snapshot_id:
        raise RevalidationError("RESERVATION_POLICY_REVISION_MISMATCH")

    if not (
        res.provider_id
        == route.provider
        == provider.provider_id
        == model.provider_id
        == tariff.provider_id
    ):
        raise RevalidationError("PROVIDER_BINDING_MISMATCH")
    if not (res.model_id == route.model == model.model_id == tariff.model_id):
        raise RevalidationError("MODEL_BINDING_MISMATCH")
    if not (res.model_revision == model.revision == tariff.revision):
        raise RevalidationError("MODEL_REVISION_BINDING_MISMATCH")
    if res.tariff_id != tariff.tariff_id or res.tariff_version != tariff.version:
        raise RevalidationError("TARIFF_BINDING_MISMATCH")

    if not provider.is_active_at(now):
        raise RevalidationError("PROVIDER_INACTIVE_AT_DISPATCH", provider.provider_id)
    if not model.is_active_at(now):
        raise RevalidationError("MODEL_INACTIVE_AT_DISPATCH", model.model_id)
    if not tariff.is_effective_at(now):
        raise RevalidationError("TARIFF_INACTIVE_AT_DISPATCH", tariff.tariff_id)

    _validate_credential_ref(provider.credential_ref)
    if f"ai:provider:{provider.provider_id}" not in route.effective_scopes:
        raise RevalidationError("EFFECTIVE_PROVIDER_SCOPE_MISSING")
    if f"ai:model:{provider.provider_id}/{model.model_id}" not in route.effective_scopes:
        raise RevalidationError("EFFECTIVE_MODEL_SCOPE_MISSING")


@runtime_checkable
class ProviderAdapter(Protocol):
    provider_id: str

    def dispatch(self, ctx: ProviderDispatchContext) -> ProviderDispatchResult: ...


class MockPolicyGovernedProviderAdapter:
    """Hermetic mock provider adapter with zero live network calls and strict revalidation.

    Supports interchangeable providers: openai, gemini, claude, local, antigravity.
    """

    def __init__(
        self,
        provider_id: str,
        *,
        mode: str = "SUCCESS",
        measured_input_tokens: int | None = None,
        measured_output_tokens: int | None = None,
        response_prefix: str = "MOCK_PUBLIC_RESPONSE",
    ) -> None:
        pid = _require_non_empty_str(provider_id, "provider_id").lower()
        if pid not in SUPPORTED_PROVIDER_ADAPTERS:
            raise AuthorityValidationError(f"PROVIDER_ADAPTER_UNSUPPORTED:{pid}")
        self.provider_id = pid
        self.mode = mode
        self.measured_input_tokens = measured_input_tokens
        self.measured_output_tokens = measured_output_tokens
        self.response_prefix = response_prefix
        self.dispatch_count = 0
        self.last_correlation_id: str | None = None

    def dispatch(self, ctx: ProviderDispatchContext) -> ProviderDispatchResult:
        revalidate_before_transport(ctx)
        if ctx.provider_record.allowed_adapter != self.provider_id:
            raise RevalidationError(
                "ADAPTER_PROVIDER_MISMATCH",
                f"{ctx.provider_record.allowed_adapter} != {self.provider_id}",
            )
        self.dispatch_count += 1
        self.last_correlation_id = ctx.correlation_id
        req_id = f"{self.provider_id}-req-{uuid.uuid4().hex[:10]}"

        if self.mode == "TIMEOUT_UNKNOWN_USAGE":
            return ProviderDispatchResult(
                ok=False,
                provider_id=self.provider_id,
                model_id=ctx.model_record.model_id,
                provider_request_id=req_id,
                output_text=None,
                trusted_input_tokens=None,
                trusted_output_tokens=None,
                usage_known=False,
                timed_out=True,
                retryable_transport_error=False,
                error_code="PROVIDER_TIMEOUT_USAGE_UNKNOWN",
            )

        if self.mode == "MISSING_USAGE_METADATA":
            return ProviderDispatchResult(
                ok=True,
                provider_id=self.provider_id,
                model_id=ctx.model_record.model_id,
                provider_request_id=req_id,
                output_text=f"{self.response_prefix}:{self.provider_id}/{ctx.model_record.model_id}",
                trusted_input_tokens=None,
                trusted_output_tokens=None,
                usage_known=False,
                timed_out=False,
                retryable_transport_error=False,
                error_code="PROVIDER_USAGE_METADATA_MISSING",
            )

        if self.mode in {"PROVIDER_UNAVAILABLE", "TRANSPORT_ERROR"}:
            return ProviderDispatchResult(
                ok=False,
                provider_id=self.provider_id,
                model_id=ctx.model_record.model_id,
                provider_request_id=req_id,
                output_text=None,
                trusted_input_tokens=0,
                trusted_output_tokens=0,
                usage_known=True,
                timed_out=False,
                retryable_transport_error=True,
                error_code=self.mode,
            )

        in_tok = (
            self.measured_input_tokens
            if self.measured_input_tokens is not None
            else ctx.reservation.estimated_input_tokens
        )
        out_tok = (
            self.measured_output_tokens
            if self.measured_output_tokens is not None
            else ctx.reservation.estimated_output_tokens
        )
        return ProviderDispatchResult(
            ok=True,
            provider_id=self.provider_id,
            model_id=ctx.model_record.model_id,
            provider_request_id=req_id,
            output_text=f"{self.response_prefix}:{self.provider_id}/{ctx.model_record.model_id}",
            trusted_input_tokens=in_tok,
            trusted_output_tokens=out_tok,
            usage_known=True,
            timed_out=False,
            retryable_transport_error=False,
            error_code=None,
        )


class ProviderAdapterRegistry:
    """Interchangeable registry of policy-governed provider adapters."""

    def __init__(self, adapters: Iterable[ProviderAdapter] = ()) -> None:
        self._adapters: dict[str, ProviderAdapter] = {}
        for adapter in adapters:
            self.register(adapter)

    def register(self, adapter: ProviderAdapter) -> None:
        pid = _require_non_empty_str(adapter.provider_id, "provider_id").lower()
        if pid not in SUPPORTED_PROVIDER_ADAPTERS:
            raise AuthorityValidationError(f"PROVIDER_ADAPTER_UNSUPPORTED:{pid}")
        self._adapters[pid] = adapter

    def get(self, adapter_name: str) -> ProviderAdapter | None:
        return self._adapters.get(str(adapter_name or "").strip().lower())

    def registered_providers(self) -> tuple[str, ...]:
        return tuple(sorted(self._adapters.keys()))

    @classmethod
    def default_mock_registry(cls) -> ProviderAdapterRegistry:
        return cls(
            MockPolicyGovernedProviderAdapter(pid)
            for pid in sorted(SUPPORTED_PROVIDER_ADAPTERS)
        )


# ---------------------------------------------------------------------------
# Governed Inference Orchestrator (Full Section 3 Runtime Chain)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InferenceIntentRequest:
    """Caller-supplied intent ONLY. Never carries authority, budgets, scopes, or routes."""

    correlation_id: str
    idempotency_key: str
    required_model_capabilities: FrozenSet[str]
    estimated_input_tokens: int
    estimated_output_tokens: int
    payload: OutboundInferencePayload
    risk: RiskLevel = RiskLevel.R1
    allow_fallback: bool = False
    max_fallback_attempts: int = 1
    forged_client_overrides: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class GovernedInferenceOutcome:
    allowed: bool
    status: str
    reasons: tuple[str, ...]
    correlation_id: str
    production_touched: bool = False
    output_text: str | None = None
    provider_id: str | None = None
    model_id: str | None = None
    reservation: UsageReservation | None = None
    gate_decision: ExecutionGateDecision | None = None
    is_idempotent_replay: bool = False
    fallback_used: bool = False
    attempts: int = 0
    forged_client_fields_ignored: bool = False


class GovernedInferenceOrchestrator:
    """Executes the full Section 3 runtime authority chain end-to-end, fail-closed."""

    def __init__(
        self,
        repository: InferenceAuthorityRepository | None = None,
        adapter_registry: ProviderAdapterRegistry | None = None,
        *,
        environment_allowed_capabilities: FrozenSet[str] = frozenset({"AI_INFERENCE"}),
        environment_allowed_scopes: FrozenSet[str] | None = None,
    ) -> None:
        # Default repository is strictly fail-closed absent SQL migration
        self.repository: InferenceAuthorityRepository = (
            repository if repository is not None else FailClosedSQLInferenceAuthorityRepository()
        )
        self.adapter_registry = adapter_registry if adapter_registry is not None else ProviderAdapterRegistry()
        self.environment_allowed_capabilities = frozenset(environment_allowed_capabilities)
        self.environment_allowed_scopes = (
            frozenset(environment_allowed_scopes) if environment_allowed_scopes is not None else None
        )

    def _audit(self, event: Mapping[str, Any]) -> None:
        try:
            self.repository.append_audit_event(event)
        except AuthorityUnavailableError:
            # Repository itself is fail-closed/unmigrated; never crash error path
            pass

    @staticmethod
    def _validate_principal(principal: ServerPrincipalContext) -> tuple[str, ...]:
        reasons: list[str] = []
        if not isinstance(principal, ServerPrincipalContext):
            return ("PRINCIPAL_CONTEXT_REQUIRED",)
        if principal.authorized is not True:
            reasons.append("RBAC_PRINCIPAL_NOT_AUTHORIZED")
        if principal.active is not True:
            reasons.append("RBAC_PRINCIPAL_INACTIVE")
        if principal.auth_source != "RBAC_SQL":
            reasons.append("RBAC_SOURCE_NOT_SQL")
        if principal.source_policy != "EDARSAHUB_ONLY":
            reasons.append("RBAC_SOURCE_POLICY_INVALID")
        if not str(principal.usuario_id or "").strip():
            reasons.append("RBAC_USUARIO_ID_REQUIRED")
        if not str(principal.empresa_id or "").strip():
            reasons.append("CORP_EMPRESA_ID_REQUIRED")
        if not str(principal.unidad_negocio_pk or "").strip():
            reasons.append("CORP_UNIDAD_NEGOCIO_PK_REQUIRED")
        if principal.scope_truncated:
            reasons.append("RBAC_SCOPE_TRUNCATED_DENIED")
        if not principal.empresa_ids_allowed or principal.empresa_id not in principal.empresa_ids_allowed:
            reasons.append("TENANT_EMPRESA_SCOPE_DENIED")
        if not principal.unidad_pks_allowed or principal.unidad_negocio_pk not in principal.unidad_pks_allowed:
            reasons.append("TENANT_UNIDAD_SCOPE_DENIED")
        if len(principal.available_servidor_ids) > 1 and not str(principal.servidor_id or "").strip():
            reasons.append("SHARED_SERVER_AMBIGUITY_DENIED")
        if principal.servidor_id and principal.available_servidor_ids:
            if principal.servidor_id not in principal.available_servidor_ids:
                reasons.append("SHARED_SERVER_MEMBERSHIP_DENIED")
        return tuple(dict.fromkeys(reasons))

    @staticmethod
    def _compute_payload_fingerprint(
        principal: ServerPrincipalContext,
        intent: InferenceIntentRequest,
    ) -> str:
        canonical = {
            "usuario_id": principal.usuario_id,
            "empresa_id": principal.empresa_id,
            "unidad_negocio_pk": principal.unidad_negocio_pk,
            "servidor_id": principal.servidor_id,
            "required_model_capabilities": sorted(intent.required_model_capabilities),
            "estimated_input_tokens": intent.estimated_input_tokens,
            "estimated_output_tokens": intent.estimated_output_tokens,
            "risk": int(intent.risk),
            "user_prompt": intent.payload.user_prompt,
            "system_instructions": intent.payload.system_instructions,
            "context_text": intent.payload.context_text,
            "attachments": list(intent.payload.attachments),
            "tool_results": list(intent.payload.tool_results),
            "conversation_history": [dict(m) for m in intent.payload.conversation_history],
            "provider_history_id": intent.payload.provider_history_id,
        }
        return hashlib.sha256(
            json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

    def _select_active_budgets(
        self,
        snapshot: AuthoritySnapshot,
        principal: ServerPrincipalContext,
        *,
        now_utc: datetime,
    ) -> tuple[tuple[BudgetPolicy, ...], Decimal, int, tuple[str, ...]]:
        applicable = [
            b
            for b in snapshot.budgets
            if b.empresa_id == principal.empresa_id
            and b.unidad_negocio_pk == principal.unidad_negocio_pk
            and (b.usuario_id is None or b.usuario_id == principal.usuario_id)
            and b.capability == "AI_INFERENCE"
            and b.is_effective_at(now_utc)
        ]
        if not applicable:
            return (), _ZERO, 0, ("BUDGET_POLICY_MISSING_OR_INACTIVE",)

        # Detect ambiguous duplicate policies (same scope & period_code & usuario_id)
        seen_keys: set[tuple[str, str, str | None, str]] = set()
        for b in applicable:
            key = (b.empresa_id, b.unidad_negocio_pk, b.usuario_id, b.period_code)
            if key in seen_keys:
                return (), _ZERO, 0, ("BUDGET_POLICY_AMBIGUOUS",)
            seen_keys.add(key)

        most_restrictive_usd: Decimal | None = None
        min_external_calls: int | None = None
        for b in applicable:
            try:
                rem_usd = b.remaining_amount_usd(now_utc)
            except AuthorityValidationError as exc:
                return (), _ZERO, 0, (exc.code,)
            cap_usd = min(rem_usd, b.max_request_cost_usd)
            if most_restrictive_usd is None or cap_usd < most_restrictive_usd:
                most_restrictive_usd = cap_usd
            if min_external_calls is None or b.max_external_calls < min_external_calls:
                min_external_calls = b.max_external_calls

        assert most_restrictive_usd is not None and min_external_calls is not None
        if most_restrictive_usd <= _ZERO:
            return tuple(applicable), _ZERO, min_external_calls, ("BUDGET_EXHAUSTED",)
        return tuple(applicable), most_restrictive_usd, min_external_calls, ()

    def _authorize_once(
        self,
        *,
        principal: ServerPrincipalContext,
        snapshot: AuthoritySnapshot,
        intent: InferenceIntentRequest,
        valid_grants: tuple[InferenceGrant, ...],
        most_restrictive_budget_usd: Decimal,
        min_external_calls: int,
        excluded_pairs: set[tuple[str, str]],
        now_utc: datetime,
    ) -> tuple[
        ExecutionGateDecision | None,
        dict[tuple[str, str], tuple[ProviderRecord, ModelRecord, TariffVersion]],
        tuple[str, ...],
    ]:
        # Build union of explicitly granted scopes across valid grants for this principal/tenant
        effective_user_scopes: set[str] = set()
        for grant in valid_grants:
            effective_user_scopes.update(grant.to_gateway_scopes())

        if not effective_user_scopes:
            return None, {}, ("GRANT_EFFECTIVE_SCOPES_EMPTY",)

        providers_by_id = {
            p.provider_id: p
            for p in snapshot.providers
            if p.is_active_at(now_utc)
        }
        if not providers_by_id:
            return None, {}, ("NO_ACTIVE_PROVIDERS",)

        candidates: list[ModelCandidate] = []
        candidate_bindings: dict[tuple[str, str], tuple[ProviderRecord, ModelRecord, TariffVersion]] = {}
        tariff_errors: list[str] = []

        for model in snapshot.models:
            if not model.is_active_at(now_utc):
                continue
            if (model.provider_id, model.model_id) in excluded_pairs:
                continue
            provider = providers_by_id.get(model.provider_id)
            if provider is None:
                continue
            if intent.estimated_input_tokens > model.max_input_tokens:
                continue
            if intent.estimated_output_tokens > model.max_output_tokens:
                continue
            try:
                tariff = resolve_effective_tariff(
                    snapshot.tariffs,
                    provider_id=model.provider_id,
                    model_id=model.model_id,
                    revision=model.revision,
                    now_utc=now_utc,
                )
                in_usd_1k, out_usd_1k = tariff.usd_prices_per_1k(now_utc)
                in_float = _decimal_to_safe_gateway_float(in_usd_1k, "input_cost_per_1k_usd")
                out_float = _decimal_to_safe_gateway_float(out_usd_1k, "output_cost_per_1k_usd")
            except InferenceAuthorityError as exc:
                tariff_errors.append(exc.code)
                continue

            candidates.append(
                ModelCandidate(
                    provider=model.provider_id,
                    model=model.model_id,
                    capabilities=model.capabilities,
                    allowed_data_classifications=model.allowed_data_classifications,
                    max_risk=model.max_risk,
                    input_cost_per_1k_usd=in_float,
                    output_cost_per_1k_usd=out_float,
                )
            )
            candidate_bindings[(model.provider_id, model.model_id)] = (provider, model, tariff)

        if not candidates:
            if tariff_errors:
                return None, {}, tuple(dict.fromkeys(tariff_errors))
            return None, {}, ("NO_ELIGIBLE_MODEL_CANDIDATES",)

        budget_usd_float = _decimal_to_safe_gateway_float(most_restrictive_budget_usd, "inference_cost_usd")
        user_scopes_fs = frozenset(effective_user_scopes)
        env_scopes_fs = (
            self.environment_allowed_scopes
            if self.environment_allowed_scopes is not None
            else user_scopes_fs
        )
        req_scopes = user_scopes_fs.intersection(env_scopes_fs)

        route_req = ModelRouteRequest(
            required_model_capabilities=frozenset(c.upper() for c in intent.required_model_capabilities),
            estimated_input_tokens=intent.estimated_input_tokens,
            estimated_output_tokens=intent.estimated_output_tokens,
        )
        policy_req = PolicyRequest(
            capabilities=frozenset({"AI_INFERENCE"}),
            scopes=req_scopes,
            risk=intent.risk,
            data_classification=DataClassification.PUBLIC,
            budgets=BudgetRequest(
                runtime_seconds=30,
                files_changed=0,
                lines_changed=0,
                external_calls=1,
                sql_rows=0,
                inference_cost_usd=budget_usd_float,
            ),
            external_egress=True,
            production_allowed=False,
            privilege_expansion=False,
            approval_granted=False,
            procedure=AI_GATEWAY_PROCEDURE.name,
        )
        policy_ctx = PolicyContext(
            user_allowed_capabilities=frozenset({"AI_INFERENCE"}),
            agent_allowed_capabilities=frozenset({"AI_INFERENCE"}),
            environment_allowed_capabilities=self.environment_allowed_capabilities,
            policy_allowed_capabilities=frozenset({"AI_INFERENCE"}),
            user_allowed_scopes=user_scopes_fs,
            agent_allowed_scopes=user_scopes_fs,
            environment_allowed_scopes=env_scopes_fs,
            policy_allowed_scopes=user_scopes_fs,
            budget_limits={
                "runtime_seconds": 60,
                "files_changed": 0,
                "lines_changed": 0,
                "external_calls": min_external_calls,
                "sql_rows": 0,
                "inference_cost_usd": budget_usd_float,
            },
        )

        # Delegate route authorization & selection EXCLUSIVELY to canonical Execution Gate + Gateway!
        gate_decision = authorize_ai_inference_execution(
            {"allowed": True, "reason": "RBAC_SQL_VERIFIED"},
            route_req,
            policy_req,
            policy_ctx,
            candidates,
        )
        return gate_decision, candidate_bindings, gate_decision.reasons

    def execute(
        self,
        principal: ServerPrincipalContext,
        intent: InferenceIntentRequest,
        *,
        now_utc: datetime | None = None,
    ) -> GovernedInferenceOutcome:
        now = _require_utc_datetime(now_utc, "now_utc") if now_utc is not None else _utc_now()
        forged_ignored = bool(intent.forged_client_overrides)
        corr_id = str(intent.correlation_id or "").strip() or f"corr-{uuid.uuid4().hex[:8]}"

        def deny(
            status: str,
            reasons: tuple[str, ...],
            *,
            gate_decision: ExecutionGateDecision | None = None,
            reservation: UsageReservation | None = None,
            attempts: int = 0,
        ) -> GovernedInferenceOutcome:
            self._audit({
                "event": "ai_inference_denied",
                "correlation_id": corr_id,
                "usuario_id": getattr(principal, "usuario_id", None),
                "empresa_id": getattr(principal, "empresa_id", None),
                "unidad_negocio_pk": getattr(principal, "unidad_negocio_pk", None),
                "status": status,
                "reasons": list(reasons),
                "forged_client_fields_ignored": forged_ignored,
                "production_touched": False,
                "at_utc": now.isoformat(),
            })
            return GovernedInferenceOutcome(
                allowed=False,
                status=status,
                reasons=reasons,
                correlation_id=corr_id,
                production_touched=False,
                reservation=reservation,
                gate_decision=gate_decision,
                attempts=attempts,
                forged_client_fields_ignored=forged_ignored,
            )

        # Step 1: Validate server-side principal & tenant/unit/shared-server scope
        principal_reasons = self._validate_principal(principal)
        if principal_reasons:
            return deny("DENIED_PRINCIPAL_OR_SCOPE", principal_reasons)

        # Step 2: Validate intent numeric & required fields strictly
        try:
            _require_non_empty_str(intent.correlation_id, "correlation_id")
            _require_non_empty_str(intent.idempotency_key, "idempotency_key")
            _require_int(intent.estimated_input_tokens, "estimated_input_tokens", minimum=0)
            _require_int(intent.estimated_output_tokens, "estimated_output_tokens", minimum=0)
            _require_int(intent.max_fallback_attempts, "max_fallback_attempts", minimum=0)
            if not isinstance(intent.risk, RiskLevel):
                raise AuthorityValidationError("INTENT_RISK_INVALID")
            if not intent.required_model_capabilities:
                raise AuthorityValidationError("MODEL_CAPABILITIES_REQUIRED")
        except InferenceAuthorityError as exc:
            return deny("DENIED_INVALID_INTENT", (exc.code,))

        # Step 3: Classify FULL outbound payload BEFORE touching credentials, snapshot or transport
        classification = PayloadClassificationGuard.classify(
            intent.payload,
            principal_usuario_id=principal.usuario_id,
        )
        if not classification.allowed_for_public_egress or classification.classification is not DataClassification.PUBLIC:
            reasons = ("EGRESS_DATA_CLASSIFICATION_FORBIDDEN", *classification.findings)
            return deny("DENIED_DATA_CLASSIFICATION", tuple(dict.fromkeys(reasons)))

        # Step 4: Load immutable authoritative snapshot (fails closed if SQL authority absent)
        try:
            snapshot = self.repository.load_snapshot(principal, now_utc=now)
        except AuthorityUnavailableError as exc:
            return deny("DENIED_AUTHORITY_UNAVAILABLE", (exc.code,))
        except InferenceAuthorityError as exc:
            return deny("DENIED_SNAPSHOT_INVALID", (exc.code,))

        # Verify snapshot integrity, expiry, identity & tenant binding
        if snapshot.is_expired(now):
            return deny("DENIED_SNAPSHOT_EXPIRED", ("SNAPSHOT_EXPIRED",))
        if (
            snapshot.usuario_id != principal.usuario_id
            or snapshot.empresa_id != principal.empresa_id
            or snapshot.unidad_negocio_pk != principal.unidad_negocio_pk
        ):
            return deny("DENIED_SNAPSHOT_BINDING_MISMATCH", ("SNAPSHOT_IDENTITY_OR_TENANT_MISMATCH",))
        if principal.servidor_id and snapshot.servidor_id and snapshot.servidor_id != principal.servidor_id:
            return deny("DENIED_SNAPSHOT_SERVER_MISMATCH", ("SNAPSHOT_SERVER_MISMATCH",))

        # Step 5: Evaluate explicit inference grants (IA_ASSISTANT_VER alone NEVER grants AI_INFERENCE)
        if not snapshot.grants:
            return deny("DENIED_NO_GRANT", ("INFERENCE_GRANT_MISSING",))

        valid_grants: list[InferenceGrant] = []
        grant_denial_reasons: list[str] = []
        for grant in snapshot.grants:
            if principal.servidor_id and grant.servidor_id and grant.servidor_id != principal.servidor_id:
                grant_denial_reasons.append("GRANT_SERVER_SCOPE_MISMATCH")
                continue
            ok, g_reasons = grant.evaluate_validity(now)
            if ok:
                valid_grants.append(grant)
            else:
                grant_denial_reasons.extend(g_reasons)

        if not valid_grants:
            return deny(
                "DENIED_GRANT_INVALID",
                tuple(dict.fromkeys(grant_denial_reasons)) or ("INFERENCE_GRANT_MISSING",),
            )

        # Step 6: Evaluate budgets (most restrictive effective limit applies; absent/ambiguous denies)
        active_budgets, most_restrictive_usd, min_ext_calls, budget_reasons = self._select_active_budgets(
            snapshot,
            principal,
            now_utc=now,
        )
        if budget_reasons:
            return deny("DENIED_BUDGET", budget_reasons)

        # Step 7..10: Route authorization -> atomic reserve -> dispatch -> settle (+ bounded fallback)
        payload_fp = self._compute_payload_fingerprint(principal, intent)
        excluded_pairs: set[tuple[str, str]] = set()
        max_attempts = 1 + (intent.max_fallback_attempts if intent.allow_fallback else 0)
        attempts = 0
        last_reservation: UsageReservation | None = None
        last_gate: ExecutionGateDecision | None = None

        while attempts < max_attempts:
            attempts += 1
            is_fallback_attempt = attempts > 1
            current_idem_key = (
                intent.idempotency_key
                if not is_fallback_attempt
                else f"{intent.idempotency_key}:fallback:{attempts - 1}"
            )

            # Recompute budgets on fallback attempts (bounded aggregate spend)
            if is_fallback_attempt:
                try:
                    snapshot = self.repository.load_snapshot(principal, now_utc=now)
                except InferenceAuthorityError as exc:
                    return deny("DENIED_FALLBACK_SNAPSHOT_ERROR", (exc.code,), attempts=attempts)
                if snapshot.is_expired(now):
                    return deny("DENIED_SNAPSHOT_EXPIRED", ("SNAPSHOT_EXPIRED",), attempts=attempts)
                active_budgets, most_restrictive_usd, min_ext_calls, budget_reasons = self._select_active_budgets(
                    snapshot,
                    principal,
                    now_utc=now,
                )
                if budget_reasons:
                    return deny("DENIED_FALLBACK_BUDGET", budget_reasons, attempts=attempts)

            gate_decision, bindings, route_reasons = self._authorize_once(
                principal=principal,
                snapshot=snapshot,
                intent=intent,
                valid_grants=tuple(valid_grants),
                most_restrictive_budget_usd=most_restrictive_usd,
                min_external_calls=min_ext_calls,
                excluded_pairs=excluded_pairs,
                now_utc=now,
            )
            last_gate = gate_decision

            # NEVER fallback after policy / RBAC / PII / budget / gateway denial!
            if gate_decision is None or not gate_decision.allowed:
                return deny(
                    "DENIED_POLICY_OR_ROUTE",
                    route_reasons or ("AI_GATEWAY_NO_AUTHORIZED_ROUTE",),
                    gate_decision=gate_decision,
                    attempts=attempts,
                )

            assert isinstance(gate_decision.downstream, ModelRouteDecision)
            prepared = gate_decision.downstream.prepared
            assert prepared is not None

            provider_rec, model_rec, tariff_ver = bindings[(prepared.provider, prepared.model)]
            reserved_cost_usd = tariff_ver.estimate_cost_usd(
                intent.estimated_input_tokens,
                intent.estimated_output_tokens,
                now_utc=now,
            )

            # Atomic budget reservation BEFORE dispatch (no SQL tx held across provider call)
            res_req = ReservationRequest(
                correlation_id=corr_id,
                idempotency_key=current_idem_key,
                payload_fingerprint=payload_fp,
                usuario_id=principal.usuario_id,
                empresa_id=principal.empresa_id,
                unidad_negocio_pk=principal.unidad_negocio_pk,
                policy_revision=snapshot.policy_revision,
                snapshot_id=snapshot.snapshot_id,
                provider_id=provider_rec.provider_id,
                model_id=model_rec.model_id,
                model_revision=model_rec.revision,
                tariff_id=tariff_ver.tariff_id,
                tariff_version=tariff_ver.version,
                budget_ids=tuple(b.budget_id for b in active_budgets),
                estimated_input_tokens=intent.estimated_input_tokens,
                estimated_output_tokens=intent.estimated_output_tokens,
                reserved_cost_usd=reserved_cost_usd,
                currency="USD",
            )
            try:
                reservation, is_replay = self.repository.reserve_usage(res_req, now_utc=now)
            except IdempotencyConflictError as exc:
                return deny("DENIED_IDEMPOTENCY_CONFLICT", (exc.code,), gate_decision=gate_decision, attempts=attempts)
            except BudgetExceededError as exc:
                return deny("DENIED_BUDGET_RESERVATION", (exc.code,), gate_decision=gate_decision, attempts=attempts)

            last_reservation = reservation
            if is_replay:
                self._audit({
                    "event": "ai_inference_idempotent_replay",
                    "correlation_id": corr_id,
                    "reservation_id": reservation.reservation_id,
                    "provider_id": reservation.provider_id,
                    "model_id": reservation.model_id,
                    "state": reservation.state.value,
                    "production_touched": False,
                    "at_utc": now.isoformat(),
                })
                return GovernedInferenceOutcome(
                    allowed=reservation.state in {ReservationState.SETTLED, ReservationState.RESERVED, ReservationState.DISPATCHED},
                    status=f"IDEMPOTENT_REPLAY:{reservation.state.value}",
                    reasons=(),
                    correlation_id=corr_id,
                    production_touched=False,
                    output_text=None,
                    provider_id=reservation.provider_id,
                    model_id=reservation.model_id,
                    reservation=reservation,
                    gate_decision=gate_decision,
                    is_idempotent_replay=True,
                    fallback_used=is_fallback_attempt,
                    attempts=attempts,
                    forged_client_fields_ignored=forged_ignored,
                )

            adapter = self.adapter_registry.get(provider_rec.allowed_adapter)
            if adapter is None:
                released = self.repository.release_reservation(
                    reservation.reservation_id,
                    reason="PROVIDER_ADAPTER_NOT_REGISTERED",
                    now_utc=now,
                )
                return deny(
                    "DENIED_ADAPTER_UNAVAILABLE",
                    ("PROVIDER_ADAPTER_NOT_REGISTERED",),
                    gate_decision=gate_decision,
                    reservation=released,
                    attempts=attempts,
                )

            # Transition reservation -> DISPATCHED before transport
            try:
                dispatched_res = self.repository.mark_dispatched(reservation.reservation_id, now_utc=now)
            except ReservationStateError as exc:
                return deny(
                    "DENIED_RESERVATION_STATE",
                    (exc.code,),
                    gate_decision=gate_decision,
                    reservation=reservation,
                    attempts=attempts,
                )

            dispatch_ctx = ProviderDispatchContext(
                correlation_id=corr_id,
                usuario_id=principal.usuario_id,
                empresa_id=principal.empresa_id,
                unidad_negocio_pk=principal.unidad_negocio_pk,
                policy_revision=snapshot.policy_revision,
                snapshot_id=snapshot.snapshot_id,
                prepared_route=prepared,
                reservation=dispatched_res,
                provider_record=provider_rec,
                model_record=model_rec,
                tariff_version=tariff_ver,
                payload=intent.payload,
                now_utc=now,
            )

            try:
                revalidate_before_transport(dispatch_ctx)
                dispatch_result = adapter.dispatch(dispatch_ctx)
            except RevalidationError as exc:
                ambiguous = self.repository.settle_usage(
                    dispatched_res.reservation_id,
                    actual_input_tokens=None,
                    actual_output_tokens=None,
                    actual_cost_usd=None,
                    usage_known=False,
                    provider_request_id=None,
                    outcome=exc.code,
                    now_utc=now,
                )
                return deny(
                    "DENIED_REVALIDATION_FAILED",
                    (exc.code,),
                    gate_decision=gate_decision,
                    reservation=ambiguous,
                    attempts=attempts,
                )

            # Timeout or missing trusted usage metadata -> AMBIGUOUS (hold reserve, require reconciliation, NO blind retry!)
            if dispatch_result.timed_out or not dispatch_result.usage_known:
                ambiguous = self.repository.settle_usage(
                    dispatched_res.reservation_id,
                    actual_input_tokens=None,
                    actual_output_tokens=None,
                    actual_cost_usd=None,
                    usage_known=False,
                    provider_request_id=dispatch_result.provider_request_id,
                    outcome=dispatch_result.error_code or "USAGE_UNKNOWN_RECONCILIATION_REQUIRED",
                    now_utc=now,
                )
                self._audit({
                    "event": "ai_inference_ambiguous_usage",
                    "correlation_id": corr_id,
                    "reservation_id": ambiguous.reservation_id,
                    "provider_id": provider_rec.provider_id,
                    "model_id": model_rec.model_id,
                    "provider_request_id": ambiguous.provider_request_id,
                    "state": ambiguous.state.value,
                    "reserved_cost_usd": str(ambiguous.reserved_cost_usd),
                    "production_touched": False,
                    "at_utc": now.isoformat(),
                })
                return GovernedInferenceOutcome(
                    allowed=False,
                    status="AMBIGUOUS_RECONCILIATION_REQUIRED",
                    reasons=(dispatch_result.error_code or "USAGE_UNKNOWN_RECONCILIATION_REQUIRED",),
                    correlation_id=corr_id,
                    production_touched=False,
                    output_text=None,
                    provider_id=provider_rec.provider_id,
                    model_id=model_rec.model_id,
                    reservation=ambiguous,
                    gate_decision=gate_decision,
                    fallback_used=is_fallback_attempt,
                    attempts=attempts,
                    forged_client_fields_ignored=forged_ignored,
                )

            # Trusted usage known: compute exact Decimal actual cost
            actual_cost_usd = tariff_ver.estimate_cost_usd(
                dispatch_result.trusted_input_tokens or 0,
                dispatch_result.trusted_output_tokens or 0,
                now_utc=now,
            )
            settled = self.repository.settle_usage(
                dispatched_res.reservation_id,
                actual_input_tokens=dispatch_result.trusted_input_tokens,
                actual_output_tokens=dispatch_result.trusted_output_tokens,
                actual_cost_usd=actual_cost_usd,
                usage_known=True,
                provider_request_id=dispatch_result.provider_request_id,
                outcome="SUCCESS" if dispatch_result.ok else (dispatch_result.error_code or "PROVIDER_ERROR"),
                now_utc=now,
            )
            last_reservation = settled

            if dispatch_result.ok:
                self._audit({
                    "event": "ai_inference_settled",
                    "correlation_id": corr_id,
                    "reservation_id": settled.reservation_id,
                    "usuario_id": principal.usuario_id,
                    "empresa_id": principal.empresa_id,
                    "unidad_negocio_pk": principal.unidad_negocio_pk,
                    "provider_id": provider_rec.provider_id,
                    "model_id": model_rec.model_id,
                    "tariff_id": tariff_ver.tariff_id,
                    "tariff_version": tariff_ver.version,
                    "provider_request_id": settled.provider_request_id,
                    "actual_input_tokens": settled.actual_input_tokens,
                    "actual_output_tokens": settled.actual_output_tokens,
                    "actual_cost_usd": str(settled.actual_cost_usd),
                    "fallback_used": is_fallback_attempt,
                    "forged_client_fields_ignored": forged_ignored,
                    "production_touched": False,
                    "at_utc": now.isoformat(),
                })
                return GovernedInferenceOutcome(
                    allowed=True,
                    status="SETTLED",
                    reasons=(),
                    correlation_id=corr_id,
                    production_touched=False,
                    output_text=dispatch_result.output_text,
                    provider_id=provider_rec.provider_id,
                    model_id=model_rec.model_id,
                    reservation=settled,
                    gate_decision=gate_decision,
                    fallback_used=is_fallback_attempt,
                    attempts=attempts,
                    forged_client_fields_ignored=forged_ignored,
                )

            # Retryable clean provider failure (verified zero usage) -> bounded policy-revalidated fallback
            if dispatch_result.retryable_transport_error and intent.allow_fallback and attempts < max_attempts:
                excluded_pairs.add((provider_rec.provider_id, model_rec.model_id))
                self._audit({
                    "event": "ai_inference_fallback_triggered",
                    "correlation_id": corr_id,
                    "failed_provider": provider_rec.provider_id,
                    "failed_model": model_rec.model_id,
                    "error_code": dispatch_result.error_code,
                    "attempt": attempts,
                    "production_touched": False,
                    "at_utc": now.isoformat(),
                })
                continue

            return deny(
                "PROVIDER_DISPATCH_FAILED",
                (dispatch_result.error_code or "PROVIDER_DISPATCH_FAILED",),
                gate_decision=gate_decision,
                reservation=settled,
                attempts=attempts,
            )

        return deny(
            "FALLBACK_ATTEMPTS_EXHAUSTED",
            ("FALLBACK_ATTEMPTS_EXHAUSTED",),
            gate_decision=last_gate,
            reservation=last_reservation,
            attempts=attempts,
        )
