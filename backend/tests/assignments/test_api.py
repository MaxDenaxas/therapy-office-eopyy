# ruff: noqa: F811  (imported fixtures are re-used as parameters, the pytest idiom)
"""Assignment API (M5.3, step 5): protection, contracts, status mapping, ownership, advisory
warnings, failure isolation, the read-only file store and privacy. Everything is synthetic; the
business rules themselves are covered by the service tests."""

from __future__ import annotations

import ast
import json
import logging
import sqlite3
import sys
import threading
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.api import assignments as api
from app.api.deps import Database
from app.services import assignments as svc
from app.storage import FileStore
from tests.assignments.test_warnings import Builder
from tests.auth.conftest import (  # noqa: F401
    admin,
    app,
    auth_db_template,
    client,
    clock,
    data_dir,
    db,
    factory,
    logged_in,
    login,
    settings,
    unsafe_headers,
)
from tests.db import factories as f
from tests.local_http import local_client
from tests.patients.amka import synthetic_amka

D = date

# distinctive synthetic personal data that must never appear in any assignment response or log
FIRST, LAST, FATHER = "Ευριπίδης", "Ζαχαρόπουλος", "Θεμιστοκλής"
AMKA = synthetic_amka(31337)
PERSONAL = (FIRST, LAST, FATHER, AMKA)
SECRET = "C:\\secret\\Ευριπίδης-Ζαχαρόπουλος\\leak.docx " + AMKA


def make_patient(client, csrf, amka):
    r = client.post(
        "/api/patients",
        json={"first_name": FIRST, "last_name": LAST, "father_name": FATHER, "amka": amka},
        headers=unsafe_headers(csrf),
    )
    assert r.status_code == 201, r.text
    return r.json()["item"]["id"]


@pytest.fixture()
def w(client, logged_in):
    """Two patients, two therapy types, three therapists, all active; the CSRF token."""
    h = unsafe_headers(logged_in)

    def ref(path, payload):
        r = client.post(path, json=payload, headers=h)
        assert r.status_code == 201, r.text
        return r.json()["item"]["id"]

    ns = SimpleNamespace(
        csrf=logged_in,
        p=make_patient(client, logged_in, AMKA),
        p2=make_patient(client, logged_in, synthetic_amka(2)),
        speech=ref(
            "/api/therapy-types",
            {"code": "speech", "name_el": "Λογοθεραπεία", "template_label": "Λογοθεραπεία:"},
        ),
        psy=ref(
            "/api/therapy-types",
            {"code": "psy", "name_el": "Ψυχοθεραπεία", "template_label": "Ψυχοθεραπεία:"},
        ),
        t1=ref("/api/therapists", {"full_name": "Θεραπεύτρια Α"}),
        t2=ref("/api/therapists", {"full_name": "Θεραπευτής Β"}),
        t3=ref("/api/therapists", {"full_name": "Θεραπεύτρια Γ"}),
    )
    ns.url = f"/api/patients/{ns.p}/assignments"
    return ns


def post(client, w, url, payload=None):
    return client.post(url, json=payload, headers=unsafe_headers(w.csrf))


def create_body(w, tt=None, th=None, valid_from="2026-01-01"):
    return {
        "therapy_type_id": tt or w.speech,
        "therapist_id": th or w.t1,
        "valid_from": valid_from,
    }


def assign(client, w, tt, th, valid_from, patient=None):
    url = f"/api/patients/{patient or w.p}/assignments"
    r = post(client, w, url, create_body(w, tt, th, valid_from))
    assert r.status_code == 201, r.text
    return r.json()


def audit(db):
    rows = db(
        lambda s: s.execute(
            text(
                "SELECT action, entity, entity_id, details FROM audit_log "
                "WHERE entity = 'therapist_assignments' ORDER BY id"
            )
        ).all()
    )
    return [(a, e, i, json.loads(d) if d else None) for a, e, i, d in rows]


def assignment_rows(db):
    return db(lambda s: s.execute(text("SELECT * FROM therapist_assignments ORDER BY id")).all())


def at(client, clock, w, moment):
    """Move the injected clock and log in again (the session would otherwise be idle too long);
    ``w.csrf`` follows the new session."""
    clock.now = moment
    r = login(client)
    assert r.status_code == 200, r.text
    w.csrf = r.json()["csrf_token"]


def codes(out):
    return [x["code"] for x in out["warnings"]]


# ---------------------------------------------------------------- protection
def test_every_route_needs_a_session(client, admin):
    for method, url in [
        ("GET", "/api/patients/1/assignments"),
        ("POST", "/api/patients/1/assignments"),
        ("POST", "/api/patients/1/assignments/1/end"),
        ("POST", "/api/patients/1/assignments/1/void"),
    ]:
        r = client.request(method, url, headers=unsafe_headers())
        assert r.status_code == 401, (method, url)
        assert r.json() == {"code": "not_authenticated"}


