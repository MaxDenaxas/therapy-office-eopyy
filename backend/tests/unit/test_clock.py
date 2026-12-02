"""Business dates (``app.clock``): UTC timestamps → ``Europe/Athens`` calendar dates.

All instants are fixed literals: nothing here depends on the system clock or on the computer's
own time zone. Greek offsets: EET (UTC+2) in winter, EEST (UTC+3) in summer; in 2026 summer time
starts on Sunday 29 March at 01:00 UTC and ends on Sunday 25 October at 01:00 UTC.
"""

from __future__ import annotations

import ast
import re
import zoneinfo
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from pathlib import Path

import pytest

import app.clock as clock_module
from app.clock import (
    BUSINESS_TIMEZONE,
    BusinessTimezoneUnavailable,
    business_date,
    business_timezone,
)

APP_DIR = Path(clock_module.__file__).parent


@pytest.fixture(autouse=True)
def fresh_zone_cache():
    """Every test starts and ends without a cached zone, so a simulated failure cannot leak."""
    business_timezone.cache_clear()
    yield
    business_timezone.cache_clear()


def utc(*args) -> datetime:
    """A naive UTC timestamp, as the application clock returns it."""
    return datetime(*args)


# ---------------------------------------------------------------- UTC date ≠ Athens date
@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (utc(2026, 1, 14, 22, 0, 0), date(2026, 1, 15)),  # winter: 00:00 EET
        (utc(2026, 1, 14, 23, 59, 59), date(2026, 1, 15)),  # 01:59:59 EET
        (utc(2026, 7, 14, 21, 0, 0), date(2026, 7, 15)),  # summer: 00:00 EEST
        (utc(2026, 7, 14, 23, 30, 0), date(2026, 7, 15)),  # 02:30 EEST
        (utc(2026, 12, 31, 22, 0, 0), date(2027, 1, 1)),  # new year in Athens first
        (utc(2028, 2, 28, 22, 0, 0), date(2028, 2, 29)),  # leap day
    ],
)
def test_a_utc_timestamp_late_in_the_day_is_already_the_next_athens_date(moment, expected):
    assert moment.date() == expected - timedelta(days=1)  # the UTC date would be wrong
    assert business_date(moment) == expected


@pytest.mark.parametrize(
    "moment",
    [utc(2026, 1, 15, 0, 0, 0), utc(2026, 1, 15, 9, 0, 0), utc(2026, 1, 15, 21, 59, 59)],
)
def test_most_of_the_day_the_dates_agree(moment):
    assert business_date(moment) == moment.date() == date(2026, 1, 15)


# ---------------------------------------------------------------- Athens midnight
@pytest.mark.parametrize(
    ("midnight_utc", "athens_day"),
    [
        (utc(2026, 1, 14, 22, 0, 0), date(2026, 1, 15)),  # EET
        (utc(2026, 7, 14, 21, 0, 0), date(2026, 7, 15)),  # EEST
    ],
)
def test_the_business_date_changes_exactly_at_athens_midnight(midnight_utc, athens_day):
    tick = timedelta(microseconds=1)
    assert business_date(midnight_utc - tick) == athens_day - timedelta(days=1)
    assert business_date(midnight_utc) == athens_day
    assert business_date(midnight_utc + tick) == athens_day


# ---------------------------------------------------------------- DST transitions
def _hours_of(day: date) -> int:
    """How many whole UTC hours fall on ``day`` in Athens (scanned hour by hour)."""
    start = datetime(day.year, day.month, day.day) - timedelta(days=1)
    return sum(business_date(start + timedelta(hours=h)) == day for h in range(72))


def test_dst_days_have_23_and_25_hours_and_ordinary_days_24():
    assert _hours_of(date(2026, 3, 29)) == 23  # spring forward
    assert _hours_of(date(2026, 10, 25)) == 25  # fall back
    assert _hours_of(date(2026, 3, 28)) == _hours_of(date(2026, 3, 30)) == 24
    assert _hours_of(date(2026, 10, 24)) == _hours_of(date(2026, 10, 26)) == 24


