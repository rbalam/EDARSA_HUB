import pytest

from modules.integrations_runtime.rest_request_policy import (
    build_rest_url,
    require_non_redirect,
)


def test_exact_configured_https_destination():
    assert build_rest_url(
        "https://API.example.com:443/", "/v1/orders/abc-123",
        allowed_hosts={"api.example.com"},
    ) == "https://api.example.com/v1/orders/abc-123"


@pytest.mark.parametrize("origin", [
    "http://api.example.com", "https://api.example.com:8443",
    "https://api.example.com@evil.example.com", "https://api.example.com.evil.com",
    "https://127.0.0.1", "https://[::1]", "https://2130706433",
    "https://api.example.com/path", "https://api.example.com?x=1",
    "https://api.example.com#fragment", " https://api.example.com",
    "https://api.example.com\n", "https://api.example.com.",
    "https://api.example.com\\evil.com",
])
def test_reject_invalid_or_unapproved_origin(origin):
    with pytest.raises(ValueError):
        build_rest_url(origin, "/v1", allowed_hosts={"api.example.com"})


@pytest.mark.parametrize("path", [
    "//evil.example.com", "https://evil.example.com", "../v1",
    "/v1/../orders", "/v1/./orders", "/%2e%2e/orders", "/v1%2forders",
    "/v1?x=1", "/v1#fragment", "/v1\\orders", "/v1\n", "/v1//orders",
])
def test_reject_ambiguous_or_absolute_path(path):
    with pytest.raises(ValueError):
        build_rest_url("https://api.example.com", path, allowed_hosts={"api.example.com"})


@pytest.mark.parametrize("allowlist", [[], "api.example.com", {"*.example.com"}, {"127.0.0.1"}])
def test_fail_closed_allowlist(allowlist):
    with pytest.raises(ValueError):
        build_rest_url("https://api.example.com", "/v1", allowed_hosts=allowlist)


@pytest.mark.parametrize("status", [300, 301, 302, 303, 304, 307, 308, 399, True, 99, 600])
def test_reject_redirect_or_invalid_status(status):
    with pytest.raises(ValueError):
        require_non_redirect(status)


@pytest.mark.parametrize("status", [200, 204, 400, 429, 500])
def test_non_redirect_status_left_to_transport(status):
    require_non_redirect(status)
