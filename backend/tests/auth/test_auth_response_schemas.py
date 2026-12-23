"""G0 / FR-02: login and session-status responses are documented in OpenAPI, unchanged at runtime.

The schemas in ``app/schemas/auth.py`` are attached with ``responses=`` only: the routes still
return their hand-built ``JSONResponse`` (which carries the cookie), so FastAPI never serialises
or filters the body through them. These tests pin both halves: the real responses (bodies, status
codes, cookies, headers) are exactly as before *and* validate against the documented models
(which forbid extra fields), and the OpenAPI document describes them. The older behaviour tests
(test_login.py, test_backoff.py, test_sessions.py) are unchanged and still pass.
"""

from __future__ import annotations

from datetime import datetime

from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import TypeAdapter

from app.auth.dependencies import SESSION_COOKIE
from app.schemas.auth import (
    ErrorCode,
    LoginLocked,
    LoginSucceeded,
    SessionAnonymous,
    SessionAuthenticated,
    SessionStatus,
)
from tests.auth.conftest import login

SESSION_STATUS = TypeAdapter(SessionStatus)
WRONG = "not the right password"


def _route(app, path: str) -> APIRoute:
    (route,) = [r.original_route for r in iter_route_contexts(app.routes) if r.path == path]
    assert isinstance(route, APIRoute)
    return route


# ---------------------------------------------------------------- runtime is unchanged
def test_the_auth_routes_have_no_response_model_so_nothing_is_reserialised(app):
    """``responses=`` documents only; a ``response_model`` would make FastAPI filter the body."""
    assert _route(app, "/api/auth/login").response_model is None
    assert _route(app, "/api/auth/session").response_model is None


def test_login_success_body_cookie_and_model(client, admin):
    r = login(client)
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/json"
    body = r.json()
    assert body == {
        "csrf_token": body["csrf_token"],
        "expires_at": "2026-01-15T21:00:00Z",  # START + the 12 h absolute lifetime, seconds, Z
        "idle_timeout_seconds": 1800,
    }
    assert isinstance(body["csrf_token"], str) and body["csrf_token"]
    parsed = LoginSucceeded.model_validate(body)  # extra fields would be refused
    assert parsed.expires_at == datetime.fromisoformat("2026-01-15T21:00:00+00:00")
    cookie = r.headers["set-cookie"].lower()
    assert cookie.startswith(f"{SESSION_COOKIE}=")
    for part in ("httponly", "samesite=strict", "path=/", "max-age=43200"):
        assert part in cookie
    assert "secure" not in cookie  # plain http on loopback, as before


def test_session_authenticated_body_and_model(client, admin):
    csrf = login(client).json()["csrf_token"]
    r = client.get("/api/auth/session")
    assert r.status_code == 200
    assert r.json() == {
        "authenticated": True,
        "csrf_token": csrf,
        "expires_at": "2026-01-15T21:00:00Z",
        "idle_timeout_seconds": 1800,
    }
    assert "set-cookie" not in r.headers  # the status check never re-issues the cookie
    SessionAuthenticated.model_validate(r.json())
    assert isinstance(SESSION_STATUS.validate_python(r.json()), SessionAuthenticated)


def test_session_anonymous_body_and_model(client, admin):
    r = client.get("/api/auth/session")
    assert r.status_code == 200
    assert r.json() == {"authenticated": False}
    assert "set-cookie" not in r.headers  # nothing to clear without a cookie
    SessionAnonymous.model_validate(r.json())
    assert isinstance(SESSION_STATUS.validate_python(r.json()), SessionAnonymous)


def test_session_anonymous_with_a_dead_cookie_still_clears_it(client, admin):
    client.cookies.set(SESSION_COOKIE, "A" * 43)
    r = client.get("/api/auth/session")
    assert (r.status_code, r.json()) == (200, {"authenticated": False})
    assert 'therapy_session=""' in r.headers["set-cookie"]


def test_the_two_session_shapes_never_validate_as_each_other():
    full = {
        "authenticated": True,
        "csrf_token": "x",
        "expires_at": "2026-01-15T21:00:00Z",
        "idle_timeout_seconds": 1800,
    }
    assert isinstance(SESSION_STATUS.validate_python(full), SessionAuthenticated)
    for wrong in ({**full, "authenticated": False}, {"authenticated": True}):
        try:
            SESSION_STATUS.validate_python(wrong)
        except ValueError:
            continue
        raise AssertionError(f"{wrong} must not validate")


def test_login_failure_and_lock_bodies_match_their_documented_models(client, admin):
    r = login(client, password=WRONG)
    assert (r.status_code, r.json()) == (401, {"code": "invalid_credentials"})
    ErrorCode.model_validate(r.json())
    for _ in range(4):
        assert login(client, password=WRONG).status_code == 401
    r = login(client)
    assert r.status_code == 429
    assert r.json() == {"code": "login_locked", "retry_after": 30}
    assert r.headers["retry-after"] == "30"
    LoginLocked.model_validate(r.json())


# ---------------------------------------------------------------- OpenAPI documents it
def _schemas(app) -> tuple[dict, dict]:
    spec = app.openapi()
    return spec["paths"], spec["components"]["schemas"]


def _json_schema(response: dict) -> dict:
    return response["content"]["application/json"]["schema"]


def test_openapi_documents_the_login_responses(app):
    paths, components = _schemas(app)
    responses = paths["/api/auth/login"]["post"]["responses"]
    assert _json_schema(responses["200"]) == {"$ref": "#/components/schemas/LoginSucceeded"}
    assert _json_schema(responses["401"]) == {"$ref": "#/components/schemas/ErrorCode"}
    assert _json_schema(responses["429"]) == {"$ref": "#/components/schemas/LoginLocked"}
    assert responses["429"]["headers"]["Retry-After"]["schema"] == {"type": "integer"}
    ok = components["LoginSucceeded"]
    assert (
        set(ok["properties"])
        == set(ok["required"])
        == {
            "csrf_token",
            "expires_at",
            "idle_timeout_seconds",
        }
    )
    assert ok["additionalProperties"] is False
    assert ok["properties"]["expires_at"]["format"] == "date-time"
    assert ok["properties"]["idle_timeout_seconds"]["type"] == "integer"
    locked = components["LoginLocked"]
    assert locked["properties"]["code"]["const"] == "login_locked"
    assert set(locked["required"]) == {"code", "retry_after"}


def test_openapi_documents_both_session_shapes(app):
    paths, components = _schemas(app)
    schema = _json_schema(paths["/api/auth/session"]["get"]["responses"]["200"])
    assert schema["anyOf"] == [
        {"$ref": "#/components/schemas/SessionAuthenticated"},
        {"$ref": "#/components/schemas/SessionAnonymous"},
    ]
    authenticated = components["SessionAuthenticated"]
    assert authenticated["properties"]["authenticated"]["const"] is True
    assert set(authenticated["required"]) == {
        "authenticated",
        "csrf_token",
        "expires_at",
        "idle_timeout_seconds",
    }
    anonymous = components["SessionAnonymous"]
    assert anonymous["properties"]["authenticated"]["const"] is False
    assert anonymous["required"] == ["authenticated"]
    assert anonymous["additionalProperties"] is False
