"""patient_usage(..., today=date) is void-aware and date-aware (M5.3 integration).

``open_assignments`` counts non-voided assignments that are current or upcoming on ``today``:
``voided_at IS NULL AND (valid_to IS NULL OR valid_to >= today)``. Every other count, and the
result shape, is unchanged. Assignments are created through the real assignment service.
"""

from __future__ import annotations

import dataclasses
from datetime import date, datetime

import pytest

from app.services import assignments as asg
from app.services import patients as psvc
from tests.db import factories as f
from tests.db.test_periods import issue, setup_period

D = date
TODAY = D(2026, 3, 2)
NOW = datetime(2026, 3, 2, 10, 0, 0)


def usage(session, ref, today=TODAY):
    return psvc.patient_usage(session, ref.p1, today=today)


def assign(session, ref, therapy, valid_from, valid_to=None, therapist="t1"):
    row = asg.assign(
        session, ref.p1, getattr(ref, therapy), getattr(ref, therapist), valid_from
    ).item
    if valid_to is not None:
        asg.end(session, row.id, valid_to, patient_id=ref.p1)
    session.commit()
    return row


def test_today_is_a_required_keyword(session, ref):
    with pytest.raises(TypeError):
        psvc.patient_usage(session, ref.p1)
    with pytest.raises(TypeError):
        psvc.patient_usage(session, ref.p1, TODAY)


def test_a_current_open_assignment_is_counted(session, ref):
    assign(session, ref, "speech", D(2025, 9, 16))
    assert usage(session, ref).open_assignments == 1


def test_a_future_open_assignment_is_counted(session, ref):
    assign(session, ref, "speech", D(2027, 1, 1))
    assert usage(session, ref).open_assignments == 1


def test_an_assignment_ending_today_is_counted(session, ref):
    assign(session, ref, "speech", D(2025, 9, 16), valid_to=TODAY)
    assert usage(session, ref).open_assignments == 1


def test_an_assignment_ending_yesterday_is_not_counted(session, ref):
    assign(session, ref, "speech", D(2025, 9, 16), valid_to=D(2026, 3, 1))
    assert usage(session, ref).open_assignments == 0


def test_an_assignment_closed_in_the_future_is_counted(session, ref):
    assign(session, ref, "speech", D(2025, 9, 16), valid_to=D(2026, 12, 31))
    assert usage(session, ref).open_assignments == 1


def test_a_voided_open_assignment_is_not_counted(session, ref):
    row = assign(session, ref, "speech", D(2025, 9, 16))
    asg.void(session, row.id, NOW, patient_id=ref.p1)
    session.commit()
    assert usage(session, ref).open_assignments == 0


def test_a_voided_future_assignment_is_not_counted(session, ref):
    row = assign(session, ref, "speech", D(2027, 1, 1))
    asg.void(session, row.id, NOW, patient_id=ref.p1)
    session.commit()
    assert usage(session, ref).open_assignments == 0


def test_counts_follow_the_given_date(session, ref):
    """One therapy ended in the past, one current, one future, one voided: the count moves with
    ``today``, and the voided one never counts."""
    assign(session, ref, "speech", D(2025, 1, 1), valid_to=D(2025, 6, 30))  # ended
    assign(session, ref, "psy", D(2025, 9, 16))  # current
    voided = assign(session, ref, "speech", D(2025, 9, 1))  # becomes voided
    asg.void(session, voided.id, NOW, patient_id=ref.p1)
    session.commit()
    assert usage(session, ref, today=D(2025, 3, 1)).open_assignments == 2  # ended + psy (future)
    assert usage(session, ref, today=D(2025, 6, 30)).open_assignments == 2  # ends today
    assert usage(session, ref, today=D(2025, 7, 1)).open_assignments == 1  # psy only
    assert usage(session, ref, today=TODAY).open_assignments == 1


def test_other_patients_assignments_are_not_counted(session, ref):
    asg.assign(session, ref.p2, ref.speech, ref.t1, D(2025, 9, 16))
    session.commit()
    assert usage(session, ref).open_assignments == 0


def test_the_other_counts_and_the_shape_are_unchanged(session):
    """The same scenario as M5.2's usage test, plus assignments: every non-assignment count is
    exactly as before and the result still has exactly the M5.2 fields."""
    pat, _, items, thr, per, refs = setup_period(session)
    f.period_therapy(session, per, refs["speech"], thr)
    issue(session, per)
    session.commit()
    speech = items["speech"].therapy_type_id
    asg.assign(session, pat.id, speech, thr.id, D(2025, 9, 16))
    session.commit()
    result = psvc.patient_usage(session, pat.id, today=TODAY)
    assert result == psvc.Usage(
        prescriptions=1,
        draft_prescriptions=0,
        open_assignments=1,
        unissued_periods=0,
        issued_documents=1,
    )
    assert [field.name for field in dataclasses.fields(psvc.Usage)] == [
        "prescriptions",
        "draft_prescriptions",
        "open_assignments",
        "unissued_periods",
        "issued_documents",
    ]


def test_deactivation_warnings_use_the_date_of_now(session, ref):
    """set_patient_active passes now.date(): an assignment that ended before that day is no
    longer reported as open work; one ending that day still is."""
    assign(session, ref, "speech", D(2025, 9, 16), valid_to=D(2026, 3, 1))  # ended yesterday
    saved = psvc.set_patient_active(session, ref.p1, False, NOW)
    assert "open_assignments" not in {w.code for w in saved.warnings}
    psvc.set_patient_active(session, ref.p1, True, NOW)
    assign(session, ref, "psy", D(2025, 9, 16), valid_to=TODAY)  # ends today
    saved = psvc.set_patient_active(session, ref.p1, False, NOW)
    assert [(w.code, w.count) for w in saved.warnings if w.code == "open_assignments"] == [
        ("open_assignments", 1)
    ]
