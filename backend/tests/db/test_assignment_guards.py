"""Migration 0006_assignment_voids: the ``voided_at`` column, the recreated partial unique index
and the four assignment-history triggers, exercised through **raw SQL** (no service exists yet).

Intervals are inclusive; ``valid_to IS NULL`` is open-ended. All data is synthetic (factories;
AMKAs built at runtime). Setup is committed first, so a refused statement's rollback leaves it.
"""

from __future__ import annotations

import sqlite3
from datetime import date

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app import migrate
from tests.db import factories as f
from tests.db.conftest import rejected
from tests.db.test_engine_and_migrations import names
from tests.db.test_periods import issue, setup_period
from tests.patients.amka import synthetic_amka

GUARDS = {
    "therapist_assignments_insert_check",
    "therapist_assignments_fixed",
    "therapist_assignments_void_unused",
    "therapist_assignments_no_delete",
}
INDEX = "uq_therapist_assignments_one_open"
OVERLAP = "assignment overlaps another assignment of this therapy"
D = date

INSERT = text(
    "INSERT INTO therapist_assignments "
    "(id, patient_id, therapy_type_id, therapist_id, valid_from, valid_to, voided_at) "
    "VALUES (:id, :patient, :therapy, :therapist, :valid_from, :valid_to, :voided_at)"
)


@pytest.fixture()
def ref(session):
    """Two patients, two therapists, two therapy types (all active), committed. Plain ids."""
    ids = {
        "p1": f.patient(session, amka=synthetic_amka(1)).id,
        "p2": f.patient(session, amka=synthetic_amka(2)).id,
        "t1": f.therapist(session, "Θεραπεύτρια Α").id,
        "t2": f.therapist(session, "Θεραπευτής Β").id,
        "speech": f.therapy_type(session, "speech", "Λογοθεραπεία:").id,
        "psy": f.therapy_type(session, "psychotherapy", "Ψυχοθεραπεία:").id,
    }
    session.commit()
    return ids


def insert(
    session,
    ref,
    *,
    id=None,
    patient="p1",
    therapy="speech",
    therapist="t1",
    valid_from="2025-09-16",
    valid_to=None,
    voided_at=None,
):
    session.execute(
        INSERT,
        {
            "id": id,
            "patient": ref[patient] if isinstance(patient, str) else patient,
            "therapy": ref[therapy] if isinstance(therapy, str) else therapy,
            "therapist": ref[therapist] if isinstance(therapist, str) else therapist,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "voided_at": voided_at,
        },
    )
    return session.execute(text("SELECT max(id) FROM therapist_assignments")).scalar()


def update(session, sql: str, **params):
    session.execute(text(f"UPDATE therapist_assignments SET {sql}"), params)


def snapshot(session):
    tables = ("therapist_assignments", "periods", "period_therapies", "generated_documents")
    state = {t: session.execute(text(f"SELECT * FROM {t} ORDER BY id")).all() for t in tables}
    state["audit_log"] = session.execute(text("SELECT count(*) FROM audit_log")).scalar()
    return state


# ================================================================ migration
def test_0006_adds_the_column_the_index_and_exactly_four_triggers(tmp_path):
    path = tmp_path / "m.db"
    migrate.upgrade(path, "0005")
    tables_before, triggers_before = names(path, "table"), names(path, "trigger")
    migrate.upgrade(path, "0006")
    assert names(path, "table") == tables_before  # no table added or rebuilt
    assert names(path, "trigger") == triggers_before | GUARDS
    assert len(GUARDS) == 4
    con = sqlite3.connect(path)
    try:
        columns = {r[1]: r for r in con.execute("PRAGMA table_info(therapist_assignments)")}
        assert columns["voided_at"][2] == "DATETIME" and columns["voided_at"][3] == 0  # nullable
        (index_sql,) = con.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?", (INDEX,)
        ).fetchone()
        assert "WHERE valid_to IS NULL AND voided_at IS NULL" in index_sql
        assert "UNIQUE" in index_sql.upper()
    finally:
        con.close()
    assert migrate.current_revision(path) == "0006"
    assert migrate.check(path) == []


def _raw_rows_at_0005(path):
    con = sqlite3.connect(path)
    con.executescript(f"""
        INSERT INTO patients (id, first_name, last_name, father_name, amka)
            VALUES (1, 'Α', 'Β', 'Γ', '{synthetic_amka(1)}');
        INSERT INTO therapists (id, full_name) VALUES (1, 'Τ1'), (2, 'Τ2');
        INSERT INTO therapy_types (id, code, name_el, template_label) VALUES (1, 's', 'Λ', 'Λ:');
        INSERT INTO therapist_assignments
            (id, patient_id, therapy_type_id, therapist_id, valid_from, valid_to)
            VALUES (1, 1, 1, 1, '2025-01-01', '2025-09-15'), (2, 1, 1, 2, '2025-09-16', NULL);
    """)
    con.commit()
    con.close()


def test_existing_assignment_rows_survive_with_voided_at_null(tmp_path):
    path = tmp_path / "m.db"
    migrate.upgrade(path, "0005")
    _raw_rows_at_0005(path)
    migrate.upgrade(path)
    con = sqlite3.connect(path)
    try:
        rows = con.execute(
            "SELECT id, therapist_id, valid_from, valid_to, voided_at "
            "FROM therapist_assignments ORDER BY id"
        ).fetchall()
    finally:
        con.close()
    assert rows == [(1, 1, "2025-01-01", "2025-09-15", None), (2, 2, "2025-09-16", None, None)]
    assert migrate.check(path) == []


