"""Therapist assignments (M5.3 core service; ARCHITECTURE.md §4, migration 0006).

Who delivers which therapy to a patient, over time. History is kept: an assignment is only
*closed* (``valid_to``, once) or *voided* (``voided_at``, once), never edited or deleted.
Intervals are inclusive on both ends; ``valid_to = None`` means open-ended. Voided rows stay in
the table but are invisible to every rule and calculation here.

The caller owns the transaction (one ``BEGIN IMMEDIATE`` write per request, ``app.api.deps``):
nothing here commits. Every failure raises ``AssignmentError`` (a stable ``code``, an actionable
message and ids only — never names, AMKAs or notes). The services check every rule first; the
0006 triggers are the backstop, and their refusals are mapped to the same codes by fixed message
text (the exception text is never echoed).

Operations:
  * ``assign``  first assignment or reassignment. With an open-ended assignment for the same
    patient and therapy: same therapist -> ``already_assigned``; a start on or before its start
    -> ``overlapping_assignment``; otherwise it is closed the day before the new start and the new
    one created, atomically (a SAVEPOINT: if the insert fails, the close is undone). Without one,
    any overlap with non-voided history (incl. rows closed in the future) is refused; gaps are
    never filled automatically. Past, current and future dates are all allowed.
  * ``end``  close an open assignment (any date on/after its start). Allowed even when the
    patient, therapist or therapy type has since been deactivated. Period snapshots are untouched.
  * ``void``  only while no document period (any status) of that patient and therapy overlaps
    the assignment interval. The row is kept; no other assignment is reopened or rewritten.
  * ``assignment_for_window``  read-only classification of a date window (for M6):
    ``covered`` / ``none`` / ``gap`` / ``changed``.

Audit (entity ``therapist_assignments``, ids only): ``assignment.created``
{patient_id, therapy_type_id, therapist_id}, ``assignment.ended`` {patient_id, therapy_type_id,
reason: reassigned | ended}, ``assignment.voided`` {patient_id, therapy_type_id}. Reads write
nothing. Nothing in this module logs.

Reads for the API (M5.3, step 4; all take explicit dates, nothing here reads the system clock):
  * ``history_view`` / ``assignment_view``  assignments joined with their therapy type and
    therapist *names* (never the patient's) and a derived ``status``;
    ``assignment_status`` precedence: voided -> ended -> upcoming -> current, on the
    caller-supplied Athens business date.
  * ``open_assignment_ids``  the open (current or upcoming) assignments of one therapist or
    therapy type; ``open_assignments_warnings`` wraps it as the advisory ``open_assignments``
    warning, which the reference routes compute after their commit, in a read-only transaction.
  * ``periods_overlapping``  document periods of one patient *and* therapy type whose window
    overlaps a date range (inclusive; open-ended when ``end`` is None).
  * ``warnings_for_assign`` / ``_end`` / ``_void``  advisory warnings, read-only; call them
    *after* the change, in the same transaction, so they see the history as it now is. Affected
    range: assign at D -> [D, infinity); end at E -> [E+1, infinity); void -> none (a void is
    refused while any period overlaps). Each affected period is classified against the
    non-voided history of that patient and therapy over the period's own window, one code per
    period: ``period_unassigned`` (nobody covers any day), ``period_crosses_assignment_change``
    (several therapists in the window; wins over a gap), ``period_partly_unassigned`` (one
    therapist, some days uncovered), ``period_therapist_differs`` (fully covered by one
    therapist who is not the period's stored one). A period covered by its stored therapist gives
    no warning. Issued periods are listed again in ``issued_period_ids`` (a subset of
    ``period_ids``); a reopened period is ``draft`` and so belongs to the non-issued rest.
    Warnings never change a period, ``period_therapies``, a snapshot or an assignment. They carry
    codes and ids only. With a ``store`` the matching-template check
    (``template_check_for_patient``) is added for the date the change takes effect.

Not in this slice: API/schemas, deactivation warnings.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import Patient, Period, PeriodTherapy, Therapist, TherapistAssignment, TherapyType
from app.services.audit import record_audit
from app.services.templates import TemplateCheck, template_check_for_patient
from app.storage import FileStore

ENTITY = "therapist_assignments"
OPEN_END = date.max  # stands in for valid_to IS NULL when comparing an interval end
# the approved range for every date the service accepts (inclusive); far from date.max, so a
# real date can never be confused with the open-ended stand-in
DATE_MIN = date(2000, 1, 1)
DATE_MAX = date(2100, 12, 31)


class AssignmentError(Exception):
    """``details`` holds ids only."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


