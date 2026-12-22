"""template_check_for_patient (M5.3): the advisory outcome of ``match_for_patient`` as fixed
warning codes. All data synthetic; assignments through the real service; templates real
(synthetic) files in a temporary store.

The check *is* the authoritative matching logic, so these tests assert the translation
(exception reason -> warning), that nothing leaks (messages, names, paths), that it only reads,
and that the authoritative functions behave exactly as before.
"""

from __future__ import annotations

import stat
from dataclasses import asdict
from datetime import date

import pytest
from sqlalchemy import text

from app.services import assignments as asg
from app.services.templates import (
    AmbiguousTemplates,
    NoMatchingTemplate,
    TemplateCheck,
    TemplateWarning,
    add_version,
    deactivate_template,
    match_for_patient,
    match_template,
    register_template,
    template_check_for_patient,
)
from app.storage import FileStore
from fixtures import eopyy_builder as fx
from fixtures.eopyy_maps import production_field_map
from tests.db import factories as f
from tests.patients.amka import synthetic_amka
from tests.templates.conftest import pairs_for
from tests.templates.test_matching import SPEECH_ONLY, active_template

D = date
ON = D(2025, 10, 1)
START = D(2025, 1, 1)


@pytest.fixture()
def patient_id(session):
    pid = f.patient(session, amka=synthetic_amka(7)).id
    session.commit()
    return pid


@pytest.fixture()
def speech_template(session, store, ref, tmp_path):
    return active_template(session, store, ref, tmp_path, "Λογο", ("speech",), SPEECH_ONLY)


def assign(session, ref, patient_id, code, valid_from=START):
    asg.assign(session, patient_id, ref.types[code].id, ref.therapists[code].id, valid_from)
    session.commit()


def check(session, store, patient_id, on=ON) -> TemplateCheck:
    return template_check_for_patient(session, store, patient_id, on=on)


def code_of(result: TemplateCheck):
    assert result.template_id is None and result.warning is not None
    return result.warning.code, result.warning.reason, result.warning.template_ids


def drop_trigger(session, name):
    session.execute(text(f"DROP TRIGGER {name}"))


def stored_path(session, store, template_id):
    row = session.execute(
        text(
            "SELECT v.storage_path FROM template_versions v "
            "JOIN document_templates t ON t.current_version_id = v.id WHERE t.id = :t"
        ),
        {"t": template_id},
    ).scalar_one()
    return store.resolve(row)


# ---------------------------------------------------------------- the success path
def test_one_usable_template_gives_no_warning(session, store, ref, patient_id, speech_template):
    assign(session, ref, patient_id, "speech")
    result = check(session, store, patient_id)
    assert result == TemplateCheck(ON, speech_template.id, None)


def test_on_is_a_required_keyword(session, store, patient_id):
    with pytest.raises(TypeError):
        template_check_for_patient(session, store, patient_id)
    with pytest.raises(TypeError):
        template_check_for_patient(session, store, patient_id, ON)


def test_the_check_follows_the_effective_date_like_match_for_patient(
    session, store, ref, patient_id, speech_template
):
    assign(session, ref, patient_id, "speech", D(2026, 1, 1))
    assert (
        code_of(check(session, store, patient_id, D(2025, 12, 31)))[0] == "template_no_assignments"
    )
    assert check(session, store, patient_id, D(2026, 1, 1)).warning is None


# ---------------------------------------------------------------- the five outcomes
def test_no_assignments(session, store, ref, patient_id, speech_template):
    assert code_of(check(session, store, patient_id)) == ("template_no_assignments", None, ())


def test_no_matching_template(session, store, ref, patient_id, speech_template):
    assign(session, ref, patient_id, "occupational")
    assert code_of(check(session, store, patient_id)) == ("template_no_match", None, ())


def test_an_inactive_template_is_no_match(session, store, ref, tmp_path, patient_id):
    template = active_template(session, store, ref, tmp_path, "Λογο", ("speech",), SPEECH_ONLY)
    deactivate_template(session, template.id)
    session.commit()
    assign(session, ref, patient_id, "speech")
    assert code_of(check(session, store, patient_id))[0] == "template_no_match"


