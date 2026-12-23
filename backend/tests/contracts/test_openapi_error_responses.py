"""G0: the error responses of the OpenAPI contract are accurate (documentation only).

Three layers:

* **422 is the application's body**, not FastAPI's default ``HTTPValidationError``: the snapshot
  has no ``detail``-style schema, and the documented models validate the real bodies.
* **Per operation, exactly the statuses it can return**, derived independently from the catalogue
  (``contracts/codes.md``): nothing missing, nothing blanket-added, and each status names the
  codes the catalogue gives that operation.
* **The documented models match the real responses** (``extra="forbid"`` makes an invented or
  missing field fail), and runtime behaviour is untouched: no route has a response model for its
  errors, and the OpenAPI document cannot change a status or body.
"""

from __future__ import annotations

import json
import re

import pytest
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.main import create_app
from app.schemas.auth import (
    ErrorCode,
    LoginLocked,
    LoginSucceeded,
    SessionAnonymous,
    SessionAuthenticated,
)
from app.schemas.errors import ApiValidationError, InternalError, ServiceError
from scripts.openapi_contract import REPO_ROOT
from tests.auth.conftest import PASSWORD, USERNAME, unsafe_headers
from tests.contracts.test_codes_catalogue import BEGIN, END
from tests.local_http import local_client
from tests.patients.amka import synthetic_amka

SNAPSHOT = REPO_ROOT / "contracts" / "openapi.json"
CODES_MD = REPO_ROOT / "contracts" / "codes.md"
PUBLIC = {("GET", "/api/health"), ("POST", "/api/auth/login"), ("GET", "/api/auth/session")}
HEALTH = ("GET", "/api/health")
ERROR_MODELS = {"ApiValidationError", "ErrorCode", "InternalError", "ServiceError", "LoginLocked"}
SAFE_METHODS = ("GET", "HEAD")
# models attached only through ``responses=``: documentation, never a runtime response model
DOCUMENTATION_ONLY = {
    ApiValidationError,
    ErrorCode,
    InternalError,
    LoginLocked,
    LoginSucceeded,
    ServiceError,
    SessionAnonymous,
    SessionAuthenticated,
}


