"""Patient services and routes use ``Europe/Athens`` business dates, never the UTC date
(M5.3 timezone convention, ``app.clock``).

The fixture situation: an assignment that ended on 14 January 2026. On the Athens date
14 January it is still current (``open_assignments`` = 1); from Athens midnight — 22:00 UTC on
14 January (EET, UTC+2) — it is over (0). A UTC-date implementation would keep counting it
until 00:00 UTC, two hours too long.
"""

from __future__ import annotations

import zoneinfo
from datetime import date, datetime, timedelta

import pytest
from fastapi import Depends, FastAPI

import app.clock as clock_module
from app.api.deps import BusinessToday
from app.services import assignments as asg
from app.services import patients as svc
from tests.auth.conftest import Clock
from tests.db import factories as f
from tests.local_http import local_client
from tests.patients.amka import synthetic_amka
from tests.patients.conftest import PATIENTS, person

ENDED_ON = date(2026, 1, 14)
ATHENS_MIDNIGHT = datetime(2026, 1, 14, 22, 0, 0)  # naive UTC = 00:00 EET on 15 January
JUST_BEFORE = ATHENS_MIDNIGHT - timedelta(seconds=1)  # 23:59:59 in Athens, still 14 January
JUST_AFTER = ATHENS_MIDNIGHT + timedelta(minutes=30)  # 00:30 in Athens; UTC date still 14 Jan


def _ended_assignment(session, patient_id: int) -> None:
    tt = f.therapy_type(session, "speech", "Λογοθεραπεία:").id
    thr = f.therapist(session).id
    row = asg.assign(session, patient_id, tt, thr, date(2025, 9, 1)).item
    asg.end(session, row.id, ENDED_ON, patient_id=patient_id)


# ---------------------------------------------------------------- services
@pytest.mark.parametrize(
    ("now", "expected_warnings"),
    [
        (JUST_BEFORE, {("open_assignments", 1)}),
        (JUST_AFTER, set()),  # the UTC date (14 Jan) would still report it
    ],
)
def test_deactivation_warnings_use_the_athens_date(session, now, expected_warnings):
    pat = svc.create_patient(session, person(1), datetime(2026, 1, 1, 9)).item
    _ended_assignment(session, pat.id)
    saved = svc.set_patient_active(session, pat.id, False, now)
    assert {(w.code, w.count) for w in saved.warnings} == expected_warnings


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (JUST_BEFORE, date(2026, 1, 14)),
        (JUST_AFTER, date(2026, 1, 15)),
        (datetime(2026, 7, 14, 21, 0), date(2026, 7, 15)),  # summer midnight (EEST)
    ],
)
def test_services_pass_the_athens_date_to_patient_usage(session, monkeypatch, now, expected):
    """``correct_amka`` and ``set_patient_active`` hand ``patient_usage`` the business date of
    the ``now`` they receive (``patient_usage`` itself is unchanged and takes it explicitly)."""
    seen: list[date] = []
    real = svc.patient_usage

    def spy(session, patient_id, *, today):
        seen.append(today)
        return real(session, patient_id, today=today)

    monkeypatch.setattr(svc, "patient_usage", spy)
    pat = svc.create_patient(session, person(1), datetime(2026, 1, 1, 9)).item
    svc.correct_amka(session, pat.id, synthetic_amka(2), now)
    svc.set_patient_active(session, pat.id, False, now)
    assert seen == [expected, expected]
    assert all(type(d) is date for d in seen)


def test_timestamps_stay_utc(session):
    """Only the date for business rules changes; ``updated_at`` is still the UTC instant."""
    pat = svc.create_patient(session, person(1), datetime(2026, 1, 1, 9)).item
    saved = svc.set_patient_active(session, pat.id, False, JUST_AFTER)
    assert saved.item.updated_at == JUST_AFTER  # 22:30 UTC, not 00:30 Athens


