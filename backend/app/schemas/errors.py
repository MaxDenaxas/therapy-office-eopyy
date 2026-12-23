"""Error body schemas, for the OpenAPI contract only (G0).

These models **document** the error bodies the application already returns (``app/errors.py``,
``app/security.py``, the routes' ``_http`` mappings). They are attached through ``responses=``
(``app/api/responses.py``) and never serialise anything: no route declares a ``response_model``
for errors, so bodies, statuses and headers at runtime are exactly as before. The catalogue
``contracts/codes.md`` lists every code; a code that is not described here is still an
``ErrorCode`` (``{"code": "<code>"}``).

Nothing here is personal: codes, fixed English developer messages, ids, counts and locations.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ApiValidationErrorItem(BaseModel):
    """One refused input: where (``loc``, at most 6 parts) and the rule's message. The submitted
    value is never included, and the unexpected key of an unknown-field error is dropped from
    ``loc`` (``app/errors.py``)."""

    model_config = ConfigDict(extra="forbid")

    loc: list[str] = Field(max_length=6)
    msg: str


class ApiValidationError(BaseModel):
    """422 ``validation_error``: the request body, a path parameter or a query parameter does not
    satisfy the schema. Not FastAPI's default ``{"detail": [...]}``."""

    model_config = ConfigDict(extra="forbid")

    code: Literal["validation_error"]
    errors: list[ApiValidationErrorItem] = Field(max_length=20)


def _absent_unless_set(schema: dict[str, Any]) -> None:
    """The server omits a detail field it does not use; it never sends ``null``. So the field is
    optional (not ``required``), its type does not admit ``null``, and no ``default`` is shown."""
    schema.pop("default", None)


def _detail(description: str) -> Any:
    # ``default=None`` only marks the field optional; Pydantic does not validate the default, so the
    # annotated type (without ``None``) is what the schema shows and what a sent value must match
    return Field(default=None, description=description, json_schema_extra=_absent_unless_set)


class ServiceError(BaseModel):
    """An error of a service (reference data, patients, assignments): ``code`` is stable, whereas
    ``message`` is fixed English developer text that must not be shown. Which detail fields are
    present depends on the code (see ``contracts/codes.md``); each is **absent** otherwise, never
    ``null``."""

    model_config = ConfigDict(extra="forbid")

    code: str
    message: str
    assignment_id: int = _detail("already_assigned: the open assignment.")
    assignment_ids: list[int] = _detail("overlapping_assignment: the conflicting assignments.")
    period_ids: list[int] = _detail(
        "assignment_in_use: the document periods that use the assignment."
    )
    patient_id: int = _detail("duplicate_amka: the id of the *other* patient.")
    active: bool = _detail("duplicate_amka: whether that patient is active.")
    issued_documents: int = _detail(
        "amka_change_needs_confirmation: the number of issued documents."
    )
    referenced_by: list[str] = _detail(
        "code_locked: names of the tables that use the therapy type."
    )
    templates: list[dict[str, int | str]] = _detail(
        "in_use_by_active_template, identity_locked: the active templates "
        "({'id': int, 'name': string})."
    )


class InternalError(BaseModel):
    """500 ``internal_error``: an unexpected failure; nothing about it is revealed."""

    model_config = ConfigDict(extra="forbid")

    code: Literal["internal_error"]
    request_id: str = Field(description="Also in the server log, to correlate the two.")
