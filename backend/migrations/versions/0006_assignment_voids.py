"""assignment voids and history guards (M5.3)

Additive, no table rebuild and no data migration (existing rows get ``voided_at = NULL``):

  * **preflight**: before anything changes, the upgrade refuses to run if existing assignments of
    the same patient and therapy type have overlapping (inclusive, open-ended) intervals. Before
    0006 only the "one open row" index and ``valid_to >= valid_from`` existed, so two closed rows,
    or a closed row and the open one, could overlap (raw SQL or a bug). Nothing is repaired
    automatically: the error names the assignment ids (never personal data) to resolve first;
  * column ``therapist_assignments.voided_at`` (DATETIME, NULL = not voided) with the column
    CHECK ``ck_therapist_assignments_voided_at_datetime``: NULL, or text of exactly 19 or 26 bytes
    shaped ``YYYY-MM-DD HH:MM:SS`` (as ``CURRENT_TIMESTAMP`` writes) or ``YYYY-MM-DD
    HH:MM:SS.ffffff`` (as SQLAlchemy writes: always six fraction digits), whose date part is a real
    calendar date (``date()`` of it returns it unchanged) with year >= 0001 (``date()`` accepts year
    0000, which Python's ``datetime`` cannot read back), hour 00-23, minute and second 00-59.
    ``datetime()`` is deliberately **not** applied to the whole value: on SQLite 3.45.3 it rolls a
    fraction of .9995 s or more at 23:59:59 on some 29th-31st days over to the next day, which
    would refuse legitimate timestamps; it also accepts hour 24. The byte length (not
    ``length()``, which stops at a NUL) refuses hidden trailing bytes; ``typeof`` refuses numbers
    and BLOBs. A voided assignment stays in the table and in the history; it is excluded from
    effective-assignment, overlap and "one open assignment" rules;
  * the partial unique index ``uq_therapist_assignments_one_open`` is recreated with
    ``WHERE valid_to IS NULL AND voided_at IS NULL``, so a voided open row no longer occupies the
    open slot;
  * four triggers (intervals are inclusive; ``valid_to IS NULL`` means open-ended):

    ``therapist_assignments_insert_check``  BEFORE INSERT: refuses an existing id (REPLACE would
        otherwise delete-and-reinsert), a pre-voided row, a missing or inactive patient,
        therapist or therapy type, and any overlap with a non-voided assignment of the same
        patient and therapy type;
    ``therapist_assignments_fixed``  BEFORE UPDATE: a voided row never changes; id, patient,
        therapy type, therapist, valid_from and created_at never change; valid_to may only go
        from NULL to a date (closing, once); closing and voiding are separate updates;
    ``therapist_assignments_void_unused``  BEFORE UPDATE OF voided_at, only for a genuine
        NULL -> non-NULL transition: refused while any document period of that patient (any
        status) has a therapy of that type and a window overlapping the assignment interval;
    ``therapist_assignments_no_delete``  BEFORE DELETE: always refused (end or void instead).

No overlap check on UPDATE is needed: the only updates allowed shrink an interval (closing) or
take it out of the overlap rules (voiding). Inactive records are checked on INSERT only, so an
existing assignment of a since-deactivated therapist can still be closed or voided. The services
(M5.3) check the same rules first with actionable errors; these triggers are the backstop.

Downgrade refuses, before changing anything, while any assignment is voided: dropping
``voided_at`` would silently turn voided rows back into live (possibly overlapping) history. The
error lists assignment ids only.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-21
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OPEN_END = "'9999-12-31'"
INDEX = "uq_therapist_assignments_one_open"
# must equal the model's CheckConstraint text exactly (tests compare it with the stored DDL)
VOIDED_AT_CHECK = (
    "voided_at IS NULL OR (typeof(voided_at) = 'text' "
    "AND length(CAST(voided_at AS BLOB)) IN (19, 26) "
    "AND voided_at GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9] "
    "[0-2][0-9]:[0-5][0-9]:[0-5][0-9]*' "
    "AND date(substr(voided_at, 1, 10)) IS substr(voided_at, 1, 10) "
    "AND substr(voided_at, 12, 2) <= '23' "
    "AND (length(CAST(voided_at AS BLOB)) = 19 "
    "OR substr(voided_at, 20) GLOB '.[0-9][0-9][0-9][0-9][0-9][0-9]') "
    "AND substr(voided_at, 1, 4) >= '0001')"
)
VOIDED = "SELECT id FROM therapist_assignments WHERE voided_at IS NOT NULL ORDER BY id"
OVERLAPS = f"""SELECT a.id, b.id FROM therapist_assignments a
    JOIN therapist_assignments b
      ON b.patient_id = a.patient_id AND b.therapy_type_id = a.therapy_type_id AND a.id < b.id
     AND a.valid_from <= coalesce(b.valid_to, {_OPEN_END})
     AND coalesce(a.valid_to, {_OPEN_END}) >= b.valid_from
    ORDER BY a.id, b.id"""


class OverlappingAssignments(RuntimeError):
    """Existing data violates the invariant 0006 introduces. Ids only, never personal data."""


class VoidedAssignmentsExist(RuntimeError):
    """A downgrade would drop ``voided_at`` and turn voided rows back into live history. Ids only,
    never personal data."""


def _ids(rows, cap: int = 20) -> str:
    shown = ", ".join(str(r[0]) for r in rows[:cap])
    return shown + (f" (and {len(rows) - cap} more)" if len(rows) > cap else "")


TRIGGERS = [
    f"""CREATE TRIGGER therapist_assignments_insert_check BEFORE INSERT ON therapist_assignments
    BEGIN
      SELECT RAISE(ABORT, 'assignment id already exists')
        WHERE EXISTS (SELECT 1 FROM therapist_assignments WHERE id = NEW.id);
      SELECT RAISE(ABORT, 'a new assignment cannot be voided') WHERE NEW.voided_at IS NOT NULL;
      SELECT RAISE(ABORT, 'assignment patient does not exist or is inactive')
        WHERE (SELECT active FROM patients WHERE id = NEW.patient_id) IS NOT 1;
      SELECT RAISE(ABORT, 'assignment therapist does not exist or is inactive')
        WHERE (SELECT active FROM therapists WHERE id = NEW.therapist_id) IS NOT 1;
      SELECT RAISE(ABORT, 'assignment therapy type does not exist or is inactive')
        WHERE (SELECT active FROM therapy_types WHERE id = NEW.therapy_type_id) IS NOT 1;
      SELECT RAISE(ABORT, 'assignment overlaps another assignment of this therapy')
        WHERE EXISTS (SELECT 1 FROM therapist_assignments a
                      WHERE a.patient_id = NEW.patient_id
                        AND a.therapy_type_id = NEW.therapy_type_id
                        AND a.voided_at IS NULL
                        AND a.valid_from <= coalesce(NEW.valid_to, {_OPEN_END})
                        AND coalesce(a.valid_to, {_OPEN_END}) >= NEW.valid_from);
    END""",
    """CREATE TRIGGER therapist_assignments_fixed BEFORE UPDATE ON therapist_assignments
    BEGIN
      SELECT RAISE(ABORT, 'a voided assignment cannot change') WHERE OLD.voided_at IS NOT NULL;
      SELECT RAISE(ABORT, 'assignment identity and start cannot change')
        WHERE NEW.id IS NOT OLD.id
           OR NEW.patient_id IS NOT OLD.patient_id
           OR NEW.therapy_type_id IS NOT OLD.therapy_type_id
           OR NEW.therapist_id IS NOT OLD.therapist_id
           OR NEW.valid_from IS NOT OLD.valid_from
           OR NEW.created_at IS NOT OLD.created_at;
      SELECT RAISE(ABORT, 'assignment end date can be set only once')
        WHERE NEW.valid_to IS NOT OLD.valid_to AND OLD.valid_to IS NOT NULL;
      SELECT RAISE(ABORT, 'close and void an assignment in separate updates')
        WHERE NEW.valid_to IS NOT OLD.valid_to AND NEW.voided_at IS NOT OLD.voided_at;
    END""",
    f"""CREATE TRIGGER therapist_assignments_void_unused
    BEFORE UPDATE OF voided_at ON therapist_assignments
    WHEN OLD.voided_at IS NULL AND NEW.voided_at IS NOT NULL
    BEGIN
      SELECT RAISE(ABORT, 'assignment is used by a document period and cannot be voided')
        WHERE EXISTS (SELECT 1 FROM period_therapies pt
                      JOIN periods p ON p.id = pt.period_id
                      WHERE p.patient_id = OLD.patient_id
                        AND pt.therapy_type_id = OLD.therapy_type_id
                        AND p.start_date <= coalesce(OLD.valid_to, {_OPEN_END})
                        AND p.end_date >= OLD.valid_from);
    END""",
    """CREATE TRIGGER therapist_assignments_no_delete BEFORE DELETE ON therapist_assignments
    BEGIN SELECT RAISE(ABORT, 'assignments are ended or voided, never deleted'); END""",
]

NAMES = [
    "therapist_assignments_insert_check",
    "therapist_assignments_fixed",
    "therapist_assignments_void_unused",
    "therapist_assignments_no_delete",
]


def _refuse_existing_overlaps() -> None:
    pairs = op.get_bind().exec_driver_sql(OVERLAPS).fetchall()
    if pairs:
        shown = ", ".join(f"{a}/{b}" for a, b in pairs[:20])
        more = f" (and {len(pairs) - 20} more)" if len(pairs) > 20 else ""
        raise OverlappingAssignments(
            f"migration 0006 refused: {len(pairs)} pair(s) of existing therapist assignments "
            f"overlap for the same patient and therapy type (assignment ids {shown}{more}). "
            "Resolve those intervals, then upgrade again. No assignment was changed."
        )


def upgrade() -> None:
    _refuse_existing_overlaps()  # before any change: a refusal leaves the database untouched
    # ALTER TABLE ... ADD COLUMN: SQLite adds a nullable column with a column CHECK in place
    op.execute(
        "ALTER TABLE therapist_assignments ADD COLUMN voided_at DATETIME "
        f"CONSTRAINT ck_therapist_assignments_voided_at_datetime CHECK ({VOIDED_AT_CHECK})"
    )
    op.execute(f"DROP INDEX {INDEX}")
    op.execute(
        f"CREATE UNIQUE INDEX {INDEX} ON therapist_assignments (patient_id, therapy_type_id) "
        "WHERE valid_to IS NULL AND voided_at IS NULL"
    )
    for sql in TRIGGERS:
        op.execute(sql)


def _refuse_voided_rows() -> None:
    voided = op.get_bind().exec_driver_sql(VOIDED).fetchall()
    if voided:
        raise VoidedAssignmentsExist(
            f"downgrade of 0006 refused: {len(voided)} therapist assignment(s) are voided "
            f"(assignment ids {_ids(voided)}). Removing voided_at would turn them back into live "
            "assignment history. No assignment was changed."
        )


def downgrade() -> None:
    _refuse_voided_rows()  # before any change: a refusal leaves the database untouched
    for name in NAMES:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.execute(f"DROP INDEX {INDEX}")
    op.execute(
        f"CREATE UNIQUE INDEX {INDEX} ON therapist_assignments (patient_id, therapy_type_id) "
        "WHERE valid_to IS NULL"
    )
    # nothing references the column any more (index and triggers dropped; its CHECK is a column
    # constraint, dropped with it): DROP COLUMN in place
    op.execute("ALTER TABLE therapist_assignments DROP COLUMN voided_at")
