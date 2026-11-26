"""Therapist-assignment core service (M5.3): assign / reassign, end, void, window classification,
atomicity, audit and concurrency — against the real migrated database (no mocks of the data)."""

from __future__ import annotations

import json
import threading
from datetime import date, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.db import make_engine
from app.models import AuditLog, TherapistAssignment
from app.services import assignments as svc
from tests.db import factories as f
from tests.db.test_periods import issue, setup_period
from tests.patients.amka import synthetic_amka

D = date
NOW = datetime(2026, 3, 2, 10, 15, 30, 123456)
START = D(2025, 9, 16)


def code_of(call) -> str:
    with pytest.raises(svc.AssignmentError) as info:
        call()
    return info.value.code


def rows(session):
    return session.execute(
        text(
            "SELECT id, patient_id, therapy_type_id, therapist_id, valid_from, valid_to, "
            "voided_at IS NOT NULL FROM therapist_assignments ORDER BY id"
        )
    ).all()


def audit(session):
    return [
        (r.action, r.entity, r.entity_id, json.loads(r.details) if r.details else None)
        for r in session.scalars(
            select(AuditLog).where(AuditLog.entity == "therapist_assignments").order_by(AuditLog.id)
        )
    ]


def invariant_violations(session) -> list:
    """Overlapping non-voided pairs, and more than one open non-voided row per therapy."""
    overlaps = session.execute(
        text(
            "SELECT a.id, b.id FROM therapist_assignments a JOIN therapist_assignments b "
            "ON a.patient_id = b.patient_id AND a.therapy_type_id = b.therapy_type_id "
            "AND a.id < b.id AND a.voided_at IS NULL AND b.voided_at IS NULL "
            "AND a.valid_from <= coalesce(b.valid_to, '9999-12-31') "
            "AND coalesce(a.valid_to, '9999-12-31') >= b.valid_from"
        )
    ).all()
    opens = session.execute(
        text(
            "SELECT patient_id, therapy_type_id, count(*) FROM therapist_assignments "
            "WHERE valid_to IS NULL AND voided_at IS NULL "
            "GROUP BY patient_id, therapy_type_id HAVING count(*) > 1"
        )
    ).all()
    return list(overlaps) + list(opens)


def assign(session, ref, therapist="t1", valid_from=START, patient="p1", therapy="speech"):
    return svc.assign(
        session,
        getattr(ref, patient),
        getattr(ref, therapy),
        getattr(ref, therapist),
        valid_from,
    )


# ================================================================ assign
def test_a_first_assignment(session, ref):
    result = assign(session, ref)
    session.commit()
    assert result.closed is None
    item = result.item
    assert (item.patient_id, item.therapy_type_id, item.therapist_id) == (
        ref.p1,
        ref.speech,
        ref.t1,
    )
    assert item.valid_from == D(2025, 9, 16) and item.valid_to is None and item.voided_at is None
    assert audit(session) == [
        (
            "assignment.created",
            "therapist_assignments",
            item.id,
            {"patient_id": ref.p1, "therapy_type_id": ref.speech, "therapist_id": ref.t1},
        )
    ]


def test_a_reassignment_closes_the_predecessor_the_day_before(session, ref):
    first = assign(session, ref).item
    session.commit()
    result = assign(session, ref, therapist="t2", valid_from=D(2025, 11, 16))
    session.commit()
    assert result.closed.id == first.id
    assert result.closed.valid_to == D(2025, 11, 15)  # exactly the day before
    assert result.item.valid_from == D(2025, 11, 16) and result.item.valid_to is None
    assert rows(session) == [
        (first.id, ref.p1, ref.speech, ref.t1, "2025-09-16", "2025-11-15", 0),
        (result.item.id, ref.p1, ref.speech, ref.t2, "2025-11-16", None, 0),
    ]
    assert [a[0] for a in audit(session)] == [
        "assignment.created",
        "assignment.ended",
        "assignment.created",
    ]
    assert audit(session)[1] == (
        "assignment.ended",
        "therapist_assignments",
        first.id,
        {"patient_id": ref.p1, "therapy_type_id": ref.speech, "reason": "reassigned"},
    )


def test_reassignment_the_day_after_the_start_gives_a_one_day_predecessor(session, ref):
    first = assign(session, ref, valid_from=D(2025, 9, 16)).item
    assign(session, ref, therapist="t2", valid_from=D(2025, 9, 17))
    session.commit()
    assert session.get(TherapistAssignment, first.id).valid_to == D(2025, 9, 16)


def test_the_same_therapist_is_already_assigned(session, ref):
    first = assign(session, ref).item
    session.commit()
    before = rows(session), audit(session)
    with pytest.raises(svc.AssignmentError) as info:
        assign(session, ref, valid_from=D(2026, 1, 1))
    assert info.value.code == "already_assigned"
    assert info.value.details == {"assignment_id": first.id}
    assert (rows(session), audit(session)) == before


@pytest.mark.parametrize("valid_from", [D(2025, 9, 16), D(2025, 9, 1), D(2020, 1, 1)])
def test_a_reassignment_on_or_before_the_current_start_is_an_overlap(session, ref, valid_from):
    first = assign(session, ref, valid_from=D(2025, 9, 16)).item
    session.commit()
    before = rows(session), audit(session)
    with pytest.raises(svc.AssignmentError) as info:
        assign(session, ref, therapist="t2", valid_from=valid_from)
    assert info.value.code == "overlapping_assignment"
    assert info.value.details == {"assignment_ids": [first.id]}
    assert (rows(session), audit(session)) == before


