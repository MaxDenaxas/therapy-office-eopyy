# ruff: noqa: F811  (imported fixtures are re-used as parameters, the pytest idiom)
"""Fixtures for the therapist-assignment service tests (M5.3). All data is synthetic."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.db import factories as f
from tests.db.conftest import db_path, engine, migrated_template, session  # noqa: F401
from tests.patients.amka import synthetic_amka


@pytest.fixture()
def ref(session):
    """Two patients, three therapists, two therapy types (all active), committed. Plain ids."""
    ids = SimpleNamespace(
        p1=f.patient(session, amka=synthetic_amka(1)).id,
        p2=f.patient(session, amka=synthetic_amka(2)).id,
        t1=f.therapist(session, "Θεραπεύτρια Α").id,
        t2=f.therapist(session, "Θεραπευτής Β").id,
        t3=f.therapist(session, "Θεραπεύτρια Γ").id,
        speech=f.therapy_type(session, "speech", "Λογοθεραπεία:").id,
        psy=f.therapy_type(session, "psychotherapy", "Ψυχοθεραπεία:").id,
    )
    session.commit()
    return ids