def test_ambiguous_templates_list_their_ids(session, store, ref, tmp_path, patient_id):
    first = active_template(session, store, ref, tmp_path, "Α", ("speech",), SPEECH_ONLY)
    session.execute(text("DROP INDEX uq_document_templates_one_active_per_configuration"))
    built = fx.build_eopyy_docx(tmp_path / "b.docx", SPEECH_ONLY, sample_dates=True)
    second = register_template(session, "Β", pairs_for(ref, ("speech",))).template
    version = add_version(session, store, second.id, built.path, production_field_map(built))
    session.execute(
        text("UPDATE document_templates SET current_version_id = :v, active = 1 WHERE id = :t"),
        {"v": version.version.id, "t": second.id},
    )
    session.commit()
    assign(session, ref, patient_id, "speech")
    code, reason, ids = code_of(check(session, store, patient_id))
    assert (code, reason) == ("template_ambiguous", None)
    assert set(ids) == {first.id, second.id}


@pytest.fixture()
def assigned_speech(session, store, ref, patient_id, speech_template):
    assign(session, ref, patient_id, "speech")
    return speech_template


def test_an_inactive_therapist_under_an_active_template(
    session, store, ref, patient_id, assigned_speech
):
    deactivate_template(session, assigned_speech.id)
    session.execute(
        text("UPDATE therapists SET active = 0 WHERE id = :i"), {"i": ref.therapists["speech"].id}
    )
    session.execute(
        text("UPDATE document_templates SET active = 1 WHERE id = :i"), {"i": assigned_speech.id}
    )
    session.commit()
    assert code_of(check(session, store, patient_id)) == (
        "template_configuration_invalid",
        "inactive_record",
        (assigned_speech.id,),
    )


def test_an_inconsistent_configuration(session, store, ref, patient_id, assigned_speech):
    drop_trigger(session, "template_configuration_items_frozen_delete")
    session.execute(
        text("DELETE FROM template_configuration_items WHERE template_id = :t"),
        {"t": assigned_speech.id},
    )
    session.commit()
    assert code_of(check(session, store, patient_id)) == (
        "template_configuration_invalid",
        "inconsistent_configuration",
        (assigned_speech.id,),
    )


def test_a_current_version_that_is_not_valid(session, store, ref, patient_id, assigned_speech):
    drop_trigger(session, "template_versions_no_update")
    session.execute(
        text("UPDATE template_versions SET validation_status = 'invalid' WHERE template_id = :t"),
        {"t": assigned_speech.id},
    )
    session.commit()
    assert code_of(check(session, store, patient_id)) == (
        "template_configuration_invalid",
        "invalid_version",
        (assigned_speech.id,),
    )


def test_sections_that_do_not_equal_the_configuration(
    session, store, ref, tmp_path, patient_id, assigned_speech
):
    other = fx.build_eopyy_docx(tmp_path / "other.docx")  # three sections
    drop_trigger(session, "template_versions_no_update")
    session.execute(
        text("UPDATE template_versions SET field_map = :m WHERE template_id = :t"),
        {"m": production_field_map(other).model_dump_json(), "t": assigned_speech.id},
    )
    session.commit()
    assert code_of(check(session, store, patient_id)) == (
        "template_configuration_invalid",
        "map_mismatch",
        (assigned_speech.id,),
    )


def test_a_missing_file(session, store, ref, patient_id, assigned_speech):
    path = stored_path(session, store, assigned_speech.id)
    path.chmod(stat.S_IREAD | stat.S_IWRITE)
    path.unlink()
    assert code_of(check(session, store, patient_id)) == (
        "template_file_unusable",
        "missing",
        (assigned_speech.id,),
    )


def test_an_altered_file(session, store, ref, patient_id, assigned_speech):
    path = stored_path(session, store, assigned_speech.id)
    path.chmod(stat.S_IREAD | stat.S_IWRITE)
    path.write_bytes(path.read_bytes() + b"x")
    assert code_of(check(session, store, patient_id)) == (
        "template_file_unusable",
        "altered",
        (assigned_speech.id,),
    )


def test_a_missing_store_root_reports_a_missing_file(
    session, store, ref, tmp_path, patient_id, assigned_speech
):
    absent = FileStore.existing(tmp_path / "nowhere")
    assert code_of(check(session, absent, patient_id)) == (
        "template_file_unusable",
        "missing",
        (assigned_speech.id,),
    )
    assert not (tmp_path / "nowhere").exists()


def test_the_read_only_store_gives_the_same_result(
    session, store, ref, patient_id, assigned_speech
):
    ro = FileStore.existing(store.root)
    assert check(session, ro, patient_id) == TemplateCheck(ON, assigned_speech.id, None)


# ---------------------------------------------------------------- OSError, only in the wrapper
SECRET = r"C:\secret\Παπαδοπούλου-Γιώργος\templates\leak.docx"


