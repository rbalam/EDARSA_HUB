"""Bounded retry policy for idempotent REST reads only.

The budget governs admission of attempts and delays, not cancellation of
an in-flight operation. The caller must enforce its own transport deadline.
"""
import math
import random
import time

from .rest_transport import RestHTTPError

_TRANSIENT = frozenset({408, 429, 500, 502, 503, 504})


def retry_rest_read(read, *, max_attempts, budget_seconds, base_delay,
                    max_delay, clock=time.monotonic, sleep=time.sleep,
                    jitter=random.random):
    if type(max_attempts) is not int or max_attempts < 1:
        raise ValueError("Invalid attempt limit")
    limits = (budget_seconds, base_delay, max_delay)
    if any(type(x) not in (int, float) or not math.isfinite(x) or x <= 0
           for x in limits) or base_delay > max_delay:
        raise ValueError("Invalid retry limits")
    started = clock()
    delay = base_delay
    last_error = None
    for attempt in range(max_attempts):
        remaining = budget_seconds - (clock() - started)
        if remaining <= 0:
            if last_error is not None:
                raise last_error
            raise TimeoutError("REST retry budget exhausted")
        try:
            return read(remaining)
        except RestHTTPError as exc:
            if exc.status_code not in _TRANSIENT or attempt + 1 == max_attempts:
                raise
            last_error = exc
            fraction = jitter()
            if type(fraction) not in (int, float) or not 0 <= fraction <= 1:
                raise ValueError("Invalid retry jitter")
            wait = delay * (0.5 + 0.5 * fraction)
            minimum = exc.retry_after_seconds
            if minimum is not None:
                if (type(minimum) not in (int, float)
                        or not math.isfinite(minimum) or minimum < 0):
                    raise
                wait = max(wait, minimum)
            remaining = budget_seconds - (clock() - started)
            if wait >= remaining:
                raise
            sleep(wait)
            delay = min(max_delay, delay * 2)
    raise RuntimeError("Unreachable retry state")
