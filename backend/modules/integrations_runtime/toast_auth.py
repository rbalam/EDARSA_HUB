"""Pure Toast machine-client authentication contract.

The caller supplies an authorized connection and resolves credentials from
the canonical secret store. These functions perform no HTTP, logging,
persistence, token caching, scope authorization or JWT verification.
The login body and returned access token are sensitive.
"""
import json
import math
import re
from dataclasses import dataclass, field

from .rest_request_policy import build_rest_url


AUTH_PATH = "/authentication/v1/authentication/login"
_USER_ACCESS_TYPE = "TOAST_MACHINE_CLIENT"
_BEARER = re.compile(r"[A-Za-z0-9._~+/=-]+", re.ASCII)


def _positive_limit(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Invalid Toast authentication limit")
    return value


def _credential(value, limit):
    if (not isinstance(value, str) or not 0 < len(value) <= limit
            or any(ord(c) < 33 or ord(c) > 126 for c in value)):
        raise ValueError("Invalid Toast machine credential")
    return value


def build_toast_login(origin, *, allowed_hosts, client_id, client_secret,
                      max_credential_chars, max_request_bytes):
    """Return the authorized-origin URL and sensitive JSON request bytes.

    The eventual transport must POST application/json to this exact target
    with no redirects and must not attach a restaurant header or log bodies.
    """
    url = build_rest_url(origin, AUTH_PATH, allowed_hosts=allowed_hosts)
    limit = _positive_limit(max_credential_chars)
    _positive_limit(max_request_bytes)
    body = json.dumps({
        "clientId": _credential(client_id, limit),
        "clientSecret": _credential(client_secret, limit),
        "userAccessType": _USER_ACCESS_TYPE,
    }, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    if len(body) > max_request_bytes:
        raise ValueError("Toast authentication request limit exceeded")
    return url, body


@dataclass(frozen=True, repr=False)
class ToastAuthentication:
    """Sensitive in-memory credential, not a grant of BOS authorization."""
    access_token: str = field(repr=False)
    expires_in: int
    scope: str | None = field(repr=False)


def _unique_object(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Duplicate JSON field")
        obj[key] = value
    return obj


def _reject_constant(_):
    raise ValueError("Invalid JSON constant")


def parse_toast_authentication(body, *, max_response_bytes, max_token_chars,
                               max_expires_seconds, max_scope_chars):
    """Validate a successful, bounded authentication response offline.

    Expiration is a relative lifetime, not a calculated cache deadline.
    The caller must account for elapsed request time, clock policy and
    provider renewal limits. Scope is descriptive only; do not authorize
    any restaurant or operation from it or from unverified JWT claims.
    """
    for limit in (max_response_bytes, max_token_chars,
                  max_expires_seconds, max_scope_chars):
        _positive_limit(limit)
    if type(body) is not bytes or not 0 < len(body) <= max_response_bytes:
        raise ValueError("Invalid Toast authentication response size")
    try:
        result = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object,
                            parse_constant=_reject_constant)
        if not isinstance(result, dict) or result.get("status") != "SUCCESS":
            raise ValueError
        token = result.get("token")
        if not isinstance(token, dict) or token.get("tokenType") != "Bearer":
            raise ValueError
        access = token.get("accessToken")
        expiry = token.get("expiresIn")
        scope = token.get("scope")
        if (not isinstance(access, str) or not 0 < len(access) <= max_token_chars
                or _BEARER.fullmatch(access) is None
                or type(expiry) is not int or not 0 < expiry <= max_expires_seconds):
            raise ValueError
        if scope is not None and (
            not isinstance(scope, str) or len(scope) > max_scope_chars
            or any(ord(c) < 32 or ord(c) > 126 for c in scope)
        ):
            raise ValueError
        # Internal-use tokens and arbitrary provider metadata are discarded.
        return ToastAuthentication(access, expiry, scope)
    except (ValueError, UnicodeError, RecursionError, OverflowError):
        raise ValueError("Invalid Toast authentication response") from None


@dataclass(frozen=True, repr=False)
class ToastCredentialIdentity:
    """Opaque canonical identifiers, not the credential or an authorization."""
    connection_id: str
    environment: str
    credential_identity: str
    credential_version: str

    def __post_init__(self):
        if any(not isinstance(value, str) or not value
               or value != value.strip()
               or any(ord(c) < 33 or ord(c) > 126 for c in value)
               for value in (self.connection_id, self.environment,
                             self.credential_identity, self.credential_version)):
            raise ValueError("Invalid Toast credential identity")


def _monotonic_sample(value):
    if type(value) not in (int, float) or value < 0:
        raise ValueError("Invalid Toast monotonic sample")
    try:
        result = float(value)
    except OverflowError:
        raise ValueError("Invalid Toast monotonic sample") from None
    if not math.isfinite(result):
        raise ValueError("Invalid Toast monotonic sample")
    return result


@dataclass(frozen=True, repr=False)
class ToastTokenLease:
    """Process-local value only; never serialize, log or persist this lease.

    The caller must obtain the current canonical identity and authorize
    every use. Samples must come from the same monotonic clock and process.
    Carry forward the lease returned by evaluate_toast_lease so the
    monotonic high-water mark is not lost. This is not a cache, a lock,
    a credential resolver or a distributed quota mechanism.
    """
    identity: ToastCredentialIdentity
    authentication: ToastAuthentication
    renew_at: float
    last_observed: float

    def __post_init__(self):
        if (type(self.identity) is not ToastCredentialIdentity
                or type(self.authentication) is not ToastAuthentication
                or not isinstance(self.authentication.access_token, str)
                or _BEARER.fullmatch(self.authentication.access_token) is None
                or type(self.authentication.expires_in) is not int
                or self.authentication.expires_in <= 0):
            raise ValueError("Invalid Toast token lease")
        deadline = _monotonic_sample(self.renew_at)
        observed = _monotonic_sample(self.last_observed)
        if deadline <= observed:
            raise ValueError("Toast token lease no longer reusable")


def create_toast_lease(authentication, *, identity, started_at, completed_at,
                       renewal_margin_seconds):
    """Compute a conservative reuse cutoff from the start of authentication.

    Clock values are injected by the caller. The margin includes the
    caller's required minimum remaining request lifetime.
    """
    if (type(authentication) is not ToastAuthentication
            or type(identity) is not ToastCredentialIdentity
            or type(authentication.expires_in) is not int
            or authentication.expires_in <= 0):
        raise ValueError("Invalid Toast authentication lease input")
    start = _monotonic_sample(started_at)
    end = _monotonic_sample(completed_at)
    margin = _monotonic_sample(renewal_margin_seconds)
    if end < start:
        raise ValueError("Toast monotonic clock regressed")
    if margin >= authentication.expires_in:
        raise ValueError("Invalid Toast renewal margin")
    try:
        cutoff = start + (authentication.expires_in - margin)
    except OverflowError:
        raise ValueError("Invalid Toast lease deadline") from None
    if not math.isfinite(cutoff) or cutoff <= end:
        raise ValueError("Toast token lease no longer reusable")
    return ToastTokenLease(identity, authentication, cutoff, end)


def evaluate_toast_lease(lease, *, current_identity, observed_at):
    """Return an updated reusable lease, or None on rotation or expiry.

    A regressing clock is an error, not a signal to renew automatically.
    The caller must discard invalid leases and separately coordinate any
    renewal under the canonical authorization and admission policy.
    """
    if (type(lease) is not ToastTokenLease
            or type(current_identity) is not ToastCredentialIdentity):
        raise ValueError("Invalid Toast token lease context")
    now = _monotonic_sample(observed_at)
    if now < lease.last_observed:
        raise ValueError("Toast monotonic clock regressed")
    if current_identity != lease.identity or now >= lease.renew_at:
        return None
    return ToastTokenLease(lease.identity, lease.authentication,
                           lease.renew_at, now)