def test_overlaps_with_past_and_future_closed_history_are_refused(session, ref):
    past = assign(session, ref, valid_from=D(2025, 1, 1)).item
    svc.end(session, past.id, D(2025, 6, 30), patient_id=past.patient_id)
    future_closed = assign(session, ref, therapist="t2", valid_from=D(2025, 9, 1)).item
    svc.end(
        session, future_closed.id, D(2030, 12, 31), patient_id=future_closed.patient_id
    )  # closed in the future
    session.commit()
    before = rows(session), audit(session)
    for start, overlapping in (
        (D(2025, 6, 30), [past.id, future_closed.id]),  # touches the past row's last day
        (D(2026, 1, 1), [future_closed.id]),  # inside a row closed in the future
        (D(2030, 12, 31), [future_closed.id]),  # its last day
    ):
        with pytest.raises(svc.AssignmentError) as info:
            assign(session, ref, therapist="t3", valid_from=start)
        assert info.value.code == "overlapping_assignment"
        assert info.value.details == {"assignment_ids": overlapping}
    assert (rows(session), audit(session)) == before
    # the day after the future-closed row is free
    assign(session, ref, therapist="t3", valid_from=D(2031, 1, 1))
    session.commit()
    assert invariant_violations(session) == []


def test_a_new_assignment_after_a_historical_gap_does_not_fill_the_gap(session, ref):
    old = assign(session, ref, valid_from=D(2025, 1, 1)).item
    svc.end(session, old.id, D(2025, 3, 31), patient_id=old.patient_id)
    session.commit()
    new = assign(session, ref, valid_from=D(2025, 9, 1)).item  # same therapist, after a gap
    session.commit()
    assert rows(session) == [
        (old.id, ref.p1, ref.speech, ref.t1, "2025-01-01", "2025-03-31", 0),
        (new.id, ref.p1, ref.speech, ref.t1, "2025-09-01", None, 0),
    ]  # the gap 2025-04-01 .. 2025-08-31 stays a gap
    assert (
        svc.assignment_for_window(session, ref.p1, ref.speech, D(2025, 4, 1), D(2025, 8, 31)).status
        == "none"
    )


@pytest.mark.parametrize(
    "valid_from", [D(2000, 1, 1), D(2025, 9, 16), D(2026, 11, 26), D(2099, 12, 31)]
)
def test_past_current_and_future_start_dates_are_allowed(session, ref, valid_from):
    assert assign(session, ref, valid_from=valid_from).item.valid_from == valid_from


@pytest.mark.parametrize(
    "table, attr, code",
    [
        ("patients", "p1", "inactive_patient"),
        ("therapists", "t1", "inactive_therapist"),
        ("therapy_types", "speech", "inactive_therapy_type"),
    ],
)
def test_inactive_references_are_refused(session, ref, table, attr, code):
    session.execute(text(f"UPDATE {table} SET active = 0 WHERE id = :i"), {"i": getattr(ref, attr)})
    session.commit()
    assert code_of(lambda: assign(session, ref)) == code
    assert rows(session) == [] and audit(session) == []


@pytest.mark.parametrize("kwarg", ["patient_id", "therapy_type_id", "therapist_id"])
def test_missing_references_are_not_found(session, ref, kwarg):
    args = {"patient_id": ref.p1, "therapy_type_id": ref.speech, "therapist_id": ref.t1}
    args[kwarg] = 99999
    with pytest.raises(svc.AssignmentError) as info:
        svc.assign(session, valid_from=D(2025, 9, 16), **args)
    assert info.value.code == "not_found"
    assert rows(session) == []


@pytest.mark.parametrize("bad", ["2025-09-16", datetime(2025, 9, 16, 10, 0), None, 20250916])
def test_dates_must_be_dates(session, ref, bad):
    assert code_of(lambda: assign(session, ref, valid_from=bad)) == "invalid_value"


def test_assignments_are_per_patient_and_therapy(session, ref):
    assign(session, ref)
    assign(session, ref, patient="p2")
    assign(session, ref, therapy="psy")
    session.commit()
    assert len(rows(session)) == 3 and invariant_violations(session) == []


# ================================================================ atomicity
def test_a_failed_insert_undoes_the_close_at_once(session, ref, monkeypatch):
    """Force the insert to fail *after* the predecessor was closed and flushed: skip the service's
    own active check for the new therapist and deactivate it, so the 0006 insert trigger refuses.
    The SAVEPOINT must undo the close immediately — before the caller rolls anything back."""
    first = assign(session, ref).item
    session.commit()
    first_id = first.id
    before_rows, before_audit = rows(session), audit(session)
    session.execute(text("UPDATE therapists SET active = 0 WHERE id = :i"), {"i": ref.t2})
    session.commit()
    real = svc._require_active
    monkeypatch.setattr(
        svc,
        "_require_active",
        lambda s, model, rid, what: (
            s.get(model, rid) if what == "therapist" else real(s, model, rid, what)
        ),
    )
    with pytest.raises(svc.AssignmentError) as info:
        assign(session, ref, therapist="t2", valid_from=D(2025, 11, 16))
    assert info.value.code == "inactive_therapist"  # mapped from the trigger, no SQL leaked
    # still inside the caller's transaction, nothing rolled back by the caller yet:
    assert (
        session.execute(
            text("SELECT valid_to FROM therapist_assignments WHERE id = :i"), {"i": first_id}
        ).scalar()
        is None
    )
    assert rows(session) == before_rows and audit(session) == before_audit
    session.commit()  # the outer transaction is still usable and persists nothing new
    assert rows(session) == before_rows and audit(session) == before_audit
    assert session.get(TherapistAssignment, first_id).valid_to is None


