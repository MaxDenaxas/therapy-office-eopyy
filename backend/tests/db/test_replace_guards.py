"""REPLACE cannot bypass the no-delete / append-only guards (``recursive_triggers = ON``).

SQLite resolves a REPLACE conflict (``INSERT OR REPLACE`` / ``REPLACE INTO``) by deleting the
conflicting row. With ``recursive_triggers`` OFF that delete does **not** fire BEFORE DELETE
triggers, so a protected row can be silently overwritten. Every application connection now sets
the pragma (``app/db.py``), so the delete guards fire.

Each test runs the same statement twice:
  * through the application engine: refused by the table's delete guard, the row unchanged and
    no replacement row created;
  * as a **control**, through a plain ``sqlite3`` connection with the pragma OFF (foreign keys
    ON, as in the application): the bypass really happens. This proves the pragma is what blocks
    it; it is not a claim about external clients (they are not protected — see ARCHITECTURE §5.7).

All data is synthetic (factories; AMKAs built at runtime).
"""

from __future__ import annotations

import sqlite3

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import best_effort_engine, make_engine, read_only_engine
from tests.db import factories as f
from tests.db.test_periods import issue, setup_period
from tests.patients.amka import synthetic_amka


def row(session, table: str, row_id: int):
    return session.execute(text(f"SELECT * FROM {table} WHERE id = :id"), {"id": row_id}).one()


def count(session, table: str) -> int:
    return session.execute(text(f"SELECT count(*) FROM {table}")).scalar()


def replace_copy(session, table: str, row_id: int, **overrides) -> str:
    """``REPLACE INTO table (...) SELECT ...`` re-inserting row ``row_id`` with some columns
    changed (so a successful bypass would be visible)."""
    columns = [r[1] for r in session.execute(text(f"PRAGMA table_info({table})")).all()]
    select = ", ".join(
        f"{overrides[c]!r} AS {c}" if c in overrides else c for c in columns
    )  # overrides are test literals, never user data
    return (
        f"REPLACE INTO {table} ({', '.join(columns)}) "
        f"SELECT {select} FROM {table} WHERE id = {int(row_id)}"
    )


def assert_refused(session, sql: str, params: dict, message: str, table: str, row_id: int):
    before_row, before_count = row(session, table, row_id), count(session, table)
    with pytest.raises(IntegrityError, match=message):
        session.execute(text(sql), params)
    session.rollback()
    assert row(session, table, row_id) == before_row  # unchanged
    assert count(session, table) == before_count  # no replacement row
    session.rollback()  # release the write lock (BEGIN IMMEDIATE) before the control runs
    return before_row


def control_bypasses(db_path, sql: str, params: dict, table: str, row_id: int, before_row):
    """Without the pragma the same statement silently replaces the protected row."""
    con = sqlite3.connect(db_path, isolation_level=None)
    try:
        con.execute("PRAGMA foreign_keys = ON")
        assert con.execute("PRAGMA recursive_triggers").fetchone() == (0,)
        con.execute("BEGIN")
        con.execute(sql, params)
        after = con.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
        replaced = after is None or tuple(after) != tuple(before_row)
        con.execute("ROLLBACK")  # leave the database as it was
    finally:
        con.close()
    assert replaced, "control: without recursive_triggers the REPLACE should have bypassed"


# ---------------------------------------------------------------- the pragma itself
def test_recursive_triggers_is_on_for_every_application_connection(db_path):
    engine = make_engine(db_path)
    try:
        # two connections held at the same time: the pool must create a second DBAPI connection
        # (the read-only view of the same pool: deferred BEGIN, so the two never wait on a lock)
        reader = read_only_engine(engine)
        with reader.connect() as first, reader.connect() as second:
            ids = {id(first.connection.driver_connection), id(second.connection.driver_connection)}
            assert len(ids) == 2
            for conn in (first, second):
                assert conn.exec_driver_sql("PRAGMA recursive_triggers").scalar() == 1
        # a brand-new pool after dispose, and the read-only / best-effort views of the same pool
        engine.dispose()
        for eng in (engine, read_only_engine(engine), best_effort_engine(engine)):
            with eng.connect() as conn:
                assert conn.exec_driver_sql("PRAGMA recursive_triggers").scalar() == 1
        # the other pragmas are unchanged
        with engine.connect() as conn:
            assert conn.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1
            assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
            assert conn.exec_driver_sql("PRAGMA synchronous").scalar() == 2
            assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 5000
    finally:
        engine.dispose()


def test_the_web_applications_request_sessions_have_it(tmp_path):
    from app import migrate
    from app.api.deps import Database

    path = tmp_path / "therapy.db"
    migrate.upgrade(path)
    database = Database(path)
    try:
        for read_only in (False, True):
            with database.transaction(read_only=read_only) as s:
                assert s.execute(text("PRAGMA recursive_triggers")).scalar() == 1
        with database.best_effort_write() as s:
            assert s.execute(text("PRAGMA recursive_triggers")).scalar() == 1
    finally:
        database.dispose()