@pytest.fixture(scope="module")
def spec() -> dict:
    return json.loads(SNAPSHOT.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def catalogue() -> dict:
    lines = CODES_MD.read_text(encoding="utf-8").replace("\r\n", "\n").split("\n")
    block = "\n".join(lines[lines.index(BEGIN) + 1 : lines.index(END)]).strip()
    return json.loads(block.removeprefix("```json").removesuffix("```"))


def operations(spec: dict) -> list[tuple[str, str]]:
    return [(m.upper(), p) for p, item in spec["paths"].items() for m in item]


def responses(spec: dict, op: tuple[str, str]) -> dict:
    return spec["paths"][op[1]][op[0].lower()]["responses"]


def schema_refs(response: dict) -> set[str]:
    schema = response["content"]["application/json"]["schema"]
    refs = [s["$ref"] for s in schema.get("anyOf", [schema]) if "$ref" in s]
    return {r.rsplit("/", 1)[1] for r in refs}


def token_matches(token: str, op: tuple[str, str]) -> bool:
    """The catalogue's operation tokens (contracts/codes.md, section 4)."""
    unsafe = op[0] not in SAFE_METHODS
    return {
        "*": True,
        "api:any": True,
        "api:unsafe": unsafe,
        "api:protected": op not in PUBLIC,
        "api:unsafe-protected": unsafe and op not in PUBLIC,
        "api:database": op != HEALTH,
    }[token]


def expected(spec: dict, catalogue: dict) -> dict[tuple[str, str], dict[int, set[str]]]:
    """Per operation: error status -> the codes the catalogue says it can return there."""
    ops = operations(spec)
    out: dict[tuple, dict[int, set[str]]] = {op: {} for op in ops}
    for entry in catalogue["errors"]:
        for variant in entry["variants"]:
            if variant["origin"] == "framework" or variant["reachable"] != "api":
                continue
            for token in variant["operations"]:
                if token == "api:validated":
                    continue  # decided by the operation's inputs, below
                if token.startswith(("*", "api:")):
                    targets = [op for op in ops if token_matches(token, op)]
                else:
                    targets = [tuple(token.split(" ", 1))]
                for op in targets:
                    out[op].setdefault(entry["status"], set()).add(entry["code"])
    for op in ops:  # 422 validation_error: any operation with a body, path or query parameter
        item = spec["paths"][op[1]][op[0].lower()]
        if item.get("parameters") or item.get("requestBody"):
            out[op].setdefault(422, set()).add("validation_error")
    return out


def test_the_unsafe_token_never_reaches_a_safe_operation(spec, catalogue):
    want = expected(spec, catalogue)
    safe = [op for op in operations(spec) if op[0] in SAFE_METHODS]
    unsafe = [op for op in operations(spec) if op[0] not in SAFE_METHODS]
    assert safe and unsafe
    for op in safe:
        assert 415 not in want[op] and "origin_rejected" not in want[op].get(403, set()), op
        assert "origin_rejected" not in responses(spec, op)["403"]["description"], op
    for op in unsafe:
        assert 415 in want[op] and "origin_rejected" in want[op][403], op


# ---------------------------------------------------------------- error bodies: never null
def test_service_error_detail_fields_are_optional_but_never_null(spec):
    schema = spec["components"]["schemas"]["ServiceError"]
    assert schema["required"] == ["code", "message"]
    details = set(schema["properties"]) - {"code", "message"}
    assert details == set(ServiceError.model_fields) - {"code", "message"}
    assert len(details) == 8
    for name in details:
        prop = schema["properties"][name]
        assert '"type": "null"' not in json.dumps(prop), name
        assert "anyOf" not in prop and "default" not in prop and "type" in prop, name
        with pytest.raises(ValidationError):  # an explicit null is not a valid body
            ServiceError.model_validate({"code": "x", "message": "m", name: None})
    ServiceError.model_validate({"code": "x", "message": "m"})  # every detail may be absent


def test_no_error_schema_admits_null(spec):
    schemas = spec["components"]["schemas"]
    for name in ERROR_MODELS | {"ApiValidationErrorItem"}:
        assert '"type": "null"' not in json.dumps(schemas[name]), name


# ---------------------------------------------------------------- 422 is the real body
def test_the_default_fastapi_validation_schema_is_gone(spec):
    text = json.dumps(spec)
    assert "HTTPValidationError" not in text
    assert "#/components/schemas/ValidationError" not in text
    assert set(spec["components"]["schemas"]).isdisjoint({"HTTPValidationError", "ValidationError"})
    assert '"detail"' not in text


def test_the_422_body_is_the_applications_envelope(spec):
    schemas = spec["components"]["schemas"]
    envelope = schemas["ApiValidationError"]
    assert envelope["properties"]["code"]["const"] == "validation_error"
    assert set(envelope["required"]) == {"code", "errors"}
    assert envelope["properties"]["errors"]["maxItems"] == 20
    assert envelope["additionalProperties"] is False
    item = schemas["ApiValidationErrorItem"]
    assert set(item["properties"]) == set(item["required"]) == {"loc", "msg"}
    assert item["properties"]["loc"]["items"] == {"type": "string"}
    assert item["properties"]["loc"]["maxItems"] == 6
    assert "input" not in item["properties"] and "type" not in item["properties"]


def test_422_never_claims_a_single_code(spec, catalogue):
    """Where other 422 codes are reachable the schema is a union and the description names them."""
    want = expected(spec, catalogue)
    for op in operations(spec):
        codes = want[op].get(422)
        if not codes:
            assert "422" not in responses(spec, op), op
            continue
        response = responses(spec, op)["422"]
        refs = schema_refs(response)
        assert "ApiValidationError" in refs, op
        assert ("ErrorCode" in refs) is ("unknown_query_parameter" in codes), op
        needs_message = bool(codes & {"invalid_value", "invalid_query"})
        assert ("ServiceError" in refs) is needs_message, op
        for code in codes:
            assert code in response["description"], (op, code)
        if len(codes) > 1:
            assert len(refs) > 1, op  # a union, never one implied code
    # the operations with more than validation_error exist, so the union is really exercised
    assert any(len(c.get(422, ())) > 1 for c in want.values())


# ---------------------------------------------------------------- statuses per operation
def test_each_operation_documents_exactly_its_catalogued_error_statuses(spec, catalogue):
    want = expected(spec, catalogue)
    for op in operations(spec):
        documented = {int(s) for s in responses(spec, op) if int(s) >= 400}
        assert documented == set(want[op]), (op, sorted(documented), sorted(want[op]))


def test_each_status_description_names_the_catalogued_codes(spec, catalogue):
    want = expected(spec, catalogue)
    for op in operations(spec):
        for status, codes in want[op].items():
            description = responses(spec, op)[str(status)]["description"]
            for code in codes:
                assert code in description, (op, status, code)


def test_no_blanket_or_framework_only_statuses(spec):
    ops = operations(spec)
    assert not [op for op in ops if "405" in responses(spec, op)]  # a wrong method is no operation
    assert not [op for op in ops if "413" in responses(spec, op)]  # nothing produces it
    assert [op for op in ops if "429" in responses(spec, op)] == [("POST", "/api/auth/login")]
    assert set(responses(spec, HEALTH)) == {"200", "400", "403", "500"}
    for op in ops:
        statuses = set(responses(spec, op))
        assert ("415" in statuses) is (op[0] not in ("GET", "HEAD")), op
        assert ("401" in statuses) is (op not in PUBLIC or op[1] == "/api/auth/login"), op
        assert ("503" in statuses) is (op != HEALTH), op
        assert {"400", "403", "500"} <= statuses, op


def test_not_found_only_where_a_record_is_looked_up(spec):
    """Every operation with a record id in its path looks it up (404 with a message); the others
    (lists, create, search, auth, health) cannot answer a service ``not_found``."""
    for op in operations(spec):
        has_404 = "404" in responses(spec, op)
        assert has_404 is ("{" in op[1]), op
        if has_404:
            assert schema_refs(responses(spec, op)["404"]) == {"ServiceError"}
    assert ("POST", "/api/patients/{patient_id}/assignments") in operations(spec)


def test_the_login_documentation_is_unchanged_and_complete(spec):
    login = responses(spec, ("POST", "/api/auth/login"))
    assert schema_refs(login["200"]) == {"LoginSucceeded"}
    assert (
        schema_refs(login["401"]) == {"ErrorCode"}
        and "invalid_credentials" in (login["401"]["description"])
    )
    assert schema_refs(login["429"]) == {"LoginLocked"}
    assert login["429"]["headers"]["Retry-After"]["schema"] == {"type": "integer"}
    retry = [op for op in operations(spec) if "Retry-After" in json.dumps(responses(spec, op))]
    assert retry == [("POST", "/api/auth/login")]


def test_error_schemas_are_referenced_only_from_error_statuses(spec):
    for op in operations(spec):
        for status, response in responses(spec, op).items():
            if "content" not in response:
                continue
            refs = schema_refs(response)
            if int(status) >= 400:
                assert refs <= ERROR_MODELS, (op, status, refs)
            else:
                assert not refs & ERROR_MODELS, (op, status)


def test_the_description_says_what_is_not_listed_per_operation(spec):
    description = spec["info"]["description"]
    assert "404" in description and "405" in description and "codes.md" in description


# ---------------------------------------------------------------- documented models == real bodies
def test_the_documented_models_validate_the_real_error_bodies(client, logged_in, admin):
    csrf = unsafe_headers(logged_in)
    # 422 validation_error (body)
    r = client.post("/api/auth/login", json={}, headers=unsafe_headers())
    assert r.status_code == 422 and ApiValidationError.model_validate(r.json())
    # 422 unknown_query_parameter (code only)
    r = client.get("/api/patients?surname=x")
    assert (r.status_code, r.json()) == (422, {"code": "unknown_query_parameter"})
    ErrorCode.model_validate(r.json())
    # 422 invalid_query (service error with a message)
    r = client.post("/api/patients/search", json={"query": "!!"}, headers=csrf)
    assert (r.status_code, r.json()["code"]) == (422, "invalid_query")
    ServiceError.model_validate(r.json())
    # 404 not_found with a message
    r = client.get("/api/patients/999")
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    ServiceError.model_validate(r.json())
    # 409 duplicate_amka with the other patient's id and active flag
    body = {
        "first_name": "Γεώργιος",
        "last_name": "Δοκιμαστικός",
        "father_name": "Νικόλαος",
        "amka": synthetic_amka(1),
    }
    assert client.post("/api/patients", json=body, headers=csrf).status_code == 201
    r = client.post("/api/patients", json=body, headers=csrf)
    assert (r.status_code, r.json()["code"]) == (409, "duplicate_amka")
    parsed = ServiceError.model_validate(r.json())
    assert parsed.patient_id == 1 and parsed.active is True
    assert set(r.json()) == {"code", "message", "patient_id", "active"}  # the rest is absent
    assert None not in r.json().values()
    # 403 csrf_failed, 401 after logout
    r = client.post("/api/auth/logout", headers=unsafe_headers("wrong"))
    assert (r.status_code, r.json()) == (403, {"code": "csrf_failed"})
    ErrorCode.model_validate(r.json())
    assert client.post("/api/auth/logout", headers=csrf).status_code == 204
    r = client.get("/api/patients")
    assert (r.status_code, r.json()) == (401, {"code": "not_authenticated"})
    ErrorCode.model_validate(r.json())


def test_the_filter_and_database_bodies_match_their_models(app, tmp_path):
    with local_client(app) as c:
        r = c.get("/api/health", headers={"Host": "evil.example"})
        assert (r.status_code, r.json()) == (400, {"code": "invalid_host"})
        r = c.post(
            "/api/auth/login",
            content="x=1",
            headers={**unsafe_headers(), "Content-Type": "text/plain"},
        )
        assert (r.status_code, r.json()) == (415, {"code": "unsupported_media_type"})
        r = c.post(
            "/api/auth/login",
            json={"username": USERNAME, "password": PASSWORD},
            headers={"Origin": "http://evil.example"},
        )
        assert (r.status_code, r.json()) == (403, {"code": "origin_rejected"})
    with local_client(create_app(Settings(_env_file=None, data_dir=tmp_path / "empty"))) as c:
        r = c.post(
            "/api/auth/login", json={"username": "a", "password": "b"}, headers=unsafe_headers()
        )
        assert (r.status_code, r.json()) == (503, {"code": "service_unavailable"})
        ErrorCode.model_validate(r.json())


def test_login_locked_still_matches_its_model(client, admin):
    for _ in range(5):
        client.post(
            "/api/auth/login",
            json={"username": USERNAME, "password": "wrong"},
            headers=unsafe_headers(),
        )
    r = client.post(
        "/api/auth/login",
        json={"username": USERNAME, "password": PASSWORD},
        headers=unsafe_headers(),
    )
    assert r.status_code == 429 and LoginLocked.model_validate(r.json())
    assert r.headers["retry-after"] == str(r.json()["retry_after"])


def test_a_real_crash_answers_the_documented_500_and_reveals_nothing(
    client, logged_in, monkeypatch, caplog
):
    """The real application (crash guard, security headers) with one service made to fail."""
    from app.api import reference as reference_api

    def broken(*_args, **_kwargs):
        raise RuntimeError("C:/private/path leaked-detail")

    monkeypatch.setattr(reference_api.service, "list_therapy_types", broken)
    r = client.get("/api/therapy-types")
    assert r.status_code == 500
    body = InternalError.model_validate(r.json())
    assert set(r.json()) == {"code", "request_id"}
    assert re.fullmatch(r"[0-9a-f]{16}", body.request_id)
    assert "leaked-detail" not in r.text and "private" not in r.text
    assert r.headers["cache-control"] == "no-store"
    assert "leaked-detail" not in caplog.text  # logged by exception type only
    responses_500 = json.loads(SNAPSHOT.read_text(encoding="utf-8"))["paths"]["/api/therapy-types"]
    assert schema_refs(responses_500["get"]["responses"]["500"]) == {"InternalError"}


# ---------------------------------------------------------------- nothing changes at runtime
def test_no_operation_serialises_through_a_documentation_model(app, spec):
    """For every registered operation: no documentation-only model is a runtime
    ``response_model``; a declared ``response_model`` is exactly what the success schema shows
    (so ``responses=`` never replaced it); the auth routes, whose success bodies are documented
    through ``responses=``, have none, so FastAPI never filters their hand-built responses."""
    seen = set()
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        if not isinstance(route, APIRoute):
            continue
        for method in context.methods:
            op = (method, context.path)
            seen.add(op)
            assert route.response_model not in DOCUMENTATION_ONLY, op
            success = {s: r for s, r in responses(spec, op).items() if s.startswith("2")}
            (status,) = success
            assert int(status) == route.status_code or (
                route.status_code is None and status == "200"
            )
            model = route.response_model
            if isinstance(model, type) and issubclass(model, BaseModel):
                assert schema_refs(success[status]) == {model.__name__}, op
            if context.path.startswith("/api/auth/"):
                assert model is None, op
            for code in route.responses:
                assert int(code) >= 400 or context.path in (
                    "/api/auth/login",
                    "/api/auth/session",
                ), (op, code)
    assert seen == set(operations(spec)) and len(seen) == 28


def test_the_openapi_document_does_not_change_runtime_answers(app, client, admin):
    """Generating the schema leaves behaviour alone; framework answers are exact."""
    before = client.get("/api/auth/session")
    assert app.openapi() and app.openapi() is app.openapi()  # cached, deterministic
    after = client.get("/api/auth/session")
    assert (before.status_code, before.json()) == (after.status_code, after.json())
    r = client.get("/api/nowhere")
    assert (r.status_code, r.json()) == (404, {"code": "not_found"})
    r = client.request("DELETE", "/api/patients", headers=unsafe_headers())
    assert (r.status_code, r.json()) == (405, {"code": "method_not_allowed"})
    # Starlette names the methods of the first route that matches the path (here: GET)
    allowed = set(r.headers["allow"].replace(" ", "").split(","))
    assert allowed and allowed <= {"GET", "POST"}