def test_spring_forward_moves_athens_midnight_from_22_to_21_utc():
    tick = timedelta(microseconds=1)
    # midnight starting 29 March is still in winter time (UTC+2)
    assert business_date(utc(2026, 3, 28, 22) - tick) == date(2026, 3, 28)
    assert business_date(utc(2026, 3, 28, 22)) == date(2026, 3, 29)
    # the jump itself (03:00 EET → 04:00 EEST at 01:00 UTC) does not change the date
    assert business_date(utc(2026, 3, 29, 1) - tick) == date(2026, 3, 29)
    assert business_date(utc(2026, 3, 29, 1)) == date(2026, 3, 29)
    # the next midnight is in summer time (UTC+3)
    assert business_date(utc(2026, 3, 29, 21) - tick) == date(2026, 3, 29)
    assert business_date(utc(2026, 3, 29, 21)) == date(2026, 3, 30)


def test_fall_back_moves_athens_midnight_from_21_to_22_utc():
    tick = timedelta(microseconds=1)
    assert business_date(utc(2026, 10, 24, 21) - tick) == date(2026, 10, 24)
    assert business_date(utc(2026, 10, 24, 21)) == date(2026, 10, 25)
    # 03:30 local happens twice (00:30 UTC in EEST, 01:30 UTC in EET): the same date
    assert business_date(utc(2026, 10, 25, 0, 30)) == date(2026, 10, 25)
    assert business_date(utc(2026, 10, 25, 1, 30)) == date(2026, 10, 25)
    assert business_date(utc(2026, 10, 25, 22) - tick) == date(2026, 10, 25)
    assert business_date(utc(2026, 10, 25, 22)) == date(2026, 10, 26)


# ---------------------------------------------------------------- inputs and fixed clocks
def test_naive_aware_utc_and_other_offsets_agree_on_the_same_instant():
    naive = utc(2026, 1, 14, 22, 30)
    same_instant = [
        naive,
        naive.replace(tzinfo=UTC),
        (naive.replace(tzinfo=UTC)).astimezone(timezone(timedelta(hours=-5))),  # 17:30 -05:00
        (naive.replace(tzinfo=UTC)).astimezone(timezone(timedelta(hours=9))),  # 07:30 +09:00
        (naive.replace(tzinfo=UTC)).astimezone(business_timezone()),  # 00:30 Athens
    ]
    assert {business_date(m) for m in same_instant} == {date(2026, 1, 15)}


def test_a_tzinfo_without_an_offset_is_treated_as_utc():
    class NoOffset(tzinfo):
        def utcoffset(self, dt):
            return None

        def dst(self, dt):
            return None

    moment = datetime(2026, 1, 14, 22, 30, tzinfo=NoOffset())
    assert business_date(moment) == date(2026, 1, 15)


def test_naive_means_utc_not_the_computers_local_time(monkeypatch):
    """Changing the process's local zone does not change the result: naive is always UTC."""
    import time

    if not hasattr(time, "tzset"):  # Windows: local time is never consulted by the code anyway
        assert business_date(utc(2026, 1, 14, 22)) == date(2026, 1, 15)
        return
    for tz in ("UTC", "America/New_York", "Asia/Tokyo"):
        monkeypatch.setenv("TZ", tz)
        time.tzset()
        assert business_date(utc(2026, 1, 14, 22)) == date(2026, 1, 15)
    monkeypatch.delenv("TZ")
    time.tzset()


@pytest.mark.parametrize("value", [date(2026, 1, 15), "2026-01-15T22:00:00", None, 0])
def test_only_datetimes_are_accepted(value):
    with pytest.raises(TypeError):
        business_date(value)


def test_an_injected_fixed_clock_gives_a_fixed_business_date():
    """The helper is pure: the same instant always gives the same date, whatever today is."""
    fixed = utc(2001, 6, 30, 21, 0)  # far from the real date

    def frozen() -> datetime:
        return fixed

    assert [business_date(frozen()) for _ in range(3)] == [date(2001, 7, 1)] * 3


