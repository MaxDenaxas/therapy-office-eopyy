"""match_for_patient(..., on=date) (M5.3 integration): the patient's assignments *effective on a
date* — non-voided, valid_from <= on, valid_to open or >= on — then the unchanged match_template.

Assignments are created through the real assignment service; templates are real synthetic ones.
"""

from __future__ import annotations

from datetime import date, datetime

import pytest
from sqlalchemy import text

from app.services import assignments as asg
from app.services.templates import (
    AmbiguousTemplates,
    NoMatchingTemplate,
    add_version,
    match_for_patient,
    register_template,
)
from fixtures import eopyy_builder as fx
from fixtures.eopyy_maps import production_field_map
from tests.db import factories as f
from tests.patients.amka import synthetic_amka
from tests.templates.conftest import pairs_for
from tests.templates.test_matching import SPEECH_ONLY, active_template

D = date
NOW = datetime(2026, 3, 2, 10, 0, 0)
NONE_MSG = "no current therapist assignments"


@pytest.fixture()
def patient_id(session):
    pid = f.patient(session, amka=synthetic_amka(7)).id
    session.commit()
    return pid


@pytest.fixture()
def speech_template(session, store, ref, tmp_path):
    return active_template(session, store, ref, tmp_path, "Λογο", ("speech",), SPEECH_ONLY)


def assign(session, ref, patient_id, code, valid_from, valid_to=None):
    row = asg.assign(
        session, patient_id, ref.types[code].id, ref.therapists[code].id, valid_from
    ).item
    if valid_to is not None:
        asg.end(session, row.id, valid_to, patient_id=patient_id)
    session.commit()
    return row


def test_on_is_a_required_keyword(session, store, patient_id):
    with pytest.raises(TypeError):
        match_for_patient(session, store, patient_id)  # no date
    with pytest.raises(TypeError):
        match_for_patient(session, store, patient_id, D(2025, 10, 1))  # positional


def test_a_current_assignment_matches(session, store, ref, patient_id, speech_template):
    assign(session, ref, patient_id, "speech", D(2025, 9, 16))
    match = match_for_patient(session, store, patient_id, on=D(2025, 10, 1))
    assert match.template_id == speech_template.id


def test_a_future_assignment_is_not_selected_before_it_starts(
    session, store, ref, patient_id, speech_template
):
    assign(session, ref, patient_id, "speech", D(2026, 1, 1))
    with pytest.raises(NoMatchingTemplate, match=NONE_MSG):
        match_for_patient(session, store, patient_id, on=D(2025, 12, 31))  # the day before
    match = match_for_patient(session, store, patient_id, on=D(2026, 1, 1))  # inclusive start
    assert match.template_id == speech_template.id


def test_an_ended_assignment_is_not_selected_after_it_ends(
    session, store, ref, patient_id, speech_template
):
    assign(session, ref, patient_id, "speech", D(2025, 1, 1), valid_to=D(2025, 6, 30))
    match = match_for_patient(session, store, patient_id, on=D(2025, 6, 30))  # inclusive end
    assert match.template_id == speech_template.id
    with pytest.raises(NoMatchingTemplate, match=NONE_MSG):
        match_for_patient(session, store, patient_id, on=D(2025, 7, 1))  # the day after


@pytest.mark.parametrize("on", [D(2025, 9, 16), D(2025, 12, 1), D(2030, 1, 1)])
def test_a_voided_assignment_is_never_selected(
    session, store, ref, patient_id, speech_template, on
):
    row = assign(session, ref, patient_id, "speech", D(2025, 9, 16))
    asg.void(session, row.id, NOW, patient_id=patient_id)
    session.commit()
    with pytest.raises(NoMatchingTemplate, match=NONE_MSG):
        match_for_patient(session, store, patient_id, on=on)


def test_the_effective_combination_depends_on_the_date(
    session, store, ref, tmp_path, patient_id, speech_template
):
    """Speech from January, occupational and physiotherapy from June: in March only the
    speech-only template applies, in July the three-therapy template."""
    full = active_template(
        session, store, ref, tmp_path, "Πλήρες", ("speech", "occupational", "physiotherapy")
    )
    assign(session, ref, patient_id, "speech", D(2025, 1, 1))
    assign(session, ref, patient_id, "occupational", D(2025, 6, 1))
    assign(session, ref, patient_id, "physiotherapy", D(2025, 6, 1))
    assert match_for_patient(session, store, patient_id, on=D(2025, 3, 1)).template_id == (
        speech_template.id
    )
    july = match_for_patient(session, store, patient_id, on=D(2025, 7, 1))
    assert july.template_id == full.id
    assert set(july.selected_therapies) == {"speech", "occupational", "physiotherapy"}
    # the day before the two later therapies start is still speech only (inclusive boundaries)
    assert match_for_patient(session, store, patient_id, on=D(2025, 5, 31)).template_id == (
        speech_template.id
    )


