"""Offline tests for Toast order requests and normalized pagination."""
from datetime import datetime, timedelta, timezone

import pytest

from modules.integrations_runtime.toast_orders import collect_toast_orders


GUID = "4622e7a9-b4be-3fef-9220-b3dad273e0b4"
START = datetime(2026, 1, 2, 8, 0, tzinfo=timezone(timedelta(hours=-6)))
END = START + timedelta(hours=1)


def _run(fetch, **kwargs):
    options = dict(restaurant_guid=GUID, start=START, end=END,
                   page_size=2, max_pages=3, max_window=timedelta(days=1))
    options.update(kwargs)
    return collect_toast_orders(fetch, **options)


def test_request_scope_and_pagination():
    requests = []

    def fetch(path, headers, query):
        requests.append((path, headers, query))
        if query["page"] == 1:
            return b'[{"guid":"a"}]', True
        return b'[{"guid":"b"},{"guid":"c"}]', False

    assert _run(fetch) == [{"guid": "a"}, {"guid": "b"}, {"guid": "c"}]
    for page, (path, headers, query) in enumerate(requests, 1):
        assert path == "/orders/v2/ordersBulk"
        assert headers == {"Toast-Restaurant-External-ID": GUID}
        assert query == {"startDate": "2026-01-02T14:00:00.000Z",
                         "endDate": "2026-01-02T15:00:00.000Z",
                         "page": page, "pageSize": 2}
    assert len(requests) == 2


def test_empty_final_page():
    assert _run(lambda *_: (b"[]", False)) == []


@pytest.mark.parametrize("kwargs", [
    {"restaurant_guid": "not-a-guid"},
    {"restaurant_guid": "00000000-0000-0000-0000-000000000000"},
    {"start": START.replace(tzinfo=None)},
    {"start": START.replace(microsecond=1)},
    {"end": START},
    {"start": datetime(2015, 12, 1, tzinfo=timezone.utc)},
    {"max_window": timedelta(minutes=1)},
    {"max_window": timedelta(days=29)},
    {"page_size": 101},
    {"page_size": True},
    {"max_pages": 0},
])
def test_invalid_request_never_fetches(kwargs):
    with pytest.raises(ValueError):
        _run(lambda *_: pytest.fail("Unexpected request"), **kwargs)


@pytest.mark.parametrize("response", [
    (b'{}', False), (b'[1]', False), (b'bad json', False),
    (b'[{"x":NaN}]', False), (b'[{"x":1,"x":2}]', False),
    (b'[{}, {}, {}]', False), (b'[]', True), (b'[]', 0),
    ("[]", False),
])
def test_invalid_response_fails_closed(response):
    with pytest.raises(ValueError):
        _run(lambda *_: response)


def test_page_limit_fails_without_partial_result():
    pages = []

    def fetch(path, headers, query):
        pages.append(query["page"])
        return b'[{}]', True

    with pytest.raises(ValueError, match="Page limit"):
        _run(fetch, max_pages=2)
    assert pages == [1, 2]
