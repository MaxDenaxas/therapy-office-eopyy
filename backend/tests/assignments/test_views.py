"""Joined assignment views and the derived status (M5.3, step 4). The status always comes from
the caller-supplied business date (``app.clock.business_date`` of the injected clock in the
API); nothing here reads the system clock."""

from __future__ import annotations

from dataclasses import fields
from datetime import date, datetime

import pytest
from sqlalchemy import event

from app.clock import business_date
from app.services import assignments as svc
from tests.db import factories as f
from tests.patients.amka import synthetic_amka

D = date
TODAY = D(2026, 3, 2)
NOW = datetime(2026, 3, 2, 10, 0, 0)


def add(session, ref, therapist, valid_from, valid_to=None, patient=None, tt=None):
    row = svc.assign(session, patient or ref.p1, tt or ref.speech, therapist, valid_from).item
    if valid_to is not None:
        svc.end(session, row.id, valid_to, patient_id=patient or ref.p1)
    session.commit()
    return row


# ---------------------------------------------------------------- status
def test_status_precedence_is_voided_then_ended_then_upcoming_then_current(session, ref):
    open_now = add(session, ref, ref.t1, D(2026, 1, 1))
    assert svc.assignment_status(open_now, TODAY) == "current"
    future = add(session, ref, ref.t1, D(2026, 6, 1), tt=ref.psy)
    assert svc.assignment_status(future, TODAY) == "upcoming"
    ended = add(session, ref, ref.t1, D(2025, 1, 1), D(2025, 12, 31), tt=ref.psy, patient=ref.p2)
    assert svc.assignment_status(ended, TODAY) == "ended"
    svc.void(session, future.id, NOW, patient_id=ref.p1)  # voided and (still) in the future
    assert svc.assignment_status(future, TODAY) == "voided"
    # voided wins over ended too
    gone = add(session, ref, ref.t2, D(2025, 1, 1), D(2025, 2, 1), tt=ref.speech, patient=ref.p2)
    svc.void(session, gone.id, NOW, patient_id=ref.p2)
    assert svc.assignment_status(gone, TODAY) == "voided"


@pytest.mark.parametrize(
    ("valid_from", "valid_to", "today", "expected"),
    [
        (D(2026, 3, 2), None, D(2026, 3, 2), "current"),  # starts today
        (D(2026, 3, 3), None, D(2026, 3, 2), "upcoming"),  # starts tomorrow
        (D(2026, 3, 2), None, D(2026, 3, 1), "upcoming"),  # the day before it starts
        (D(2026, 1, 1), D(2026, 3, 2), D(2026, 3, 2), "current"),  # ends today (inclusive)
        (D(2026, 1, 1), D(2026, 3, 1), D(2026, 3, 2), "ended"),  # ended yesterday
        (D(2026, 3, 2), D(2026, 3, 2), D(2026, 3, 2), "current"),  # a single day
        (D(2026, 1, 1), None, D(2100, 1, 1), "current"),
    ],
)
def test_status_boundaries(session, ref, valid_from, valid_to, today, expected):
    row = add(session, ref, ref.t1, valid_from, valid_to)
    assert svc.assignment_status(row, today) == expected


def test_status_follows_the_athens_business_date_not_the_utc_date(session, ref):
    row = add(session, ref, ref.t1, D(2025, 1, 1), D(2025, 12, 31))
    before_midnight = datetime(2025, 12, 31, 21, 59)  # 23:59 in Athens (EET): still 31 Dec
    after_midnight = datetime(2025, 12, 31, 22, 0)  # 00:00 on 1 Jan in Athens, 31 Dec in UTC
    assert svc.assignment_status(row, business_date(before_midnight)) == "current"
    assert svc.assignment_status(row, business_date(after_midnight)) == "ended"


@pytest.mark.parametrize("bad", [datetime(2026, 3, 2, 10), "2026-03-02", None])
def test_today_must_be_a_plain_date(session, ref, bad):
    row = add(session, ref, ref.t1, D(2026, 1, 1))
    with pytest.raises(svc.AssignmentError) as info:
        svc.assignment_status(row, bad)
    assert info.value.code == "invalid_value"
    with pytest.raises(svc.AssignmentError):
        svc.history_view(session, ref.p1, today=bad)


# ---------------------------------------------------------------- joined views
def test_history_view_has_the_therapy_and_therapist_names_and_status(session, ref):
    first = add(session, ref, ref.t1, D(2025, 9, 16))
    second = svc.assign(session, ref.p1, ref.speech, ref.t2, D(2026, 1, 1)).item
    session.commit()
    views = svc.history_view(session, ref.p1, today=TODAY)
    assert [v.id for v in views] == [second.id, first.id]  # same order as history()
    assert [r.id for r in svc.history(session, ref.p1)] == [v.id for v in views]
    new, old = views
    assert (new.therapy_type_name, new.therapist_name) == ("Λογοθεραπεία", "Θεραπευτής Β")
    assert (old.therapy_type_name, old.therapist_name) == ("Λογοθεραπεία", "Θεραπεύτρια Α")
    assert (new.status, old.status) == ("current", "ended")
    assert (old.valid_from, old.valid_to, new.valid_to) == (D(2025, 9, 16), D(2025, 12, 31), None)
    assert new.voided_at is None and new.created_at is not None
    assert (new.patient_id, new.therapy_type_id, new.therapist_id) == (ref.p1, ref.speech, ref.t2)


