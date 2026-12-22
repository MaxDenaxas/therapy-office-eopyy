"""Schemas for therapist assignments (M5.3).

Requests are strict: ids are real integers (no strings, floats or booleans), dates are ISO
dates (no timestamps), unknown fields are refused *without naming them* (a key could be an AMKA
or a name; the error body echoes locations, ``app/errors.py`` drops the key as a backstop).
Responses carry the names of the therapy type and therapist only — never anything about the
patient, who is identified by id.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

RecordId = Field(strict=True, ge=1, le=2**63 - 1)  # SQLite integers are 64-bit
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _iso_date(value: Any) -> date:
    """Exactly ``YYYY-MM-DD`` (ASCII digits) naming a real date: no timestamp, number, other
    format or null. (Pydantic's strict ``date`` refuses even ISO strings once FastAPI has parsed
    the JSON, so the text is checked here.) The message never repeats the value."""
    if isinstance(value, str) and _ISO_DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("must be a date written YYYY-MM-DD")


IsoDate = Annotated[date, BeforeValidator(_iso_date)]


class _Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _no_unknown_fields(cls, data):
        if isinstance(data, dict) and not set(data) <= set(cls.model_fields):
            raise ValueError("unknown fields are not allowed")
        return data


class AssignmentCreate(_Request):
    therapy_type_id: int = RecordId
    therapist_id: int = RecordId
    valid_from: IsoDate


class AssignmentEnd(_Request):
    valid_to: IsoDate


class AssignmentOut(BaseModel):
    id: int
    patient_id: int
    therapy_type_id: int
    therapy_type_name: str
    therapist_id: int
    therapist_name: str
    valid_from: date
    valid_to: date | None
    voided_at: datetime | None
    status: Literal["current", "upcoming", "ended", "voided"]
    created_at: datetime


class AdvisoryWarning(BaseModel):
    """A fixed ``code`` plus ids and dates only: ``ids`` are period ids (period warnings) or
    template ids (template warnings); ``issued_ids`` (period warnings) is a subset of ``ids``;
    ``on`` is the date a template check describes; ``reason`` is a fixed code."""

    code: str
    ids: list[int] = []
    issued_ids: list[int] = []
    on: date | None = None
    reason: str | None = None


class AssignmentList(BaseModel):
    items: list[AssignmentOut]


class AssignmentCreated(BaseModel):
    item: AssignmentOut
    closed: AssignmentOut | None = None  # the assignment closed by a reassignment
    warnings: list[AdvisoryWarning] = []


class AssignmentChanged(BaseModel):
    item: AssignmentOut
    warnings: list[AdvisoryWarning] = []