def test_downgrade_restores_the_0005_schema_and_keeps_every_row(tmp_path):
    path = tmp_path / "m.db"
    migrate.upgrade(path, "0005")
    _raw_rows_at_0005(path)
    migrate.upgrade(path)
    migrate.downgrade(path, "0005")
    assert not (names(path, "trigger") & GUARDS)
    con = sqlite3.connect(path)
    try:
        columns = {r[1] for r in con.execute("PRAGMA table_info(therapist_assignments)")}
        assert "voided_at" not in columns
        (index_sql,) = con.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?", (INDEX,)
        ).fetchone()
        assert index_sql.rstrip().endswith("WHERE valid_to IS NULL")
        assert con.execute("SELECT count(*) FROM therapist_assignments").fetchone() == (2,)
    finally:
        con.close()
    migrate.upgrade(path)  # and forward again
    assert GUARDS <= names(path, "trigger")
    assert migrate.check(path) == []


# ================================================================ the partial unique index
def test_the_index_alone_allows_one_open_non_voided_row(session, ref):
    """The insert trigger normally refuses the overlap first; drop it here to prove the index is
    a real backstop on its own (this test database only)."""
    session.execute(text("DROP TRIGGER therapist_assignments_insert_check"))
    session.commit()
    first = insert(session, ref, valid_from="2025-09-16")
    session.commit()
    with rejected(session, "UNIQUE constraint failed: therapist_assignments"):
        insert(session, ref, therapist="t2", valid_from="2026-01-01")
    update(session, "voided_at = '2026-01-01 10:00:00' WHERE id = :i", i=first)
    insert(session, ref, therapist="t2", valid_from="2026-01-01")  # the slot is free again
    session.commit()


def test_a_voided_open_row_no_longer_occupies_the_open_slot(session, ref):
    a = insert(session, ref, valid_from="2025-09-16")
    update(session, "voided_at = '2026-01-01 10:00:00' WHERE id = :i", i=a)
    # an overlapping open row for the same patient and therapy is now allowed (voided is ignored)
    b = insert(session, ref, therapist="t2", valid_from="2025-09-16")
    session.commit()
    rows = session.execute(
        text("SELECT id, voided_at IS NOT NULL FROM therapist_assignments ORDER BY id")
    ).all()
    assert rows == [(a, 1), (b, 0)]


# ================================================================ INSERT
def test_insert_refuses_an_existing_id_including_through_replace(session, ref):
    a = insert(session, ref)
    session.commit()
    before = snapshot(session)
    with rejected(session, "assignment id already exists"):
        insert(session, ref, id=a, patient="p2")
    with rejected(session, "assignment id already exists"):
        session.execute(
            text(
                "REPLACE INTO therapist_assignments "
                "(id, patient_id, therapy_type_id, therapist_id, valid_from) "
                "VALUES (:id, :p, :t, :th, '2030-01-01')"
            ),
            {"id": a, "p": ref["p2"], "t": ref["speech"], "th": ref["t2"]},
        )
    assert snapshot(session) == before


def test_insert_refuses_a_pre_voided_row(session, ref):
    before = snapshot(session)
    with rejected(session, "a new assignment cannot be voided"):
        insert(session, ref, voided_at="2026-01-01 10:00:00")
    assert snapshot(session) == before


@pytest.mark.parametrize(
    "table, key, column, message",
    [
        ("patients", "p1", "patient", "assignment patient does not exist"),
        ("therapists", "t1", "therapist", "assignment therapist does not exist"),
        ("therapy_types", "speech", "therapy", "assignment therapy type does not exist"),
    ],
)
def test_insert_refuses_inactive_references(session, ref, table, key, column, message):
    session.execute(text(f"UPDATE {table} SET active = 0 WHERE id = :i"), {"i": ref[key]})
    session.commit()
    before = snapshot(session)
    with rejected(session, message):
        insert(session, ref)
    assert snapshot(session) == before


@pytest.mark.parametrize("column", ["patient", "therapist", "therapy"])
def test_insert_refuses_missing_references(session, ref, column):
    with rejected(session, "does not exist or is inactive"):
        insert(session, ref, **{column: 99999})


@pytest.mark.parametrize(
    "existing, new, overlaps",
    [
        # existing (from, to)            new (from, to)
        (("2025-09-16", "2025-11-15"), ("2025-11-16", None), False),  # adjacent: day after
        (("2025-09-16", "2025-11-15"), ("2025-11-15", None), True),  # same boundary date
        (("2025-09-16", "2025-11-15"), ("2025-01-01", "2025-09-15"), False),  # adjacent before
        (("2025-09-16", "2025-11-15"), ("2025-01-01", "2025-09-16"), True),  # touches the start
        (("2025-09-16", "2025-11-15"), ("2025-10-01", "2025-10-31"), True),  # inside
        (("2025-09-16", "2025-11-15"), ("2025-01-01", None), True),  # open-ended, covers all
        (("2025-09-16", None), ("2030-01-01", "2030-01-31"), True),  # inside an open-ended row
        (("2025-09-16", None), ("2025-01-01", "2025-09-15"), False),  # before an open-ended row
    ],
)
def test_inclusive_overlap_rules(session, ref, existing, new, overlaps):
    insert(session, ref, valid_from=existing[0], valid_to=existing[1])
    session.commit()
    before = snapshot(session)
    if overlaps:
        with rejected(session, OVERLAP):
            insert(session, ref, therapist="t2", valid_from=new[0], valid_to=new[1])
        assert snapshot(session) == before
    else:
        insert(session, ref, therapist="t2", valid_from=new[0], valid_to=new[1])
        session.commit()