def test_unsafe_routes_need_the_csrf_token_and_origin(client, db, w):
    unsafe = [
        (w.url, create_body(w)),
        (f"{w.url}/1/end", {"valid_to": "2026-01-01"}),
        (f"{w.url}/1/void", {}),
    ]
    for url, payload in unsafe:
        no_csrf = client.post(url, json=payload, headers=unsafe_headers())
        assert no_csrf.status_code == 403 and no_csrf.json() == {"code": "csrf_failed"}
        no_origin = client.post(url, json=payload, headers={"X-CSRF-Token": w.csrf})
        assert no_origin.status_code == 403
    assert assignment_rows(db) == []


def test_there_is_no_patch_put_or_delete(client, w):
    row = assign(client, w, w.speech, w.t1, "2026-01-01")["item"]
    for url in (w.url, f"{w.url}/{row['id']}/end", f"{w.url}/{row['id']}/void"):
        for method in ("PATCH", "DELETE", "PUT"):
            r = client.request(method, url, json={}, headers=unsafe_headers(w.csrf))
            assert r.status_code == 405, (method, url)
    for method in ("PATCH", "DELETE", "PUT", "GET"):  # an assignment has no URL of its own
        r = client.request(method, f"{w.url}/{row['id']}", headers=unsafe_headers(w.csrf))
        assert r.status_code in (404, 405), method
    assert len(client.get(w.url).json()["items"]) == 1


def test_no_query_parameters_are_accepted(client, w):
    row = assign(client, w, w.speech, w.t1, "2026-01-01")["item"]
    calls = [
        ("GET", f"{w.url}?x=1", None),
        ("POST", f"{w.url}?x=1", create_body(w, w.psy)),
        ("POST", f"{w.url}/{row['id']}/end?x=1", {"valid_to": "2026-01-10"}),
        ("POST", f"{w.url}/{row['id']}/void?x=1", {}),
    ]
    for method, url, payload in calls:
        r = client.request(method, url, json=payload, headers=unsafe_headers(w.csrf))
        assert r.status_code == 422 and r.json() == {"code": "unknown_query_parameter"}
    assert len(client.get(w.url).json()["items"]) == 1  # nothing was changed


# ---------------------------------------------------------------- GET history and status
def test_history_is_empty_for_a_patient_without_assignments(client, w):
    assert client.get(w.url).json() == {"items": []}


def test_history_of_an_unknown_patient_is_404_and_ids_are_bounded(client, w):
    r = client.get("/api/patients/999999/assignments")
    assert r.status_code == 404 and r.json()["code"] == "not_found"
    assert client.get("/api/patients/0/assignments").status_code == 422
    assert client.get(f"/api/patients/{2**63}/assignments").status_code == 422


def test_history_shape_names_and_no_patient_data(client, w):
    assign(client, w, w.speech, w.t1, "2025-10-01")
    r = client.get(w.url)
    assert r.status_code == 200
    (item,) = r.json()["items"]
    assert set(item) == {
        "id",
        "patient_id",
        "therapy_type_id",
        "therapy_type_name",
        "therapist_id",
        "therapist_name",
        "valid_from",
        "valid_to",
        "voided_at",
        "status",
        "created_at",
    }
    assert (item["therapy_type_name"], item["therapist_name"]) == ("Λογοθεραπεία", "Θεραπεύτρια Α")
    assert (item["valid_from"], item["valid_to"], item["voided_at"], item["status"]) == (
        "2025-10-01",
        None,
        None,
        "current",
    )
    assert not any(value in r.text for value in PERSONAL)


def test_history_statuses_follow_the_athens_business_date(client, clock, w):
    assign(client, w, w.speech, w.t1, "2025-10-01")
    assign(client, w, w.speech, w.t2, "2026-01-20")  # t1 is closed on 19 Jan
    voided = assign(client, w, w.psy, w.t3, "2026-03-01")["item"]
    assert post(client, w, f"{w.url}/{voided['id']}/void").status_code == 200

    def statuses():
        return {
            (i["therapist_id"], i["therapy_type_id"]): i["status"]
            for i in client.get(w.url).json()["items"]
        }

    # 15 Jan 2026: t1 current (ends 19 Jan), t2 upcoming, the voided one voided
    assert statuses() == {
        (w.t1, w.speech): "current",
        (w.t2, w.speech): "upcoming",
        (w.t3, w.psy): "voided",
    }
    at(client, clock, w, datetime(2026, 1, 19, 21, 59))  # 23:59 on 19 Jan in Athens (EET)
    assert statuses()[(w.t1, w.speech)] == "current"
    at(client, clock, w, datetime(2026, 1, 19, 22, 0))  # 00:00 on 20 Jan in Athens, 19 Jan in UTC
    assert statuses()[(w.t1, w.speech)] == "ended"
    assert statuses()[(w.t2, w.speech)] == "current"
    assert statuses()[(w.t3, w.psy)] == "voided"  # voided wins whatever the date