def _write_target(statement: str) -> tuple[str, str] | None:
    """(operation, table) of an UPDATE / INSERT statement, else None."""
    words = statement.split()
    if not words:
        return None
    op = words[0].upper()
    if op == "UPDATE" and len(words) > 1:
        return op, words[1].strip('"').lower()
    if op == "INSERT" and len(words) > 2 and words[1].upper() == "INTO":
        return op, words[2].strip('"').lower()
    return None


def _assignment_writes(session, ref, call) -> list[tuple[str, str]]:
    from sqlalchemy import event

    statements = []

    def listener(conn, cur, stmt, *a):
        statements.append(stmt)

    event.listen(session.get_bind(), "before_cursor_execute", listener)
    try:
        call()
    finally:
        event.remove(session.get_bind(), "before_cursor_execute", listener)
    return [t for t in map(_write_target, statements) if t and t[1] == "therapist_assignments"]


def test_the_close_is_flushed_before_the_insert(session, ref):
    """Within assign(): ``UPDATE therapist_assignments`` (the close) is emitted before
    ``INSERT INTO therapist_assignments`` (the new row), whatever the audit inserts do."""
    assign(session, ref)
    session.commit()
    writes = _assignment_writes(
        session, ref, lambda: assign(session, ref, therapist="t2", valid_from=D(2025, 11, 16))
    )
    assert writes == [("UPDATE", "therapist_assignments"), ("INSERT", "therapist_assignments")]


def test_the_flush_order_capture_distinguishes_an_insert_before_the_close(session, ref):
    """The capture used above sees real statements and their target tables: an INSERT executed
    *before* the UPDATE is recorded in that order (so the assertion above would fail), and an
    audit INSERT is not mistaken for an assignment INSERT."""
    a = assign(session, ref).item
    session.commit()

    def insert_first_then_close():
        session.execute(
            text(
                "INSERT INTO audit_log (action, entity, entity_id) VALUES ('test.order', 'test', 1)"
            )
        )
        session.execute(
            text(
                "INSERT INTO therapist_assignments "
                "(patient_id, therapy_type_id, therapist_id, valid_from) "
                "VALUES (:p, :t, :th, '2025-09-16')"
            ),
            {"p": ref.p2, "t": ref.speech, "th": ref.t2},
        )
        session.execute(
            text("UPDATE therapist_assignments SET valid_to = '2025-11-15' WHERE id = :i"),
            {"i": a.id},
        )

    writes = _assignment_writes(session, ref, insert_first_then_close)
    session.rollback()
    assert writes == [("INSERT", "therapist_assignments"), ("UPDATE", "therapist_assignments")]
    assert writes != [("UPDATE", "therapist_assignments"), ("INSERT", "therapist_assignments")]


# ================================================================ end
def test_end_an_open_assignment(session, ref):
    a = assign(session, ref).item
    session.commit()
    ended = svc.end(session, a.id, D(2025, 12, 31), patient_id=a.patient_id)
    session.commit()
    assert ended.valid_to == D(2025, 12, 31)
    assert audit(session)[-1] == (
        "assignment.ended",
        "therapist_assignments",
        a.id,
        {"patient_id": ref.p1, "therapy_type_id": ref.speech, "reason": "ended"},
    )


@pytest.mark.parametrize("valid_to", [D(2025, 9, 16), D(2026, 11, 26), D(2099, 1, 1)])
def test_end_on_the_start_day_today_or_in_the_future(session, ref, valid_to):
    a = assign(session, ref).item
    assert svc.end(session, a.id, valid_to, patient_id=a.patient_id).valid_to == valid_to


def test_an_end_before_the_start_is_refused(session, ref):
    a = assign(session, ref).item
    session.commit()
    before = rows(session), audit(session)
    assert (
        code_of(lambda: svc.end(session, a.id, D(2025, 9, 15), patient_id=a.patient_id))
        == "invalid_value"
    )
    assert (rows(session), audit(session)) == before


def test_an_already_closed_assignment_cannot_be_ended_again(session, ref):
    a = assign(session, ref).item
    svc.end(session, a.id, D(2025, 12, 31), patient_id=a.patient_id)
    session.commit()
    assert (
        code_of(lambda: svc.end(session, a.id, D(2026, 1, 31), patient_id=a.patient_id))
        == "not_open"
    )
    assert (
        code_of(lambda: svc.end(session, a.id, D(2025, 12, 31), patient_id=a.patient_id))
        == "not_open"
    )


def test_a_voided_assignment_cannot_be_ended(session, ref):
    a = assign(session, ref).item
    svc.void(session, a.id, NOW, patient_id=a.patient_id)
    session.commit()
    assert (
        code_of(lambda: svc.end(session, a.id, D(2025, 12, 31), patient_id=a.patient_id))
        == "voided"
    )


def test_ending_works_after_the_references_became_inactive(session, ref):
    a = assign(session, ref).item
    session.commit()
    for table, attr in (("patients", "p1"), ("therapists", "t1"), ("therapy_types", "speech")):
        session.execute(
            text(f"UPDATE {table} SET active = 0 WHERE id = :i"), {"i": getattr(ref, attr)}
        )
    session.commit()
    assert svc.end(session, a.id, D(2025, 12, 31), patient_id=a.patient_id).valid_to == D(
        2025, 12, 31
    )
    session.commit()


def test_end_and_void_check_the_owning_patient(session, ref):
    a = assign(session, ref).item
    session.commit()
    assert (
        code_of(lambda: svc.end(session, a.id, D(2025, 12, 31), patient_id=ref.p2)) == "not_found"
    )
    assert code_of(lambda: svc.void(session, a.id, NOW, patient_id=ref.p2)) == "not_found"
    assert (
        code_of(lambda: svc.end(session, 99999, D(2025, 12, 31), patient_id=ref.p1)) == "not_found"
    )
    assert svc.end(session, a.id, D(2025, 12, 31), patient_id=ref.p1).valid_to is not None