def test_the_helper_never_reads_the_system_clock():
    source = (APP_DIR / "clock.py").read_text(encoding="utf-8")
    assert not re.search(r"\.now\(|\.today\(|\butcnow\(|\btime\.time\(", source)


def test_no_application_code_takes_a_business_date_from_a_utc_timestamp():
    """Regression guard for the three sites this convention replaced (patient detail,
    ``correct_amka``, ``set_patient_active``): a business date comes from
    ``app.clock.business_date`` / ``BusinessToday``, never from ``.date()`` of the clock."""

    def suspicious(node: ast.AST) -> bool:
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            return False
        owner, attr = node.func.value, node.func.attr
        if attr == "today":  # date.today() / datetime.today(): local system date
            return True
        # now.date(), clock().date(), datetime.now(UTC).date(), ...
        return attr == "date" and not node.args and isinstance(owner, ast.Name | ast.Call)

    offenders = [
        f"{path.relative_to(APP_DIR)}:{node.lineno}"
        for path in APP_DIR.rglob("*.py")
        if path.name != "clock.py" or path.parent != APP_DIR  # the one sanctioned conversion
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if suspicious(node)
    ]
    assert offenders == []


# ---------------------------------------------------------------- loading the zone
def test_the_zone_is_europe_athens_and_loaded_once():
    zone = business_timezone()
    assert BUSINESS_TIMEZONE == "Europe/Athens"
    assert isinstance(zone, zoneinfo.ZoneInfo) and zone.key == "Europe/Athens"
    assert business_timezone() is zone


def test_the_required_tzdata_package_provides_the_zone_without_a_system_database():
    """Windows has no system time-zone database; ``tzdata`` alone must be enough."""
    import tzdata  # noqa: F401  (required dependency)

    zoneinfo.reset_tzpath(to=[])  # ignore any system zone files
    try:
        zone = zoneinfo.ZoneInfo.no_cache("Europe/Athens")
        assert datetime(2026, 1, 15, 12, tzinfo=zone).utcoffset() == timedelta(hours=2)
        assert datetime(2026, 7, 15, 12, tzinfo=zone).utcoffset() == timedelta(hours=3)
    finally:
        zoneinfo.reset_tzpath()


@pytest.mark.parametrize(
    "error",
    [
        zoneinfo.ZoneInfoNotFoundError("No time zone found with key Europe/Athens"),
        ValueError("Invalid TZif file"),
        OSError("unreadable"),
    ],
)
def test_a_missing_or_broken_zone_fails_closed(monkeypatch, error):
    def broken(key):
        raise error

    monkeypatch.setattr(clock_module, "ZoneInfo", broken)
    with pytest.raises(BusinessTimezoneUnavailable) as info:
        business_timezone()
    assert "Europe/Athens" in str(info.value) and "tzdata" in str(info.value)
    with pytest.raises(BusinessTimezoneUnavailable):
        business_date(utc(2026, 1, 15, 9))  # no fallback to UTC or local time


def test_a_failure_is_not_cached(monkeypatch):
    real = clock_module.ZoneInfo
    monkeypatch.setattr(
        clock_module, "ZoneInfo", lambda key: (_ for _ in ()).throw(zoneinfo.ZoneInfoNotFoundError)
    )
    with pytest.raises(BusinessTimezoneUnavailable):
        business_timezone()
    monkeypatch.setattr(clock_module, "ZoneInfo", real)
    assert business_date(utc(2026, 1, 14, 22)) == date(2026, 1, 15)


def test_the_application_refuses_to_start_without_the_zone(monkeypatch, tmp_path):
    from app.config import Settings
    from app.main import create_app

    def broken(key):
        raise zoneinfo.ZoneInfoNotFoundError(key)

    monkeypatch.setattr(clock_module, "ZoneInfo", broken)
    with pytest.raises(BusinessTimezoneUnavailable):
        create_app(Settings(data_dir=tmp_path / "data"))
