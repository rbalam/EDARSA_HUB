"""Pure request-target policy for external REST integrations.

This module performs no DNS, HTTP, credential or database operations.
The transport must disable automatic redirects and independently enforce
its network egress policy (including resolved addresses).
"""
import re

_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)
_ORIGIN = re.compile(r"https://([A-Za-z0-9.-]+)(?::443)?/?", re.ASCII)
_PATH = re.compile(r"/(?:[A-Za-z0-9._~-]+(?:/[A-Za-z0-9._~-]+)*/?)?", re.ASCII)


def _canonical_host(value):
    if not isinstance(value, str) or not value.isascii():
        raise ValueError("Invalid REST host")
    host = value.lower()
    labels = host.split(".")
    if (
        len(host) > 253
        or len(labels) < 2
        or not all(_LABEL.fullmatch(label) for label in labels)
        or not labels[-1][0].isalpha()
    ):
        raise ValueError("Invalid REST host")
    return host


def build_rest_url(origin, path, *, allowed_hosts):
    """Build an HTTPS URL from trusted host configuration and a relative path.

    Only DNS hostnames on the exact allowlist are accepted. Query parameters
    must be passed separately to the transport, not embedded in the path.
    """
    if not isinstance(origin, str):
        raise ValueError("Invalid REST origin")
    match = _ORIGIN.fullmatch(origin)
    if match is None:
        raise ValueError("Invalid REST origin")
    host = _canonical_host(match.group(1))
    if not isinstance(allowed_hosts, (tuple, list, set, frozenset)):
        raise ValueError("Invalid REST allowlist")
    if host not in {_canonical_host(entry) for entry in allowed_hosts}:
        raise ValueError("REST host not authorized")
    if not isinstance(path, str) or not _PATH.fullmatch(path):
        raise ValueError("Invalid REST path")
    if any(segment in (".", "..") for segment in path.split("/")):
        raise ValueError("Invalid REST path segment")
    return "https://" + host + path


def require_non_redirect(status_code):
    """Reject all 3xx responses; the caller must disable redirects in HTTP."""
    if type(status_code) is not int or not 100 <= status_code <= 599:
        raise ValueError("Invalid HTTP status")
    if 300 <= status_code < 400:
        raise ValueError("REST redirects are not permitted")