def test_history_of_one_patient_never_shows_another(client, w):
    assign(client, w, w.speech, w.t1, "2025-10-01")
    other = assign(client, w, w.speech, w.t2, "2025-10-01", patient=w.p2)["item"]
    ids = [i["id"] for i in client.get(w.url).json()["items"]]
    assert other["id"] not in ids and len(ids) == 1


# ---------------------------------------------------------------- create
def test_assign_creates_the_assignment_and_audits_ids_only(client, db, w):
    out = assign(client, w, w.speech, w.t1, "2025-10-01")
    assert set(out) == {"item", "closed", "warnings"} and out["closed"] is None
    item = out["item"]
    assert (item["patient_id"], item["therapy_type_id"], item["therapist_id"]) == (
        w.p,
        w.speech,
        w.t1,
    )
    assert item["status"] == "current" and item["voided_at"] is None
    assert audit(db) == [
        (
            "assignment.created",
            "therapist_assignments",
            item["id"],
            {"patient_id": w.p, "therapy_type_id": w.speech, "therapist_id": w.t1},
        )
    ]


def test_reassign_returns_the_closed_assignment(client, db, w):
    first = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]
    out = assign(client, w, w.speech, w.t2, "2026-01-01")
    assert out["closed"]["id"] == first["id"]
    assert (out["closed"]["valid_to"], out["closed"]["status"]) == ("2025-12-31", "ended")
    assert out["item"]["status"] == "current"
    trail = audit(db)
    assert trail[-2][0] == "assignment.ended"
    assert trail[-2][3] == {
        "patient_id": w.p,
        "therapy_type_id": w.speech,
        "reason": "reassigned",
    }
    assert trail[-1][0] == "assignment.created"


@pytest.mark.parametrize(
    "payload",
    [
        {"therapy_type_id": 1, "therapist_id": 1},  # missing date
        {"therapist_id": 1, "valid_from": "2026-01-01"},  # missing therapy type
        {"therapy_type_id": "1", "therapist_id": 1, "valid_from": "2026-01-01"},
        {"therapy_type_id": 1.0, "therapist_id": 1, "valid_from": "2026-01-01"},
        {"therapy_type_id": True, "therapist_id": 1, "valid_from": "2026-01-01"},
        {"therapy_type_id": None, "therapist_id": 1, "valid_from": "2026-01-01"},
        {"therapy_type_id": 0, "therapist_id": 1, "valid_from": "2026-01-01"},
        {"therapy_type_id": 2**63, "therapist_id": 1, "valid_from": "2026-01-01"},
        {"therapy_type_id": 1, "therapist_id": -4, "valid_from": "2026-01-01"},
        {"therapy_type_id": 1, "therapist_id": 1, "valid_from": "2026-01-01T00:00:00"},
        {"therapy_type_id": 1, "therapist_id": 1, "valid_from": 20260101},
        {"therapy_type_id": 1, "therapist_id": 1, "valid_from": "01/01/2026"},
        {"therapy_type_id": 1, "therapist_id": 1, "valid_from": "2026-02-30"},
        {"therapy_type_id": 1, "therapist_id": 1, "valid_from": None},
    ],
)
def test_invalid_create_payloads_are_422_and_change_nothing(client, db, w, payload):
    r = post(client, w, w.url, payload)
    assert r.status_code == 422 and r.json()["code"] == "validation_error"
    assert assignment_rows(db) == [] and audit(db) == []


def test_create_needs_a_json_object(client, w):
    headers = {**unsafe_headers(w.csrf), "Content-Type": "application/json"}
    for raw in ("[]", "null", '"x"', "7", "{"):
        assert client.post(w.url, content=raw, headers=headers).status_code == 422
    plain = {**unsafe_headers(w.csrf), "Content-Type": "text/plain"}
    assert client.post(w.url, content="x=1", headers=plain).status_code == 415


