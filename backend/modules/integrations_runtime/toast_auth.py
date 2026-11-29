"""Pure Toast machine-client authentication contract.

The caller supplies an authorized connection and resolves credentials from
the canonical secret store. These functions perform no HTTP, logging,
persistence, token caching, scope authorization or JWT verification.
The login body and returned access token are sensitive.
"""
import json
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