@dataclass(frozen=True)
class Assigned:
    """The new assignment, and the one closed to make room for it (reassignment), if any."""

    item: TherapistAssignment
    closed: TherapistAssignment | None = None


@dataclass(frozen=True)
class WindowAssignment:
    """How a date window is covered by the non-voided assignments of one patient and therapy.

    ``status``: ``covered`` (one therapist, every day), ``none`` (no assignment overlaps),
    ``gap`` (one therapist, some days uncovered) or ``changed`` (several therapists; wins over
    ``gap``). ``has_gap``: at least one day of the requested window is uncovered; this is always
    ``True`` for ``none``, and for ``changed`` it keeps the gap that the status does not show.
    ``therapist_id`` is set only when exactly one therapist appears."""

    status: str
    therapist_id: int | None
    therapist_ids: tuple[int, ...]
    assignment_ids: tuple[int, ...]
    has_gap: bool


# ---------------------------------------------------------------- helpers
_OVERLAP_MESSAGE = "the dates overlap another assignment of this therapy"
_INTEGRITY_MESSAGES = (
    ("assignment overlaps another assignment", "overlapping_assignment", _OVERLAP_MESSAGE),
    ("UNIQUE constraint failed: therapist_assignments", "overlapping_assignment", _OVERLAP_MESSAGE),
    ("assignment patient does not exist", "inactive_patient", "the patient is inactive"),
    ("assignment therapist does not exist", "inactive_therapist", "the therapist is inactive"),
    (
        "assignment therapy type does not exist",
        "inactive_therapy_type",
        "the therapy type is inactive",
    ),
    ("a voided assignment cannot change", "voided", "the assignment is voided"),
    ("assignment end date can be set only once", "not_open", "the assignment is already closed"),
    ("used by a document period", "assignment_in_use", "a document period uses this assignment"),
    (
        "valid_to_after_valid_from",
        "invalid_value",
        "the end date must be on or after the start date",
    ),
)


def _flush(session: Session) -> None:
    """Database rules the checks above missed become ``AssignmentError`` (the message is looked
    up by fixed text, never taken from the exception: it could carry data)."""
    try:
        session.flush()
    except IntegrityError as exc:
        text = str(exc.orig)
        for needle, code, message in _INTEGRITY_MESSAGES:
            if needle in text:
                raise AssignmentError(code, message) from None
        raise AssignmentError("constraint_violation", "the data violates a database rule") from None


def _require_date(value: Any, field: str) -> date:
    """A real ``date`` (not a datetime) within DATE_MIN..DATE_MAX inclusive; never clamped."""
    if not isinstance(value, date) or isinstance(value, datetime):
        raise AssignmentError("invalid_value", f"{field} must be a date")
    if not DATE_MIN <= value <= DATE_MAX:
        raise AssignmentError("invalid_value", f"{field} must be between {DATE_MIN} and {DATE_MAX}")
    return value


def _require_active(session: Session, model, record_id: int, what: str):
    row = session.get(model, record_id)
    if row is None:
        raise AssignmentError("not_found", f"{what.replace('_', ' ')} not found")
    if not row.active:
        raise AssignmentError(f"inactive_{what}", f"the {what.replace('_', ' ')} is inactive")
    return row


def _end(row: TherapistAssignment) -> date:
    return OPEN_END if row.valid_to is None else row.valid_to


def _live_rows(session: Session, patient_id: int, therapy_type_id: int):
    """Non-voided assignments of one patient and therapy, oldest first."""
    return session.scalars(
        select(TherapistAssignment)
        .where(
            TherapistAssignment.patient_id == patient_id,
            TherapistAssignment.therapy_type_id == therapy_type_id,
            TherapistAssignment.voided_at.is_(None),
        )
        .order_by(TherapistAssignment.valid_from, TherapistAssignment.id)
    ).all()


