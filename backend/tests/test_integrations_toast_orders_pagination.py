"""Hermetic tests of the Toast Link contract and transport composition."""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import pytest

from modules.integrations_runtime.toast_orders_pagination import (
    collect_scoped_toast_orders,
    toast_has_next,
)


ORIGIN = "https://api.example.com"
PATH = "/orders/v2/ordersBulk"
HOSTS = {"api.example.com", "other.example.com"}
GUID = "4622e7a9-b4be-3fef-9220-b3dad273e0b4"
START = datetime(2026, 1, 2, 14, tzinfo=timezone.utc)
END = START + timedelta(hours=1)
QUERY = {"startDate": "2026-01-02T14:00:00.000Z",
         "endDate": "2026-01-02T15:00:00.000Z", "page": 1, "pageSize": 2}


def _link(page=2, relation="next", origin=ORIGIN, path=PATH, **overrides):
    query = dict(QUERY, page=page)
    query.update(overrides)
    return f'<{origin}{path}?{urlencode(query)}>; rel="{relation}"'


def _next(*links, query=QUERY, max_link_bytes=4096):
    return toast_has_next(links, origin=ORIGIN, allowed_hosts=HOSTS,
                          query=query, max_link_bytes=max_link_bytes)


def test_valid_next_links_and_final_page():
    assert _next(_link())
    assert _next(_link(origin=""))
    assert _next(_link(origin="https://API.EXAMPLE.COM:443"))
    assert _next(_link() + ", " + _link(page=4, relation="last"))
    assert not _next()
    assert not _next(_link(page=1, relation="last"))


@pytest.mark.parametrize("link", [
    _link(origin="https://other.example.com"),
    _link(origin="http://api.example.com"),
    _link(origin="https://api.example.com:444"),
    _link(origin="https://user@api.example.com"),
    _link(origin="//api.example.com"),
    _link(path="/orders/v2/other"),
    _link(path="/orders/v2/../ordersBulk"),
    _link(page=1), _link(page=3), _link(page=0),
    _link(page="02"), _link(pageSize=3),
    _link(startDate="2026-01-01T00:00:00.000Z"),
    _link(restaurantGuid=GUID),
    _link().replace('>; rel=', '&page=2>; rel='),
    _link().replace('>; rel=', '#fragment>; rel='),
    _link().replace('>; rel=', '%zz>; rel='),
    _link(relation="unknown"),
    _link() + ",",
    _link() + '; title="extra"',
    _link() + "\r\n",
])
def test_invalid_links_fail_closed(link):
    with pytest.raises(ValueError):
        _next(link)


def test_ambiguous_or_inconsistent_links_fail_closed():
    for values in [
        (_link(), _link()),
        (_link(page=3, relation="last"),),
        (_link(), _link(page=1, relation="last")),
        (_link(page=1, relation="prev"),),
    ]:
        with pytest.raises(ValueError):
            _next(*values)


def test_link_limit():
    with pytest.raises(ValueError, match="limit"):
        _next(_link(), max_link_bytes=8)


def _collect(get_response, **overrides):
    options = dict(origin=ORIGIN, allowed_hosts=HOSTS,
                   bearer_token="test-token", timeout=3,
                   max_response_bytes=4096, max_link_bytes=4096,
                   restaurant_guid=GUID, start=START, end=END,
                   page_size=2, max_pages=3, max_window=timedelta(days=1))
    options.update(overrides)
    return collect_scoped_toast_orders(get_response, **options)


def test_transport_is_injected_and_requests_rebuilt():
    calls = []

    def get_response(origin, path, **kwargs):
        calls.append((origin, path, kwargs))
        if kwargs["query"]["page"] == 1:
            return b'[{"guid":"a"}]', (_link(),)
        return b'[{"guid":"b"}]', ()

    assert _collect(get_response) == [{"guid": "a"}, {"guid": "b"}]
    assert len(calls) == 2
    for page, (origin, path, kwargs) in enumerate(calls, 1):
        assert (origin, path) == (ORIGIN, PATH)
        assert kwargs["scope_headers"] == {"Toast-Restaurant-External-ID": GUID}
        assert kwargs["query"] == dict(QUERY, page=page)
        assert kwargs["bearer_token"] == "test-token"


def test_malicious_link_never_causes_second_request():
    calls = []

    def get_response(*args, **kwargs):
        calls.append(kwargs["query"]["page"])
        return b'[{}]', (_link(origin="https://other.example.com"),)

    with pytest.raises(ValueError):
        _collect(get_response)
    assert calls == [1]


def test_missing_credential_fails_before_transport():
    with pytest.raises(ValueError):
        _collect(lambda *_: pytest.fail("Unexpected transport"), bearer_token=None)
