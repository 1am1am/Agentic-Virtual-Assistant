"""Unit tests for app/llm/quota.py: the token bucket (no real waiting).

Owner: M1 | Layer: L0 | Status: implemented (T1.6 chunk B)
Module doc: docs/modules/M01_Platform_and_LLM_Gateway.md
"""

import pytest

from app.llm.quota import TokenBucket


class Clock:
    """A manual clock whose `sleep` advances time and records the waits."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make(capacity: int) -> tuple[TokenBucket, Clock]:
    clock = Clock()
    return TokenBucket(capacity, clock=clock.time, sleep=clock.sleep), clock


def test_capacity_is_available_as_a_burst() -> None:
    bucket, clock = make(3)
    assert [bucket.acquire(max_wait_seconds=0) for _ in range(4)] == [True, True, True, False]
    assert clock.sleeps == []
    assert bucket.capacity == 3


def test_tokens_refill_evenly_over_a_minute() -> None:
    bucket, clock = make(6)  # one token per 10 s
    for _ in range(6):
        assert bucket.acquire(max_wait_seconds=0)
    clock.now = 9.9
    assert not bucket.acquire(max_wait_seconds=0)
    clock.now = 10.0
    assert bucket.acquire(max_wait_seconds=0)
    assert not bucket.acquire(max_wait_seconds=0)


def test_refill_never_exceeds_capacity() -> None:
    bucket, clock = make(2)
    clock.now = 3600.0
    assert [bucket.acquire(max_wait_seconds=0) for _ in range(3)] == [True, True, False]


def test_waits_for_a_token_when_the_wait_is_short_enough() -> None:
    bucket, clock = make(6)
    for _ in range(6):
        bucket.acquire(max_wait_seconds=0)
    assert bucket.acquire(max_wait_seconds=10.0)
    assert clock.sleeps == [pytest.approx(10.0)]


def test_refuses_without_reserving_when_the_wait_is_too_long() -> None:
    bucket, clock = make(6)
    for _ in range(6):
        bucket.acquire(max_wait_seconds=0)
    assert not bucket.acquire(max_wait_seconds=5.0)
    assert clock.sleeps == []
    clock.now = 10.0  # the refused call took nothing: the next token is still available
    assert bucket.acquire(max_wait_seconds=0)


def test_reservations_queue_up() -> None:
    # Two callers reserve before either wakes up: no time passes between them (sleep is recorded
    # but does not advance the clock).
    clock_no_sleep = Clock()
    waits: list[float] = []
    queued = TokenBucket(6, clock=clock_no_sleep.time, sleep=waits.append)
    for _ in range(6):
        queued.acquire(max_wait_seconds=0)
    assert queued.acquire(max_wait_seconds=60.0)
    assert queued.acquire(max_wait_seconds=60.0)
    assert waits == [pytest.approx(10.0), pytest.approx(20.0)]


def test_capacity_must_be_positive() -> None:
    with pytest.raises(ValueError):
        TokenBucket(0)