def test_ending_never_touches_period_snapshots(session):
    pat, _, items, thr, per, refs = setup_period(session)
    f.period_therapy(session, per, refs["speech"], thr)
    session.commit()
    a = svc.assign(session, pat.id, items["speech"].therapy_type_id, thr.id, D(2025, 9, 16)).item
    session.commit()
    before = session.execute(text("SELECT * FROM period_therapies ORDER BY id")).all()
    svc.end(
        session, a.id, D(2025, 10, 31), patient_id=a.patient_id
    )  # ends inside the period window
    session.commit()
    assert session.execute(text("SELECT * FROM period_therapies ORDER BY id")).all() == before


# ================================================================ void
def test_void_an_unused_assignment(session, ref):
    a = assign(session, ref).item
    session.commit()
    voided = svc.void(session, a.id, NOW, patient_id=a.patient_id)
    session.commit()
    assert voided.voided_at == NOW
    stored = session.execute(
        text("SELECT voided_at FROM therapist_assignments WHERE id = :i"), {"i": a.id}
    ).scalar()
    assert stored == "2026-03-02 10:15:30.123456"  # the row is kept, stamped by SQLAlchemy
    assert len(rows(session)) == 1
    assert audit(session)[-1] == (
        "assignment.voided",
        "therapist_assignments",
        a.id,
        {"patient_id": ref.p1, "therapy_type_id": ref.speech},
    )


def test_an_end_of_month_void_stamp_is_accepted(session, ref):
    """The timestamp class that broke the first CHECK expression (SQLite 3.45 datetime())."""
    a = assign(session, ref).item
    svc.void(session, a.id, datetime(2026, 12, 31, 23, 59, 59, 999999), patient_id=a.patient_id)
    session.commit()


def test_an_assignment_cannot_be_voided_twice(session, ref):
    a = assign(session, ref).item
    svc.void(session, a.id, NOW, patient_id=a.patient_id)
    session.commit()
    before = audit(session)
    assert (
        code_of(lambda: svc.void(session, a.id, NOW, patient_id=a.patient_id)) == "already_voided"
    )
    assert audit(session) == before


def _period_setup(session, status="draft"):
    pat, _, items, thr, per, refs = setup_period(session)  # period 16/10/2025 - 15/11/2025
    f.period_therapy(session, per, refs["speech"], thr)
    if status == "issued":
        issue(session, per)
    session.commit()
    return pat.id, items["speech"].therapy_type_id, thr.id, per.id


@pytest.mark.parametrize("status", ["draft", "issued"])
def test_an_assignment_used_by_a_period_cannot_be_voided(session, status):
    patient_id, speech, therapist_id, period_id = _period_setup(session, status)
    a = svc.assign(session, patient_id, speech, therapist_id, D(2025, 9, 16)).item
    session.commit()
    before = rows(session), audit(session)
    with pytest.raises(svc.AssignmentError) as info:
        svc.void(session, a.id, NOW, patient_id=a.patient_id)
    assert info.value.code == "assignment_in_use"
    assert info.value.details == {"period_ids": [period_id]}
    assert (rows(session), audit(session)) == before


def test_an_approved_schedule_period_also_blocks_a_void(session):
    patient_id, speech, therapist_id, period_id = _period_setup(session)
    session.execute(
        text("UPDATE periods SET status = 'schedule_approved' WHERE id = :i"), {"i": period_id}
    )
    a = svc.assign(session, patient_id, speech, therapist_id, D(2025, 9, 16)).item
    session.commit()
    assert (
        code_of(lambda: svc.void(session, a.id, NOW, patient_id=a.patient_id))
        == "assignment_in_use"
    )


@pytest.mark.parametrize(
    "valid_from, valid_to, used",
    [
        (D(2025, 11, 15), None, True),  # starts on the period's last day
        (D(2025, 11, 16), None, False),  # the day after
        (D(2025, 1, 1), D(2025, 10, 16), True),  # ends on the period's first day
        (D(2025, 1, 1), D(2025, 10, 15), False),  # the day before
    ],
)
def test_void_usage_uses_the_inclusive_overlap(session, valid_from, valid_to, used):
    patient_id, speech, therapist_id, _ = _period_setup(session)
    a = svc.assign(session, patient_id, speech, therapist_id, valid_from).item
    if valid_to is not None:
        svc.end(session, a.id, valid_to, patient_id=a.patient_id)
    session.commit()
    if used:
        assert (
            code_of(lambda: svc.void(session, a.id, NOW, patient_id=a.patient_id))
            == "assignment_in_use"
        )
    else:
        svc.void(session, a.id, NOW, patient_id=a.patient_id)
        session.commit()


def test_voiding_does_not_reopen_the_predecessor(session, ref):
    first = assign(session, ref).item
    second = assign(session, ref, therapist="t2", valid_from=D(2025, 11, 16)).item
    session.commit()
    svc.void(session, second.id, NOW, patient_id=second.patient_id)
    session.commit()
    assert session.get(TherapistAssignment, first.id).valid_to == D(2025, 11, 15)  # still closed
    # the slot it left is free for a new (e.g. corrected) assignment
    third = assign(session, ref, therapist="t3", valid_from=D(2025, 11, 16)).item
    session.commit()
    assert third.valid_to is None and invariant_violations(session) == []