# ---------------------------------------------------------------- the BusinessToday dependency
def _probe_app(clock) -> FastAPI:
    probe = FastAPI()
    probe.state.clock = clock

    @probe.get("/today")
    def today(value: BusinessToday) -> dict:
        return {"today": value.isoformat()}

    def via_sub_dependency(value: BusinessToday) -> date:
        return value

    @probe.get("/reused")
    def reused(first: BusinessToday, second: BusinessToday, third=Depends(via_sub_dependency)):
        return {"dates": [first.isoformat(), second.isoformat(), third.isoformat()]}

    return probe


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        (datetime(2026, 1, 14, 21, 59, 59), "2026-01-14"),
        (datetime(2026, 1, 14, 22, 0, 0), "2026-01-15"),
        (datetime(2026, 3, 29, 21, 0, 0), "2026-03-30"),  # first midnight in summer time
        (datetime(2026, 10, 25, 21, 30, 0), "2026-10-25"),  # first evening back in winter time
    ],
)
def test_business_today_is_the_athens_date_of_the_injected_clock(instant, expected):
    with local_client(_probe_app(Clock(instant))) as client:
        assert client.get("/today").json() == {"today": expected}


def test_business_today_is_evaluated_once_per_request_when_reused():
    """Within one request FastAPI evaluates the ``BusinessToday`` dependency once, however often
    it is used (directly twice and through a sub-dependency): one clock read per request by this
    dependency, and one date for all its users. This says nothing about other code (e.g.
    authentication) reading the application clock in the same request."""
    calls: list[int] = []

    def counting() -> datetime:
        calls.append(1)
        return datetime(2026, 1, 14, 22, 0)

    with local_client(_probe_app(counting)) as client:
        assert client.get("/reused").json() == {"dates": ["2026-01-15"] * 3}
        assert len(calls) == 1
        client.get("/reused")
        assert len(calls) == 2  # a new request evaluates it again


def test_business_today_follows_the_clock_across_athens_midnight():
    clock = Clock(JUST_BEFORE)
    with local_client(_probe_app(clock)) as client:
        assert client.get("/today").json()["today"] == "2026-01-14"
        clock.advance(seconds=1)
        assert client.get("/today").json()["today"] == "2026-01-15"


# ---------------------------------------------------------------- the patient detail route
@pytest.fixture()
def clock():
    """Overrides the shared clock: log in shortly before Athens midnight, so one live session
    (30 min idle limit; the clock never goes backwards) can cross it."""
    return Clock(JUST_BEFORE - timedelta(minutes=5))


def test_the_patient_detail_counts_on_the_athens_date(client, logged_in, create, db, clock):
    pid = create(1)["id"]
    db(lambda s: _ended_assignment(s, pid))

    clock.now = JUST_BEFORE
    assert client.get(f"{PATIENTS}/{pid}").json()["usage"]["open_assignments"] == 1

    clock.now = ATHENS_MIDNIGHT
    assert client.get(f"{PATIENTS}/{pid}").json()["usage"]["open_assignments"] == 0

    clock.now = ATHENS_MIDNIGHT + timedelta(minutes=10)  # within the 30 min idle limit
    assert clock().date() == ENDED_ON  # the UTC date is still 14 January
    assert client.get(f"{PATIENTS}/{pid}").json()["usage"]["open_assignments"] == 0


def test_the_patient_detail_fails_closed_without_the_zone(
    client, logged_in, create, monkeypatch, clock
):
    """If the zone vanishes after startup the route answers a generic 500 (no UTC fallback, no
    message or personal data in the body)."""
    pid = create(1)["id"]

    def broken(key):
        raise zoneinfo.ZoneInfoNotFoundError(key)

    clock_module.business_timezone.cache_clear()
    monkeypatch.setattr(clock_module, "ZoneInfo", broken)
    try:
        r = client.get(f"{PATIENTS}/{pid}")
    finally:
        monkeypatch.undo()
        clock_module.business_timezone.cache_clear()
    assert r.status_code == 500
    assert r.json()["code"] == "internal_error"
    assert "Europe" not in r.text and "tzdata" not in r.text
    assert client.get(f"{PATIENTS}/{pid}").status_code == 200  # recovers once available