@pytest.mark.parametrize("key", [AMKA, "Ξανθίππη Δοκιμαστοπούλου", "therapist"])
def test_unknown_fields_are_refused_without_being_echoed(client, db, w, key):
    for url, body in (
        (w.url, {**create_body(w), key: 1}),
        (f"{w.url}/1/end", {"valid_to": "2026-01-01", key: 1}),
        (f"{w.url}/1/void", {key: 1}),
    ):
        r = post(client, w, url, body)
        assert r.status_code == 422, r.text
        assert key not in r.text and r.json()["code"] == "validation_error"
    assert assignment_rows(db) == []


@pytest.mark.parametrize("bad_date", ["1999-12-31", "2101-01-01", "9999-12-31"])
def test_dates_outside_the_supported_range_are_invalid_value(client, db, w, bad_date):
    r = post(client, w, w.url, create_body(w, valid_from=bad_date))
    assert (r.status_code, r.json()["code"]) == (422, "invalid_value")
    assert assignment_rows(db) == []


@pytest.mark.parametrize("edge", ["2000-01-01", "2100-12-31"])
def test_the_supported_range_edges_are_accepted(client, w, edge):
    assert assign(client, w, w.speech, w.t1, edge)["item"]["valid_from"] == edge


def test_status_mapping_of_service_errors(client, db, w):
    first = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]

    def create(patient=None, tt=None, th=None, valid_from="2026-02-01"):
        url = f"/api/patients/{patient or w.p}/assignments"
        return post(client, w, url, create_body(w, tt, th, valid_from))

    for r in (create(patient=999_999), create(tt=999_999), create(th=999_999)):
        assert r.status_code == 404 and r.json()["code"] == "not_found"
    r = create()  # the same therapist again
    assert (r.status_code, r.json()["code"]) == (409, "already_assigned")
    assert r.json()["assignment_id"] == first["id"]
    r = create(th=w.t2, valid_from="2025-10-01")  # not after the current start
    assert (r.status_code, r.json()["code"]) == (409, "overlapping_assignment")
    assert r.json()["assignment_ids"] == [first["id"]]
    for path, ident, code, kwarg in (
        ("therapists", w.t3, "inactive_therapist", "th"),
        ("therapy-types", w.psy, "inactive_therapy_type", "tt"),
    ):
        assert post(client, w, f"/api/{path}/{ident}/deactivate").status_code == 200
        r = create(**{kwarg: ident})
        assert (r.status_code, r.json()["code"]) == (409, code)
    assert post(client, w, f"/api/patients/{w.p2}/deactivate").status_code == 200
    r = create(patient=w.p2)
    assert (r.status_code, r.json()["code"]) == (409, "inactive_patient")
    for r in (create(), create(patient=999_999)):  # code, fixed message and ids only
        assert set(r.json()) <= {"code", "message", "assignment_id", "assignment_ids"}
    assert len(assignment_rows(db)) == 1


def service_error_codes() -> set[str]:
    """Every code ``app/services/assignments.py`` can raise, read from its source: the string
    literals given to ``AssignmentError(...)``, the codes of ``_INTEGRITY_MESSAGES`` and the
    ``inactive_<what>`` codes of ``_require_active``. A code added to the service without
    being classified in the API makes the test below fail."""
    tree = ast.parse(Path(svc.__file__).read_text(encoding="utf-8"))
    codes: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = getattr(node.func, "id", None)
            if name == "AssignmentError" and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    codes.add(first.value)
            if name == "_require_active" and isinstance(node.args[-1], ast.Constant):
                codes.add(f"inactive_{node.args[-1].value}")
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", None) == "_INTEGRITY_MESSAGES" for t in node.targets
        ):
            codes |= {elt.elts[1].value for elt in node.value.elts}
    return codes


def test_every_service_error_code_has_exactly_one_intended_status():
    raised = service_error_codes()
    assert raised == {
        "not_found",
        "invalid_value",
        "inactive_patient",
        "inactive_therapy_type",
        "inactive_therapist",
        "already_assigned",
        "overlapping_assignment",
        "not_open",
        "voided",
        "already_voided",
        "assignment_in_use",
        "constraint_violation",
    }  # a new service code must be classified here and in app.api.assignments first
    classes = {404: {"not_found"}, 422: {"invalid_value"}, 409: set(api.CONFLICT_CODES)}
    for code in raised:
        owners = [status for status, members in classes.items() if code in members]
        assert len(owners) == 1, code  # one mapping each, none unmapped, none twice
        mapped = api._http(svc.AssignmentError(code, "fixed message", period_ids=[1]))
        assert mapped.status_code == owners[0], code
        assert mapped.detail == {"code": code, "message": "fixed message", "period_ids": [1]}
    assert set().union(*classes.values()) == raised  # no stale code in the sets