def test_voided_assignments_are_excluded_from_every_calculation(session, ref):
    mistake = assign(session, ref).item
    svc.void(session, mistake.id, NOW, patient_id=mistake.patient_id)
    session.commit()
    # no open row any more: a new assignment of the same dates is not an overlap ...
    fresh = assign(session, ref, therapist="t2").item
    session.commit()
    # ... nor "already assigned", and the window only sees the live row
    window = svc.assignment_for_window(session, ref.p1, ref.speech, D(2025, 10, 1), D(2025, 10, 31))
    assert window.status == "covered" and window.assignment_ids == (fresh.id,)
    assert window.therapist_id == ref.t2
    # a voided row is still in the history, marked
    history = svc.history(session, ref.p1)
    assert {r.id for r in history} == {mistake.id, fresh.id}
    assert [r.voided_at is not None for r in history if r.id == mistake.id] == [True]


# ================================================================ window classification
def window(session, ref, start, end, therapy="speech"):
    return svc.assignment_for_window(session, ref.p1, getattr(ref, therapy), start, end)


def test_window_covered_by_one_assignment(session, ref):
    a = assign(session, ref, valid_from=D(2025, 9, 16)).item
    session.commit()
    w = window(session, ref, D(2025, 10, 16), D(2025, 11, 15))
    assert (w.status, w.therapist_id, w.therapist_ids, w.assignment_ids, w.has_gap) == (
        "covered",
        ref.t1,
        (ref.t1,),
        (a.id,),
        False,
    )


def test_window_covered_exactly_to_the_edges(session, ref):
    a = assign(session, ref, valid_from=D(2025, 10, 16)).item
    svc.end(session, a.id, D(2025, 11, 15), patient_id=a.patient_id)
    session.commit()
    assert window(session, ref, D(2025, 10, 16), D(2025, 11, 15)).status == "covered"
    assert window(session, ref, D(2025, 10, 15), D(2025, 11, 15)).status == "gap"  # one day early
    assert window(session, ref, D(2025, 10, 16), D(2025, 11, 16)).status == "gap"  # one day late


def test_window_none(session, ref):
    assign(session, ref, therapy="psy")  # another therapy only
    session.commit()
    w = window(session, ref, D(2025, 10, 16), D(2025, 11, 15))
    assert (w.status, w.therapist_id, w.therapist_ids, w.assignment_ids) == ("none", None, (), ())


@pytest.mark.parametrize(
    "intervals, start, end",
    [
        ([("2025-10-20", None)], "2025-10-16", "2025-11-15"),  # gap at the start
        ([("2025-01-01", "2025-11-10")], "2025-10-16", "2025-11-15"),  # gap at the end
        (
            [("2025-10-16", "2025-10-25"), ("2025-11-01", None)],
            "2025-10-16",
            "2025-11-15",
        ),  # middle
    ],
)
def test_window_gap(session, ref, intervals, start, end):
    for valid_from, valid_to in intervals:
        a = assign(session, ref, valid_from=D.fromisoformat(valid_from)).item
        if valid_to:
            svc.end(session, a.id, D.fromisoformat(valid_to), patient_id=a.patient_id)
    session.commit()
    w = window(session, ref, D.fromisoformat(start), D.fromisoformat(end))
    assert (w.status, w.therapist_id, w.has_gap) == ("gap", ref.t1, True)


def test_window_changed(session, ref):
    assign(session, ref, valid_from=D(2025, 9, 16))
    assign(session, ref, therapist="t2", valid_from=D(2025, 11, 1))
    session.commit()
    w = window(session, ref, D(2025, 10, 16), D(2025, 11, 15))
    assert (w.status, w.therapist_id, w.therapist_ids, w.has_gap) == (
        "changed",
        None,
        (ref.t1, ref.t2),
        False,
    )


def test_window_contiguous_rows_of_the_same_therapist_are_covered(session, ref):
    """A, voided B, then A again from B's start: contiguous rows, one therapist."""
    a = assign(session, ref, valid_from=D(2025, 9, 16)).item
    b = assign(session, ref, therapist="t2", valid_from=D(2025, 11, 1)).item
    svc.void(session, b.id, NOW, patient_id=b.patient_id)
    a2 = assign(session, ref, valid_from=D(2025, 11, 1)).item  # same therapist resumes
    session.commit()
    w = window(session, ref, D(2025, 10, 16), D(2025, 11, 15))
    assert (w.status, w.therapist_id, w.assignment_ids, w.has_gap) == (
        "covered",
        ref.t1,
        (a.id, a2.id),
        False,
    )


def test_window_with_both_a_gap_and_a_change_is_changed_and_reports_the_gap(session, ref):
    a = assign(session, ref, valid_from=D(2025, 9, 16)).item
    svc.end(session, a.id, D(2025, 10, 25), patient_id=a.patient_id)
    assign(session, ref, therapist="t2", valid_from=D(2025, 11, 1))  # gap 26-31 October
    session.commit()
    w = window(session, ref, D(2025, 10, 16), D(2025, 11, 15))
    assert (w.status, w.therapist_ids, w.has_gap) == ("changed", (ref.t1, ref.t2), True)


def test_window_arguments_are_validated(session, ref):
    assert (
        code_of(lambda: window(session, ref, D(2025, 11, 15), D(2025, 10, 16))) == "invalid_value"
    )
    assert code_of(lambda: window(session, ref, "2025-10-16", D(2025, 11, 15))) == "invalid_value"
    assert window(session, ref, D(2025, 10, 16), D(2025, 10, 16)).status == "none"  # one day


def test_reads_write_nothing(session, ref):
    a = assign(session, ref).item
    session.commit()
    before = audit(session), session.execute(text("SELECT count(*) FROM audit_log")).scalar()
    window(session, ref, D(2025, 10, 1), D(2025, 10, 31))
    svc.history(session, ref.p1)
    svc.get_assignment(session, a.id)
    svc.periods_using(session, a)
    assert not session.new and not session.dirty
    session.commit()
    assert (
        audit(session),
        session.execute(text("SELECT count(*) FROM audit_log")).scalar(),
    ) == before


