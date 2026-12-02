"""Business calendar dates (M5.3 timezone convention, ARCHITECTURE.md §5.15).

Two kinds of time exist in the application and are never mixed:

  * **Timestamps** (``created_at``, ``updated_at``, ``voided_at``, session times, audit ``at``) are
    UTC. The application clock (``app.state.clock``, ``app.api.deps.utc_now``) returns a *naive*
    UTC ``datetime``; this module does not change that, nor how timestamps are stored or
    serialised.
  * **Business dates** ("today" for usage counts, template matching, validity checks) are calendar
    dates in ``Europe/Athens``, where the center works. No business operation may take "today"
    from a UTC date: for 2–3 hours after Athens midnight the UTC date is still the previous day.

``business_date(moment)`` is the only conversion. It is pure: it never reads the system clock, so
callers pass the injected clock's value (API routes use the ``BusinessToday`` dependency in
``app.api.deps``; services convert the ``now`` they already receive). Services that work on dates
keep taking them as explicit arguments.

Fail closed: if the ``Europe/Athens`` zone cannot be loaded (on Windows the IANA database comes
only from the required ``tzdata`` package), ``BusinessTimezoneUnavailable`` is raised. There is no
fallback to UTC or to the computer's local time zone; ``create_app`` checks the zone at startup.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, tzinfo
from functools import cache
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

BUSINESS_TIMEZONE = "Europe/Athens"


class BusinessTimezoneUnavailable(RuntimeError):
    """The business time zone cannot be loaded; no business date can be computed."""


@cache
def business_timezone() -> tzinfo:
    """The ``Europe/Athens`` zone, loaded once. Raises ``BusinessTimezoneUnavailable`` (never
    falls back to another zone) when the time-zone database does not provide it. A failure is not
    cached: the next call tries again."""
    try:
        return ZoneInfo(BUSINESS_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise BusinessTimezoneUnavailable(
            f"time zone {BUSINESS_TIMEZONE} is not available; install the 'tzdata' package"
        ) from exc


def business_date(moment: datetime) -> date:
    """The ``Europe/Athens`` calendar date of an instant.

    A naive ``moment`` (or one whose ``tzinfo`` gives no UTC offset) is UTC by convention: that is
    what the application clock returns. An aware ``moment`` is converted from its own offset. Only
    a ``datetime`` is accepted: a plain ``date`` carries no instant and is refused (``TypeError``).
    """
    if not isinstance(moment, datetime):
        raise TypeError("business_date needs a datetime")
    if moment.utcoffset() is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(business_timezone()).date()


__all__ = [
    "BUSINESS_TIMEZONE",
    "BusinessTimezoneUnavailable",
    "business_date",
    "business_timezone",
]
