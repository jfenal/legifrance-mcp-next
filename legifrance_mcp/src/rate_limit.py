"""Proactive client-side rate limiting for PISTE-backed API calls.

PISTE enforces its own per-application quotas (not configurable, not
negotiable): every Légifrance endpoint is throttled to 2 requests/second
and 25,000 requests/day, under a looser 20 requests/second and 1,000,000
requests/day account-wide ceiling. Judilibre only has the looser pair: 20
requests/second and 1,000,000 requests/day. The per-second numbers are
the ones that matter for an interactively-used MCP server; the daily caps
are tracked by PISTE itself and surface as 429s (which pylegifrance's own
client already retries with exponential backoff) long before a normal
session could approach them.

Enforcement lives at the HTTP-client boundary (LegifranceClient.call_api /
JudilibreClient.get, wrapped in legifrance_client.py) rather than on the
tool functions:

* One shared limiter instance per API family (see legifrance_limiter /
  judilibre_limiter below) -- a per-tool limiter would let the five
  Légifrance-backed tools issue up to 10 req/s aggregate against PISTE's
  2 req/s per-application quota.
* A single tool call can make several API requests (get_text_history up
  to 3, get_article 2), so counting per tool invocation would undercount.
  Wrapping call_api counts every actual HTTP request.

pylegifrance is synchronous (requests-based), so the limiter is too:
acquire() blocks the calling thread. Waiters serialize on the lock, which
keeps the check-then-record step race-free and avoids a thundering herd
at window boundaries.
"""

import threading
import time
from functools import wraps
from typing import Any, Callable, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

# PISTE's published per-second quotas (see module docstring).
LEGIFRANCE_CALLS_PER_SECOND = 2
JUDILIBRE_CALLS_PER_SECOND = 20


class SlidingWindowLimiter:
    """Thread-safe sliding-window rate limiter with a blocking acquire().

    Uses a sliding-window call log (not a fixed-window reset) so a burst
    can't occur right at a window boundary. All functions sharing one
    instance share one window -- that sharing is the point: every
    Légifrance-backed tool must be throttled against the same quota.
    """

    def __init__(self, calls: int, period: float) -> None:
        """Configure the window: at most `calls` invocations per `period` seconds."""
        if calls <= 0:
            raise ValueError("calls must be positive")
        if period <= 0:
            raise ValueError("period must be positive")
        self.calls = calls
        self.period = period
        self._call_times: list[float] = []
        self._lock = threading.Lock()

    def acquire(self) -> None:
        """Block until a slot is available, then record this call."""
        with self._lock:
            while True:
                now = time.monotonic()
                self._call_times[:] = [
                    t for t in self._call_times if now - t < self.period
                ]
                if len(self._call_times) < self.calls:
                    self._call_times.append(now)
                    return
                time.sleep(self.period - (now - self._call_times[0]))


# Shared instances: one window for ALL Légifrance-backed tools, one for
# Judilibre. legifrance_client.py wraps the cached clients' HTTP methods
# with these (wrap_with_rate_limit) at construction time.
legifrance_limiter = SlidingWindowLimiter(LEGIFRANCE_CALLS_PER_SECOND, 1.0)
judilibre_limiter = SlidingWindowLimiter(JUDILIBRE_CALLS_PER_SECOND, 1.0)


def wrap_with_rate_limit(func: F, limiter: SlidingWindowLimiter) -> F:
    """Wraps a synchronous callable with the shared `limiter`.

    Every invocation consumes one slot from the shared `limiter` before
    running.
    """

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        limiter.acquire()
        return func(*args, **kwargs)

    return wrapper  # type: ignore[return-value]