# ================================================================ audit privacy
def test_audit_entries_carry_ids_only(session, ref):
    names = [
        session.execute(text("SELECT first_name || last_name || father_name || amka FROM patients"))
        .scalars()
        .all(),
        session.execute(text("SELECT full_name FROM therapists")).scalars().all(),
    ]
    a = assign(session, ref).item
    b = assign(session, ref, therapist="t2", valid_from=D(2025, 11, 16)).item
    svc.end(session, b.id, D(2025, 12, 31), patient_id=b.patient_id)
    c = assign(session, ref, therapy="psy").item
    svc.void(session, c.id, NOW, patient_id=c.patient_id)
    session.commit()
    entries = audit(session)
    assert [e[0] for e in entries] == [
        "assignment.created",
        "assignment.ended",
        "assignment.created",
        "assignment.ended",
        "assignment.created",
        "assignment.voided",
    ]
    allowed = {"patient_id", "therapy_type_id", "therapist_id", "reason"}
    for _, entity, entity_id, details in entries:
        assert entity == "therapist_assignments" and isinstance(entity_id, int)
        assert set(details) <= allowed
        assert all(isinstance(v, int) for k, v in details.items() if k != "reason")
    dump = json.dumps(entries, ensure_ascii=False)
    for value in [v for group in names for v in group] + [synthetic_amka(1), synthetic_amka(2)]:
        assert value not in dump
    assert {a.id, b.id, c.id} <= {e[2] for e in entries}


# ================================================================ concurrency
def _race(db_path, work, n=2):
    """Run ``work(session)`` in n threads at once, each with its own engine (its own SQLite
    connection, BEGIN IMMEDIATE), committing on success. Returns the outcomes."""
    barrier = threading.Barrier(n)
    outcomes = [None] * n

    def run(i):
        engine = make_engine(db_path)
        try:
            with Session(engine) as s:
                barrier.wait(timeout=15)
                try:
                    work(s, i)
                    s.commit()
                    outcomes[i] = "ok"
                except svc.AssignmentError as exc:
                    s.rollback()
                    outcomes[i] = exc.code
        finally:
            engine.dispose()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    return outcomes


def test_concurrent_first_assignments_give_exactly_one(session, ref, db_path):
    therapists = (ref.t1, ref.t2)
    for round_no in range(5):
        patient = f.patient(session, amka=synthetic_amka(100 + round_no)).id
        session.commit()
        outcomes = _race(
            db_path,
            lambda s, i, p=patient: svc.assign(s, p, ref.speech, therapists[i], D(2025, 9, 16)),
        )
        assert sorted(outcomes) == ["ok", "overlapping_assignment"], outcomes
    session.expire_all()
    assert invariant_violations(session) == []


def test_concurrent_reassignments_never_leave_two_open_rows(session, ref, db_path):
    for round_no in range(5):
        patient = f.patient(session, amka=synthetic_amka(200 + round_no)).id
        session.commit()
        svc.assign(session, patient, ref.speech, ref.t1, D(2025, 9, 16))
        session.commit()
        starts = (D(2025, 11, 16), D(2025, 12, 1))
        therapists = (ref.t2, ref.t3)
        outcomes = _race(
            db_path,
            lambda s, i, p=patient, t=therapists, d=starts: svc.assign(
                s, p, ref.speech, t[i], d[i]
            ),
        )
        assert "ok" in outcomes and set(outcomes) <= {"ok", "overlapping_assignment"}, outcomes
    session.expire_all()
    assert invariant_violations(session) == []


def test_concurrent_end_and_reassignment_keep_the_invariants(session, ref, db_path):
    for round_no in range(5):
        patient = f.patient(session, amka=synthetic_amka(300 + round_no)).id
        session.commit()
        first = svc.assign(session, patient, ref.speech, ref.t1, D(2025, 9, 16)).item.id
        session.commit()

        def work(s, i, p=patient, a=first):
            if i == 0:
                svc.end(s, a, D(2025, 12, 31), patient_id=p)
            else:
                svc.assign(s, p, ref.speech, ref.t2, D(2025, 11, 16))

        outcomes = _race(db_path, work)
        # either order is valid: end then a refused overlapping reassignment, or reassign then a
        # refused end of the now-closed row
        assert sorted(outcomes) in (["ok", "overlapping_assignment"], ["not_open", "ok"]), outcomes
    session.expire_all()
    assert invariant_violations(session) == []


# ================================================================ audit fixes: date bounds
@pytest.mark.parametrize("valid_from", [svc.DATE_MIN, svc.DATE_MAX])
def test_the_date_bounds_themselves_are_accepted(session, ref, valid_from):
    assert assign(session, ref, valid_from=valid_from).item.valid_from == valid_from


@pytest.mark.parametrize("valid_from", [D(1999, 12, 31), D(2101, 1, 1), D(1, 1, 1), D.max])
def test_assign_refuses_dates_outside_the_bounds(session, ref, valid_from):
    with pytest.raises(svc.AssignmentError) as info:
        assign(session, ref, valid_from=valid_from)
    assert info.value.code == "invalid_value" and info.value.details == {}
    assert "2000-01-01" in info.value.message and "2100-12-31" in info.value.message
    assert rows(session) == [] and audit(session) == []