def _require_owner(patient_id: Any) -> int:
    """The owning patient's id for a write: a real ``int`` (``bool``, ``None`` and anything else
    refused), so an invalid value can never turn the ownership check off."""
    if type(patient_id) is not int:
        raise AssignmentError("invalid_value", "patient_id must be an integer id")
    return patient_id


def get_assignment(
    session: Session, assignment_id: int, patient_id: int | None = None
) -> TherapistAssignment:
    """``patient_id`` (when given) must own the assignment; otherwise it is ``not_found``."""
    row = session.get(TherapistAssignment, assignment_id)
    if row is None or (patient_id is not None and row.patient_id != patient_id):
        raise AssignmentError("not_found", "assignment not found")
    return row


def _audit_ended(session: Session, row: TherapistAssignment, reason: str) -> None:
    record_audit(
        session,
        "assignment.ended",
        ENTITY,
        row.id,
        patient_id=row.patient_id,
        therapy_type_id=row.therapy_type_id,
        reason=reason,
    )


# ---------------------------------------------------------------- writes
def assign(
    session: Session,
    patient_id: int,
    therapy_type_id: int,
    therapist_id: int,
    valid_from: date,
) -> Assigned:
    valid_from = _require_date(valid_from, "valid_from")
    _require_active(session, Patient, patient_id, "patient")
    _require_active(session, TherapyType, therapy_type_id, "therapy_type")
    _require_active(session, Therapist, therapist_id, "therapist")

    rows = _live_rows(session, patient_id, therapy_type_id)
    open_row = next((r for r in rows if r.valid_to is None), None)
    if open_row is not None:
        if open_row.therapist_id == therapist_id:
            raise AssignmentError(
                "already_assigned",
                "this therapist is already assigned to this therapy",
                assignment_id=open_row.id,
            )
        if valid_from <= open_row.valid_from:
            raise AssignmentError(
                "overlapping_assignment",
                "a reassignment must start after the current assignment's start date",
                assignment_ids=[open_row.id],
            )
    else:
        overlapping = [r.id for r in rows if _end(r) >= valid_from]  # the new row is open-ended
        if overlapping:
            raise AssignmentError(
                "overlapping_assignment",
                _OVERLAP_MESSAGE,
                assignment_ids=overlapping,
            )

    new = TherapistAssignment(
        patient_id=patient_id,
        therapy_type_id=therapy_type_id,
        therapist_id=therapist_id,
        valid_from=valid_from,
    )
    # one atomic unit inside the caller's transaction: the close is flushed *before* the insert
    # (the partial unique index and the overlap trigger must see it), and a failed insert undoes
    # the close at once (SAVEPOINT), whatever the caller does next
    try:
        with session.begin_nested():
            if open_row is not None:
                open_row.valid_to = valid_from - timedelta(days=1)
                _flush(session)
                _audit_ended(session, open_row, "reassigned")
            session.add(new)
            _flush(session)
            record_audit(
                session,
                "assignment.created",
                ENTITY,
                new.id,
                patient_id=patient_id,
                therapy_type_id=therapy_type_id,
                therapist_id=therapist_id,
            )
            _flush(session)
    except AssignmentError:
        if new in session:
            session.expunge(new)
        raise
    return Assigned(new, open_row)


def end(
    session: Session, assignment_id: int, valid_to: date, *, patient_id: int
) -> TherapistAssignment:
    """``patient_id`` is required (a real ``int``): an assignment of another patient is
    ``not_found``."""
    patient_id = _require_owner(patient_id)
    valid_to = _require_date(valid_to, "valid_to")
    row = get_assignment(session, assignment_id, patient_id)
    if row.voided_at is not None:
        raise AssignmentError("voided", "the assignment is voided")
    if row.valid_to is not None:
        raise AssignmentError("not_open", "the assignment is already closed")
    if valid_to < row.valid_from:
        raise AssignmentError("invalid_value", "the end date must be on or after the start date")
    row.valid_to = valid_to
    _flush(session)
    _audit_ended(session, row, "ended")
    _flush(session)
    return row