def test_an_unrecognised_code_is_not_turned_into_a_client_error():
    unknown = svc.AssignmentError("brand_new_code", "fixed message")
    with pytest.raises(svc.AssignmentError) as raised:
        api._http(unknown)
    assert raised.value is unknown  # the original exception, unchanged


@pytest.mark.parametrize("operation", ["assign", "end", "void"])
def test_an_unrecognised_code_is_a_generic_500_and_changes_nothing(
    client, db, w, monkeypatch, caplog, operation
):
    row = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]
    before, trail = assignment_rows(db), audit(db)

    def defect(*_a, **_k):
        raise svc.AssignmentError("brand_new_code", "secret detail " + AMKA)

    monkeypatch.setattr(svc, {"assign": "assign", "end": "end", "void": "void"}[operation], defect)
    urls = {
        "assign": (w.url, create_body(w, tt=w.psy)),
        "end": (f"{w.url}/{row['id']}/end", {"valid_to": "2026-01-10"}),
        "void": (f"{w.url}/{row['id']}/void", {}),
    }
    url, payload = urls[operation]
    with caplog.at_level(logging.DEBUG):
        r = post(client, w, url, payload)
    assert r.status_code == 500
    assert set(r.json()) == {"code", "request_id"} and r.json()["code"] == "internal_error"
    assert "brand_new_code" not in r.text and "secret" not in r.text and AMKA not in r.text
    assert assignment_rows(db) == before and audit(db) == trail
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "AssignmentError" in logged and "secret" not in logged and AMKA not in logged


# ---------------------------------------------------------------- end
def test_end_closes_the_assignment(client, db, w):
    row = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]
    r = post(client, w, f"{w.url}/{row['id']}/end", {"valid_to": "2026-01-10"})
    assert r.status_code == 200, r.text
    assert set(r.json()) == {"item", "warnings"}
    assert (r.json()["item"]["valid_to"], r.json()["item"]["status"]) == ("2026-01-10", "ended")
    assert audit(db)[-1] == (
        "assignment.ended",
        "therapist_assignments",
        row["id"],
        {"patient_id": w.p, "therapy_type_id": w.speech, "reason": "ended"},
    )


def test_end_errors(client, w):
    row = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]
    url = f"{w.url}/{row['id']}/end"
    r = post(client, w, url, {"valid_to": "2025-09-30"})  # before the start
    assert (r.status_code, r.json()["code"]) == (422, "invalid_value")
    assert post(client, w, url, {"valid_to": "2101-01-01"}).status_code == 422
    for bad in ({}, {"valid_to": None}, {"valid_to": "2026-01-01T00:00:00"}, {"valid_to": 5}):
        assert post(client, w, url, bad).status_code == 422
    assert post(client, w, url, {"valid_to": "2026-01-10"}).status_code == 200
    r = post(client, w, url, {"valid_to": "2026-01-11"})
    assert (r.status_code, r.json()["code"]) == (409, "not_open")
    other = assign(client, w, w.psy, w.t1, "2026-02-01")["item"]
    assert post(client, w, f"{w.url}/{other['id']}/void").status_code == 200
    r = post(client, w, f"{w.url}/{other['id']}/end", {"valid_to": "2026-02-02"})
    assert (r.status_code, r.json()["code"]) == (409, "voided")


def test_end_works_for_a_deactivated_patient(client, w):
    row = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]
    assert post(client, w, f"/api/patients/{w.p}/deactivate").status_code == 200
    r = post(client, w, f"{w.url}/{row['id']}/end", {"valid_to": "2026-01-10"})
    assert r.status_code == 200


# ---------------------------------------------------------------- void
def test_void_marks_the_assignment_and_stamps_the_clock(client, clock, db, w):
    row = assign(client, w, w.speech, w.t1, "2026-03-01")["item"]
    clock.now = datetime(2026, 1, 15, 9, 20, 15)  # within the session's idle limit
    r = post(client, w, f"{w.url}/{row['id']}/void")  # no body at all
    assert r.status_code == 200, r.text
    assert r.json()["item"]["voided_at"].startswith("2026-01-15T09:20:15")
    assert r.json()["item"]["status"] == "voided"
    again = post(client, w, f"{w.url}/{row['id']}/void", {})
    assert (again.status_code, again.json()["code"]) == (409, "already_voided")
    assert audit(db)[-1] == (
        "assignment.voided",
        "therapist_assignments",
        row["id"],
        {"patient_id": w.p, "therapy_type_id": w.speech},
    )


def test_void_accepts_an_empty_object_and_refuses_anything_else(client, w):
    a = assign(client, w, w.speech, w.t1, "2026-03-01")["item"]
    assert post(client, w, f"{w.url}/{a['id']}/void", {"x": 1}).status_code == 422
    assert post(client, w, f"{w.url}/{a['id']}/void", [1]).status_code == 422
    assert post(client, w, f"{w.url}/{a['id']}/void", {}).status_code == 200