def test_end_accepts_the_upper_bound_and_refuses_beyond_it(session, ref):
    a = assign(session, ref).item
    session.commit()
    before = rows(session), audit(session)
    for bad in (D(2101, 1, 1), D.max):
        assert code_of(lambda b=bad: svc.end(session, a.id, b, patient_id=ref.p1)) == (
            "invalid_value"
        )
    assert (rows(session), audit(session)) == before
    assert svc.end(session, a.id, svc.DATE_MAX, patient_id=ref.p1).valid_to == svc.DATE_MAX


@pytest.mark.parametrize(
    "start, end",
    [
        (D(1999, 12, 31), D(2025, 1, 31)),
        (D(2025, 1, 1), D(2101, 1, 1)),
        (D(1, 1, 1), D.max),
    ],
)
def test_window_bounds_are_enforced(session, ref, start, end):
    assert code_of(lambda: window(session, ref, start, end)) == "invalid_value"


def test_window_accepts_the_full_allowed_range(session, ref):
    assign(session, ref, valid_from=svc.DATE_MIN)
    session.commit()
    w = window(session, ref, svc.DATE_MIN, svc.DATE_MAX)
    assert (w.status, w.has_gap) == ("covered", False)


# ================================================================ audit fixes: the sentinel
def test_a_row_ending_the_day_before_the_upper_bound_leaves_the_last_day_uncovered(session, ref):
    """Regression: with ``date.max`` as the open-ended stand-in, advancing the cursor past a real
    end date could equal it and read as "open-ended". The last allowed day must stay a gap."""
    a = assign(session, ref, valid_from=D(2100, 1, 1)).item
    svc.end(session, a.id, D(2100, 12, 30), patient_id=ref.p1)
    session.commit()
    w = window(session, ref, D(2100, 12, 1), svc.DATE_MAX)
    assert (w.status, w.has_gap, w.therapist_id) == ("gap", True, ref.t1)
    # exactly the final day is the uncovered one
    assert window(session, ref, D(2100, 12, 1), D(2100, 12, 30)).status == "covered"
    last = window(session, ref, svc.DATE_MAX, svc.DATE_MAX)
    assert (last.status, last.has_gap) == ("none", True)


def test_a_row_ending_on_the_upper_bound_covers_it(session, ref):
    a = assign(session, ref, valid_from=D(2100, 1, 1)).item
    svc.end(session, a.id, svc.DATE_MAX, patient_id=ref.p1)
    session.commit()
    assert window(session, ref, D(2100, 12, 1), svc.DATE_MAX).status == "covered"


# ================================================================ audit fixes: void timestamps
def _stored_void(session, ref, now) -> str:
    a = assign(session, ref).item
    svc.void(session, a.id, now, patient_id=ref.p1)
    session.commit()
    return session.execute(
        text("SELECT voided_at FROM therapist_assignments WHERE id = :i"), {"i": a.id}
    ).scalar()


