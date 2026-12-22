# ruff: noqa: F811  (imported fixtures are re-used as parameters, the pytest idiom)
"""The ``open_assignments`` warning when a therapist or a therapy type is deactivated (M5.3).

Advisory only: it lists the ids of the *current and upcoming* assignments (not voided, not ended
before today's Athens business date) of that therapist / therapy type, after the deactivation went
through. An active template still refuses deactivation first. No assignment is ever changed.
Service tests use a migrated database; API tests use the application's own. All data synthetic.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import date, datetime

import pytest
from sqlalchemy import event, text

from app.api.deps import Database
from app.services import assignments as asg
from app.services import reference as svc
from app.services.reference import ReferenceDataError
from app.services.templates import deactivate_template
from tests.db import factories as f
from tests.patients.amka import synthetic_amka
from tests.patients.conftest import person
from tests.reference.conftest import (  # noqa: F401
    activate_center_template,
    active_center,
    admin,
    app,
    auth_db_template,
    client,
    clock,
    data_dir,
    db,
    db_path,
    engine,
    factory,
    logged_in,
    login,
    migrated_template,
    ref,
    session,
    settings,
    soffice,
    store,
    unsafe_headers,
    upload,
)

D = date
TODAY = D(2026, 3, 2)
NOW = datetime(2026, 3, 2, 10, 0, 0)
TH, TT = "/api/therapists", "/api/therapy-types"


# ================================================================ service
@pytest.fixture()
def world(session, ref):
    """Two patients; the template fixture's types (speech, occupational, physiotherapy) and
    therapists, all active, no template registered."""
    p1 = f.patient(session, amka=synthetic_amka(1)).id
    p2 = f.patient(session, amka=synthetic_amka(2)).id
    session.commit()
    return type("World", (), {"p1": p1, "p2": p2, "ref": ref})()


def assign(session, world, patient, code, valid_from, valid_to=None, therapist=None):
    ref = world.ref
    row = asg.assign(
        session,
        patient,
        ref.types[code].id,
        (therapist or ref.therapists[code]).id,
        valid_from,
    ).item
    if valid_to is not None:
        asg.end(session, row.id, valid_to, patient_id=patient)
    session.commit()
    return row.id


def rows(session):
    return session.execute(text("SELECT * FROM therapist_assignments ORDER BY id")).all()


def deactivate_therapist(session, world, code, today=TODAY):
    """Deactivate (change + audit only), then the warnings as a route computes them."""
    th = world.ref.therapists[code]
    assert svc.set_therapist_active(session, th.id, False).changed is True
    session.commit()
    return asg.open_assignments_warnings(session, today=today, therapist_id=th.id)


def deactivate_type(session, world, code, today=TODAY):
    tt = world.ref.types[code]
    assert svc.set_therapy_type_active(session, tt.id, False).changed is True
    session.commit()
    return asg.open_assignments_warnings(session, today=today, therapy_type_id=tt.id)


def test_no_assignments_gives_no_warning(session, world):
    assert deactivate_therapist(session, world, "speech") == []
    assert deactivate_type(session, world, "speech") == []
    assert (
        world.ref.therapists["speech"].active is False and world.ref.types["speech"].active is False
    )


def test_a_current_assignment_is_reported(session, world):
    a = assign(session, world, world.p1, "speech", D(2025, 9, 16))
    found = deactivate_therapist(session, world, "speech")
    assert found == [asg.OpenAssignmentsWarning("open_assignments", (a,))]


def test_an_upcoming_assignment_is_reported(session, world):
    a = assign(session, world, world.p1, "speech", D(2026, 9, 1))
    assert deactivate_therapist(session, world, "speech") == [
        asg.OpenAssignmentsWarning("open_assignments", (a,))
    ]


def test_an_ended_assignment_is_not_reported_but_one_ending_today_is(session, world):
    assign(session, world, world.p1, "speech", D(2025, 1, 1), D(2026, 3, 1))  # ended yesterday
    today_ends = assign(session, world, world.p2, "speech", D(2025, 1, 1), TODAY)  # ends today
    found = deactivate_therapist(session, world, "speech")
    assert found == [asg.OpenAssignmentsWarning("open_assignments", (today_ends,))]


def test_a_voided_assignment_is_not_reported(session, world):
    a = assign(session, world, world.p1, "speech", D(2026, 9, 1))  # upcoming, then voided
    asg.void(session, a, NOW, patient_id=world.p1)
    session.commit()
    assert deactivate_therapist(session, world, "speech") == []
    assert deactivate_type(session, world, "speech") == []


def test_all_and_only_the_relevant_assignments_are_returned(session, world):
    ref = world.ref
    other = f.therapist(session, "Άλλη Θεραπεύτρια")
    session.commit()
    wanted = [
        assign(session, world, world.p1, "speech", D(2025, 1, 1)),  # current
        assign(session, world, world.p2, "speech", D(2026, 8, 1)),  # upcoming, another patient
        assign(
            session,
            world,
            world.p1,
            "occupational",
            D(2025, 1, 1),
            therapist=ref.therapists["speech"],
        ),
    ]
    assign(session, world, world.p1, "physiotherapy", D(2025, 1, 1), D(2025, 6, 30))  # ended
    voided = assign(session, world, world.p2, "occupational", D(2026, 8, 1))
    asg.void(session, voided, NOW, patient_id=world.p2)
    session.commit()
    assign(session, world, world.p2, "physiotherapy", D(2025, 1, 1), therapist=other)  # another one
    found = deactivate_therapist(session, world, "speech")
    # the speech therapist's own three open assignments, in id order, across types and patients
    assert found == [asg.OpenAssignmentsWarning("open_assignments", tuple(sorted(wanted)))]


def test_filtering_by_therapist_excludes_other_therapists(session, world):
    ref = world.ref
    mine = assign(session, world, world.p1, "speech", D(2025, 1, 1))
    assign(session, world, world.p1, "occupational", D(2025, 1, 1))  # another therapist
    assign(session, world, world.p2, "physiotherapy", D(2025, 1, 1))
    found = deactivate_therapist(session, world, "speech")
    assert found == [asg.OpenAssignmentsWarning("open_assignments", (mine,))]
    assert ref.therapists["occupational"].active and ref.therapists["physiotherapy"].active


def test_filtering_by_therapy_type_excludes_other_types(session, world):
    ref = world.ref
    a = assign(session, world, world.p1, "speech", D(2025, 1, 1))
    b = assign(session, world, world.p2, "speech", D(2026, 8, 1))
    # the same therapist on another therapy type belongs to that type, not to this one
    assign(
        session, world, world.p1, "occupational", D(2025, 1, 1), therapist=ref.therapists["speech"]
    )
    found = deactivate_type(session, world, "speech")
    assert found == [asg.OpenAssignmentsWarning("open_assignments", (a, b))]


def test_the_active_template_refusal_comes_first(session, world, store, upload):
    template_id = activate_center_template(session, store, upload, world.ref)
    a = assign(session, world, world.p1, "speech", D(2025, 1, 1))
    before = rows(session)
    for call in (
        lambda: deactivate_therapist(session, world, "speech"),
        lambda: deactivate_type(session, world, "speech"),
    ):
        with pytest.raises(ReferenceDataError) as refused:
            call()
        assert refused.value.code == "in_use_by_active_template"  # not a warning
    session.rollback()
    assert world.ref.therapists["speech"].active and world.ref.types["speech"].active
    assert rows(session) == before
    actions = [r[0] for r in session.execute(text("SELECT action FROM audit_log"))]
    assert "therapist.deactivated" not in actions and "therapy_type.deactivated" not in actions
    # once the template is deactivated the very same call succeeds and warns
    deactivate_template(session, template_id)
    session.commit()
    assert deactivate_therapist(session, world, "speech") == [
        asg.OpenAssignmentsWarning("open_assignments", (a,))
    ]


def test_deactivation_never_changes_assignments_or_history(session, world):
    assign(session, world, world.p1, "speech", D(2025, 1, 1))
    assign(session, world, world.p2, "speech", D(2026, 8, 1))
    ended = assign(session, world, world.p1, "occupational", D(2025, 1, 1), D(2025, 5, 1))
    session.commit()
    before = rows(session)
    history_before = [asg.history(session, p) for p in (world.p1, world.p2)]
    deactivate_therapist(session, world, "speech")
    deactivate_type(session, world, "speech")
    session.commit()
    assert rows(session) == before
    assert [asg.history(session, p) for p in (world.p1, world.p2)] == history_before
    assert session.get(asg.TherapistAssignment, ended).valid_to == D(2025, 5, 1)
    actions = [r[0] for r in session.execute(text("SELECT action FROM audit_log ORDER BY id"))]
    assert [a for a in actions if "deactivated" in a] == [
        "therapist.deactivated",
        "therapy_type.deactivated",
    ]
    assert actions.count("assignment.voided") == 0 and actions.count("assignment.ended") == 1


def test_existing_behaviour_is_unchanged(session, world):
    a = assign(session, world, world.p1, "speech", D(2025, 1, 1))
    th = world.ref.therapists["speech"]
    # the result is a Saved(item, ...), the item is the changed record; the service itself
    # computes no warning (that is the route's, after its commit)
    saved = svc.set_therapist_active(session, th.id, False)
    assert saved.item is th and th.active is False
    assert saved.changed is True and saved.warnings == []
    audit_count = len(session.execute(text("SELECT id FROM audit_log")).all())
    # repeating it is idempotent: no change, no audit entry
    again = svc.set_therapist_active(session, th.id, False)
    assert again.changed is False and again.warnings == []
    assert len(session.execute(text("SELECT id FROM audit_log")).all()) == audit_count
    # activating changes, never warns, even with open assignments
    back = svc.set_therapist_active(session, th.id, True)
    assert back.changed is True and back.warnings == []
    assert th.active is True and asg.get_assignment(session, a).valid_to is None
    assert svc.set_therapist_active(session, th.id, True).changed is False
    # unknown ids; the date is no longer a parameter of the mutation
    with pytest.raises(ReferenceDataError) as missing:
        svc.set_therapist_active(session, 999_999, False)
    assert missing.value.code == "not_found"
    with pytest.raises(TypeError):
        svc.set_therapist_active(session, th.id, False, today=TODAY)
    with pytest.raises(TypeError):
        svc.set_therapy_type_active(session, world.ref.types["speech"].id, False, today=TODAY)


def test_the_service_never_queries_assignments_when_changing_activity(session, world, monkeypatch):
    def boom(*_a, **_k):
        raise AssertionError("the mutation must not compute the warning")

    monkeypatch.setattr(asg, "open_assignment_ids", boom)
    monkeypatch.setattr(asg, "open_assignments_warnings", boom)
    for call in (
        lambda: svc.set_therapist_active(session, world.ref.therapists["speech"].id, False),
        lambda: svc.set_therapy_type_active(session, world.ref.types["speech"].id, False),
    ):
        assert call().changed is True
    session.commit()


def test_the_warning_helper_needs_exactly_one_owner_and_returns_ids_only(session, world):
    for kwargs in ({}, {"therapist_id": 1, "therapy_type_id": 1}):
        with pytest.raises(asg.AssignmentError):
            asg.open_assignments_warnings(session, today=TODAY, **kwargs)
    a = assign(session, world, world.p1, "speech", D(2025, 1, 1))
    got = asg.open_assignments_warnings(
        session, today=TODAY, therapy_type_id=world.ref.types["speech"].id
    )
    assert got == [asg.OpenAssignmentsWarning("open_assignments", (a,))]
    assert (
        asg.open_assignments_warnings(
            session, today=TODAY, therapy_type_id=world.ref.types["occupational"].id
        )
        == []
    )


def test_the_ids_are_those_of_the_current_and_upcoming_statuses(session, world):
    """The query and ``assignment_status`` agree, whatever the history looks like."""
    ref = world.ref
    assign(session, world, world.p1, "speech", D(2025, 1, 1), D(2025, 12, 31))  # ended
    assign(session, world, world.p1, "speech", D(2026, 1, 1))  # current
    assign(session, world, world.p2, "speech", D(2026, 3, 2))  # starts today
    assign(
        session, world, world.p2, "occupational", D(2026, 3, 3), therapist=ref.therapists["speech"]
    )
    gone = assign(
        session, world, world.p1, "physiotherapy", D(2026, 5, 1), therapist=ref.therapists["speech"]
    )
    asg.void(session, gone, NOW, patient_id=world.p1)
    session.commit()
    views = [v for p in (world.p1, world.p2) for v in asg.history_view(session, p, today=TODAY)]
    expected = sorted(v.id for v in views if v.status in ("current", "upcoming"))
    assert (
        asg.open_assignment_ids(session, today=TODAY, therapist_id=ref.therapists["speech"].id)
        == expected
    )
    assert {v.status for v in views} == {"ended", "current", "upcoming", "voided"}


def test_open_assignment_ids_needs_exactly_one_owner(session, world):
    for kwargs in ({}, {"therapist_id": 1, "therapy_type_id": 1}):
        with pytest.raises(asg.AssignmentError) as info:
            asg.open_assignment_ids(session, today=TODAY, **kwargs)
        assert info.value.code == "invalid_value"
    with pytest.raises(asg.AssignmentError):
        asg.open_assignment_ids(session, today=datetime(2026, 3, 2), therapist_id=1)


def test_the_ids_come_from_one_query(session, world):
    for p in (world.p1, world.p2):
        assign(session, world, p, "speech", D(2025, 1, 1))
        assign(
            session,
            world,
            p,
            "occupational",
            D(2025, 1, 1),
            therapist=world.ref.therapists["speech"],
        )
    therapist_id = world.ref.therapists["speech"].id  # read before counting
    seen: list[str] = []

    def record(_c, _cur, statement, *_a):
        if statement.lstrip().upper().startswith("SELECT"):
            seen.append(statement)

    engine = session.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        ids = asg.open_assignment_ids(session, today=TODAY, therapist_id=therapist_id)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert len(ids) == 4 and len(seen) == 1


# ================================================================ API
def create_patient(client, csrf, n=1):
    r = client.post("/api/patients", json=person(n), headers=unsafe_headers(csrf))
    assert r.status_code == 201, r.text
    return r.json()["item"]["id"]


def api_assign(client, csrf, patient, tt, th, valid_from):
    r = client.post(
        f"/api/patients/{patient}/assignments",
        json={"therapy_type_id": tt, "therapist_id": th, "valid_from": valid_from},
        headers=unsafe_headers(csrf),
    )
    assert r.status_code == 201, r.text
    return r.json()["item"]["id"]


def api_assignments(db):
    return db(lambda s: s.execute(text("SELECT * FROM therapist_assignments ORDER BY id")).all())


@pytest.fixture()
def booked(client, logged_in, active_center, db):
    """The application's database with the center's types, therapists and (still active) template;
    one patient with a current speech and an upcoming occupational assignment."""
    patient = create_patient(client, logged_in)
    t = active_center
    speech = api_assign(
        client, logged_in, patient, t.type_ids["speech"], t.therapist_ids["speech"], "2026-01-01"
    )
    occ = api_assign(
        client,
        logged_in,
        patient,
        t.type_ids["occupational"],
        t.therapist_ids["occupational"],
        "2026-09-01",
    )
    return type("Booked", (), {"patient": patient, "speech": speech, "occ": occ, "c": t})()


def deactivate(client, csrf, kind, ident):
    return client.post(f"{kind}/{ident}/deactivate", headers=unsafe_headers(csrf))


def test_the_active_template_refusal_has_priority_over_the_warning(client, logged_in, booked, db):
    before = api_assignments(db)
    for kind, ident in (
        (TH, booked.c.therapist_ids["speech"]),
        (TT, booked.c.type_ids["speech"]),
    ):
        r = deactivate(client, logged_in, kind, ident)
        assert r.status_code == 409 and r.json()["code"] == "in_use_by_active_template"
        assert "warnings" not in r.json()
        assert client.get(f"{kind}/{ident}").json()["item"]["active"] is True
    assert api_assignments(db) == before


def test_a_therapist_deactivation_lists_its_open_assignments(client, logged_in, booked, db):
    db(lambda s: deactivate_template(s, booked.c.template_id))
    before = api_assignments(db)
    r = deactivate(client, logged_in, TH, booked.c.therapist_ids["speech"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"item", "warnings"} and body["item"]["active"] is False
    assert body["warnings"] == [{"code": "open_assignments", "ids": [booked.speech]}]
    assert api_assignments(db) == before  # nothing was closed, voided or moved


def test_a_therapy_type_deactivation_lists_its_open_assignments(client, logged_in, booked, db):
    db(lambda s: deactivate_template(s, booked.c.template_id))
    r = deactivate(client, logged_in, TT, booked.c.type_ids["occupational"])
    assert r.status_code == 200
    assert r.json()["warnings"] == [{"code": "open_assignments", "ids": [booked.occ]}]  # upcoming


def test_without_open_assignments_the_response_is_unchanged(client, logged_in, booked, db):
    db(lambda s: deactivate_template(s, booked.c.template_id))
    r = deactivate(client, logged_in, TH, booked.c.therapist_ids["physiotherapy"])
    assert r.status_code == 200 and r.json()["warnings"] == []
    again = deactivate(client, logged_in, TH, booked.c.therapist_ids["physiotherapy"])
    assert again.status_code == 200 and again.json()["warnings"] == []  # idempotent
    back = client.post(
        f"{TH}/{booked.c.therapist_ids['speech']}/activate", headers=unsafe_headers(logged_in)
    )
    assert back.status_code == 200 and back.json()["warnings"] == []


def test_activation_never_warns_even_with_open_assignments(client, logged_in, booked, db):
    db(lambda s: deactivate_template(s, booked.c.template_id))
    assert deactivate(client, logged_in, TH, booked.c.therapist_ids["speech"]).status_code == 200
    r = client.post(
        f"{TH}/{booked.c.therapist_ids['speech']}/activate", headers=unsafe_headers(logged_in)
    )
    assert r.status_code == 200 and r.json()["warnings"] == []
    assert r.json()["item"]["active"] is True


def test_the_warning_uses_the_athens_business_date(client, clock, logged_in, booked, db):
    """An assignment that ends on 15 Jan stays "open" for the whole Athens day of 15 Jan."""
    db(lambda s: deactivate_template(s, booked.c.template_id))
    ended = client.post(
        f"/api/patients/{booked.patient}/assignments/{booked.speech}/end",
        json={"valid_to": "2026-01-15"},
        headers=unsafe_headers(logged_in),
    )
    assert ended.status_code == 200

    def at(moment):
        clock.now = moment
        r = login(client)
        assert r.status_code == 200
        return r.json()["csrf_token"]

    csrf = at(datetime(2026, 1, 15, 21, 59))  # 23:59 on 15 Jan in Athens (EET)
    r = deactivate(client, csrf, TH, booked.c.therapist_ids["speech"])
    assert r.json()["warnings"] == [{"code": "open_assignments", "ids": [booked.speech]}]
    client.post(f"{TH}/{booked.c.therapist_ids['speech']}/activate", headers=unsafe_headers(csrf))
    csrf = at(datetime(2026, 1, 15, 22, 0))  # 00:00 on 16 Jan in Athens, still 15 Jan in UTC
    r = deactivate(client, csrf, TH, booked.c.therapist_ids["speech"])
    assert r.status_code == 200 and r.json()["warnings"] == []  # ended before today


def test_routes_keep_their_protection_and_query_rejection(client, logged_in, booked):
    ident = booked.c.therapist_ids["speech"]
    assert client.post(f"{TH}/{ident}/deactivate", headers=unsafe_headers()).status_code == 403
    r = client.post(f"{TH}/{ident}/deactivate?x=1", headers=unsafe_headers(logged_in))
    assert r.status_code in (200, 409, 422)  # reference routes never rejected queries: unchanged
    assert deactivate(client, logged_in, TH, 999_999).status_code == 404


def test_no_personal_data_in_responses_audit_or_logs(client, logged_in, booked, db, caplog):
    db(lambda s: deactivate_template(s, booked.c.template_id))
    with caplog.at_level(logging.DEBUG):
        r1 = deactivate(client, logged_in, TH, booked.c.therapist_ids["speech"])
        r2 = deactivate(client, logged_in, TT, booked.c.type_ids["occupational"])
    audit = db(
        lambda s: [
            tuple(row)
            for row in s.execute(text("SELECT action, details FROM audit_log ORDER BY id"))
        ]
    )
    everything = r1.text + r2.text + json.dumps(audit, ensure_ascii=False)
    everything += "\n".join(rec.getMessage() for rec in caplog.records)
    person_data = person()
    for value in (
        person_data["first_name"],
        person_data["last_name"],
        person_data["father_name"],
        person_data["amka"],
    ):
        assert value not in everything
    deactivations = [(a, d) for a, d in audit if a.startswith(("therapist.", "therapy_type."))]
    deactivations = [x for x in deactivations if x[0].endswith(".deactivated")]
    assert [a for a, _ in deactivations] == ["therapist.deactivated", "therapy_type.deactivated"]
    assert all(d is None for _, d in deactivations)  # no details at all


# ================================================================ advisory failure isolation
SECRET = "synthetic-secret /private/path/leak"


def failing(*_a, **_k):
    raise RuntimeError(SECRET)


UNAVAILABLE = [{"code": "advisory_unavailable", "ids": []}]


def actions(db):
    return db(lambda s: [a for (a,) in s.execute(text("SELECT action FROM audit_log ORDER BY id"))])


@pytest.fixture(params=["therapist", "therapy_type"])
def target(request, booked, db):
    """One deactivation target (kind, url prefix, table, id, audit action); no active template."""
    db(lambda s: deactivate_template(s, booked.c.template_id))
    if request.param == "therapist":
        return TH, "therapists", booked.c.therapist_ids["speech"], "therapist.deactivated"
    return TT, "therapy_types", booked.c.type_ids["speech"], "therapy_type.deactivated"


def committed_active(db, table, ident):
    return db(
        lambda s: s.execute(
            text(f"SELECT active FROM {table} WHERE id = :i"), {"i": ident}
        ).scalar()
    )


def test_a_failing_advisory_never_undoes_the_deactivation(
    client, logged_in, booked, db, target, monkeypatch, caplog
):
    kind, table, ident, action = target
    monkeypatch.setattr(asg, "open_assignment_ids", failing)
    with caplog.at_level(logging.DEBUG):
        r = deactivate(client, logged_in, kind, ident)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["item"]["active"] is False and body["warnings"] == UNAVAILABLE
    assert committed_active(db, table, ident) == 0  # committed, seen by another connection
    assert actions(db).count(action) == 1  # and so is its audit entry
    assert "synthetic-secret" not in r.text and "private" not in r.text
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "RuntimeError" in logged  # the exception type only
    assert "synthetic-secret" not in logged and "private" not in logged
    assert person()["amka"] not in r.text + logged


def test_an_advisory_that_cannot_open_its_transaction_is_isolated_too(
    client, logged_in, booked, db, target, monkeypatch
):
    kind, table, ident, action = target
    real = Database.transaction

    def broken(self, read_only=False):
        # authentication also uses it; only the reference router's own call fails
        if sys._getframe(1).f_globals["__name__"] == "app.api.reference":
            raise RuntimeError(SECRET)
        return real(self, read_only)

    monkeypatch.setattr(Database, "transaction", broken)
    r = deactivate(client, logged_in, kind, ident)
    assert r.status_code == 200 and r.json()["warnings"] == UNAVAILABLE
    assert committed_active(db, table, ident) == 0 and actions(db).count(action) == 1
    assert "synthetic-secret" not in r.text


def test_the_advisory_runs_after_the_commit_in_a_fresh_read_only_transaction(
    client, logged_in, booked, db, target, monkeypatch
):
    kind, table, ident, _action = target
    seen = {}
    real = asg.open_assignments_warnings

    def probe(session, **kwargs):
        seen["active_in_another_connection"] = committed_active(db, table, ident)
        seen["query_only"] = session.execute(text("PRAGMA query_only")).scalar()
        seen["session"] = id(session)
        return real(session, **kwargs)

    monkeypatch.setattr(asg, "open_assignments_warnings", probe)
    r = deactivate(client, logged_in, kind, ident)
    assert r.status_code == 200 and r.json()["warnings"][0]["code"] == "open_assignments"
    assert seen["active_in_another_connection"] == 0 and seen["query_only"] == 1


def test_a_write_attempted_by_the_advisory_fails_and_persists_nothing(
    client, logged_in, booked, db, target, monkeypatch
):
    kind, table, ident, action = target

    def writes(session, **_k):
        session.execute(
            text("INSERT INTO audit_log (action, entity, entity_id) VALUES ('x.leak', 'x', 1)")
        )
        return []

    monkeypatch.setattr(asg, "open_assignments_warnings", writes)
    r = deactivate(client, logged_in, kind, ident)
    assert r.status_code == 200 and r.json()["warnings"] == UNAVAILABLE
    done = actions(db)
    assert "x.leak" not in done and action in done and committed_active(db, table, ident) == 0


def test_a_repeated_deactivation_runs_no_advisory(
    client, logged_in, booked, db, target, monkeypatch
):
    kind, table, ident, action = target
    calls = []
    real = asg.open_assignment_ids

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(asg, "open_assignment_ids", counting)
    first = deactivate(client, logged_in, kind, ident)
    assert first.status_code == 200 and calls == [1] and first.json()["warnings"]
    monkeypatch.setattr(asg, "open_assignment_ids", failing)  # would show as a warning if run
    again = deactivate(client, logged_in, kind, ident)
    assert again.status_code == 200 and again.json()["warnings"] == [] and calls == [1]
    assert actions(db).count(action) == 1


def test_an_unknown_id_runs_no_advisory(client, logged_in, booked, monkeypatch):
    monkeypatch.setattr(asg, "open_assignment_ids", failing)
    assert deactivate(client, logged_in, TH, 999_999).status_code == 404
    assert deactivate(client, logged_in, TT, 999_999).status_code == 404


def test_the_active_template_refusal_precedes_mutation_and_advisory(
    client, logged_in, booked, db, monkeypatch
):
    def must_not_run(*_a, **_k):
        raise AssertionError("advisory ran after a refused deactivation")

    monkeypatch.setattr(asg, "open_assignment_ids", must_not_run)
    monkeypatch.setattr(asg, "open_assignments_warnings", must_not_run)
    before = actions(db)
    for kind, table, ident in (
        (TH, "therapists", booked.c.therapist_ids["speech"]),
        (TT, "therapy_types", booked.c.type_ids["speech"]),
    ):
        r = deactivate(client, logged_in, kind, ident)
        assert r.status_code == 409 and r.json()["code"] == "in_use_by_active_template"
        assert committed_active(db, table, ident) == 1
    assert actions(db) == before


def test_activation_runs_no_advisory_and_needs_no_date(client, logged_in, booked, db, monkeypatch):
    db(lambda s: deactivate_template(s, booked.c.template_id))
    ident = booked.c.therapist_ids["speech"]
    assert deactivate(client, logged_in, TH, ident).status_code == 200
    monkeypatch.setattr(asg, "open_assignment_ids", failing)
    monkeypatch.setattr(asg, "open_assignments_warnings", failing)
    r = client.post(f"{TH}/{ident}/activate", headers=unsafe_headers(logged_in))
    assert r.status_code == 200 and r.json()["warnings"] == [] and r.json()["item"]["active"]
    assert committed_active(db, "therapists", ident) == 1
