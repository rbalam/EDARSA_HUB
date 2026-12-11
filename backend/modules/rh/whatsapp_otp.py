"""Non-persistent OTP core for RH WhatsApp phone verification.

This module is intentionally NOT production-ready: challenges are in memory,
not durable or atomic across workers. Attendance must remain disabled until a
separate SQL persistence/replay-protection Gate and approved delivery adapter.
"""
from __future__ import annotations
import hashlib
import hmac
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

OTP_DIGITS = 6
DEFAULT_TTL_SECONDS = 300
MIN_TTL_SECONDS = 60
MAX_TTL_SECONDS = 600
DEFAULT_MAX_ATTEMPTS = 3
MAX_ALLOWED_ATTEMPTS = 10
_PURPOSE = b"EDARSAHUB:RH:WHATSAPP:PHONE-VERIFICATION:OTP:v1"


@dataclass
class OtpChallenge:
    challenge_id: str
    code_mac: bytes
    expires_at_utc: datetime
    attempts_remaining: int
    max_attempts: int
    consumed: bool = False
    verified_at_utc: datetime | None = None
    persistence_status: Literal["NOT_PERSISTED"] = "NOT_PERSISTED"
    delivery_status: Literal["NOT_DELIVERED"] = "NOT_DELIVERED"


@dataclass(frozen=True)
class OtpIssue:
    challenge: OtpChallenge
    code: str
    attendance_authorized: bool = False


@dataclass(frozen=True)
class OtpVerification:
    valid: bool
    reason: str
    attempts_remaining: int
    consumed: bool
    attendance_authorized: bool = False


def _utc_now(value: datetime | None) -> datetime:
    current = value if value is not None else datetime.now(timezone.utc)
    if not isinstance(current, datetime) or current.tzinfo is None:
        raise ValueError("OTP_TIME_MUST_BE_TIMEZONE_AWARE")
    return current.astimezone(timezone.utc)


def _secret_bytes(secret: str | bytes) -> bytes:
    key = secret.encode("utf-8") if isinstance(secret, str) else secret
    if not isinstance(key, bytes):
        raise ValueError("OTP_SECRET_INVALID")
    if len(key) < 32:
        raise ValueError("OTP_SECRET_TOO_SHORT")
    return key


def _mac(key: bytes, challenge_id: str, code: str) -> bytes:
    payload = b"|".join((_PURPOSE, challenge_id.encode("ascii"), code.encode("ascii")))
    return hmac.new(key, payload, hashlib.sha256).digest()


def issue_otp_challenge(
    *,
    secret: str | bytes,
    now: datetime | None = None,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> OtpIssue:
    key = _secret_bytes(secret)
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int):
        raise ValueError("OTP_TTL_INVALID")
    if not MIN_TTL_SECONDS <= ttl_seconds <= MAX_TTL_SECONDS:
        raise ValueError("OTP_TTL_OUT_OF_RANGE")
    if isinstance(max_attempts, bool) or not isinstance(max_attempts, int):
        raise ValueError("OTP_ATTEMPTS_INVALID")
    if not 1 <= max_attempts <= MAX_ALLOWED_ATTEMPTS:
        raise ValueError("OTP_ATTEMPTS_OUT_OF_RANGE")

    issued_at = _utc_now(now)
    challenge_id = uuid.uuid4().hex
    code = f"{secrets.randbelow(10 ** OTP_DIGITS):0{OTP_DIGITS}d}"
    challenge = OtpChallenge(
        challenge_id=challenge_id,
        code_mac=_mac(key, challenge_id, code),
        expires_at_utc=issued_at + timedelta(seconds=ttl_seconds),
        attempts_remaining=max_attempts,
        max_attempts=max_attempts,
    )
    return OtpIssue(challenge=challenge, code=code)


def verify_otp_challenge(
    *,
    challenge: OtpChallenge,
    submitted_code: str,
    secret: str | bytes,
    now: datetime | None = None,
) -> OtpVerification:
    key = _secret_bytes(secret)
    current = _utc_now(now)
    if not isinstance(challenge, OtpChallenge):
        raise ValueError("OTP_CHALLENGE_INVALID")
    if challenge.consumed:
        return OtpVerification(False, "OTP_ALREADY_CONSUMED", challenge.attempts_remaining, True)
    if current >= challenge.expires_at_utc:
        challenge.consumed = True
        return OtpVerification(False, "OTP_EXPIRED", challenge.attempts_remaining, True)
    if challenge.attempts_remaining <= 0:
        challenge.consumed = True
        return OtpVerification(False, "OTP_ATTEMPTS_EXHAUSTED", 0, True)

    well_formed = (
        isinstance(submitted_code, str)
        and len(submitted_code) == OTP_DIGITS
        and submitted_code.isascii()
        and submitted_code.isdigit()
    )
    candidate = submitted_code if well_formed else "0" * OTP_DIGITS
    matches = hmac.compare_digest(challenge.code_mac, _mac(key, challenge.challenge_id, candidate))
    if not well_formed or not matches:
        challenge.attempts_remaining -= 1
        if challenge.attempts_remaining == 0:
            challenge.consumed = True
            return OtpVerification(False, "OTP_ATTEMPTS_EXHAUSTED", 0, True)
        return OtpVerification(False, "OTP_INVALID", challenge.attempts_remaining, False)

    challenge.consumed = True
    challenge.verified_at_utc = current
    return OtpVerification(True, "OTP_VERIFIED_PENDING_PERSISTENCE", challenge.attempts_remaining, True)


def otp_may_authorize_attendance(challenge: OtpChallenge) -> bool:
    """Always false in this in-memory phase; later Gate owns authorization."""
    return False