def test_overlap_is_per_patient_and_therapy_and_ignores_voided_rows(session, ref):
    insert(session, ref, valid_from="2025-09-16")
    insert(session, ref, patient="p2", valid_from="2025-09-16")  # another patient
    insert(session, ref, therapy="psy", valid_from="2025-09-16")  # another therapy
    voided = insert(session, ref, patient="p2", therapy="psy", valid_from="2025-01-01")
    update(session, "voided_at = '2026-01-01 10:00:00' WHERE id = :i", i=voided)
    insert(session, ref, patient="p2", therapy="psy", therapist="t2", valid_from="2025-01-01")
    session.commit()
    assert session.execute(text("SELECT count(*) FROM therapist_assignments")).scalar() == 5


# ================================================================ UPDATE
@pytest.mark.parametrize(
    "assignment, message",
    [
        ("id = id + 1000", "assignment identity and start cannot change"),
        ("patient_id = :p2", "assignment identity and start cannot change"),
        ("therapy_type_id = :psy", "assignment identity and start cannot change"),
        ("therapist_id = :t2", "assignment identity and start cannot change"),
        ("valid_from = '2025-09-01'", "assignment identity and start cannot change"),
        ("created_at = '2000-01-01 00:00:00'", "assignment identity and start cannot change"),
    ],
)
def test_immutable_fields_cannot_change(session, ref, assignment, message):
    a = insert(session, ref, valid_from="2025-09-16")
    session.commit()
    before = snapshot(session)
    with rejected(session, message):
        update(session, f"{assignment} WHERE id = :i", i=a, **ref)
    assert snapshot(session) == before


def test_valid_to_is_write_once(session, ref):
    a = insert(session, ref, valid_from="2025-09-16")
    update(session, "valid_to = '2025-11-15' WHERE id = :i", i=a)  # closing once: allowed
    session.commit()
    before = snapshot(session)
    with rejected(session, "assignment end date can be set only once"):
        update(session, "valid_to = NULL WHERE id = :i", i=a)  # clearing
    with rejected(session, "assignment end date can be set only once"):
        update(session, "valid_to = '2025-12-31' WHERE id = :i", i=a)  # moving
    assert snapshot(session) == before


def test_closing_before_the_start_is_refused_by_the_existing_check(session, ref):
    a = insert(session, ref, valid_from="2025-09-16")
    session.commit()
    with rejected(session, "ck_therapist_assignments_valid_to_after_valid_from"):
        update(session, "valid_to = '2025-09-15' WHERE id = :i", i=a)


def test_closing_and_voiding_in_one_update_is_refused(session, ref):
    a = insert(session, ref, valid_from="2025-09-16")
    session.commit()
    before = snapshot(session)
    with rejected(session, "close and void an assignment in separate updates"):
        update(session, "valid_to = '2025-12-31', voided_at = '2026-01-01' WHERE id = :i", i=a)
    assert snapshot(session) == before


def test_closing_still_works_after_the_references_became_inactive(session, ref):
    a = insert(session, ref, valid_from="2025-09-16")
    for table, key in (("patients", "p1"), ("therapists", "t1"), ("therapy_types", "speech")):
        session.execute(text(f"UPDATE {table} SET active = 0 WHERE id = :i"), {"i": ref[key]})
    update(session, "valid_to = '2025-12-31' WHERE id = :i", i=a)
    session.commit()
    assert (
        session.execute(
            text("SELECT valid_to FROM therapist_assignments WHERE id = :i"), {"i": a}
        ).scalar()
        == "2025-12-31"
    )


def test_a_no_op_update_of_a_live_row_is_allowed(session, ref):
    a = insert(session, ref, valid_from="2025-09-16")
    update(session, "valid_to = valid_to, voided_at = voided_at WHERE id = :i", i=a)
    session.commit()


@pytest.mark.parametrize(
    "assignment",
    [
        "valid_to = '2026-03-31'",
        "voided_at = NULL",  # un-void
        "voided_at = '2027-01-01 10:00:00'",  # re-void
        "therapist_id = :t2",
        "valid_to = valid_to",  # even a no-op
    ],
)
def test_a_voided_row_never_changes(session, ref, assignment):
    a = insert(session, ref, valid_from="2025-09-16")
    update(session, "voided_at = '2026-01-01 10:00:00' WHERE id = :i", i=a)
    session.commit()
    before = snapshot(session)
    with rejected(session, "a voided assignment cannot change"):
        update(session, f"{assignment} WHERE id = :i", i=a, **ref)
    assert snapshot(session) == before


# ================================================================ VOID
def test_an_unused_assignment_can_be_voided(session, ref):
    a = insert(session, ref, valid_from="2025-09-16", valid_to="2025-12-31")
    update(session, "voided_at = '2026-01-01 10:00:00' WHERE id = :i", i=a)
    session.commit()
    assert (
        session.execute(
            text("SELECT voided_at FROM therapist_assignments WHERE id = :i"), {"i": a}
        ).scalar()
        == "2026-01-01 10:00:00"
    )