def test_the_view_has_no_patient_fields(session, ref):
    names = {fld.name for fld in fields(svc.AssignmentView)}
    assert names == {
        "id",
        "patient_id",
        "therapy_type_id",
        "therapy_type_name",
        "therapist_id",
        "therapist_name",
        "valid_from",
        "valid_to",
        "voided_at",
        "status",
        "created_at",
    }
    add(session, ref, ref.t1, D(2026, 1, 1))
    rendered = repr(svc.history_view(session, ref.p1, today=TODAY))
    assert "ΔΟΚΙΜΑΣΤΙΚΟΣ" not in rendered and synthetic_amka(1) not in rendered


def test_the_view_includes_voided_rows_with_their_timestamp(session, ref):
    row = add(session, ref, ref.t1, D(2026, 6, 1))
    svc.void(session, row.id, NOW, patient_id=ref.p1)
    session.commit()
    (view,) = svc.history_view(session, ref.p1, today=TODAY)
    assert (view.status, view.voided_at) == ("voided", NOW)


def test_history_view_is_limited_to_one_patient_and_groups_by_therapy(session, ref):
    add(session, ref, ref.t1, D(2026, 1, 1))
    add(session, ref, ref.t2, D(2026, 1, 1), tt=ref.psy)
    other = add(session, ref, ref.t3, D(2026, 1, 1), patient=ref.p2)
    views = svc.history_view(session, ref.p1, today=TODAY)
    assert other.id not in [v.id for v in views]
    assert {v.patient_id for v in views} == {ref.p1}
    assert [v.therapy_type_id for v in views] == sorted(v.therapy_type_id for v in views)
    assert (
        svc.history_view(session, f.patient(session, amka=synthetic_amka(9)).id, today=TODAY) == []
    )


def test_history_view_is_a_single_query(session, ref):
    add(session, ref, ref.t1, D(2025, 1, 1), D(2025, 12, 31))
    add(session, ref, ref.t2, D(2026, 1, 1))
    add(session, ref, ref.t3, D(2026, 1, 1), tt=ref.psy)
    seen = []

    def record(_c, _cur, statement, *_a):
        if statement.lstrip().upper().startswith("SELECT"):  # not the transaction's pragmas
            seen.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert len(svc.history_view(session, ref.p1, today=TODAY)) == 3
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert len(seen) == 1  # joined: no per-row lookups of names


def test_assignment_view_belongs_to_the_patient(session, ref):
    row = add(session, ref, ref.t1, D(2026, 1, 1))
    view = svc.assignment_view(session, row.id, patient_id=ref.p1, today=TODAY)
    assert (view.id, view.therapist_name, view.status) == (row.id, "Θεραπεύτρια Α", "current")
    for wrong in (ref.p2, 999_999):
        with pytest.raises(svc.AssignmentError) as info:
            svc.assignment_view(session, row.id, patient_id=wrong, today=TODAY)
        assert info.value.code == "not_found"
    with pytest.raises(svc.AssignmentError) as info:
        svc.assignment_view(session, row.id, patient_id=None, today=TODAY)
    assert info.value.code == "invalid_value"  # the ownership check cannot be switched off
    with pytest.raises(svc.AssignmentError) as info:
        svc.assignment_view(session, 999_999, patient_id=ref.p1, today=TODAY)
    assert info.value.code == "not_found"


def test_the_closed_row_of_a_reassignment_has_its_own_status(session, ref):
    add(session, ref, ref.t1, D(2025, 1, 1))
    out = svc.assign(session, ref.p1, ref.speech, ref.t2, D(2026, 3, 2))
    session.commit()
    closed = svc.assignment_view(session, out.closed.id, patient_id=ref.p1, today=TODAY)
    assert (closed.valid_to, closed.status) == (D(2026, 3, 1), "ended")


# ---------------------------------------------------------------- periods_overlapping
def test_periods_overlapping_validates_its_dates(session, ref):
    for bad in ("2025-01-01", None, datetime(2025, 1, 1)):
        with pytest.raises(svc.AssignmentError):
            svc.periods_overlapping(session, ref.p1, ref.speech, bad)
    with pytest.raises(svc.AssignmentError):
        svc.periods_overlapping(session, ref.p1, ref.speech, D(2025, 1, 1), "x")