def make_periods(db, w, windows, issued=()):
    """Document periods of patient ``w.p`` for speech therapy (stored therapist ``w.t1``)."""

    def build(s):
        tv = f.version(s, f.template(s, "Πρότυπο", "1:1"))
        b = Builder(s, None, tv)
        return [
            b.period(w.p, w.speech, w.t1, win, status="issued" if i in issued else "draft")
            for i, win in enumerate(windows)
        ]

    return db(build)


def test_void_is_refused_while_a_period_uses_the_assignment(client, db, w):
    row = assign(client, w, w.speech, w.t1, "2025-01-01")["item"]
    (period_id,) = make_periods(db, w, [(D(2025, 10, 16), D(2025, 11, 15))])
    r = post(client, w, f"{w.url}/{row['id']}/void")
    assert (r.status_code, r.json()["code"]) == (409, "assignment_in_use")
    assert r.json()["period_ids"] == [period_id]
    assert client.get(w.url).json()["items"][0]["voided_at"] is None


# ---------------------------------------------------------------- ownership
def test_another_patients_assignment_is_404_and_nothing_changes(client, db, w):
    mine = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]
    theirs = assign(client, w, w.speech, w.t2, "2025-10-01", patient=w.p2)["item"]
    before, trail = assignment_rows(db), audit(db)
    for suffix, payload in (("end", {"valid_to": "2026-01-10"}), ("void", None)):
        for url in (
            f"{w.url}/{theirs['id']}/{suffix}",  # p's URL, p2's assignment
            f"/api/patients/{w.p2}/assignments/{mine['id']}/{suffix}",
            f"{w.url}/999999/{suffix}",  # no such assignment
            f"/api/patients/999999/assignments/{mine['id']}/{suffix}",  # no such patient
        ):
            r = post(client, w, url, payload)
            assert r.status_code == 404 and r.json()["code"] == "not_found", url
            assert set(r.json()) == {"code", "message"}
    assert assignment_rows(db) == before and audit(db) == trail


def test_the_path_ids_are_bounded(client, w):
    for url in (f"{w.url}/0/end", f"{w.url}/{2**63}/end", f"{w.url}/x/end"):
        assert post(client, w, url, {"valid_to": "2026-01-01"}).status_code == 422


# ---------------------------------------------------------------- advisory warnings
def test_assign_reports_the_template_check_for_the_effective_date(client, w):
    out = assign(client, w, w.speech, w.t1, "2025-10-01")  # backdated: its own date, not today
    (warning,) = out["warnings"]
    assert warning == {
        "code": "template_no_match",
        "ids": [],
        "issued_ids": [],
        "on": "2025-10-01",
        "reason": None,
    }


def test_end_and_void_report_their_own_dates(client, w):
    row = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]
    ended = post(client, w, f"{w.url}/{row['id']}/end", {"valid_to": "2026-01-10"}).json()
    assert [(x["code"], x["on"]) for x in ended["warnings"]] == [
        ("template_no_assignments", "2026-01-11")
    ]
    other = assign(client, w, w.psy, w.t2, "2026-06-01")["item"]
    voided = post(client, w, f"{w.url}/{other['id']}/void").json()
    assert [(x["code"], x["on"]) for x in voided["warnings"]] == [
        ("template_no_assignments", "2026-06-01")
    ]


def test_end_on_the_last_supported_date_has_no_template_check(client, w):
    row = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]
    out = post(client, w, f"{w.url}/{row['id']}/end", {"valid_to": "2100-12-31"}).json()
    assert out["warnings"] == []


def test_period_warnings_list_affected_periods_and_the_issued_subset(client, db, w):
    ids = make_periods(
        db,
        w,
        [(D(2025, 10, 16), D(2025, 11, 15)), (D(2025, 11, 16), D(2025, 12, 15))],
        issued={0},
    )
    out = assign(client, w, w.speech, w.t2, "2025-01-01")  # t2 covers both; stored is t1
    differs = next(x for x in out["warnings"] if x["code"] == "period_therapist_differs")
    assert differs["ids"] == ids and differs["issued_ids"] == [ids[0]]
    assert differs["on"] is None and differs["reason"] is None
    assert len(db(lambda s: s.execute(text("SELECT * FROM period_therapies")).all())) == 2


