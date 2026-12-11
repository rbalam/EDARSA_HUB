"""Gate 8H-B H1: fail-closed quarantine for Catalogo Ampliado external canary.

This module intentionally blocks all external notification canary execution
in every environment until Gate 8H-B H2 is implemented and certified.

Security and operational invariants enforced by H1 containment:
1. No external provider initialization (SMTP, Twilio, or third-party SDKs).
2. No writes, enqueues, locks, or drains against any notification queue table.
3. No real email or WhatsApp dispatches under any input or environment flag.
4. Production and unrecognized environments fail closed immediately with
   ``CATALOGO_CANARY_ENVIRONMENT_FORBIDDEN``.
5. Development and Preview environments fail closed immediately with
   ``CATALOGO_CANARY_H2_REQUIRED`` before touching providers or persistence.

Required H2 remediation controls before canary execution may be re-enabled:
- Server-enforced recipient allowlist scoped to authorized test accounts.
- Atomic enqueue-and-claim transition eliminating race conditions.
- Durable idempotency key persistence backed by canonical SQL storage.
- Canonical ``EventType.DOCUMENTO_VENCIMIENTO`` registration in schemas.
- Isolated sandbox/dry-run provider contract without live credential paths.
"""
from __future__ import annotations

from typing import Any
from uuid import NAMESPACE_URL, uuid5

from modules.scheduler_runtime.policy import runtime_environment

MODULE = "catalogo_ampliado"
EVENT_CODE = "DOCUMENTO_VENCIMIENTO"
TEMPLATE_CODE = "catalogo_ampliado_documento_vencimiento"
ALLOWED_ENVIRONMENTS = {"DEVELOPMENT", "PREVIEW"}
QUARANTINE_STATUS = "QUARANTINED_PENDING_H2"
QUARANTINE_ERROR_CODE = "CATALOGO_CANARY_H2_REQUIRED"
ENVIRONMENT_FORBIDDEN_ERROR_CODE = "CATALOGO_CANARY_ENVIRONMENT_FORBIDDEN"

H2_REQUIRED_CONTROLS: tuple[str, ...] = (
    "authorized_recipient_allowlist",
    "atomic_enqueue_and_claim",
    "durable_idempotency_store",
    "canonical_event_type_documento_vencimiento",
    "isolated_sandbox_provider_contract",
)


def _queue_id(canary_key: str, channel: str) -> str:
    """Compute deterministic identifier for future H2 idempotency tracing."""
    return str(uuid5(NAMESPACE_URL, f"edarsahub:{MODULE}:gate8h-b:{canary_key}:{channel}"))


def _validate_email(value: str) -> str:
    """Pure syntax validator preserved for H2 allowlist integration."""
    email = str(value or "").strip()
    if not email or "@" not in email or email.startswith("@") or email.endswith("@"):
        raise ValueError("CANARY_EMAIL_INVALID")
    return email


def _validate_whatsapp(value: str) -> str:
    """Pure syntax validator preserved for H2 allowlist integration."""
    phone = str(value or "").strip().replace(" ", "")
    if not phone.startswith("+") or not phone[1:].isdigit() or len(phone) < 10:
        raise ValueError("CANARY_WHATSAPP_INVALID")
    return phone


def get_canary_quarantine_status() -> dict[str, Any]:
    """Return read-only diagnostic metadata describing active H1 containment."""
    environment = runtime_environment()
    return {
        "module": MODULE,
        "event": EVENT_CODE,
        "template": TEMPLATE_CODE,
        "environment": environment,
        "environment_allowed_for_future_h2": environment in ALLOWED_ENVIRONMENTS,
        "quarantine_status": QUARANTINE_STATUS,
        "real_send_enabled": False,
        "required_h2_controls": list(H2_REQUIRED_CONTROLS),
        "production_touched": False,
    }


async def run_notification_canary(*, email: str, whatsapp: str, canary_key: str) -> dict:
    """Fail closed in all environments until H2 security controls are certified.

    Parameters are accepted strictly to preserve the canonical HTTP route
    signature while guaranteeing zero external I/O, zero provider bootstrap,
    and zero queue mutations during H1 containment.
    """
    del email, whatsapp, canary_key
    environment = runtime_environment()
    if environment not in ALLOWED_ENVIRONMENTS:
        raise RuntimeError(ENVIRONMENT_FORBIDDEN_ERROR_CODE)
    raise RuntimeError(QUARANTINE_ERROR_CODE)