def periods_using(session: Session, row: TherapistAssignment) -> list[int]:
    """Document periods (any status) of the patient with a therapy of this type whose window
    overlaps the assignment interval (inclusive). The same rule as the void trigger."""
    return list(
        session.scalars(
            select(Period.id)
            .join(PeriodTherapy, PeriodTherapy.period_id == Period.id)
            .where(
                Period.patient_id == row.patient_id,
                PeriodTherapy.therapy_type_id == row.therapy_type_id,
                Period.start_date <= _end(row),
                Period.end_date >= row.valid_from,
            )
            .distinct()
            .order_by(Period.id)
        )
    )


def void(
    session: Session, assignment_id: int, now: datetime, *, patient_id: int
) -> TherapistAssignment:
    """``patient_id`` is required (a real ``int``): an assignment of another patient is
    ``not_found``. ``now``: with a UTC offset it is converted to UTC; without one (naive, or a
    tzinfo whose ``utcoffset()`` is ``None``) it is taken as UTC (the application clock) and its
    clock time kept. Microseconds are kept either way."""
    patient_id = _require_owner(patient_id)
    row = get_assignment(session, assignment_id, patient_id)
    if row.voided_at is not None:
        raise AssignmentError("already_voided", "the assignment is already voided")
    used = periods_using(session, row)
    if used:
        raise AssignmentError(
            "assignment_in_use",
            "a document period uses this assignment; it cannot be voided",
            period_ids=used,
        )
    if not isinstance(now, datetime):
        raise AssignmentError("invalid_value", "now must be a datetime")
    if now.utcoffset() is not None:  # aware: convert, then drop the zone
        row.voided_at = now.astimezone(UTC).replace(tzinfo=None)
    else:  # naive (or an offset-less tzinfo): already UTC by convention, never shifted
        row.voided_at = now.replace(tzinfo=None)
    _flush(session)
    record_audit(
        session,
        "assignment.voided",
        ENTITY,
        row.id,
        patient_id=row.patient_id,
        therapy_type_id=row.therapy_type_id,
    )
    _flush(session)
    return row


# ---------------------------------------------------------------- reads
def history(session: Session, patient_id: int) -> list[TherapistAssignment]:
    """Every assignment of a patient, voided ones included (marked by ``voided_at``)."""
    return list(
        session.scalars(
            select(TherapistAssignment)
            .where(TherapistAssignment.patient_id == patient_id)
            .order_by(
                TherapistAssignment.therapy_type_id,
                TherapistAssignment.valid_from.desc(),
                TherapistAssignment.id.desc(),
            )
        )
    )


def assignment_for_window(
    session: Session, patient_id: int, therapy_type_id: int, start_date: date, end_date: date
) -> WindowAssignment:
    start_date = _require_date(start_date, "start_date")
    end_date = _require_date(end_date, "end_date")
    if end_date < start_date:
        raise AssignmentError("invalid_value", "the window end must be on or after its start")
    return _classify_window(_live_rows(session, patient_id, therapy_type_id), start_date, end_date)


def _classify_window(
    live_rows: list[TherapistAssignment], start_date: date, end_date: date
) -> WindowAssignment:
    """The pure part of ``assignment_for_window``: ``live_rows`` are the non-voided assignments of
    one patient and therapy ordered by start (the dates are not range-checked here, so a period
    window can be classified as it is stored)."""
    rows = [r for r in live_rows if r.valid_from <= end_date and _end(r) >= start_date]
    if not rows:
        return WindowAssignment("none", None, (), (), True)
    # ``cursor``: the first day not yet known to be covered; ``None`` once an open-ended row
    # covers everything from there on (kept apart from any real date, never compared to one)
    has_gap = False
    cursor: date | None = start_date
    for r in rows:  # non-voided rows never overlap (0006), so a single sweep suffices
        if cursor is None:
            break
        if r.valid_from > cursor:
            has_gap = True
        if r.valid_to is None:
            cursor = None
        elif r.valid_to >= cursor:
            cursor = r.valid_to + timedelta(days=1)
    if cursor is not None and cursor <= end_date:
        has_gap = True
    therapist_ids = tuple(dict.fromkeys(r.therapist_id for r in rows))
    if len(therapist_ids) > 1:
        status = "changed"
    else:
        status = "gap" if has_gap else "covered"
    return WindowAssignment(
        status,
        therapist_ids[0] if len(therapist_ids) == 1 else None,
        therapist_ids,
        tuple(r.id for r in rows),
        has_gap,
    )