def _used_setup(session, status: str = "draft", other_therapist: bool = False):
    """A period 16/10/2025-15/11/2025 of the example patient with a speech therapy, and an
    assignment of that patient for speech; returns plain ids."""
    pat, _, items, thr, per, refs = setup_period(session)
    snapshot_therapist = f.therapist(session, "Άλλος Θεραπευτής") if other_therapist else thr
    f.period_therapy(session, per, refs["speech"], snapshot_therapist)
    ids = {
        "patient": pat.id,
        "therapist": thr.id,
        "speech": items["speech"].therapy_type_id,
        "psy": items["psychotherapy"].therapy_type_id,
        "period": per.id,
    }
    if status == "issued":
        issue(session, per)
    elif status == "schedule_approved":
        session.execute(
            text("UPDATE periods SET status = 'schedule_approved' WHERE id = :i"), {"i": per.id}
        )
    session.commit()
    return ids


def _assign(session, ids, valid_from, valid_to=None, therapy="speech"):
    return insert(
        session,
        {},
        patient=ids["patient"],
        therapy=ids[therapy],
        therapist=ids["therapist"],
        valid_from=valid_from,
        valid_to=valid_to,
    )


@pytest.mark.parametrize("status", ["draft", "schedule_approved", "issued"])
def test_void_is_refused_while_an_overlapping_period_uses_it(session, status):
    ids = _used_setup(session, status)
    a = _assign(session, ids, "2025-09-16")
    session.commit()
    before = snapshot(session)
    with rejected(session, "assignment is used by a document period and cannot be voided"):
        update(session, "voided_at = '2026-01-01 10:00:00' WHERE id = :i", i=a)
    assert snapshot(session) == before


def test_void_is_refused_whatever_therapist_the_period_snapshot_holds(session):
    ids = _used_setup(session, other_therapist=True)
    a = _assign(session, ids, "2025-09-16")
    session.commit()
    with rejected(session, "used by a document period"):
        update(session, "voided_at = '2026-01-01 10:00:00' WHERE id = :i", i=a)


@pytest.mark.parametrize(
    "valid_from, valid_to, used",
    [
        ("2025-11-15", None, True),  # starts on the period's last day
        ("2025-11-16", None, False),  # starts the day after the period
        ("2025-01-01", "2025-10-16", True),  # ends on the period's first day
        ("2025-01-01", "2025-10-15", False),  # ends the day before the period
        ("2025-10-20", "2025-10-25", True),  # inside the period
    ],
)
def test_void_usage_is_an_inclusive_window_overlap(session, valid_from, valid_to, used):
    ids = _used_setup(session)
    a = _assign(session, ids, valid_from, valid_to)
    session.commit()
    sql = "voided_at = '2026-01-01 10:00:00' WHERE id = :i"
    if used:
        with rejected(session, "used by a document period"):
            update(session, sql, i=a)
    else:
        update(session, sql, i=a)
        session.commit()


def test_periods_of_another_therapy_or_patient_do_not_block_a_void(session):
    ids = _used_setup(session)  # the example patient's period uses speech only
    psy = _assign(session, ids, "2025-09-16", therapy="psy")
    other_patient = f.patient(session, amka=synthetic_amka(9)).id
    other = _assign(session, {**ids, "patient": other_patient}, "2025-09-16")  # same therapy
    for a in (psy, other):
        update(session, "voided_at = '2026-01-01 10:00:00' WHERE id = :i", i=a)
    session.commit()


def test_a_void_check_runs_only_on_the_genuine_transition(session):
    ids = _used_setup(session)
    a = _assign(session, ids, "2025-09-16")
    session.commit()
    # a closing update of a used, live row never consults the void rule
    update(session, "valid_to = '2025-12-31' WHERE id = :i", i=a)
    session.commit()


# ================================================================ DELETE
def test_delete_is_always_refused(session, ref):
    a = insert(session, ref, valid_from="2025-09-16")
    v = insert(session, ref, therapy="psy", valid_from="2025-09-16")
    update(session, "voided_at = '2026-01-01 10:00:00' WHERE id = :i", i=v)
    session.commit()
    before = snapshot(session)
    for row_id in (a, v):  # live and voided rows alike
        with rejected(session, "assignments are ended or voided, never deleted"):
            session.execute(text("DELETE FROM therapist_assignments WHERE id = :i"), {"i": row_id})
    with rejected(session, "never deleted"):
        session.execute(text("DELETE FROM therapist_assignments"))
    assert snapshot(session) == before


# ================================================================ voided_at CHECK
VOIDED_CHECK = "ck_therapist_assignments_voided_at_datetime"


def test_null_and_the_applications_own_timestamp_formats_are_accepted(session, ref):
    from datetime import datetime

    from app.models import TherapistAssignment

    # the format SQLAlchemy writes for this column (always six fraction digits)
    row = TherapistAssignment(
        patient_id=ref["p1"],
        therapy_type_id=ref["speech"],
        therapist_id=ref["t1"],
        valid_from=D(2025, 9, 16),
    )
    session.add(row)
    session.flush()
    assert row.voided_at is None  # NULL is accepted
    row_id = row.id
    row.voided_at = datetime(2026, 3, 2, 10, 15, 30, 123456)
    session.commit()
    stored = session.execute(
        text("SELECT voided_at FROM therapist_assignments WHERE id = :i"), {"i": row_id}
    ).scalar()
    assert stored == "2026-03-02 10:15:30.123456"
    # CURRENT_TIMESTAMP's format (raw SQL), on another row
    other = insert(session, ref, therapy="psy", valid_from="2025-09-16")
    update(session, "voided_at = CURRENT_TIMESTAMP WHERE id = :i", i=other)
    session.commit()


