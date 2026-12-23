"""Therapist assignments of a patient (M5.3). Every route requires the administrator session and
the CSRF token (``protected_router``). There is deliberately no PATCH and no DELETE: an
assignment is closed (``end``) or voided (``void``), never edited or removed.

  GET  /api/patients/{pid}/assignments              history, newest first per therapy
  POST /api/patients/{pid}/assignments              assign / reassign
  POST /api/patients/{pid}/assignments/{aid}/end    close an open assignment
  POST /api/patients/{pid}/assignments/{aid}/void   void an unused assignment

All business rules live in ``app.services.assignments``; this module maps requests, errors and
responses. No query parameters are accepted. An assignment of another patient is ``404``.

Errors: 404 ``not_found``; 422 ``invalid_value`` / ``validation_error``; 409 for the other
service codes (``already_assigned``, ``overlapping_assignment``, ``not_open``, ``voided``,
``already_voided``, ``assignment_in_use`` with ``period_ids``, ``inactive_patient``,
``inactive_therapist``, ``inactive_therapy_type``, ``constraint_violation``). Only fixed codes,
fixed messages and ids are returned.

Transaction and advisory isolation (a write route normally commits after it returns): the primary
change, its audit entry and the response data are produced in the request's write transaction,
which the route then **commits itself**. The advisory warnings (affected periods, template check)
are computed afterwards in a *separate, fresh read-only transaction*, so they see the committed
state and can never undo or break the change. If that calculation fails for any reason the change
stays, and the response carries the fixed warning ``advisory_unavailable``; the failure is logged
by exception type only (never its message, which could hold paths or data). The template check
reads files through the read-only ``FileStore`` and never writes anything.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import Depends, Path

from app.api.deps import (
    BusinessToday,
    Database,
    DbSession,
    ReadOnlyFileStore,
    allow_query,
    get_clock,
    get_database,
)
from app.api.responses import error_responses
from app.auth.dependencies import protected_router
from app.errors import ApiError, exception_type_names
from app.schemas.assignments import (
    AdvisoryWarning,
    AssignmentChanged,
    AssignmentCreate,
    AssignmentCreated,
    AssignmentEnd,
    AssignmentList,
    AssignmentOut,
)
from app.schemas.patients import EmptyBody
from app.services import assignments as service
from app.services import patients as patient_service
from app.storage import FileStore

logger = logging.getLogger("app.assignments")

assignments = protected_router(prefix="/patients/{patient_id}/assignments", tags=["assignments"])

RecordId = Annotated[int, Path(ge=1, le=2**63 - 1)]
Clock = Annotated[Callable[[], datetime], Depends(get_clock)]
DatabaseDep = Annotated[Database, Depends(get_database)]
NO_QUERY = [Depends(allow_query())]

ADVISORY_UNAVAILABLE = "advisory_unavailable"


# the service codes that mean "the request conflicts with the current data" (409)
CONFLICT_CODES = frozenset(
    {
        "inactive_patient",
        "inactive_therapy_type",
        "inactive_therapist",
        "already_assigned",
        "overlapping_assignment",
        "not_open",
        "voided",
        "already_voided",
        "assignment_in_use",
        "constraint_violation",
    }
)


def _http(exc: service.AssignmentError) -> ApiError:
    """Only the known codes become client errors. Any other code is not a refusal the client
    caused but a defect (a new service code nobody classified, or a bug): it is re-raised
    unchanged, so the crash guard answers a generic 500 and logs its type."""
    if exc.code == "not_found":
        status = 404
    elif exc.code == "invalid_value":
        status = 422
    elif exc.code in CONFLICT_CODES:
        status = 409
    else:
        raise exc
    return ApiError(status, exc.code, message=exc.message, **exc.details)


def _out(view: service.AssignmentView) -> AssignmentOut:
    return AssignmentOut(**view.__dict__)


def _warnings(result: service.AssignmentWarnings) -> list[AdvisoryWarning]:
    out = [
        AdvisoryWarning(code=w.code, ids=list(w.period_ids), issued_ids=list(w.issued_period_ids))
        for w in result.periods
    ]
    check = result.template
    if check is not None and check.warning is not None:
        w = check.warning
        out.append(
            AdvisoryWarning(code=w.code, ids=list(w.template_ids), on=check.on, reason=w.reason)
        )
    return out


def _advisory(
    database: Database,
    store: FileStore,
    calculate: Callable[[object, FileStore], service.AssignmentWarnings],
) -> list[AdvisoryWarning]:
    """Run the advisory calculation in its own read-only transaction (never the request's), after
    the primary change was committed. Any failure becomes the fixed ``advisory_unavailable``
    warning; the exception's type is logged, never its message."""
    try:
        with database.transaction(read_only=True) as session:
            return _warnings(calculate(session, store))
    except Exception as exc:
        logger.error("assignment advisory failed: %s", exception_type_names(exc))
        return [AdvisoryWarning(code=ADVISORY_UNAVAILABLE)]


@assignments.get(
    "",
    response_model=AssignmentList,
    dependencies=NO_QUERY,
    responses=error_responses(
        unsafe=False, not_found=True, unprocessable=("unknown_query_parameter",)
    ),
)
def list_assignments(patient_id: RecordId, db: DbSession, today: BusinessToday):
    try:
        patient_service.get_patient(db, patient_id)
    except patient_service.PatientError:
        raise ApiError(404, "not_found", message="patient not found") from None
    views = service.history_view(db, patient_id, today=today)
    return {"items": [_out(v) for v in views]}


@assignments.post(
    "",
    status_code=201,
    response_model=AssignmentCreated,
    dependencies=NO_QUERY,
    responses=error_responses(
        unsafe=True,
        not_found=True,
        conflicts=(
            "inactive_patient",
            "inactive_therapy_type",
            "inactive_therapist",
            "already_assigned",
            "overlapping_assignment",
            "constraint_violation",
        ),
        unprocessable=("unknown_query_parameter", "invalid_value"),
    ),
)
def create_assignment(
    patient_id: RecordId,
    body: AssignmentCreate,
    db: DbSession,
    database: DatabaseDep,
    store: ReadOnlyFileStore,
    today: BusinessToday,
):
    try:
        done = service.assign(
            db, patient_id, body.therapy_type_id, body.therapist_id, body.valid_from
        )
        item = service.assignment_view(db, done.item.id, patient_id=patient_id, today=today)
        closed = (
            service.assignment_view(db, done.closed.id, patient_id=patient_id, today=today)
            if done.closed is not None
            else None
        )
    except service.AssignmentError as exc:
        raise _http(exc) from None
    db.commit()  # the primary change is final before any advisory work starts
    warnings = _advisory(
        database,
        store,
        lambda s, st: service.warnings_for_assign(
            s, patient_id, body.therapy_type_id, body.valid_from, store=st
        ),
    )
    return AssignmentCreated(
        item=_out(item), closed=_out(closed) if closed else None, warnings=warnings
    )


@assignments.post(
    "/{assignment_id}/end",
    response_model=AssignmentChanged,
    dependencies=NO_QUERY,
    responses=error_responses(
        unsafe=True,
        not_found=True,
        conflicts=("not_open", "voided", "constraint_violation"),
        unprocessable=("unknown_query_parameter", "invalid_value"),
    ),
)
def end_assignment(
    patient_id: RecordId,
    assignment_id: RecordId,
    body: AssignmentEnd,
    db: DbSession,
    database: DatabaseDep,
    store: ReadOnlyFileStore,
    today: BusinessToday,
):
    try:
        service.end(db, assignment_id, body.valid_to, patient_id=patient_id)
        item = service.assignment_view(db, assignment_id, patient_id=patient_id, today=today)
    except service.AssignmentError as exc:
        raise _http(exc) from None
    db.commit()
    warnings = _advisory(
        database,
        store,
        lambda s, st: service.warnings_for_end(
            s, patient_id, item.therapy_type_id, body.valid_to, store=st
        ),
    )
    return AssignmentChanged(item=_out(item), warnings=warnings)


@assignments.post(
    "/{assignment_id}/void",
    response_model=AssignmentChanged,
    dependencies=NO_QUERY,
    responses=error_responses(
        unsafe=True,
        not_found=True,
        conflicts=("already_voided", "assignment_in_use", "constraint_violation"),
        unprocessable=("unknown_query_parameter",),
    ),
)
def void_assignment(
    patient_id: RecordId,
    assignment_id: RecordId,
    db: DbSession,
    clock: Clock,
    database: DatabaseDep,
    store: ReadOnlyFileStore,
    today: BusinessToday,
    body: EmptyBody | None = None,
):
    # ``clock()`` only stamps ``voided_at`` (UTC); every business date comes from ``today``
    try:
        service.void(db, assignment_id, clock(), patient_id=patient_id)
        item = service.assignment_view(db, assignment_id, patient_id=patient_id, today=today)
    except service.AssignmentError as exc:
        raise _http(exc) from None
    db.commit()
    warnings = _advisory(
        database,
        store,
        lambda s, st: service.warnings_for_void(
            s, patient_id, item.therapy_type_id, item.valid_from, store=st
        ),
    )
    return AssignmentChanged(item=_out(item), warnings=warnings)
