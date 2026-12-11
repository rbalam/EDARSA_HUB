"""Typed offline contracts for canonical CxP payment decisions.

These values are snapshots, not proof of authorization or an atomic claim.
Only a future authorized canonical repository may construct them for execution.
No SQL or ERP I/O is performed here.
"""
from dataclasses import dataclass
from decimal import Decimal, localcontext
from enum import Enum
import re
from uuid import UUID


class QueueState(str, Enum):
    PENDIENTE = "PENDIENTE"
    EN_PROCESO = "EN_PROCESO"
    ENVIADO = "ENVIADO"
    ERROR = "ERROR"
    CANCELADO = "CANCELADO"


class LookupOutcome(str, Enum):
    CONFIRMED = "CONFIRMED"
    DEFINITELY_NOT_EXECUTED = "DEFINITELY_NOT_EXECUTED"
    UNKNOWN = "UNKNOWN"


class Disposition(str, Enum):
    BLOCKED = "BLOCKED"
    CLAIM_CANDIDATE = "CLAIM_CANDIDATE"
    RECONCILE_REQUIRED = "RECONCILE_REQUIRED"
    CONFIRMATION_REVIEW = "CONFIRMATION_REVIEW"
    RETRY_REVIEW = "RETRY_REVIEW"
    ALREADY_RECORDED = "ALREADY_RECORDED"
    CANCELLED = "CANCELLED"


def valid_sql_amount(value: object, *, positive: bool = True) -> bool:
    if not isinstance(value, Decimal) or not value.is_finite():
        return False
    if value < 0 or value > Decimal("9999999999999999.99"):
        return False
    if positive and value == 0:
        return False
    with localcontext() as ctx:
        ctx.prec = 38
        return value == value.quantize(Decimal("0.01"))


def _valid_bigint(value: object) -> bool:
    return type(value) is int and 0 < value <= 9223372036854775807


def valid_moneda_id(value: object) -> bool:
    # Usuario_Autorizaciones.MonedaID is SMALLINT; existence must be proven by repository.
    return type(value) is int and 0 < value <= 32767


@dataclass(frozen=True)
class OriginIdentity:
    hash_origen: str
    unidad_negocio_id: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.hash_origen, str) or not re.fullmatch(
            r"[0-9a-f]{64}", self.hash_origen
        ):
            raise ValueError("Canonical HashOrigen required")
        if not isinstance(self.unidad_negocio_id, UUID) or not self.unidad_negocio_id.int:
            raise ValueError("Canonical UnidadNegocioID required")


@dataclass(frozen=True)
class PaymentIdentity:
    pago_origen_queue_id: int
    decision_pago_id: int
    origin: OriginIdentity

    def __post_init__(self) -> None:
        if not _valid_bigint(self.pago_origen_queue_id) or not _valid_bigint(self.decision_pago_id):
            raise ValueError("Canonical BIGINT identity required")
        if not isinstance(self.origin, OriginIdentity):
            raise ValueError("Canonical origin required")

    @property
    def internal_idempotency_key(self) -> str:
        # Queue PK in the single canonical EDARSAHUB store.
        # Not an ERP reference, and not a substitute for durable uniqueness.
        return f"FINANZAS_CXP:{self.pago_origen_queue_id}"


@dataclass(frozen=True)
class PaymentIntent:
    identity: PaymentIdentity
    importe: Decimal
    # Legacy attempts may lack these facts; never eligible for a new claim.
    revision: int | None = None
    moneda_id: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.identity, PaymentIdentity) or not valid_sql_amount(self.importe):
            raise ValueError("Canonical identity and positive DECIMAL(18,2) amount required")


@dataclass(frozen=True)
class PaymentAttempt:
    intent: PaymentIntent
    number: int

    def __post_init__(self) -> None:
        if not isinstance(self.intent, PaymentIntent) or type(self.number) is not int or self.number < 1:
            raise ValueError("A persisted positive attempt number is required")


@dataclass(frozen=True)
class DecisionSnapshot:
    decision_pago_id: int
    origin: OriginIdentity
    importe: Decimal
    active: bool
    selected: bool
    authorization_state: str
    revision: int | None = None
    moneda_id: int | None = None


@dataclass(frozen=True)
class AuthorizationSnapshot:
    """Facts from a locked canonical authorization, not a grant by themselves.

    Revision is a future persistent decision version, not a timestamp inferred
    from request data. Currency must come from the canonical monetary catalog.
    """
    autorizacion_id: int
    decision_pago_id: int
    origin: OriginIdentity
    revision: int
    importe: Decimal
    moneda_id: int
    state: str
    active: bool


@dataclass(frozen=True)
class SynchronizedBalance:
    origin: OriginIdentity
    importe_disponible: Decimal
    active: bool
    fresh: bool
    moneda_id: int | None = None


@dataclass(frozen=True)
class EligibilitySnapshot:
    intent: PaymentIntent
    state: QueueState
    attempts: int
    queue_active: bool
    decision: DecisionSnapshot
    balance: SynchronizedBalance
    authorization: AuthorizationSnapshot | None
    actor_allowed: bool
    due_for_execution: bool
    idempotency_guard_ready: bool
    existing_payment: bool


@dataclass(frozen=True)
class ReconciliationEvidence:
    attempt: PaymentAttempt
    outcome: LookupOutcome
    authoritative: bool
    external_reference: str | None = None


@dataclass(frozen=True)
class Evaluation:
    disposition: Disposition
    reason: str