@pytest.mark.parametrize(
    "bad",
    [
        "x",
        "",
        "2026-01-01",  # a date, not a date-time
        "2026-02-30 10:00:00",  # SQLite would normalise this to 2026-03-02
        "2026-01-01T10:00:00",  # ISO "T" separator: not what the application writes
        "2026-01-01 10:00",  # no seconds
        "2026-01-01 25:00:00",
        "2026-01-01 10:00:00.12345",  # five fraction digits
        "2026-01-01 10:00:00.1234567",  # seven
        "2026-01-01 10:00:00,123456",  # comma
        "2026-01-01 10:00:00.12345a",
        "2026-01-01 10:00:00Z",
    ],
)
def test_malformed_voided_at_values_are_refused(session, ref, bad):
    a = insert(session, ref, valid_from="2025-01-01", valid_to="2025-01-31")
    session.commit()
    before = snapshot(session)
    with rejected(session, VOIDED_CHECK):
        update(session, "voided_at = :v WHERE id = :i", v=bad, i=a)
    assert snapshot(session) == before


def test_a_non_text_voided_at_is_refused(session, ref):
    a = insert(session, ref, valid_from="2025-01-01", valid_to="2025-01-31")
    session.commit()
    with rejected(session, VOIDED_CHECK):
        update(session, "voided_at = 20260101 WHERE id = :i", i=a)


def test_the_check_survives_a_downgrade_and_re_upgrade(tmp_path):
    path = tmp_path / "m.db"
    migrate.upgrade(path, "0005")
    _raw_rows_at_0005(path)
    migrate.upgrade(path)
    migrate.downgrade(path, "0005")
    migrate.upgrade(path)
    con = sqlite3.connect(path)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        with pytest.raises(sqlite3.IntegrityError, match=VOIDED_CHECK):
            con.execute("UPDATE therapist_assignments SET voided_at = 'nonsense' WHERE id = 1")
        assert con.execute("SELECT count(*) FROM therapist_assignments").fetchone() == (2,)
        voided = con.execute(
            "SELECT count(*) FROM therapist_assignments WHERE voided_at IS NOT NULL"
        ).fetchone()
        assert voided == (0,)
    finally:
        con.close()


# ================================================================ pre-0006 overlap preflight
def _overlapping_rows_at_0005(path):
    """Rows the 0005 schema accepts although they overlap: two closed rows sharing 2025-06-01,
    and a closed row reaching into the open one. (Evidence that the preflight is needed: before
    0006 only the one-open-row index and valid_to >= valid_from existed.)"""
    con = sqlite3.connect(path)
    con.executescript(f"""
        INSERT INTO patients (id, first_name, last_name, father_name, amka)
            VALUES (1, 'Α', 'Β', 'Γ', '{synthetic_amka(1)}');
        INSERT INTO therapists (id, full_name) VALUES (1, 'Τ1'), (2, 'Τ2');
        INSERT INTO therapy_types (id, code, name_el, template_label) VALUES (1, 's', 'Λ', 'Λ:');
        INSERT INTO therapist_assignments
            (id, patient_id, therapy_type_id, therapist_id, valid_from, valid_to) VALUES
            (1, 1, 1, 1, '2025-01-01', '2025-06-01'),
            (2, 1, 1, 2, '2025-06-01', '2025-09-30'),
            (3, 1, 1, 1, '2025-09-16', NULL);
    """)
    con.commit()
    con.close()


def _dump(path):
    con = sqlite3.connect(path)
    try:
        return (
            con.execute("SELECT * FROM therapist_assignments ORDER BY id").fetchall(),
            sorted(r[0] for r in con.execute("SELECT name FROM sqlite_master")),
            con.execute(
                "SELECT sql FROM sqlite_master WHERE name = 'therapist_assignments'"
            ).fetchone(),
        )
    finally:
        con.close()


def test_an_upgrade_over_overlapping_assignments_is_refused_and_changes_nothing(tmp_path):
    path = tmp_path / "m.db"
    migrate.upgrade(path, "0005")
    _overlapping_rows_at_0005(path)
    before = _dump(path)
    with pytest.raises(Exception, match="migration 0006 refused") as info:
        migrate.upgrade(path)
    message = str(info.value)
    assert "2 pair(s)" in message and "1/2" in message and "2/3" in message
    assert synthetic_amka(1) not in message and "Α" not in message  # ids only, no personal data
    assert migrate.current_revision(path) == "0005"
    assert _dump(path) == before  # rows, schema objects and table DDL all unchanged
    assert not (names(path, "trigger") & GUARDS)


def test_after_repairing_the_intervals_the_upgrade_succeeds(tmp_path):
    path = tmp_path / "m.db"
    migrate.upgrade(path, "0005")
    _overlapping_rows_at_0005(path)
    with pytest.raises(Exception, match="migration 0006 refused"):
        migrate.upgrade(path)
    con = sqlite3.connect(path)  # the administrator's repair, at 0005 (no guards yet)
    con.execute("UPDATE therapist_assignments SET valid_to = '2025-05-31' WHERE id = 1")
    con.execute("UPDATE therapist_assignments SET valid_to = '2025-09-15' WHERE id = 2")
    con.commit()
    con.close()
    migrate.upgrade(path)
    assert migrate.current_revision(path) == migrate.head_revision()
    assert GUARDS <= names(path, "trigger")
    assert migrate.check(path) == []


