"""Therapy types and therapists (M5.1). Every route requires the administrator session and
the CSRF token (``protected_router``). There is deliberately no DELETE: referenced records are
deactivated, never removed (D-14, Q-06).

Errors: 404 ``not_found``; 409 with a stable code (``duplicate_code``, ``duplicate_eopyy_code``,
``code_locked``, ``in_use_by_active_template``, ``identity_locked``, ``constraint_violation``)
and an actionable ``message``; 422 for invalid input (no submitted value is echoed).

Warnings (``{item, warnings}``): create/update report duplicates; deactivating a therapist or a
therapy type reports ``open_assignments`` (``ids`` = the current and upcoming assignments of that
therapist or therapy type on today's Athens business date) when there are any. It is advisory:
deactivation stays allowed, an active template still refuses it first, and no assignment changes.

Advisory isolation (a write route normally commits after it returns): a deactivation and its audit
entry are written in the request's write transaction, which the route then **commits itself**.
Only when something actually changed, the warning is computed afterwards in a *separate, fresh
read-only transaction*, so it can never undo or fail the deactivation. If that calculation fails
for any reason the deactivation stays and the response carries the fixed warning
``advisory_unavailable`` (``ids`` empty); the failure is logged by exception type only.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Annotated

from fastapi import Depends, Path

from app.api.deps import BusinessToday, Database, DbSession, get_database
from app.api.responses import error_responses
from app.auth.dependencies import protected_router
from app.errors import ApiError, exception_type_names
from app.schemas.reference import (
    TherapistCreate,
    TherapistList,
    TherapistResponse,
    TherapistUpdate,
    TherapyTypeCreate,
    TherapyTypeList,
    TherapyTypeResponse,
    TherapyTypeUpdate,
    WarningOut,
)
from app.services import assignments as assignment_service
from app.services import reference as service

logger = logging.getLogger("app.reference")

therapy_types = protected_router(prefix="/therapy-types", tags=["therapy types"])
therapists = protected_router(prefix="/therapists", tags=["therapists"])

# SQLite integers are 64-bit: a larger id could never exist and would fail to bind (a 500)
RecordId = Annotated[int, Path(ge=1, le=2**63 - 1)]
DatabaseDep = Annotated[Database, Depends(get_database)]

ADVISORY_UNAVAILABLE = "advisory_unavailable"


def _http(exc: service.ReferenceDataError) -> ApiError:
    if exc.code == "not_found":
        status = 404
    elif exc.code in ("invalid_value", "invalid_field"):
        status = 422
    else:
        status = 409
    return ApiError(status, exc.code, message=exc.message, **exc.details)


def _warnings(saved: service.Saved) -> list[WarningOut]:
    return [WarningOut(code=w.code, ids=list(w.ids)) for w in saved.warnings]


def _open_assignments(
    database: Database, saved: service.Saved, today: date, **owner: int
) -> list[WarningOut]:
    """The ``open_assignments`` advisory, after the deactivation was committed: none when nothing
    changed, otherwise computed in its own read-only transaction (never the request's). Any
    failure becomes the fixed ``advisory_unavailable`` warning; only the exception's type is
    logged, never its message (it could hold paths or data)."""
    if not saved.changed:
        return []
    try:
        with database.transaction(read_only=True) as session:
            found = assignment_service.open_assignments_warnings(session, today=today, **owner)
        return [WarningOut(code=w.code, ids=list(w.ids)) for w in found]
    except Exception as exc:
        logger.error("deactivation advisory failed: %s", exception_type_names(exc))
        return [WarningOut(code=ADVISORY_UNAVAILABLE)]


# ---------------------------------------------------------------- therapy types
@therapy_types.get(
    "",
    response_model=TherapyTypeList,
    responses=error_responses(unsafe=False, validated=True),
)
def list_therapy_types(db: DbSession, active: bool | None = None):
    return {"items": service.list_therapy_types(db, active)}


@therapy_types.post(
    "",
    status_code=201,
    response_model=TherapyTypeResponse,
    responses=error_responses(
        unsafe=True,
        conflicts=("duplicate_code", "duplicate_eopyy_code", "constraint_violation"),
        validated=True,
    ),
)
def create_therapy_type(body: TherapyTypeCreate, db: DbSession):
    try:
        saved = service.create_therapy_type(db, body.model_dump())
    except service.ReferenceDataError as exc:
        raise _http(exc) from None
    return {"item": saved.item, "warnings": _warnings(saved)}


@therapy_types.get(
    "/{type_id}",
    response_model=TherapyTypeResponse,
    responses=error_responses(unsafe=False, not_found=True, validated=True),
)
def get_therapy_type(type_id: RecordId, db: DbSession):
    try:
        return {"item": service.get_therapy_type(db, type_id), "warnings": []}
    except service.ReferenceDataError as exc:
        raise _http(exc) from None


@therapy_types.patch(
    "/{type_id}",
    response_model=TherapyTypeResponse,
    responses=error_responses(
        unsafe=True,
        not_found=True,
        conflicts=("duplicate_code", "duplicate_eopyy_code", "code_locked", "constraint_violation"),
        validated=True,
    ),
)
def update_therapy_type(type_id: RecordId, body: TherapyTypeUpdate, db: DbSession):
    try:
        saved = service.update_therapy_type(db, type_id, body.changes())
    except service.ReferenceDataError as exc:
        raise _http(exc) from None
    return {"item": saved.item, "warnings": _warnings(saved)}


@therapy_types.post(
    "/{type_id}/deactivate",
    response_model=TherapyTypeResponse,
    responses=error_responses(
        unsafe=True,
        not_found=True,
        conflicts=("in_use_by_active_template", "constraint_violation"),
        validated=True,
    ),
)
def deactivate_therapy_type(
    type_id: RecordId, db: DbSession, database: DatabaseDep, today: BusinessToday
):
    try:
        saved = service.set_therapy_type_active(db, type_id, False)
    except service.ReferenceDataError as exc:
        raise _http(exc) from None
    db.commit()  # the deactivation is final before any advisory work starts
    warnings = _open_assignments(database, saved, today, therapy_type_id=type_id)
    return {"item": saved.item, "warnings": warnings}


@therapy_types.post(
    "/{type_id}/activate",
    response_model=TherapyTypeResponse,
    responses=error_responses(
        unsafe=True, not_found=True, conflicts=("constraint_violation",), validated=True
    ),
)
def activate_therapy_type(type_id: RecordId, db: DbSession):
    try:
        saved = service.set_therapy_type_active(db, type_id, True)
    except service.ReferenceDataError as exc:
        raise _http(exc) from None
    return {"item": saved.item, "warnings": _warnings(saved)}


# ---------------------------------------------------------------- therapists
@therapists.get(
    "",
    response_model=TherapistList,
    responses=error_responses(unsafe=False, validated=True),
)
def list_therapists(db: DbSession, active: bool | None = None):
    return {"items": service.list_therapists(db, active)}


@therapists.post(
    "",
    status_code=201,
    response_model=TherapistResponse,
    responses=error_responses(unsafe=True, conflicts=("constraint_violation",), validated=True),
)
def create_therapist(body: TherapistCreate, db: DbSession):
    try:
        saved = service.create_therapist(db, body.model_dump())
    except service.ReferenceDataError as exc:
        raise _http(exc) from None
    return {"item": saved.item, "warnings": _warnings(saved)}


@therapists.get(
    "/{therapist_id}",
    response_model=TherapistResponse,
    responses=error_responses(unsafe=False, not_found=True, validated=True),
)
def get_therapist(therapist_id: RecordId, db: DbSession):
    try:
        return {"item": service.get_therapist(db, therapist_id), "warnings": []}
    except service.ReferenceDataError as exc:
        raise _http(exc) from None


@therapists.patch(
    "/{therapist_id}",
    response_model=TherapistResponse,
    responses=error_responses(
        unsafe=True,
        not_found=True,
        conflicts=("identity_locked", "constraint_violation"),
        validated=True,
    ),
)
def update_therapist(therapist_id: RecordId, body: TherapistUpdate, db: DbSession):
    try:
        saved = service.update_therapist(db, therapist_id, body.changes())
    except service.ReferenceDataError as exc:
        raise _http(exc) from None
    return {"item": saved.item, "warnings": _warnings(saved)}


@therapists.post(
    "/{therapist_id}/deactivate",
    response_model=TherapistResponse,
    responses=error_responses(
        unsafe=True,
        not_found=True,
        conflicts=("in_use_by_active_template", "constraint_violation"),
        validated=True,
    ),
)
def deactivate_therapist(
    therapist_id: RecordId, db: DbSession, database: DatabaseDep, today: BusinessToday
):
    try:
        saved = service.set_therapist_active(db, therapist_id, False)
    except service.ReferenceDataError as exc:
        raise _http(exc) from None
    db.commit()  # the deactivation is final before any advisory work starts
    warnings = _open_assignments(database, saved, today, therapist_id=therapist_id)
    return {"item": saved.item, "warnings": warnings}


@therapists.post(
    "/{therapist_id}/activate",
    response_model=TherapistResponse,
    responses=error_responses(
        unsafe=True, not_found=True, conflicts=("constraint_violation",), validated=True
    ),
)
def activate_therapist(therapist_id: RecordId, db: DbSession):
    try:
        saved = service.set_therapist_active(db, therapist_id, True)
    except service.ReferenceDataError as exc:
        raise _http(exc) from None
    return {"item": saved.item, "warnings": _warnings(saved)}