def open_assignment_ids(
    session: Session,
    *,
    today: date,
    therapist_id: int | None = None,
    therapy_type_id: int | None = None,
) -> list[int]:
    """Ids of the *open* assignments of one therapist or one therapy type (exactly one of the two
    is given): not voided, and not ended before ``today`` (``valid_to`` open, or on/after the
    caller's Athens business date). That is the same set as the statuses ``current`` and
    ``upcoming`` of ``assignment_status``, in one query across all patients; ended and voided
    rows are left out. Read-only; ids only (no patient data)."""
    if (therapist_id is None) == (therapy_type_id is None):
        raise AssignmentError("invalid_value", "give either a therapist or a therapy type")
    today = _plain_date(today, "today")
    column = (
        TherapistAssignment.therapist_id
        if therapist_id is not None
        else TherapistAssignment.therapy_type_id
    )
    return list(
        session.scalars(
            select(TherapistAssignment.id)
            .where(
                column == (therapist_id if therapist_id is not None else therapy_type_id),
                TherapistAssignment.voided_at.is_(None),
                or_(TherapistAssignment.valid_to.is_(None), TherapistAssignment.valid_to >= today),
            )
            .order_by(TherapistAssignment.id)
        )
    )


OPEN_ASSIGNMENTS = "open_assignments"


@dataclass(frozen=True)
class OpenAssignmentsWarning:
    """Advisory ``open_assignments``: ids of the open assignments of a therapist or therapy type
    that is being deactivated (the same ``code``/``ids`` shape as the reference warnings)."""

    code: str
    ids: tuple[int, ...]


def open_assignments_warnings(
    session: Session,
    *,
    today: date,
    therapist_id: int | None = None,
    therapy_type_id: int | None = None,
) -> list[OpenAssignmentsWarning]:
    """The ``open_assignments`` warning for exactly one therapist or therapy type: a list with
    one warning, or empty when nothing is open. Read-only, ids only. It catches nothing: callers
    run it after their commit, in a read-only transaction of its own, and decide what a failure
    means."""
    ids = open_assignment_ids(
        session, today=today, therapist_id=therapist_id, therapy_type_id=therapy_type_id
    )
    return [OpenAssignmentsWarning(OPEN_ASSIGNMENTS, tuple(ids))] if ids else []


# ---------------------------------------------------------------- views (M5.3 API reads)
@dataclass(frozen=True)
class AssignmentView:
    """An assignment with the *names of its therapy type and therapist* (never the patient's)
    and its derived ``status`` on the supplied business date."""

    id: int
    patient_id: int
    therapy_type_id: int
    therapy_type_name: str
    therapist_id: int
    therapist_name: str
    valid_from: date
    valid_to: date | None
    voided_at: datetime | None
    status: str
    created_at: datetime


def _plain_date(value: Any, field: str) -> date:
    """A real ``date`` (not a datetime); the approved range is not applied (a business "today",
    or a period window as stored)."""
    if not isinstance(value, date) or isinstance(value, datetime):
        raise AssignmentError("invalid_value", f"{field} must be a date")
    return value


def assignment_status(row: TherapistAssignment, today: date) -> str:
    """``voided`` -> ``ended`` (``valid_to`` before today) -> ``upcoming`` (``valid_from`` after
    today) -> ``current``. ``today`` is the caller's Athens business date."""
    today = _plain_date(today, "today")
    if row.voided_at is not None:
        return "voided"
    if row.valid_to is not None and row.valid_to < today:
        return "ended"
    if row.valid_from > today:
        return "upcoming"
    return "current"