def test_non_overlapping_history_and_other_patients_pass_the_preflight(tmp_path):
    path = tmp_path / "m.db"
    migrate.upgrade(path, "0005")
    con = sqlite3.connect(path)
    con.executescript(f"""
        INSERT INTO patients (id, first_name, last_name, father_name, amka) VALUES
            (1, 'Α', 'Β', 'Γ', '{synthetic_amka(1)}'), (2, 'Δ', 'Ε', 'Ζ', '{synthetic_amka(2)}');
        INSERT INTO therapists (id, full_name) VALUES (1, 'Τ1');
        INSERT INTO therapy_types (id, code, name_el, template_label)
            VALUES (1, 's', 'Λ', 'Λ:'), (2, 'p', 'Ψ', 'Ψ:');
        INSERT INTO therapist_assignments
            (patient_id, therapy_type_id, therapist_id, valid_from, valid_to) VALUES
            (1, 1, 1, '2025-01-01', '2025-05-31'), (1, 1, 1, '2025-06-01', NULL),
            (1, 2, 1, '2025-01-01', NULL), (2, 1, 1, '2025-01-01', NULL);
    """)
    con.commit()
    con.close()
    migrate.upgrade(path)  # adjacent intervals, other therapies and other patients: no overlap
    assert migrate.current_revision(path) == "0006"


# ================================================================ voided_at CHECK: audit fixes
# The audited candidate expression plus the approved year bound (>= 0001), verbatim (whitespace
# aside). The constraint must be exactly it.
AUDITED_CHECK = """
voided_at IS NULL OR (typeof(voided_at) = 'text' AND length(CAST(voided_at AS BLOB)) IN (19, 26)
 AND voided_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] [0-2][0-9]:[0-5][0-9]:[0-5][0-9]*'
 AND date(substr(voided_at, 1, 10)) IS substr(voided_at, 1, 10) AND substr(voided_at, 12, 2) <= '23'
 AND (length(CAST(voided_at AS BLOB)) = 19
      OR substr(voided_at, 20) GLOB '.[0-9][0-9][0-9][0-9][0-9][0-9]')
 AND substr(voided_at, 1, 4) >= '0001')
"""


def _model_check_text() -> str:
    from app.models import TherapistAssignment

    (check,) = [
        c
        for c in TherapistAssignment.__table__.constraints
        if str(getattr(c, "name", "")).endswith("voided_at_datetime")
    ]
    return str(check.sqltext)


def test_the_constraint_is_exactly_the_audited_expression(session):
    from importlib import import_module

    migration = import_module("migrations.versions.0006_assignment_voids")
    normal = " ".join(AUDITED_CHECK.split())
    assert " ".join(_model_check_text().split()) == normal
    assert " ".join(migration.VOIDED_AT_CHECK.split()) == normal
    # and the stored table DDL carries it (the drift test checks the model text; this re-checks)
    ddl = session.execute(
        text("SELECT sql FROM sqlite_master WHERE name = 'therapist_assignments'")
    ).scalar()
    assert migration.VOIDED_AT_CHECK in ddl


def _live_row(session, ref) -> int:
    """One committed, unvoided assignment whose ``voided_at`` the probes below update."""
    row_id = insert(session, ref, valid_from="2025-01-01", valid_to="2025-01-31")
    session.commit()
    return row_id


def _table_accepts(session, row_id: int, value) -> bool:
    """Try ``UPDATE ... SET voided_at = value`` on the real migrated table inside its own SAVEPOINT
    and always roll back to it, accepted or not, so the row stays unvoided for the next value. An
    accepted value must also be stored unchanged, as text. A refusal must come from the CHECK."""
    conn = session.connection()
    conn.exec_driver_sql("SAVEPOINT voided_at_probe")
    try:
        try:
            conn.exec_driver_sql(
                "UPDATE therapist_assignments SET voided_at = ? WHERE id = ?", (value, row_id)
            )
        except IntegrityError as exc:
            assert VOIDED_CHECK in str(exc.orig), str(exc.orig)
            return False
        stored = conn.exec_driver_sql(
            "SELECT voided_at, typeof(voided_at) FROM therapist_assignments WHERE id = ?",
            (row_id,),
        ).one()
        assert tuple(stored) == (value, "text"), (value, tuple(stored))
        return True
    finally:
        conn.exec_driver_sql("ROLLBACK TO voided_at_probe")
        conn.exec_driver_sql("RELEASE voided_at_probe")


def test_a_deterministic_three_year_sweep_through_the_real_table_check(session, ref):
    """Every day of 2026-2028 (incl. 29 February 2028) at midnight, an ordinary time and the last
    instants before midnight, in SQLAlchemy's format and CURRENT_TIMESTAMP's, written to the real
    migrated table (one SAVEPOINT per value, always rolled back). Some of these are exactly the
    values SQLite's datetime() rolls over to the next day."""
    from datetime import datetime, timedelta

    row_id = _live_row(session, ref)
    before = snapshot(session)
    day, end = datetime(2026, 1, 1), datetime(2029, 1, 1)
    refused, rollover_days = [], 0
    while day < end:
        values = [
            day.strftime("%Y-%m-%d %H:%M:%S.%f"),  # midnight, .000000
            day.replace(hour=12, minute=34, second=56, microsecond=789012).strftime(
                "%Y-%m-%d %H:%M:%S.%f"
            ),
            day.replace(hour=23, minute=59, second=59, microsecond=999999).strftime(
                "%Y-%m-%d %H:%M:%S.%f"
            ),
            day.replace(hour=23, minute=59, second=59, microsecond=999500).strftime(
                "%Y-%m-%d %H:%M:%S.%f"
            ),
            day.strftime("%Y-%m-%d 00:00:00"),  # CURRENT_TIMESTAMP style
            day.strftime("%Y-%m-%d 23:59:59"),
        ]
        refused += [v for v in values if not _table_accepts(session, row_id, v)]
        late = values[2]
        if session.execute(text("SELECT datetime(:v)"), {"v": late}).scalar() != late[:19]:
            rollover_days += 1
        day += timedelta(days=1)
    assert refused == []
    assert rollover_days > 0  # the sweep really covers the dates where datetime() misbehaves
    session.rollback()
    assert snapshot(session) == before  # nothing left behind: the row is still unvoided
    assert (
        session.execute(
            text("SELECT voided_at FROM therapist_assignments WHERE id = :i"), {"i": row_id}
        ).scalar()
        is None
    )


