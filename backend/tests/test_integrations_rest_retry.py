import pytest

from modules.integrations_runtime.rest_retry import retry_rest_read
from modules.integrations_runtime.rest_transport import RestHTTPError, RestTransportError


class FakeClock:
    def __init__(self):
        self.now = 0
        self.delays = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.delays.append(seconds)
        self.now += seconds


def _run(read, fake, **kwargs):
    options = dict(max_attempts=4, budget_seconds=20, base_delay=1,
                   max_delay=3, clock=fake.clock, sleep=fake.sleep,
                   jitter=lambda: 1)
    options.update(kwargs)
    return retry_rest_read(read, **options)


def test_transient_retry_and_capped_backoff():
    fake = FakeClock()
    calls = []

    def read(remaining):
        calls.append(remaining)
        if len(calls) < 4:
            raise RestHTTPError(503)
        return b"ok"

    assert _run(read, fake) == b"ok"
    assert fake.delays == [1, 2, 3]
    assert calls == [20, 19, 17, 14]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409, 422])
def test_permanent_http_errors_not_retried(status):
    fake = FakeClock()
    calls = []

    def read(remaining):
        calls.append(remaining)
        raise RestHTTPError(status)

    with pytest.raises(RestHTTPError):
        _run(read, fake)
    assert len(calls) == 1
    assert fake.delays == []


def test_security_failure_not_retried():
    fake = FakeClock()

    def read(remaining):
        raise RestTransportError("Non-public DNS result")

    with pytest.raises(RestTransportError):
        _run(read, fake)
    assert fake.delays == []


def test_attempt_limit():
    fake = FakeClock()

    def read(remaining):
        raise RestHTTPError(503)

    with pytest.raises(RestHTTPError):
        _run(read, fake, max_attempts=2)
    assert fake.delays == [1]


def test_budget_rejects_delay():
    fake = FakeClock()

    def read(remaining):
        fake.now += 0.5
        raise RestHTTPError(503)

    with pytest.raises(RestHTTPError):
        _run(read, fake, budget_seconds=1)
    assert fake.delays == []


def test_jitter():
    fake = FakeClock()

    def read(remaining):
        raise RestHTTPError(503)

    with pytest.raises(RestHTTPError):
        _run(read, fake, max_attempts=2, jitter=lambda: 0)
    assert fake.delays == [0.5]


@pytest.mark.parametrize("options", [
    {"max_attempts": 0}, {"budget_seconds": float("inf")},
    {"base_delay": 0}, {"max_delay": 0.5},
])
def test_invalid_limits(options):
    with pytest.raises(ValueError):
        _run(lambda _: pytest.fail("Unexpected read"), FakeClock(), **options)


def test_retry_after_is_minimum_not_capped_by_local_backoff():
    fake = FakeClock()
    calls = []

    def read(remaining):
        calls.append(remaining)
        if len(calls) == 1:
            raise RestHTTPError(429, retry_after_seconds=7)
        return b"ok"

    assert _run(read, fake) == b"ok"
    assert fake.delays == [7]
    assert calls == [20, 13]


def test_retry_after_beyond_budget_does_not_retry_early():
    fake = FakeClock()
    calls = []

    def read(remaining):
        calls.append(remaining)
        raise RestHTTPError(503, retry_after_seconds=20)

    with pytest.raises(RestHTTPError):
        _run(read, fake)
    assert fake.delays == []
    assert len(calls) == 1


@pytest.mark.parametrize("minimum", [float("inf"), float("nan"), -1, "invalid"])
def test_invalid_retry_after_metadata_does_not_retry(minimum):
    fake = FakeClock()

    def read(remaining):
        raise RestHTTPError(429, retry_after_seconds=minimum)

    with pytest.raises(RestHTTPError):
        _run(read, fake)
    assert fake.delays == []