_VIEW_COLUMNS = (
    TherapistAssignment,
    TherapyType.name_el,
    Therapist.full_name,
)


def _views(session: Session, today: date, *conditions, order=()) -> list[AssignmentView]:
    """One joined query (no per-row lookups)."""
    today = _plain_date(today, "today")
    result = session.execute(
        select(*_VIEW_COLUMNS)
        .join(TherapyType, TherapyType.id == TherapistAssignment.therapy_type_id)
        .join(Therapist, Therapist.id == TherapistAssignment.therapist_id)
        .where(*conditions)
        .order_by(*order)
    ).all()
    return [
        AssignmentView(
            id=row.id,
            patient_id=row.patient_id,
            therapy_type_id=row.therapy_type_id,
            therapy_type_name=therapy_type_name,
            therapist_id=row.therapist_id,
            therapist_name=therapist_name,
            valid_from=row.valid_from,
            valid_to=row.valid_to,
            voided_at=row.voided_at,
            status=assignment_status(row, today),
            created_at=row.created_at,
        )
        for row, therapy_type_name, therapist_name in result
    ]


def history_view(session: Session, patient_id: int, *, today: date) -> list[AssignmentView]:
    """``history`` with names and status: every assignment of the patient (voided included), in
    the same order."""
    return _views(
        session,
        today,
        TherapistAssignment.patient_id == patient_id,
        order=(
            TherapistAssignment.therapy_type_id,
            TherapistAssignment.valid_from.desc(),
            TherapistAssignment.id.desc(),
        ),
    )


def assignment_view(
    session: Session, assignment_id: int, *, patient_id: int, today: date
) -> AssignmentView:
    """One assignment of the given patient; another patient's is ``not_found``."""
    patient_id = _require_owner(patient_id)
    found = _views(
        session,
        today,
        TherapistAssignment.id == assignment_id,
        TherapistAssignment.patient_id == patient_id,
    )
    if not found:
        raise AssignmentError("not_found", "assignment not found")
    return found[0]


# ---------------------------------------------------------------- advisory period warnings
@dataclass(frozen=True)
class PeriodRef:
    id: int
    start_date: date
    end_date: date
    status: str
    therapist_id: int  # the therapist stored for this therapy in the period (its snapshot)


@dataclass(frozen=True)
class PeriodWarning:
    """``issued_period_ids`` is a subset of ``period_ids``; the rest are not issued (draft,
    including reopened periods, or schedule_approved)."""

    code: str
    period_ids: tuple[int, ...]
    issued_period_ids: tuple[int, ...]


@dataclass(frozen=True)
class AssignmentWarnings:
    """``periods``: only the codes that apply, in a fixed order. ``template``: the advisory
    template check (None when no ``store`` was supplied or no date applies)."""

    periods: tuple[PeriodWarning, ...]
    template: TemplateCheck | None


PERIOD_WARNING_CODES = (
    "period_therapist_differs",
    "period_crosses_assignment_change",
    "period_partly_unassigned",
    "period_unassigned",
)


def periods_overlapping(
    session: Session,
    patient_id: int,
    therapy_type_id: int,
    start: date,
    end: date | None = None,
) -> list[PeriodRef]:
    """Document periods (any status) of this patient with a therapy of this type whose window
    overlaps ``[start, end]`` (inclusive; ``end`` None = open-ended; ``end`` before ``start`` is
    ``invalid_value``), by id. Scoped by both the patient and the therapy type; one row per period
    (``UNIQUE(period_id, therapy_type_id)``)."""
    start = _plain_date(start, "start")
    if end is not None:
        end = _plain_date(end, "end")
        if end < start:
            raise AssignmentError("invalid_value", "the range end must be on or after its start")
    query = (
        select(
            Period.id,
            Period.start_date,
            Period.end_date,
            Period.status,
            PeriodTherapy.therapist_id,
        )
        .join(PeriodTherapy, PeriodTherapy.period_id == Period.id)
        .where(
            Period.patient_id == patient_id,
            PeriodTherapy.therapy_type_id == therapy_type_id,
            Period.end_date >= start,
        )
        .order_by(Period.id)
    )
    if end is not None:
        query = query.where(Period.start_date <= end)
    return [PeriodRef(*r) for r in session.execute(query)]