@pytest.mark.parametrize(
    "value",
    [
        "2026-01-31 23:59:59.999999",  # datetime() -> 2026-02-01 23:59:59
        "2026-12-31 23:59:59.999999",  # datetime() -> 2027-01-01 23:59:59
        "2028-02-29 23:59:59.999999",  # leap day
        "2026-03-02 00:00:00.000000",
        "2026-03-02 00:00:00",
        "2026-07-15 08:30:15.250000",
        "0001-01-01 00:00:00",  # the lowest year the CHECK allows (Python's datetime.min)
    ],
)
def test_the_real_table_accepts_end_of_month_and_ordinary_timestamps(session, ref, value):
    a = insert(session, ref, valid_from="2025-01-01", valid_to="2025-01-31")
    update(session, "voided_at = :v WHERE id = :i", v=value, i=a)
    session.commit()
    stored = session.execute(
        text("SELECT voided_at FROM therapist_assignments WHERE id = :i"), {"i": a}
    ).scalar()
    assert stored == value


def test_sqlalchemys_stored_end_of_month_value_round_trips(session, ref):
    from datetime import datetime

    from app.models import TherapistAssignment

    row = TherapistAssignment(
        patient_id=ref["p1"],
        therapy_type_id=ref["speech"],
        therapist_id=ref["t1"],
        valid_from=D(2025, 1, 1),
        valid_to=D(2025, 1, 31),
    )
    session.add(row)
    session.flush()
    row_id = row.id
    row.voided_at = datetime(2026, 12, 31, 23, 59, 59, 999999)  # the audited counterexample
    session.commit()
    assert (
        session.execute(
            text("SELECT voided_at FROM therapist_assignments WHERE id = :i"), {"i": row_id}
        ).scalar()
        == "2026-12-31 23:59:59.999999"
    )


@pytest.mark.parametrize(
    "bad",
    [
        "2026-02-29 10:00:00",  # not a leap year
        "2026-04-31 10:00:00",
        "2026-13-01 10:00:00",
        "2026-00-10 10:00:00",
        "2026-01-01 24:00:00",  # hour 24 (datetime() would echo it back)
        "2026-01-01 24:59:59",
        "2026-01-01 24:00:00.000000",
        "2026-01-01 23:60:00",
        "2026-01-01 23:59:60",
        "2026-01-01 10:00:00.12345",  # five fraction digits
        "2026-01-01 10:00:00.1234567",  # seven
        "2026-01-01 10:00:00\x00abcdef",  # hidden NUL + extra bytes (26 bytes)
        "2026-01-01 10:00:00\x00",
        "2026-01-01 10:00:00.\x0012345",
        "2026-01-01 10:00:00 ",
        "0000-01-01 00:00:00",  # year 0: SQLite's date() accepts it, Python's datetime cannot
        "0000-12-31 23:59:59.999999",
    ],
)
def test_invalid_dates_times_and_hidden_bytes_are_refused(session, ref, bad):
    a = _live_row(session, ref)
    assert not _table_accepts(session, a, bad)
    before = snapshot(session)
    with rejected(session, VOIDED_CHECK):
        update(session, "voided_at = :v WHERE id = :i", v=bad, i=a)
    assert snapshot(session) == before


@pytest.mark.parametrize(
    "literal", ["20260101", "2461041.5", "X'323032362D30312D30312031303A30303A3030'"]
)
def test_non_text_values_are_refused(session, ref, literal):
    a = insert(session, ref, valid_from="2025-01-01", valid_to="2025-01-31")
    session.commit()
    with rejected(session, VOIDED_CHECK):
        update(session, f"voided_at = {literal} WHERE id = :i", i=a)


# ================================================================ downgrade refuses voided rows
def _at_0006_with(path, rows_sql: str):
    migrate.upgrade(path)
    con = sqlite3.connect(path)
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA recursive_triggers = ON")
    con.executescript(
        f"""
        INSERT INTO patients (id, first_name, last_name, father_name, amka)
            VALUES (1, 'Α', 'Β', 'Γ', '{synthetic_amka(1)}');
        INSERT INTO therapists (id, full_name) VALUES (1, 'Τ1'), (2, 'Τ2');
        INSERT INTO therapy_types (id, code, name_el, template_label) VALUES (1, 's', 'Λ', 'Λ:');
        """
        + rows_sql
    )
    con.commit()
    con.close()


