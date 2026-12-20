"""Unit tests for the proactive client-side rate limiter."""

import threading
import time

import pytest

from legifrance_mcp.src import rate_limit as rl
from legifrance_mcp.src.rate_limit import (
    SlidingWindowLimiter,
    judilibre_limiter,
    legifrance_limiter,
    wrap_with_rate_limit,
)


def run_concurrently(funcs, timeout=5):
    """Run zero-arg callables in threads; return (results, exceptions, elapsed)."""
    results: list = [None] * len(funcs)
    exceptions: list = [None] * len(funcs)

    def worker(index, fn):
        try:
            results[index] = fn()
        except Exception as exc:  # noqa: BLE001 - captured for assertions
            exceptions[index] = exc

    threads = [
        threading.Thread(target=worker, args=(i, fn)) for i, fn in enumerate(funcs)
    ]
    start = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout)
    return results, exceptions, time.monotonic() - start


class TestSlidingWindowLimiter:
    def test_allows_calls_up_to_the_limit_without_delay(self):
        limiter = SlidingWindowLimiter(calls=3, period=10.0)

        start = time.monotonic()
        for _ in range(3):
            limiter.acquire()
        elapsed = time.monotonic() - start

        assert elapsed < 0.5

    def test_delays_calls_beyond_the_limit_until_the_window_clears(self):
        limiter = SlidingWindowLimiter(calls=2, period=0.2)

        start = time.monotonic()
        limiter.acquire()
        limiter.acquire()
        limiter.acquire()  # third call within the same 0.2s window must wait
        elapsed = time.monotonic() - start

        assert elapsed >= 0.2

    def test_independent_limiters_do_not_share_state(self):
        limiter_a = SlidingWindowLimiter(calls=1, period=10.0)
        limiter_b = SlidingWindowLimiter(calls=1, period=10.0)

        start = time.monotonic()
        limiter_a.acquire()
        limiter_b.acquire()
        elapsed = time.monotonic() - start

        # limiter_b has its own window, so it isn't throttled by limiter_a.
        assert elapsed < 0.5

    def test_concurrent_calls_are_serialized_through_the_window(self):
        limiter = SlidingWindowLimiter(calls=1, period=0.2)

        _, _, elapsed = run_concurrently([lambda: limiter.acquire()] * 3)

        assert elapsed >= 0.4  # 3 calls at 1/0.2s each take >= 2 full windows

    def test_shared_window_across_different_functions(self):
        """The regression this module exists for: two different Légifrance-
        backed tools must draw from ONE window, not get their own each."""
        limiter = SlidingWindowLimiter(calls=2, period=0.3)
        tool_a = wrap_with_rate_limit(lambda: "a", limiter)
        tool_b = wrap_with_rate_limit(lambda: "b", limiter)

        results, exceptions, elapsed = run_concurrently([tool_a, tool_b, tool_b])

        assert exceptions == [None, None, None]
        assert results == ["a", "b", "b"]
        # 3 calls on one 2-per-0.3s window: the third must wait ~0.3s.
        assert elapsed >= 0.25

    def test_separate_limiters_let_different_tools_burst(self):
        """Contrast case proving the test above measures sharing: with two
        independent windows, the same 3 calls finish without delay."""
        limiter_a = SlidingWindowLimiter(calls=2, period=0.3)
        limiter_b = SlidingWindowLimiter(calls=2, period=0.3)
        tool_a = wrap_with_rate_limit(lambda: "a", limiter_a)
        tool_b = wrap_with_rate_limit(lambda: "b", limiter_b)

        _, _, elapsed = run_concurrently([tool_a, tool_b, tool_b])

        assert elapsed < 0.25

    def test_invalid_parameters_rejected(self):
        with pytest.raises(ValueError, match="calls must be positive"):
            SlidingWindowLimiter(calls=0, period=1.0)
        with pytest.raises(ValueError, match="period must be positive"):
            SlidingWindowLimiter(calls=1, period=0)


class TestWrapWithRateLimit:
    def test_preserves_return_value_and_propagates_exceptions(self):
        limiter = SlidingWindowLimiter(calls=5, period=1.0)

        def fn(x):
            if x < 0:
                raise ValueError("negative")
            return x * 2

        wrapped = wrap_with_rate_limit(fn, limiter)

        assert wrapped(3) == 6
        with pytest.raises(ValueError, match="negative"):
            wrapped(-1)

    def test_acquires_one_slot_per_invocation(self):
        calls = []

        class CountingLimiter(SlidingWindowLimiter):
            def acquire(self):
                calls.append(time.monotonic())

        limiter = CountingLimiter(calls=100, period=1.0)
        wrapped = wrap_with_rate_limit(lambda: "ok", limiter)

        wrapped()
        wrapped()

        assert len(calls) == 2


class TestSharedInstances:
    def test_legifrance_limiter_matches_published_quota(self):
        assert isinstance(legifrance_limiter, SlidingWindowLimiter)
        assert legifrance_limiter.calls == rl.LEGIFRANCE_CALLS_PER_SECOND
        assert legifrance_limiter.period == 1.0

    def test_judilibre_limiter_matches_published_quota(self):
        assert isinstance(judilibre_limiter, SlidingWindowLimiter)
        assert judilibre_limiter.calls == rl.JUDILIBRE_CALLS_PER_SECOND
        assert judilibre_limiter.period == 1.0

    def test_api_families_have_distinct_windows(self):
        assert legifrance_limiter is not judilibre_limiter
