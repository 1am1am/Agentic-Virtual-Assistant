"""app.core.timeutil: aware UTC now(), to_local(), clock override hook. No database needed."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core import timeutil


@pytest.fixture(autouse=True)
def _restore_clock() -> Iterator[None]:
    yield
    timeutil.set_clock(None)


def test_now_is_aware_utc_and_close_to_the_system_clock() -> None:
    value = timeutil.now()
    assert value.tzinfo is not None
    assert value.utcoffset() == timedelta(0)
    assert abs(datetime.now(UTC) - value) < timedelta(seconds=5)


def test_local_tz_is_ho_chi_minh_utc_plus_7() -> None:
    assert timeutil.LOCAL_TZ.key == "Asia/Ho_Chi_Minh"
    assert datetime(2026, 11, 18, tzinfo=timeutil.LOCAL_TZ).utcoffset() == timedelta(hours=7)


def test_to_local_converts_across_midnight() -> None:
    result = timeutil.to_local(datetime(2026, 11, 18, 17, 0, tzinfo=UTC))
    assert result.isoformat() == "2026-11-19T00:00:00+07:00"


def test_to_local_keeps_the_instant() -> None:
    original = datetime(2026, 12, 4, 1, 30, tzinfo=UTC)
    assert timeutil.to_local(original) == original


def test_to_local_accepts_any_aware_zone() -> None:
    source = datetime(2026, 11, 18, 10, 0, tzinfo=timezone(timedelta(hours=-5)))  # = 15:00 UTC
    assert timeutil.to_local(source).isoformat() == "2026-11-18T22:00:00+07:00"


def test_to_local_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        timeutil.to_local(datetime(2026, 11, 18, 10, 0))


def test_frozen_clock_pins_now_and_restores() -> None:
    moment = datetime(2026, 11, 18, 3, 0, tzinfo=UTC)
    with timeutil.frozen_clock(moment):
        assert timeutil.now() == moment
        assert timeutil.now() == moment
    assert abs(datetime.now(UTC) - timeutil.now()) < timedelta(seconds=5)


def test_frozen_clock_restores_even_after_an_exception() -> None:
    moment = datetime(2020, 1, 1, tzinfo=UTC)
    with pytest.raises(RuntimeError), timeutil.frozen_clock(moment):
        raise RuntimeError("boom")
    assert timeutil.now().year >= 2026


def test_frozen_clock_nests_and_restores_the_outer_clock() -> None:
    outer = datetime(2026, 1, 1, tzinfo=UTC)
    inner = datetime(2027, 1, 1, tzinfo=UTC)
    with timeutil.frozen_clock(outer):
        with timeutil.frozen_clock(inner):
            assert timeutil.now() == inner
        assert timeutil.now() == outer


def test_frozen_clock_rejects_naive_moment() -> None:
    with (
        pytest.raises(ValueError, match="timezone-aware"),
        timeutil.frozen_clock(datetime(2026, 1, 1)),
    ):
        pass


def test_now_converts_a_non_utc_override_to_utc() -> None:
    local = datetime(2026, 11, 18, 7, 0, tzinfo=timeutil.LOCAL_TZ)
    with timeutil.frozen_clock(local):
        result = timeutil.now()
    assert result == local
    assert result.utcoffset() == timedelta(0)
    assert result.hour == 0


def test_set_clock_with_a_callable_and_reset() -> None:
    ticks = iter([datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)])
    timeutil.set_clock(lambda: next(ticks))
    assert timeutil.now().day == 1
    assert timeutil.now().day == 2
    timeutil.set_clock(None)
    assert timeutil.now().year >= 2026


def test_naive_override_result_raises_when_now_is_called() -> None:
    timeutil.set_clock(lambda: datetime(2026, 1, 1))
    with pytest.raises(ValueError, match="timezone-aware"):
        timeutil.now()
