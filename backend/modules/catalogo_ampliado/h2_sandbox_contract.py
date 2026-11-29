"""Gate 8H-B H2A: pure sandbox authorization contract; never dispatches messages.

This module does not import providers, write SQL, enqueue, or unlock the H1
quarantine. Real notification delivery remains prohibited until H2 is certified.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Collection

_ALLOWED_ENVIRONMENTS = frozenset({"DEVELOPMENT", "PREVIEW"})
_EVENT = "DOCUMENTO_VENCIMIENTO"
_CHANNELS = frozenset({"email", "whatsapp"})
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = re.compile(r"^\+[1-9][0-9]{7,14}$")


class CanarySandboxDenied(ValueError):
    """Fail-closed sandbox precondition error."""


@dataclass(frozen=True)
class SandboxPreview:
    event: str
    channel: str
    recipient: str
    tenant_id: str
    sandbox_key: str
    idempotency_sha256: str
    send_enabled: bool = False
    queue_write_enabled: bool = False


def _deny(reason: str) -> None:
    raise CanarySandboxDenied(reason)


def build_sandbox_preview(
    *,
    environment: str,
    tenant_id: str,
    event: str,
    channel: str,
    recipient: str,
    allowed_recipients: Collection[str],
    sandbox_key: str,
    operator_opt_in: bool,
    event_registered: bool,
) -> SandboxPreview:
    """Validate a caller-supplied allowlist, not a source of SQL authority.

    event_registered is an external proof input: callers MUST establish this
    using the canonical EventType registry. No execution path is provided here.
    The result is descriptive only; authorization for delivery is never granted.
    """
    env = str(environment or "").strip().upper()
    if env not in _ALLOWED_ENVIRONMENTS:
        _deny("SANDBOX_ENVIRONMENT_FORBIDDEN")
    if operator_opt_in is not True:
        _deny("SANDBOX_EXPLICIT_OPT_IN_REQUIRED")
    if event_registered is not True or event != _EVENT:
        _deny("SANDBOX_CANONICAL_EVENT_NOT_REGISTERED")
    clean_tenant = str(tenant_id or "").strip()
    clean_key = str(sandbox_key or "").strip()
    clean_channel = str(channel or "").strip().lower()
    clean_recipient = str(recipient or "").strip()
    if not clean_tenant or len(clean_tenant) > 100 or not clean_key or len(clean_key) > 128:
        _deny("SANDBOX_CONTEXT_REQUIRED")
    if clean_channel not in _CHANNELS:
        _deny("SANDBOX_CHANNEL_UNSUPPORTED")
    if clean_channel == "email":
        clean_recipient = clean_recipient.lower()
        if not _EMAIL_RE.fullmatch(clean_recipient):
            _deny("SANDBOX_RECIPIENT_INVALID")
    elif not _PHONE_RE.fullmatch(clean_recipient):
        _deny("SANDBOX_RECIPIENT_INVALID")
    if not allowed_recipients or isinstance(allowed_recipients, (str, bytes)):
        _deny("SANDBOX_ALLOWLIST_REQUIRED")
    normalized = {
        str(item or "").strip().lower() if clean_channel == "email" else str(item or "").strip()
        for item in allowed_recipients
    }
    if clean_recipient not in normalized:
        _deny("SANDBOX_RECIPIENT_NOT_AUTHORIZED")

    data = {
        "v": 1, "tenant": clean_tenant, "event": _EVENT,
        "channel": clean_channel, "recipient": clean_recipient, "key": clean_key,
    }
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return SandboxPreview(
        event=_EVENT, channel=clean_channel, recipient=clean_recipient,
        tenant_id=clean_tenant, sandbox_key=clean_key, idempotency_sha256=digest,
    )
