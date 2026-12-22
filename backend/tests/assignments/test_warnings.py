"""Advisory period warnings of the assignment service (M5.3, step 4): ``periods_overlapping`` and
``warnings_for_assign`` / ``_end`` / ``_void``. Real migrated database, the real assignment
service, synthetic data. Warnings are read-only and carry codes and ids only."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime

import pytest
from sqlalchemy import event, text

from app.models import Patient, Therapist, TherapyType
from app.services import assignments as svc
from app.storage import FileStore
from tests.db import factories as f

D = date

OCT = (D(2025, 10, 16), D(2025, 11, 15))
NOV = (D(2025, 11, 16), D(2025, 12, 15))
DEC = (D(2025, 12, 16), D(2026, 1, 15))
JAN = (D(2026, 1, 16), D(2026, 2, 15))
START = D(2025, 1, 1)


@pytest.fixture()
def tv(session):
    return f.version(session, f.template(session, "Πρότυπο", "1:1"))


class Builder:
    """Creates document periods (with their prescription chain) for tests."""

    def __init__(self, session, ref, tv):
        self.session, self.ref, self.tv = session, ref, tv

    def period(self, patient_id, therapy_type_id, therapist_id, window, status="draft"):
        s = self.session
        pat = s.get(Patient, patient_id)
        rx = f.prescription(s, pat, *window)
        item = f.item(s, rx, s.get(TherapyType, therapy_type_id), 8)
        referral = f.referral(s, item, 1, *window, 8)
        per = f.period(s, pat, *window)
        f.period_therapy(s, per, referral, s.get(Therapist, therapist_id))
        if status == "issued":
            self.issue(per)
        elif status != "draft":
            s.execute(
                text("UPDATE periods SET status = :st WHERE id = :i"), {"st": status, "i": per.id}
            )
        s.commit()
        return per.id

    def issue(self, per):
        f.document(self.session, per, self.tv)
        self.session.execute(
            text("UPDATE periods SET status = 'issued' WHERE id = :i"), {"i": per.id}
        )

    def reopen(self, period_id):
        self.session.execute(
            text("UPDATE periods SET status = 'draft' WHERE id = :i"), {"i": period_id}
        )
        self.session.commit()


@pytest.fixture()
def make(session, ref, tv):
    return Builder(session, ref, tv)


def assign(session, ref, therapist, valid_from=START, patient=None, tt=None):
    out = svc.assign(session, patient or ref.p1, tt or ref.speech, therapist, valid_from)
    session.commit()
    return out.item


def end(session, ref, row, valid_to, patient=None):
    svc.end(session, row.id, valid_to, patient_id=patient or ref.p1)
    session.commit()


def codes(result):
    return {w.code: (w.period_ids, w.issued_period_ids) for w in result.periods}


# ---------------------------------------------------------------- classification
def test_a_period_covered_by_its_stored_therapist_gives_no_warning(session, ref, make):
    make.period(ref.p1, ref.speech, ref.t1, OCT)
    assign(session, ref, ref.t1)
    result = svc.warnings_for_assign(session, ref.p1, ref.speech, START)
    assert result.periods == () and result.template is None


def test_a_period_fully_covered_by_another_therapist_differs(session, ref, make):
    per = make.period(ref.p1, ref.speech, ref.t1, OCT)  # stored: t1
    assign(session, ref, ref.t2)  # whole period is t2's
    result = svc.warnings_for_assign(session, ref.p1, ref.speech, START)
    assert codes(result) == {"period_therapist_differs": ((per,), ())}


def test_a_reassignment_inside_the_window_crosses_the_change(session, ref, make):
    per = make.period(ref.p1, ref.speech, ref.t1, OCT)
    assign(session, ref, ref.t1)
    assign(session, ref, ref.t2, D(2025, 11, 1))  # t1 until 31 Oct, t2 from 1 Nov
    result = svc.warnings_for_assign(session, ref.p1, ref.speech, D(2025, 11, 1))
    assert codes(result) == {"period_crosses_assignment_change": ((per,), ())}


def test_crossing_is_reported_even_when_the_period_therapist_is_one_of_them(session, ref, make):
    """Stored t2 equals the later therapist, but the window still has two therapists."""
    per = make.period(ref.p1, ref.speech, ref.t2, OCT)
    assign(session, ref, ref.t1)
    assign(session, ref, ref.t2, D(2025, 11, 1))
    assert codes(svc.warnings_for_assign(session, ref.p1, ref.speech, D(2025, 11, 1))) == {
        "period_crosses_assignment_change": ((per,), ())
    }


def test_an_assignment_that_starts_inside_the_window_leaves_the_start_unassigned(
    session, ref, make
):
    per = make.period(ref.p1, ref.speech, ref.t1, OCT)
    assign(session, ref, ref.t1, D(2025, 10, 20))  # 16-19 Oct are uncovered
    result = svc.warnings_for_assign(session, ref.p1, ref.speech, D(2025, 10, 20))
    assert codes(result) == {"period_partly_unassigned": ((per,), ())}


def test_ending_inside_the_window_leaves_the_rest_unassigned(session, ref, make):
    per = make.period(ref.p1, ref.speech, ref.t1, OCT)
    row = assign(session, ref, ref.t1)
    end(session, ref, row, D(2025, 11, 14))  # 15 Nov uncovered
    result = svc.warnings_for_end(session, ref.p1, ref.speech, D(2025, 11, 14))
    assert codes(result) == {"period_partly_unassigned": ((per,), ())}


def test_a_window_with_no_assignment_at_all_is_unassigned(session, ref, make):
    per = make.period(ref.p1, ref.speech, ref.t1, OCT)
    row = assign(session, ref, ref.t1)
    end(session, ref, row, D(2025, 9, 30))
    result = svc.warnings_for_end(session, ref.p1, ref.speech, D(2025, 9, 30))
    assert codes(result) == {"period_unassigned": ((per,), ())}


def test_a_patient_without_any_assignment_has_unassigned_periods(session, ref, make):
    per = make.period(ref.p1, ref.speech, ref.t1, OCT)
    assert codes(svc.warnings_for_assign(session, ref.p1, ref.speech, START)) == {
        "period_unassigned": ((per,), ())
    }


def test_several_therapists_win_over_a_gap(session, ref, make):
    per = make.period(ref.p1, ref.speech, ref.t1, OCT)
    first = assign(session, ref, ref.t1, D(2025, 10, 10))
    end(session, ref, first, D(2025, 10, 20))
    assign(session, ref, ref.t2, D(2025, 10, 25))  # gap 21-24 Oct, two therapists
    win = svc.assignment_for_window(session, ref.p1, ref.speech, *OCT)
    assert win.status == "changed" and win.has_gap
    assert codes(svc.warnings_for_assign(session, ref.p1, ref.speech, D(2025, 10, 25))) == {
        "period_crosses_assignment_change": ((per,), ())
    }


def test_one_code_per_period_and_every_period_is_classified_on_its_own_window(session, ref, make):
    differs = make.period(ref.p1, ref.speech, ref.t1, OCT)  # t2 covers it fully
    crossing = make.period(ref.p1, ref.speech, ref.t2, NOV)
    fine = make.period(ref.p1, ref.speech, ref.t3, DEC)
    assign(session, ref, ref.t2, D(2025, 1, 1))
    assign(session, ref, ref.t3, D(2025, 12, 1))  # t2 until 30 Nov, t3 from 1 Dec
    # NOV is 16 Nov-15 Dec: t2 then t3 -> crossing; DEC: t3 only, stored t3 -> fine
    result = svc.warnings_for_assign(session, ref.p1, ref.speech, START)
    assert [w.code for w in result.periods] == [
        "period_therapist_differs",
        "period_crosses_assignment_change",
    ]  # the fixed order of PERIOD_WARNING_CODES
    assert codes(result) == {
        "period_therapist_differs": ((differs,), ()),
        "period_crosses_assignment_change": ((crossing,), ()),
    }
    assert fine not in [i for w in result.periods for i in w.period_ids]


# ---------------------------------------------------------------- affected range (inclusive)
def test_assign_range_starts_on_the_assignment_date_inclusive(session, ref, make):
    ends_before = make.period(ref.p1, ref.speech, ref.t1, OCT)  # ends 15 Nov
    assign(session, ref, ref.t2, D(2025, 1, 1))  # t2 covers everything: mismatch for all
    # D = 16 Nov: the period ended the day before -> not affected
    assert svc.warnings_for_assign(session, ref.p1, ref.speech, D(2025, 11, 16)).periods == ()
    # D = 15 Nov: its last day -> affected (inclusive)
    result = svc.warnings_for_assign(session, ref.p1, ref.speech, D(2025, 11, 15))
    assert codes(result) == {"period_therapist_differs": ((ends_before,), ())}


def test_periods_starting_after_the_date_are_affected(session, ref, make):
    later = make.period(ref.p1, ref.speech, ref.t1, JAN)
    assign(session, ref, ref.t2)
    assert codes(svc.warnings_for_assign(session, ref.p1, ref.speech, D(2025, 10, 1))) == {
        "period_therapist_differs": ((later,), ())
    }


def test_end_range_starts_the_day_after_the_end_date(session, ref, make):
    per = make.period(ref.p1, ref.speech, ref.t1, OCT)  # ends 15 Nov
    row = assign(session, ref, ref.t1)
    end(session, ref, row, D(2025, 11, 14))  # 15 Nov is uncovered
    # range [15 Nov, ...): the period's last day is inside it (inclusive overlap)
    assert codes(svc.warnings_for_end(session, ref.p1, ref.speech, D(2025, 11, 14))) == {
        "period_partly_unassigned": ((per,), ())
    }
    # the same period is outside the range [16 Nov, ...) of an end on 15 Nov
    assert svc.warnings_for_end(session, ref.p1, ref.speech, D(2025, 11, 15)).periods == ()


def test_a_period_that_ends_before_the_end_range_is_never_reported(session, ref, make):
    early = make.period(ref.p1, ref.speech, ref.t1, OCT)  # ends 15 Nov
    later = make.period(ref.p1, ref.speech, ref.t1, JAN)
    row = assign(session, ref, ref.t1)
    end(session, ref, row, D(2025, 11, 15))
    result = svc.warnings_for_end(session, ref.p1, ref.speech, D(2025, 11, 15))
    assert codes(result) == {"period_unassigned": ((later,), ())}
    assert early not in result.periods[0].period_ids


def test_void_has_no_period_range(session, ref, make):
    make.period(ref.p1, ref.speech, ref.t1, OCT)  # a period elsewhere in time
    assign(session, ref, ref.t2, D(2024, 1, 1))
    assert svc.warnings_for_void(session, ref.p1, ref.speech, D(2024, 1, 1)).periods == ()


# ---------------------------------------------------------------- issued / draft / reopened
def test_issued_periods_are_a_subset_and_reopened_ones_are_not_issued(session, ref, make):
    issued = make.period(ref.p1, ref.speech, ref.t1, OCT, status="issued")
    draft = make.period(ref.p1, ref.speech, ref.t1, NOV)
    approved = make.period(ref.p1, ref.speech, ref.t1, DEC, status="schedule_approved")
    reopened = make.period(ref.p1, ref.speech, ref.t1, JAN, status="issued")
    make.reopen(reopened)  # a correction in progress: status draft again
    assign(session, ref, ref.t2)
    (warning,) = svc.warnings_for_assign(session, ref.p1, ref.speech, START).periods
    assert warning.code == "period_therapist_differs"
    assert warning.period_ids == (issued, draft, approved, reopened)
    assert warning.issued_period_ids == (issued,)
    assert set(warning.issued_period_ids) <= set(warning.period_ids)


def test_all_issued_periods(session, ref, make):
    a = make.period(ref.p1, ref.speech, ref.t1, OCT, status="issued")
    assign(session, ref, ref.t2)
    (warning,) = svc.warnings_for_assign(session, ref.p1, ref.speech, START).periods
    assert (warning.period_ids, warning.issued_period_ids) == ((a,), (a,))


# ---------------------------------------------------------------- periods_overlapping range
def test_periods_overlapping_rejects_a_non_date_end(session, ref):
    for bad in ("2025-12-31", 20251231, datetime(2025, 12, 31)):
        with pytest.raises(svc.AssignmentError) as info:
            svc.periods_overlapping(session, ref.p1, ref.speech, START, bad)
        assert info.value.code == "invalid_value"


def test_periods_overlapping_rejects_an_inverted_range(session, ref, make):
    make.period(ref.p1, ref.speech, ref.t1, OCT)
    with pytest.raises(svc.AssignmentError) as info:
        svc.periods_overlapping(session, ref.p1, ref.speech, D(2025, 11, 1), D(2025, 10, 31))
    assert info.value.code == "invalid_value"


def test_periods_overlapping_still_works_for_valid_ranges(session, ref, make):
    oct_id = make.period(ref.p1, ref.speech, ref.t1, OCT)  # 16 Oct - 15 Nov
    nov_id = make.period(ref.p1, ref.speech, ref.t1, NOV)  # 16 Nov - 15 Dec

    def ids(start, end=None):
        return [r.id for r in svc.periods_overlapping(session, ref.p1, ref.speech, start, end)]

    assert ids(D(2025, 11, 15), D(2025, 11, 16)) == [oct_id, nov_id]  # both touch it
    assert ids(D(2025, 11, 15), D(2025, 11, 15)) == [oct_id]  # a one-day range (end == start)
    assert ids(D(2025, 11, 16), D(2025, 11, 16)) == [nov_id]
    assert ids(D(2025, 10, 1), D(2025, 10, 15)) == []  # ends the day before the first window
    assert ids(D(2025, 12, 15)) == [nov_id]  # open-ended: the last day is inclusive
    assert ids(D(2025, 12, 16)) == []


# ---------------------------------------------------------------- isolation and voided rows
def test_another_patients_and_another_therapys_periods_are_ignored(session, ref, make):
    mine = make.period(ref.p1, ref.speech, ref.t1, OCT)
    make.period(ref.p2, ref.speech, ref.t1, OCT)  # same window and therapy, another patient
    make.period(ref.p1, ref.psy, ref.t1, NOV)  # same patient, another therapy
    assign(session, ref, ref.t2)  # p1 speech only
    assert [r.id for r in svc.periods_overlapping(session, ref.p1, ref.speech, START)] == [mine]
    result = svc.warnings_for_assign(session, ref.p1, ref.speech, START)
    assert codes(result) == {"period_therapist_differs": ((mine,), ())}
    # the others have no assignments at all: asking about them reports only their own periods
    other_patient = svc.warnings_for_assign(session, ref.p2, ref.speech, START)
    assert [i for w in other_patient.periods for i in w.period_ids] != [mine]
    other_therapy = svc.warnings_for_assign(session, ref.p1, ref.psy, START)
    assert mine not in [i for w in other_therapy.periods for i in w.period_ids]


def test_another_patients_assignments_do_not_cover_a_period(session, ref, make):
    per = make.period(ref.p1, ref.speech, ref.t1, OCT)
    assign(session, ref, ref.t1, patient=ref.p2)  # p2 is covered, p1 is not
    assert codes(svc.warnings_for_assign(session, ref.p1, ref.speech, START)) == {
        "period_unassigned": ((per,), ())
    }


def test_a_voided_assignment_is_invisible(session, ref, make):
    assign(session, ref, ref.t1)
    second = assign(session, ref, ref.t2, D(2025, 10, 1))  # t1 until 30 Sep
    svc.void(session, second.id, datetime(2026, 1, 1), patient_id=ref.p1)
    session.commit()
    per = make.period(ref.p1, ref.speech, ref.t2, OCT)  # created after the void
    # t2's voided row would cover the window; without it nobody does
    assert codes(svc.warnings_for_void(session, ref.p1, ref.speech, D(2025, 10, 1))) == {}
    assert codes(svc.warnings_for_assign(session, ref.p1, ref.speech, D(2025, 10, 1))) == {
        "period_unassigned": ((per,), ())
    }


# ---------------------------------------------------------------- read-only, privacy, queries
TABLES = (
    "periods",
    "period_therapies",
    "scheduled_sessions",
    "generated_documents",
    "therapist_assignments",
    "audit_log",
    "patients",
)


def snapshot(session):
    return {t: session.execute(text(f"SELECT * FROM {t} ORDER BY 1")).all() for t in TABLES}


def test_warnings_change_nothing(session, ref, make):
    make.period(ref.p1, ref.speech, ref.t1, OCT, status="issued")
    make.period(ref.p1, ref.speech, ref.t1, NOV)
    assign(session, ref, ref.t2)
    before = snapshot(session)
    svc.warnings_for_assign(session, ref.p1, ref.speech, START)
    svc.warnings_for_end(session, ref.p1, ref.speech, D(2025, 10, 31))
    svc.warnings_for_void(session, ref.p1, ref.speech, START)
    svc.periods_overlapping(session, ref.p1, ref.speech, START, D(2026, 1, 1))
    assert not session.new and not session.dirty and not session.deleted
    assert snapshot(session) == before


def test_payloads_hold_only_codes_and_ids(session, ref, make):
    make.period(ref.p1, ref.speech, ref.t1, OCT)
    assign(session, ref, ref.t2)
    result = svc.warnings_for_assign(session, ref.p1, ref.speech, START)
    for warning in result.periods:
        payload = asdict(warning)
        assert set(payload) == {"code", "period_ids", "issued_period_ids"}
        assert payload["code"] in svc.PERIOD_WARNING_CODES
        assert all(type(i) is int for i in payload["period_ids"] + payload["issued_period_ids"])
    assert set(asdict(svc.PeriodRef(1, START, START, "draft", 1))) == {
        "id",
        "start_date",
        "end_date",
        "status",
        "therapist_id",
    }  # no names, no patient data


def statements(session, work):
    seen: list[str] = []

    def record(_conn, _cursor, statement, *_rest):
        if statement.lstrip().upper().startswith("SELECT"):  # not the transaction's pragmas
            seen.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        work()
    finally:
        event.remove(engine, "before_cursor_execute", record)
    return len(seen)


def test_the_number_of_queries_does_not_grow_with_the_number_of_periods(session, ref, make):
    assign(session, ref, ref.t2)
    make.period(ref.p1, ref.speech, ref.t1, OCT)
    one = statements(session, lambda: svc.warnings_for_assign(session, ref.p1, ref.speech, START))
    for window in (NOV, DEC, JAN):
        make.period(ref.p1, ref.speech, ref.t1, window)
    many = statements(session, lambda: svc.warnings_for_assign(session, ref.p1, ref.speech, START))
    assert one == many == 2  # the periods, then the assignments once


# ---------------------------------------------------------------- inputs and the template check
@pytest.mark.parametrize("call", ["assign", "end", "void"])
def test_dates_are_validated_like_the_service(session, ref, call):
    fn = {
        "assign": svc.warnings_for_assign,
        "end": svc.warnings_for_end,
        "void": svc.warnings_for_void,
    }[call]
    for bad in (
        datetime(2025, 1, 1),
        "2025-01-01",
        None,
        D(1999, 12, 31),
        D(2101, 1, 1),
    ):
        with pytest.raises(svc.AssignmentError) as info:
            fn(session, ref.p1, ref.speech, bad)
        assert info.value.code == "invalid_value"


class Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, session, store, patient_id, *, on):
        self.calls.append((patient_id, on))
        return ("check", on)


@pytest.fixture()
def recorder(monkeypatch):
    rec = Recorder()
    monkeypatch.setattr(svc, "template_check_for_patient", rec)
    return rec


def test_the_template_check_uses_the_effective_change_date(session, ref, recorder):
    store = object()
    assert svc.warnings_for_assign(
        session, ref.p1, ref.speech, D(2024, 3, 5), store=store
    ).template == (
        "check",
        D(2024, 3, 5),
    )  # backdated: its own date, never "today"
    assert svc.warnings_for_end(
        session, ref.p1, ref.speech, D(2025, 6, 30), store=store
    ).template == (
        "check",
        D(2025, 7, 1),
    )
    assert svc.warnings_for_void(
        session, ref.p1, ref.speech, D(2025, 2, 1), store=store
    ).template == (
        "check",
        D(2025, 2, 1),
    )
    assert recorder.calls == [
        (ref.p1, D(2024, 3, 5)),
        (ref.p1, D(2025, 7, 1)),
        (ref.p1, D(2025, 2, 1)),
    ]


def test_end_on_the_last_supported_date_skips_the_template_check(session, ref, recorder):
    result = svc.warnings_for_end(session, ref.p1, ref.speech, svc.DATE_MAX, store=object())
    assert result.template is None and recorder.calls == []


def test_without_a_store_no_template_check_runs(session, ref, recorder):
    assert svc.warnings_for_assign(session, ref.p1, ref.speech, START).template is None
    assert recorder.calls == []


def test_the_real_template_check_runs_with_a_read_only_store(session, ref, tmp_path):
    root = tmp_path / "nowhere"
    assign(session, ref, ref.t1)
    result = svc.warnings_for_assign(
        session, ref.p1, ref.speech, START, store=FileStore.existing(root)
    )
    assert result.template.on == START
    assert result.template.warning.code == "template_no_match"  # no template registered
    assert not root.exists()
