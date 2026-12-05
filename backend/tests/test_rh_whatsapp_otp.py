from datetime import datetime, timedelta, timezone
import pytest

from modules.rh.whatsapp_otp import (
    DEFAULT_MAX_ATTEMPTS,
    DEFAULT_TTL_SECONDS,
    issue_otp_challenge,
    otp_may_authorize_attendance,
    verify_otp_challenge,
)

SECRET = "unit-test-only-secret-with-at-least-32-bytes"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)


def test_issue_generates_six_digit_code_and_stores_only_mac():
    issued = issue_otp_challenge(secret=SECRET, now=NOW)
    assert len(issued.code) == 6 and issued.code.isascii() and issued.code.isdigit()
    assert issued.challenge.code_mac != issued.code.encode()
    assert issued.challenge.expires_at_utc == NOW + timedelta(seconds=DEFAULT_TTL_SECONDS)
    assert issued.challenge.attempts_remaining == DEFAULT_MAX_ATTEMPTS
    assert issued.challenge.persistence_status == "NOT_PERSISTED"
    assert issued.challenge.delivery_status == "NOT_DELIVERED"
    assert issued.attendance_authorized is False


def test_valid_code_consumes_once_but_never_authorizes_attendance():
    issued = issue_otp_challenge(secret=SECRET, now=NOW)
    result = verify_otp_challenge(
        challenge=issued.challenge, submitted_code=issued.code, secret=SECRET,
        now=NOW + timedelta(seconds=1),
    )
    assert result.valid is True
    assert result.reason == "OTP_VERIFIED_PENDING_PERSISTENCE"
    assert result.consumed is True
    assert issued.challenge.verified_at_utc == NOW + timedelta(seconds=1)
    assert otp_may_authorize_attendance(issued.challenge) is False
    replay = verify_otp_challenge(
        challenge=issued.challenge, submitted_code=issued.code, secret=SECRET,
        now=NOW + timedelta(seconds=2),
    )
    assert replay.reason == "OTP_ALREADY_CONSUMED"
    assert replay.valid is False


def test_wrong_codes_decrement_attempts_and_consume_on_last_failure():
    issued = issue_otp_challenge(secret=SECRET, now=NOW, max_attempts=2)
    first = verify_otp_challenge(challenge=issued.challenge, submitted_code="000000",
                                 secret=SECRET, now=NOW + timedelta(seconds=1))
    assert first.reason == "OTP_INVALID" and first.attempts_remaining == 1
    second = verify_otp_challenge(challenge=issued.challenge, submitted_code="111111",
                                  secret=SECRET, now=NOW + timedelta(seconds=2))
    assert second.reason == "OTP_ATTEMPTS_EXHAUSTED"
    assert second.consumed is True and second.attempts_remaining == 0


def test_expired_challenge_is_consumed_and_rejected():
    issued = issue_otp_challenge(secret=SECRET, now=NOW, ttl_seconds=60)
    result = verify_otp_challenge(challenge=issued.challenge, submitted_code=issued.code,
                                  secret=SECRET, now=NOW + timedelta(seconds=60))
    assert result.reason == "OTP_EXPIRED" and result.consumed is True


def test_wrong_secret_does_not_verify():
    issued = issue_otp_challenge(secret=SECRET, now=NOW)
    result = verify_otp_challenge(challenge=issued.challenge, submitted_code=issued.code,
                                  secret="different-secret-also-at-least-32-bytes", now=NOW)
    assert result.reason == "OTP_INVALID" and result.valid is False


@pytest.mark.parametrize("bad_code", ["12345", "1234567", "１２３４５６", "", None, 123456])
def test_invalid_code_format_fails_closed(bad_code):
    issued = issue_otp_challenge(secret=SECRET, now=NOW)
    result = verify_otp_challenge(challenge=issued.challenge, submitted_code=bad_code,
                                  secret=SECRET, now=NOW)
    assert result.valid is False and result.reason == "OTP_INVALID"


@pytest.mark.parametrize(
    "kwargs,error",
    [
        ({"secret": "short"}, "OTP_SECRET_TOO_SHORT"),
        ({"ttl_seconds": 30}, "OTP_TTL_OUT_OF_RANGE"),
        ({"ttl_seconds": 700}, "OTP_TTL_OUT_OF_RANGE"),
        ({"max_attempts": 0}, "OTP_ATTEMPTS_OUT_OF_RANGE"),
        ({"max_attempts": 99}, "OTP_ATTEMPTS_OUT_OF_RANGE"),
    ],
)
def test_rejects_unsafe_issue_configuration(kwargs, error):
    options = {"secret": SECRET, "now": NOW}
    options.update(kwargs)
    with pytest.raises(ValueError, match=error):
        issue_otp_challenge(**options)


def test_naive_datetime_is_rejected():
    with pytest.raises(ValueError, match="TIME_MUST_BE_TIMEZONE_AWARE"):
        issue_otp_challenge(secret=SECRET, now=datetime(2026, 12, 1, 12, 0))