VOIDED_CLOSED_OVERLAPPING_LIVE = """
    INSERT INTO therapist_assignments
        (id, patient_id, therapy_type_id, therapist_id, valid_from, valid_to)
        VALUES (1, 1, 1, 1, '2025-01-01', '2025-06-30');
    UPDATE therapist_assignments SET voided_at = '2026-01-01 10:00:00.000000' WHERE id = 1;
    INSERT INTO therapist_assignments
        (id, patient_id, therapy_type_id, therapist_id, valid_from, valid_to)
        VALUES (2, 1, 1, 2, '2025-03-01', '2025-12-31');
"""
VOIDED_OPEN_PLUS_LIVE_OPEN = """
    INSERT INTO therapist_assignments (id, patient_id, therapy_type_id, therapist_id, valid_from)
        VALUES (1, 1, 1, 1, '2025-01-01');
    UPDATE therapist_assignments SET voided_at = '2026-01-01 10:00:00.000000' WHERE id = 1;
    INSERT INTO therapist_assignments (id, patient_id, therapy_type_id, therapist_id, valid_from)
        VALUES (2, 1, 1, 2, '2025-03-01');
"""


@pytest.mark.parametrize(
    "rows_sql", [VOIDED_CLOSED_OVERLAPPING_LIVE, VOIDED_OPEN_PLUS_LIVE_OPEN], ids=["A", "B"]
)
def test_a_downgrade_is_refused_while_voided_rows_exist(tmp_path, rows_sql):
    """A: a voided closed row overlapping a live row (would silently become live history).
    B: a voided open row plus a live open row (would hit the old unique index). Both are refused
    before any DDL: revision, rows and schema stay exactly as they were."""
    path = tmp_path / "m.db"
    _at_0006_with(path, rows_sql)
    before = _dump(path)
    with pytest.raises(Exception, match="downgrade of 0006 refused") as info:
        migrate.downgrade(path, "0005")
    message = str(info.value)
    assert "1 therapist assignment(s) are voided" in message and "assignment ids 1" in message
    assert synthetic_amka(1) not in message and "Α" not in message  # ids only
    assert "UNIQUE" not in message  # B: refused before the old index is recreated
    assert migrate.current_revision(path) == "0006"
    assert _dump(path) == before
    assert GUARDS <= names(path, "trigger")


def test_the_refusal_caps_the_listed_ids(tmp_path):
    rows = "\n".join(
        f"""INSERT INTO therapist_assignments
              (id, patient_id, therapy_type_id, therapist_id, valid_from, valid_to)
              VALUES ({i}, 1, 1, 1, '{2000 + i}-01-01', '{2000 + i}-01-31');
            UPDATE therapist_assignments SET voided_at = '2026-01-01 10:00:00' WHERE id = {i};"""
        for i in range(1, 26)
    )
    path = tmp_path / "m.db"
    _at_0006_with(path, rows)
    before = _dump(path)
    with pytest.raises(Exception, match=r"25 therapist assignment\(s\) are voided") as info:
        migrate.downgrade(path, "0005")
    message = str(info.value)
    assert "(and 5 more)" in message
    assert "assignment ids 1, 2, 3" in message and ", 20 (and 5 more)" in message  # 20 listed
    assert ", 21" not in message
    assert migrate.current_revision(path) == "0006"
    assert _dump(path) == before  # rows, schema objects and table DDL byte-identical


def test_a_downgrade_without_voided_rows_still_works_and_re_upgrades(tmp_path):
    path = tmp_path / "m.db"
    _at_0006_with(
        path,
        """INSERT INTO therapist_assignments
               (id, patient_id, therapy_type_id, therapist_id, valid_from, valid_to)
               VALUES (1, 1, 1, 1, '2025-01-01', '2025-06-30'),
                      (2, 1, 1, 2, '2025-07-01', NULL);""",
    )
    migrate.downgrade(path, "0005")
    assert migrate.current_revision(path) == "0005"
    assert not (names(path, "trigger") & GUARDS)
    migrate.upgrade(path)
    assert migrate.current_revision(path) == migrate.head_revision()
    assert migrate.check(path) == []


# ================================================================ multi-revision atomicity
def test_a_failed_multi_revision_upgrade_rolls_back_every_revision(tmp_path):
    """From 0004 straight to head: 0005 runs, then 0006's preflight refuses. The migration
    environment runs the whole upgrade in one transaction (transactional_ddl), so 0005 must be
    rolled back too: the database stays exactly at 0004."""
    path = tmp_path / "m.db"
    migrate.upgrade(path, "0004")
    _overlapping_rows_at_0005(path)  # the same raw rows are valid at 0004
    before = _dump(path)
    with pytest.raises(Exception, match="migration 0006 refused"):
        migrate.upgrade(path)
    assert migrate.current_revision(path) == "0004"
    assert "patients_no_delete" not in names(path, "trigger")  # 0005 rolled back
    assert not (names(path, "trigger") & GUARDS)  # 0006 never applied
    con = sqlite3.connect(path)
    try:
        columns = {r[1] for r in con.execute("PRAGMA table_info(therapist_assignments)")}
    finally:
        con.close()
    assert "voided_at" not in columns
    assert _dump(path) == before  # rows, schema objects and table DDL unchanged
    # repair, then the same multi-revision upgrade succeeds
    con = sqlite3.connect(path)
    con.execute("UPDATE therapist_assignments SET valid_to = '2025-05-31' WHERE id = 1")
    con.execute("UPDATE therapist_assignments SET valid_to = '2025-09-15' WHERE id = 2")
    con.commit()
    con.close()
    migrate.upgrade(path)
    assert migrate.current_revision(path) == migrate.head_revision()
    assert {"patients_no_delete"} | GUARDS <= names(path, "trigger")
    assert migrate.check(path) == []