def test_a_reassignment_inside_a_period_reports_the_crossing(client, db, w):
    (pid,) = make_periods(db, w, [(D(2025, 10, 16), D(2025, 11, 15))])
    assign(client, w, w.speech, w.t1, "2025-01-01")
    out = assign(client, w, w.speech, w.t2, "2025-11-01")
    crossing = next(x for x in out["warnings"] if x["code"] == "period_crosses_assignment_change")
    assert crossing["ids"] == [pid]


def test_the_advisory_runs_after_the_commit_in_a_read_only_transaction(client, db, w, monkeypatch):
    seen = {}
    real = svc.warnings_for_assign

    def probe(session, *args, **kwargs):
        seen["rows_in_another_connection"] = len(assignment_rows(db))
        seen["query_only"] = session.execute(text("PRAGMA query_only")).scalar()
        return real(session, *args, **kwargs)

    monkeypatch.setattr(svc, "warnings_for_assign", probe)
    assign(client, w, w.speech, w.t1, "2025-10-01")
    assert seen == {"rows_in_another_connection": 1, "query_only": 1}


# ---------------------------------------------------------------- advisory failure isolation
def failing(*_a, **_k):
    raise RuntimeError(SECRET)


def unavailable(out):
    return out["warnings"] == [
        {"code": "advisory_unavailable", "ids": [], "issued_ids": [], "on": None, "reason": None}
    ]


def test_a_failing_advisory_never_undoes_or_misreports_an_assignment(
    client, db, w, monkeypatch, caplog
):
    monkeypatch.setattr(svc, "warnings_for_assign", failing)
    with caplog.at_level(logging.DEBUG):
        r = post(client, w, w.url, create_body(w, valid_from="2025-10-01"))
    assert r.status_code == 201, r.text
    assert unavailable(r.json())
    assert "secret" not in r.text and "leak" not in r.text and AMKA not in r.text
    (row,) = assignment_rows(db)  # committed
    assert r.json()["item"]["id"] == row.id
    assert [a for a, *_ in audit(db)] == ["assignment.created"]
    assert client.get(w.url).json()["items"][0]["id"] == row.id
    logged = "\n".join(rec.getMessage() for rec in caplog.records)
    assert "RuntimeError" in logged  # the exception type only
    assert "secret" not in logged and "leak" not in logged and AMKA not in logged


def test_a_failing_advisory_after_end_and_void(client, db, w, monkeypatch):
    a = assign(client, w, w.speech, w.t1, "2025-10-01")["item"]
    b = assign(client, w, w.psy, w.t1, "2026-06-01")["item"]
    monkeypatch.setattr(svc, "warnings_for_end", failing)
    monkeypatch.setattr(svc, "warnings_for_void", failing)
    ended = post(client, w, f"{w.url}/{a['id']}/end", {"valid_to": "2026-01-10"})
    voided = post(client, w, f"{w.url}/{b['id']}/void")
    assert ended.status_code == voided.status_code == 200
    assert unavailable(ended.json()) and unavailable(voided.json())
    assert "secret" not in ended.text + voided.text
    rows = {r.id: r for r in assignment_rows(db)}
    assert str(rows[a["id"]].valid_to) == "2026-01-10" and rows[b["id"]].voided_at is not None
    assert [x[0] for x in audit(db)][-2:] == ["assignment.ended", "assignment.voided"]


def test_an_advisory_that_cannot_open_its_transaction_is_isolated_too(client, db, w, monkeypatch):
    real = Database.transaction

    def broken(self, read_only=False):
        # authentication also uses it; only the assignment router's own call fails
        if sys._getframe(1).f_globals["__name__"] == "app.api.assignments":
            raise RuntimeError(SECRET)
        return real(self, read_only)

    monkeypatch.setattr(Database, "transaction", broken)
    r = post(client, w, w.url, create_body(w, valid_from="2025-10-01"))
    assert r.status_code == 201 and unavailable(r.json())
    assert len(assignment_rows(db)) == 1


def test_a_write_attempted_by_advisory_code_fails_and_persists_nothing(client, db, w, monkeypatch):
    def writes(session, *_a, **_k):
        session.execute(
            text("INSERT INTO audit_log (action, entity, entity_id) VALUES ('x.leak', 'x', 1)")
        )
        return svc.AssignmentWarnings((), None)

    monkeypatch.setattr(svc, "warnings_for_assign", writes)
    r = post(client, w, w.url, create_body(w, valid_from="2025-10-01"))
    assert r.status_code == 201 and unavailable(r.json())
    actions = db(lambda s: [a for (a,) in s.execute(text("SELECT action FROM audit_log"))])
    assert "x.leak" not in actions and "assignment.created" in actions