def test_an_oserror_is_reported_as_unreadable_without_any_detail(
    session, store, ref, patient_id, assigned_speech, monkeypatch
):
    def boom(self, *_a, **_k):
        raise PermissionError(13, f"locked: {SECRET}", SECRET)

    monkeypatch.setattr(FileStore, "verify", boom)
    result = check(session, store, patient_id)
    assert result == TemplateCheck(
        ON, None, TemplateWarning("template_file_unusable", "unreadable")
    )
    assert "secret" not in repr(result) and "leak" not in repr(result)


def test_the_authoritative_match_still_lets_an_oserror_propagate(
    session, store, ref, patient_id, assigned_speech, monkeypatch
):
    def boom(self, *_a, **_k):
        raise PermissionError("locked")

    monkeypatch.setattr(FileStore, "verify", boom)
    with pytest.raises(PermissionError):
        match_template(session, store, pairs_for(ref, ("speech",)))
    with pytest.raises(PermissionError):
        match_for_patient(session, store, patient_id, on=ON)


# ---------------------------------------------------------------- privacy and read-only
TABLES = (
    "patients",
    "therapists",
    "therapy_types",
    "therapist_assignments",
    "document_templates",
    "template_versions",
    "template_configuration_items",
    "periods",
    "period_therapies",
    "audit_log",
)


def snapshot(session):
    return {t: session.execute(text(f"SELECT * FROM {t} ORDER BY 1")).all() for t in TABLES}


def listing(root):
    return sorted((p.relative_to(root).as_posix(), p.stat().st_size) for p in root.rglob("*"))


@pytest.mark.parametrize("case", ["success", "no_assignments", "no_match", "missing_file"])
def test_a_check_never_writes_to_the_database_or_the_store(
    session, store, ref, patient_id, speech_template, case
):
    if case == "success":
        assign(session, ref, patient_id, "speech")
    elif case == "no_match":
        assign(session, ref, patient_id, "occupational")
    elif case == "missing_file":
        assign(session, ref, patient_id, "speech")
        path = stored_path(session, store, speech_template.id)
        path.chmod(stat.S_IREAD | stat.S_IWRITE)
        path.unlink()
    session.commit()
    before_db, before_files = snapshot(session), listing(store.root)
    check(session, store, patient_id)
    check(session, FileStore.existing(store.root), patient_id)
    assert not session.new and not session.dirty and not session.deleted
    assert snapshot(session) == before_db
    assert listing(store.root) == before_files


def test_no_warning_payload_contains_a_message_name_or_path(
    session, store, ref, patient_id, speech_template
):
    """Every outcome is made of fixed codes and ids; the exception text (which names therapists
    and therapies) never reaches it."""
    assign(session, ref, patient_id, "occupational")  # no template for it
    results = [check(session, store, patient_id)]
    path = stored_path(session, store, speech_template.id)
    path.chmod(stat.S_IREAD | stat.S_IWRITE)
    path.unlink()
    asg.end(
        session,
        session.execute(text("SELECT id FROM therapist_assignments")).scalar_one(),
        D(2025, 6, 30),
        patient_id=patient_id,
    )
    assign(session, ref, patient_id, "speech", D(2025, 7, 1))
    results.append(check(session, store, patient_id, D(2025, 8, 1)))
    for result in results:
        payload = repr(asdict(result))
        for word in ("Λογο", "Θεραπ", "templates", ".docx", "\\", "/", "exactly", "inactive"):
            assert word not in payload
        for value in (result.warning.code, result.warning.reason):
            assert value is None or value.replace("_", "").isalpha()
        assert all(isinstance(i, int) for i in result.warning.template_ids)


# ---------------------------------------------------------------- the exceptions
def test_the_exceptions_keep_their_messages_and_gain_metadata():
    e = NoMatchingTemplate("some message")
    assert (str(e), e.reason, e.template_ids) == ("some message", None, ())
    a = AmbiguousTemplates("two", reason="ambiguous", template_ids=[3, 4])
    assert (str(a), a.reason, a.template_ids) == ("two", "ambiguous", (3, 4))
    with pytest.raises(TypeError):
        NoMatchingTemplate("m", "positional-reason")  # keyword-only


def test_the_authoritative_errors_carry_the_reason_and_unchanged_text(
    session, store, ref, patient_id, speech_template
):
    with pytest.raises(NoMatchingTemplate, match="no current therapist assignments") as none:
        match_for_patient(session, store, patient_id, on=ON)
    assert none.value.reason == "no_assignments"
    assign(session, ref, patient_id, "occupational")
    with pytest.raises(NoMatchingTemplate, match="no active template for exactly") as nomatch:
        match_for_patient(session, store, patient_id, on=ON)
    assert nomatch.value.reason == "no_template"