def _period_code(window: WindowAssignment, stored_therapist_id: int) -> str | None:
    if window.status == "none":
        return "period_unassigned"
    if window.status == "changed":  # wins over a gap, as in assignment_for_window
        return "period_crosses_assignment_change"
    if window.status == "gap":
        return "period_partly_unassigned"
    return None if window.therapist_id == stored_therapist_id else "period_therapist_differs"


def _period_warnings(
    session: Session, patient_id: int, therapy_type_id: int, start: date
) -> tuple[PeriodWarning, ...]:
    refs = periods_overlapping(session, patient_id, therapy_type_id, start)
    if not refs:
        return ()
    live = _live_rows(session, patient_id, therapy_type_id)  # once, not per period
    by_code: dict[str, list[PeriodRef]] = {}
    for ref in refs:
        code = _period_code(_classify_window(live, ref.start_date, ref.end_date), ref.therapist_id)
        if code is not None:
            by_code.setdefault(code, []).append(ref)
    return tuple(
        PeriodWarning(
            code,
            tuple(r.id for r in by_code[code]),
            tuple(r.id for r in by_code[code] if r.status == "issued"),
        )
        for code in PERIOD_WARNING_CODES
        if code in by_code
    )


def _template(
    session: Session, store: FileStore | None, patient_id: int, on: date | None
) -> TemplateCheck | None:
    if store is None or on is None:
        return None
    return template_check_for_patient(session, store, patient_id, on=on)


def warnings_for_assign(
    session: Session,
    patient_id: int,
    therapy_type_id: int,
    valid_from: date,
    *,
    store: FileStore | None = None,
) -> AssignmentWarnings:
    """After ``assign``: periods overlapping ``[valid_from, infinity)``; the template check on
    ``valid_from`` (backdated changes are described on their own date)."""
    valid_from = _require_date(valid_from, "valid_from")
    return AssignmentWarnings(
        _period_warnings(session, patient_id, therapy_type_id, valid_from),
        _template(session, store, patient_id, valid_from),
    )


def warnings_for_end(
    session: Session,
    patient_id: int,
    therapy_type_id: int,
    valid_to: date,
    *,
    store: FileStore | None = None,
) -> AssignmentWarnings:
    """After ``end``: periods overlapping ``[valid_to + 1, infinity)``; the template check on
    ``valid_to + 1``, skipped when that lies beyond the supported range."""
    valid_to = _require_date(valid_to, "valid_to")
    first_uncovered = valid_to + timedelta(days=1)
    return AssignmentWarnings(
        _period_warnings(session, patient_id, therapy_type_id, first_uncovered),
        _template(session, store, patient_id, first_uncovered if valid_to < DATE_MAX else None),
    )


def warnings_for_void(
    session: Session,
    patient_id: int,
    therapy_type_id: int,
    valid_from: date,
    *,
    store: FileStore | None = None,
) -> AssignmentWarnings:
    """After ``void`` of an assignment that started ``valid_from``: no period warnings (a void is
    refused while any period overlaps the assignment); the template check on its ``valid_from``."""
    valid_from = _require_date(valid_from, "valid_from")
    return AssignmentWarnings((), _template(session, store, patient_id, valid_from))


__all__ = [
    "Assigned",
    "AssignmentError",
    "AssignmentView",
    "AssignmentWarnings",
    "PERIOD_WARNING_CODES",
    "PeriodRef",
    "PeriodWarning",
    "WindowAssignment",
    "assign",
    "assignment_for_window",
    "assignment_status",
    "assignment_view",
    "end",
    "get_assignment",
    "history",
    "history_view",
    "OPEN_ASSIGNMENTS",
    "OpenAssignmentsWarning",
    "open_assignment_ids",
    "open_assignments_warnings",
    "periods_overlapping",
    "periods_using",
    "void",
    "warnings_for_assign",
    "warnings_for_end",
    "warnings_for_void",
]