def test_a_refused_change_runs_no_advisory_at_all(client, w, monkeypatch):
    def must_not_run(*_a, **_k):
        raise AssertionError("advisory ran after a refused change")

    for name in ("warnings_for_assign", "warnings_for_end", "warnings_for_void"):
        monkeypatch.setattr(svc, name, must_not_run)
    assert post(client, w, f"{w.url}/999999/end", {"valid_to": "2026-01-01"}).status_code == 404
    assert post(client, w, f"{w.url}/999999/void").status_code == 404
    assert post(client, w, w.url, create_body(w, tt=999)).status_code == 404


# ---------------------------------------------------------------- read-only file store
def test_the_advisory_gets_a_read_only_store_and_creates_no_folders(
    client, w, data_dir, monkeypatch
):
    seen = []
    real = svc.warnings_for_assign

    def spy(session, *args, store=None, **kwargs):
        seen.append((store.read_only, str(store.root)))
        return real(session, *args, store=store, **kwargs)

    monkeypatch.setattr(svc, "warnings_for_assign", spy)
    out = assign(client, w, w.speech, w.t1, "2025-10-01")
    assert seen == [(True, str(data_dir.resolve()))]
    assert codes(out) == ["template_no_match"]
    for folder in ("templates", "documents", "previews"):
        assert not (data_dir / folder).exists()


def test_the_writable_file_store_is_never_built(client, w, monkeypatch):
    def refuse(self, *_a, **_k):
        raise AssertionError("the writable FileStore must never be built")

    monkeypatch.setattr(FileStore, "__init__", refuse)
    assert codes(assign(client, w, w.speech, w.t1, "2025-10-01")) == ["template_no_match"]


# ---------------------------------------------------------------- privacy
def test_no_response_audit_entry_or_log_line_holds_personal_data(
    client, db, w, caplog, monkeypatch
):
    texts = []
    with caplog.at_level(logging.DEBUG):
        a = assign(client, w, w.speech, w.t1, "2025-10-01")
        b = assign(client, w, w.speech, w.t2, "2026-01-01")
        c = assign(client, w, w.psy, w.t3, "2026-06-01")
        texts += [json.dumps(a), json.dumps(b), json.dumps(c), client.get(w.url).text]
        texts.append(
            post(client, w, f"{w.url}/{b['item']['id']}/end", {"valid_to": "2026-02-01"}).text
        )
        texts.append(post(client, w, f"{w.url}/{c['item']['id']}/void").text)
        # errors too
        texts.append(
            post(client, w, f"{w.url}/{a['item']['id']}/end", {"valid_to": "2025-01-01"}).text
        )
        texts.append(
            post(client, w, f"/api/patients/{w.p2}/assignments/{a['item']['id']}/void").text
        )
        texts.append(post(client, w, w.url, {"therapy_type_id": 1, AMKA: 1}).text)
        # and an advisory failure carrying personal data in its message
        monkeypatch.setattr(svc, "warnings_for_assign", failing)
        texts.append(json.dumps(assign(client, w, w.speech, w.t1, "2027-06-01")))
    everything = "\n".join(texts + [json.dumps(audit(db), ensure_ascii=False)])
    everything += "\n".join(rec.getMessage() for rec in caplog.records)
    for value in PERSONAL:
        assert value not in everything


# ---------------------------------------------------------------- concurrency
def test_two_simultaneous_assignments_of_one_therapy_give_one_winner(app, client, w):
    """Both requests start together; the write lock serialises them. One creates the open-ended
    assignment, the other is refused with a 409 (never a 500), and the one-open rule holds."""
    cookies = dict(client.cookies)
    barrier = threading.Barrier(2)
    results = []

    def run(therapist):
        with local_client(app) as c:
            c.cookies.update(cookies)
            barrier.wait()
            r = c.post(
                w.url,
                json=create_body(w, th=therapist, valid_from="2025-10-01"),
                headers=unsafe_headers(w.csrf),
            )
            results.append((r.status_code, r.json().get("code")))

    threads = [threading.Thread(target=run, args=(t,)) for t in (w.t1, w.t2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(status for status, _ in results) == [201, 409], results
    refused = next(code for status, code in results if status == 409)
    assert refused in {"already_assigned", "overlapping_assignment"}
    items = client.get(w.url).json()["items"]
    assert len(items) == 1 and items[0]["valid_to"] is None


def test_history_answers_while_another_connection_holds_the_write_lock(client, w, data_dir):
    assign(client, w, w.speech, w.t1, "2025-10-01")
    con = sqlite3.connect(data_dir / "therapy.db", isolation_level=None)
    try:
        con.execute("BEGIN IMMEDIATE")
        r = client.get(w.url)
        assert r.status_code == 200 and len(r.json()["items"]) == 1
    finally:
        con.execute("ROLLBACK")
        con.close()