def test_an_aware_now_is_converted_to_utc(session, ref):
    from datetime import timedelta, timezone

    aware = datetime(2026, 3, 2, 12, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    assert _stored_void(session, ref, aware) == "2026-03-02 10:00:00.000000"


def test_a_naive_utc_now_is_stored_unchanged_with_microseconds(session, ref):
    assert _stored_void(session, ref, NOW) == "2026-03-02 10:15:30.123456"


def test_an_aware_now_keeps_its_microseconds_and_crosses_midnight_correctly(session, ref):
    from datetime import timedelta, timezone

    aware = datetime(2026, 1, 1, 1, 30, 0, 654321, tzinfo=timezone(timedelta(hours=2)))
    assert _stored_void(session, ref, aware) == "2025-12-31 23:30:00.654321"


def test_void_refuses_a_non_datetime_now(session, ref):
    a = assign(session, ref).item
    assert code_of(lambda: svc.void(session, a.id, D(2026, 3, 2), patient_id=ref.p1)) == (
        "invalid_value"
    )


# ================================================================ audit fixes: ownership
def test_end_and_void_cannot_be_called_without_the_owning_patient(session, ref):
    a = assign(session, ref).item
    session.commit()
    with pytest.raises(TypeError):
        svc.end(session, a.id, D(2025, 12, 31))  # patient_id omitted
    with pytest.raises(TypeError):
        svc.void(session, a.id, NOW)
    with pytest.raises(TypeError):
        svc.end(session, a.id, D(2025, 12, 31), ref.p1)  # positional is not accepted either
    assert rows(session)[0][5] is None  # nothing changed


# ================================================================ audit fixes: edge cases
def test_reassignment_when_the_open_assignment_is_future_dated(session, ref):
    future = assign(session, ref, valid_from=D(2027, 1, 1)).item
    session.commit()
    result = assign(session, ref, therapist="t2", valid_from=D(2027, 3, 1))
    session.commit()
    assert result.closed.id == future.id and result.closed.valid_to == D(2027, 2, 28)
    # a reassignment dated before the future start is still an overlap
    assert code_of(lambda: assign(session, ref, therapist="t3", valid_from=D(2026, 12, 1))) == (
        "overlapping_assignment"
    )
    assert invariant_violations(session) == []


def test_ending_a_one_day_predecessor_on_its_only_day(session, ref):
    """A reassignment the day after a start leaves a one-day predecessor, already closed on its
    start day; a fresh one-day assignment can be ended with valid_to == valid_from."""
    first = assign(session, ref, valid_from=D(2025, 9, 16)).item
    assign(session, ref, therapist="t2", valid_from=D(2025, 9, 17))
    session.commit()
    assert session.get(TherapistAssignment, first.id).valid_to == D(2025, 9, 16)
    assert (
        code_of(lambda: svc.end(session, first.id, D(2025, 9, 16), patient_id=ref.p1)) == "not_open"
    )
    one_day = assign(session, ref, therapy="psy", valid_from=D(2025, 9, 16)).item
    ended = svc.end(session, one_day.id, D(2025, 9, 16), patient_id=ref.p1)
    session.commit()
    assert ended.valid_from == ended.valid_to == D(2025, 9, 16)
    w = svc.assignment_for_window(session, ref.p1, ref.psy, D(2025, 9, 16), D(2025, 9, 16))
    assert w.status == "covered"


def test_window_starting_before_the_first_assignment_and_ending_inside_an_open_one(session, ref):
    a = assign(session, ref, valid_from=D(2025, 10, 20)).item
    session.commit()
    w = window(session, ref, D(2025, 10, 16), D(2025, 11, 15))
    assert (w.status, w.therapist_id, w.assignment_ids, w.has_gap) == (
        "gap",
        ref.t1,
        (a.id,),
        True,
    )


# ================================================================ final audit fixes: ownership
BAD_OWNERS = [None, True, False, "1", 1.0, b"1", [1]]


@pytest.mark.parametrize("owner", BAD_OWNERS, ids=repr)
def test_end_refuses_an_invalid_owner_value_and_changes_nothing(session, ref, owner):
    a = assign(session, ref).item
    session.commit()
    before = rows(session), audit(session)
    with pytest.raises(svc.AssignmentError) as info:
        svc.end(session, a.id, D(2025, 12, 31), patient_id=owner)
    assert info.value.code == "invalid_value" and info.value.details == {}
    assert (rows(session), audit(session)) == before
    session.commit()
    assert (rows(session), audit(session)) == before


@pytest.mark.parametrize("owner", BAD_OWNERS, ids=repr)
def test_void_refuses_an_invalid_owner_value_and_changes_nothing(session, ref, owner):
    a = assign(session, ref).item
    session.commit()
    before = rows(session), audit(session)
    with pytest.raises(svc.AssignmentError) as info:
        svc.void(session, a.id, NOW, patient_id=owner)
    assert info.value.code == "invalid_value" and info.value.details == {}
    assert (rows(session), audit(session)) == before
    session.commit()
    assert (rows(session), audit(session)) == before


def test_an_invalid_owner_is_refused_even_for_an_unknown_assignment(session, ref):
    """The owner value is checked first: it can never reach the lookup and disable its check."""
    for call in (
        lambda: svc.end(session, 99999, D(2025, 12, 31), patient_id=None),
        lambda: svc.void(session, 99999, NOW, patient_id=None),
    ):
        assert code_of(call) == "invalid_value"


def test_another_patients_integer_id_is_still_not_found_and_the_owner_still_works(session, ref):
    a = assign(session, ref).item
    session.commit()
    before = rows(session), audit(session)
    assert code_of(lambda: svc.end(session, a.id, D(2025, 12, 31), patient_id=ref.p2)) == (
        "not_found"
    )
    assert code_of(lambda: svc.void(session, a.id, NOW, patient_id=ref.p2)) == "not_found"
    assert (rows(session), audit(session)) == before
    b = assign(session, ref, therapy="psy").item
    assert svc.end(session, a.id, D(2025, 12, 31), patient_id=ref.p1).valid_to == D(2025, 12, 31)
    assert svc.void(session, b.id, NOW, patient_id=ref.p1).voided_at == NOW
    session.commit()


# ================================================================ final audit fixes: timezones
def test_a_tzinfo_without_an_offset_is_taken_as_naive_utc_and_not_shifted(session, ref):
    """Python treats a datetime whose ``utcoffset()`` is ``None`` as naive (local time) for
    ``astimezone``; the service must keep its clock time as UTC instead of shifting it."""
    from datetime import tzinfo

    class NoOffset(tzinfo):
        def utcoffset(self, dt):
            return None

        def dst(self, dt):
            return None

        def tzname(self, dt):
            return "no-offset"

    odd = datetime(2026, 3, 2, 10, 15, 30, 123456, tzinfo=NoOffset())
    assert odd.tzinfo is not None and odd.utcoffset() is None
    assert _stored_void(session, ref, odd) == "2026-03-02 10:15:30.123456"


def test_a_zero_offset_aware_now_is_stored_unchanged(session, ref):
    from datetime import UTC

    assert _stored_void(session, ref, datetime(2026, 3, 2, 10, 0, 0, 7, tzinfo=UTC)) == (
        "2026-03-02 10:00:00.000007"
    )


# ================================================================ final audit fixes: one-day row
def test_a_one_day_assignment_ended_on_its_start_becomes_a_one_day_predecessor(session, ref):
    """End a fresh assignment on its own start day, then assign another therapist from the next
    day: the original row is a one-day predecessor and the new one starts the day after."""
    one_day = assign(session, ref, valid_from=D(2025, 9, 16)).item
    ended = svc.end(session, one_day.id, D(2025, 9, 16), patient_id=ref.p1)
    assert ended.valid_from == ended.valid_to == D(2025, 9, 16)
    result = assign(session, ref, therapist="t2", valid_from=D(2025, 9, 17))
    session.commit()
    assert result.closed is None  # nothing open to close: the one-day row was already ended
    assert result.item.valid_from == D(2025, 9, 17) and result.item.valid_to is None
    assert rows(session) == [
        (one_day.id, ref.p1, ref.speech, ref.t1, "2025-09-16", "2025-09-16", 0),
        (result.item.id, ref.p1, ref.speech, ref.t2, "2025-09-17", None, 0),
    ]
    w = window(session, ref, D(2025, 9, 16), D(2025, 9, 17))
    assert (w.status, w.therapist_ids, w.has_gap) == ("changed", (ref.t1, ref.t2), False)
    assert invariant_violations(session) == []