def test_no_trigger_body_writes_so_nothing_can_recurse(session):
    bodies = session.execute(text("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"))
    for name, sql in bodies:
        body = sql.upper().split("BEGIN", 1)[1]
        for verb in ("INSERT ", "UPDATE ", "DELETE ", "REPLACE "):
            assert verb not in body, f"trigger {name} writes ({verb.strip()})"


# ---------------------------------------------------------------- patients (0005)
def test_patients_replace_with_the_same_primary_key_is_refused(session, db_path):
    pat_id = f.patient(session, amka=synthetic_amka(1)).id
    session.commit()  # plain ints from here on: touching an expired ORM object would reopen a tx
    sql = (
        "REPLACE INTO patients (id, first_name, last_name, father_name, amka) "
        "VALUES (:id, 'Χ', 'Ψ', 'Ω', :amka)"
    )
    params = {"id": pat_id, "amka": synthetic_amka(2)}
    before = assert_refused(
        session, sql, params, "patients are deactivated, never deleted", "patients", pat_id
    )
    assert (
        session.execute(
            text("SELECT count(*) FROM patients WHERE amka = :a"), {"a": synthetic_amka(2)}
        ).scalar()
        == 0
    )
    session.rollback()
    control_bypasses(db_path, sql, params, "patients", pat_id, before)


def test_patients_replace_through_an_amka_conflict_with_a_new_id_is_refused(session, db_path):
    pat_id = f.patient(session, amka=synthetic_amka(3)).id
    session.commit()
    new_id = pat_id + 1000
    sql = (
        "REPLACE INTO patients (id, first_name, last_name, father_name, amka) "
        "VALUES (:id, 'Χ', 'Ψ', 'Ω', :amka)"
    )
    params = {"id": new_id, "amka": synthetic_amka(3)}
    before = assert_refused(
        session, sql, params, "patients are deactivated, never deleted", "patients", pat_id
    )
    assert (
        session.execute(
            text("SELECT count(*) FROM patients WHERE id = :id"), {"id": new_id}
        ).scalar()
        == 0
    )
    session.rollback()
    control_bypasses(db_path, sql, params, "patients", pat_id, before)


# ---------------------------------------------------------------- audit log (append-only)
def test_audit_log_replace_is_refused(session, db_path):
    session.execute(
        text("INSERT INTO audit_log (action, entity, entity_id) VALUES ('test.event', 'test', 1)")
    )
    session.commit()
    audit_id = session.execute(text("SELECT max(id) FROM audit_log")).scalar()
    sql = (
        "REPLACE INTO audit_log (id, action, entity, entity_id) "
        "VALUES (:id, 'forged.event', 'test', 2)"
    )
    params = {"id": audit_id}
    before = assert_refused(
        session, sql, params, "audit record cannot be deleted", "audit_log", audit_id
    )
    control_bypasses(db_path, sql, params, "audit_log", audit_id, before)


# ---------------------------------------------------------------- issued documents
def test_generated_document_replace_is_refused(session, db_path):
    """The period is reopened (the normal correction path) so that the documents' own INSERT
    checks pass and the REPLACE reaches the delete guard: only that guard can stop it."""
    _, _, _, thr, per, refs = setup_period(session)
    f.period_therapy(session, per, refs["speech"], thr)
    issue(session, per)
    session.execute(text("UPDATE periods SET status = 'draft' WHERE id = :id"), {"id": per.id})
    session.commit()
    doc_id = session.execute(text("SELECT id FROM generated_documents")).scalar()
    sql = replace_copy(
        session,
        "generated_documents",
        doc_id,
        version=2,  # a valid next version: the INSERT checks pass, only the delete guard is left
        reason="correction",
        correction_note="δοκιμαστική διόρθωση",
        docx_sha256=f.sha("forged"),
    )
    before = assert_refused(
        session, sql, {}, "issued document cannot be deleted", "generated_documents", doc_id
    )
    control_bypasses(db_path, sql, {}, "generated_documents", doc_id, before)


# ---------------------------------------------------------------- template versions
def test_template_version_replace_is_refused(session, db_path):
    tpl = f.template(session, "Πρότυπο αντικατάστασης", "1:1")
    tv_id = f.version(session, tpl).id
    session.commit()
    sql = replace_copy(
        session,
        "template_versions",
        tv_id,
        sha256=f.sha("forged"),
        storage_path="templates/forged.docx",
    )
    before = assert_refused(
        session, sql, {}, "template version cannot be deleted", "template_versions", tv_id
    )
    control_bypasses(db_path, sql, {}, "template_versions", tv_id, before)