def test_a_reassignment_is_followed_by_date(session, store, ref, tmp_path, patient_id):
    """The same therapy with another therapist from 1 November: before it the first
    therapist's template, from it the second's (each matched exactly)."""
    first = active_template(session, store, ref, tmp_path, "Λογο Α", ("speech",), SPEECH_ONLY)
    other = f.therapist(
        session,
        "Θεραπευτής T9",
        license_no="TEST-201/10",
        license_authority="Νομαρχία Δοκιμής",
        license_date=D(2010, 1, 1),
    )
    session.commit()
    blocks = (fx.TherapyBlock("speech", "Λογοθεραπεία:", "T9", "TEST-201/10"),)
    built = fx.build_eopyy_docx(tmp_path / "t9.docx", blocks)
    second = register_template(session, "Λογο Β", [(ref.types["speech"].id, other.id)]).template
    add_version(session, store, second.id, built.path, production_field_map(built))
    from app.services.templates import activate_template

    activate_template(session, store, second.id)
    session.commit()
    assign(session, ref, patient_id, "speech", D(2025, 9, 16))
    asg.assign(session, patient_id, ref.types["speech"].id, other.id, D(2025, 11, 1))
    session.commit()
    assert match_for_patient(session, store, patient_id, on=D(2025, 10, 31)).template_id == (
        first.id
    )
    assert match_for_patient(session, store, patient_id, on=D(2025, 11, 1)).template_id == (
        second.id
    )


def test_no_effective_assignments(session, store, ref, patient_id, speech_template):
    with pytest.raises(NoMatchingTemplate, match=NONE_MSG):
        match_for_patient(session, store, patient_id, on=D(2025, 10, 1))  # none at all
    assign(session, ref, patient_id, "speech", D(2025, 1, 1), valid_to=D(2025, 1, 31))
    assign(session, ref, patient_id, "speech", D(2025, 3, 1))
    with pytest.raises(NoMatchingTemplate, match=NONE_MSG):
        match_for_patient(session, store, patient_id, on=D(2025, 2, 15))  # inside a gap


def test_no_matching_template_is_reported_unchanged(
    session, store, ref, patient_id, speech_template
):
    """An effective combination without an active template: match_template's own error."""
    assign(session, ref, patient_id, "occupational", D(2025, 1, 1))
    with pytest.raises(NoMatchingTemplate, match="no active template for exactly"):
        match_for_patient(session, store, patient_id, on=D(2025, 10, 1))


def test_ambiguity_is_reported_unchanged(session, store, ref, tmp_path, patient_id):
    """Two active templates for the combination (the index normally forbids it; dropped here):
    match_template's AmbiguousTemplates comes through untouched."""
    active_template(session, store, ref, tmp_path, "Α", ("speech",), SPEECH_ONLY)
    session.execute(text("DROP INDEX uq_document_templates_one_active_per_configuration"))
    built = fx.build_eopyy_docx(tmp_path / "b.docx", SPEECH_ONLY, sample_dates=True)
    second = register_template(session, "Β", pairs_for(ref, ("speech",))).template
    version = add_version(session, store, second.id, built.path, production_field_map(built))
    session.execute(
        text("UPDATE document_templates SET current_version_id = :v, active = 1 WHERE id = :t"),
        {"v": version.version.id, "t": second.id},
    )
    session.commit()
    assign(session, ref, patient_id, "speech", D(2025, 1, 1))
    with pytest.raises(AmbiguousTemplates, match="Α, Β"):
        match_for_patient(session, store, patient_id, on=D(2025, 10, 1))


def test_other_patients_assignments_are_ignored(session, store, ref, patient_id, speech_template):
    other = f.patient(session, amka=synthetic_amka(8)).id
    session.commit()
    assign(session, ref, other, "speech", D(2025, 1, 1))
    with pytest.raises(NoMatchingTemplate, match=NONE_MSG):
        match_for_patient(session, store, patient_id, on=D(2025, 10, 1))
