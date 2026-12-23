"""G0: the committed OpenAPI contract (contracts/openapi.json) matches the real application.

The schema is regenerated from ``create_app`` (scripts/openapi_contract.py) and compared with the
committed snapshot. Nothing here writes the snapshot: when the API changes, the test fails with a
diff, and the snapshot is regenerated deliberately with
``python -m scripts.openapi_contract --write`` (see contracts/README.md).
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path

import pytest
from fastapi.routing import APIRoute, iter_route_contexts

from app.config import Settings
from app.main import DOCS_ROUTES, create_app
from scripts import openapi_contract as contract

HTTP_METHODS = {"get", "put", "post", "delete", "patch", "options", "head", "trace"}


@pytest.fixture(scope="module")
def snapshot_text() -> str:
    assert contract.SNAPSHOT.is_file(), "contracts/openapi.json is missing; generate it"
    return contract.read_snapshot()


@pytest.fixture(scope="module")
def snapshot(snapshot_text) -> dict:
    return json.loads(snapshot_text)


def operations(spec: dict) -> set[tuple[str, str]]:
    return {
        (method.upper(), path)
        for path, item in spec["paths"].items()
        for method in item
        if method in HTTP_METHODS
    }


# ---------------------------------------------------------------- drift
def test_the_snapshot_matches_the_live_application(snapshot_text):
    generated = contract.generate()
    assert snapshot_text == generated, (
        "The OpenAPI contract changed. If the change is intended, review it and run "
        "`python -m scripts.openapi_contract --write` in backend/, then commit "
        "contracts/openapi.json with the change.\n" + contract.diff(snapshot_text, generated)
    )


def test_the_snapshot_is_in_canonical_form(snapshot_text, snapshot):
    assert contract.render(snapshot) == snapshot_text
    assert snapshot_text.endswith("}\n") and "\r" not in snapshot_text


def test_generation_is_deterministic_and_independent_of_the_environment():
    first = contract.generate()
    assert contract.generate() == first
    assert contract.generate("production") == first  # docs routes off: the schema is the same


INVALID_ENVIRONMENT = {
    "THERAPY_FRONTEND_DIST": "Z:/no/such/frontend/dist",  # create_app refuses a missing dist
    "THERAPY_HOST": "0.0.0.0",  # refused: not loopback
    "THERAPY_PORT": "not-a-port",
    "THERAPY_ENVIRONMENT": "staging",  # not an allowed value
    "THERAPY_LOG_LEVEL": "LOUD",
    "THERAPY_SOFFICE_PATH": "Z:/no/soffice.exe",
    "THERAPY_PDF_TIMEOUT_SECONDS": "1",  # below the minimum
}


def test_generation_ignores_invalid_and_conflicting_environment(monkeypatch, tmp_path, capsys):
    """No THERAPY_* variable (or .env file) can change or break the contract: every value here
    would make the application's own settings fail, and the data directory points into this
    repository, which the real settings refuse."""
    for name, value in INVALID_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("THERAPY_DATA_DIR", str(contract.REPO_ROOT / "data"))
    (tmp_path / ".env").write_text("THERAPY_HOST=10.0.0.1\nTHERAPY_PORT=0\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert contract.generate() == contract.read_snapshot()
    assert contract.generate("production") == contract.read_snapshot()
    assert contract.main(["--check"]) == 0
    assert "matches" in capsys.readouterr().out
    settings = contract.contract_settings()
    assert (settings.host, settings.port, settings.frontend_dist) == ("127.0.0.1", 8000, None)


def test_the_applications_own_settings_still_refuse_those_values(monkeypatch):
    """The generator's isolation does not weaken the real settings' validation."""
    from pydantic import ValidationError

    for name, value in INVALID_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_the_check_command_detects_drift_and_never_writes(monkeypatch, tmp_path, capsys):
    target = tmp_path / "openapi.json"
    monkeypatch.setattr(contract, "SNAPSHOT", target)
    assert contract.main(["--check"]) == 1  # missing
    changed = contract.generate().replace('"title": "Therapy Office"', '"title": "Changed"')
    target.write_text(changed, encoding="utf-8", newline="\n")
    assert contract.main(["--check"]) == 1
    assert target.read_text(encoding="utf-8") == changed  # untouched
    assert "drift" in capsys.readouterr().err
    target.write_text(contract.generate().replace("\n", "\r\n"), encoding="utf-8", newline="")
    assert contract.main(["--check"]) == 0  # a CRLF checkout is not drift


# ---------------------------------------------------------------- coverage
def test_every_registered_api_route_is_in_the_snapshot(snapshot, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    app = create_app(Settings(_env_file=None, data_dir=tmp_path / "data", frontend_dist=dist))
    registered = set()
    for route in iter_route_contexts(app.routes):
        original = route.original_route
        if not isinstance(original, APIRoute):
            assert route.path in DOCS_ROUTES or route.path in ("", "/"), route.path
            continue
        assert original.include_in_schema, f"{route.path} is hidden from the contract"
        registered |= {(method, route.path) for method in route.methods}
    assert registered == operations(snapshot)
    assert all(path.startswith("/api/") for _, path in registered)
    assert len(registered) == 28


def test_the_snapshot_documents_request_and_response_schemas(snapshot):
    for method, path in operations(snapshot):
        operation = snapshot["paths"][path][method.lower()]
        ok = [s for s in operation["responses"] if s.startswith("2")]
        assert len(ok) == 1, (method, path)
        if ok[0] != "204" and path != "/api/health":
            assert "content" in operation["responses"][ok[0]], (method, path)
            schema = operation["responses"][ok[0]]["content"]["application/json"]["schema"]
            assert schema not in ({}, {"title": schema.get("title")}), (method, path)


def test_the_snapshot_contains_the_authentication_success_schemas(snapshot):
    components = snapshot["components"]["schemas"]
    for name in ("LoginSucceeded", "SessionAuthenticated", "SessionAnonymous", "LoginLocked"):
        assert name in components
    login = snapshot["paths"]["/api/auth/login"]["post"]["responses"]
    assert login["200"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/LoginSucceeded"
    }
    session = snapshot["paths"]["/api/auth/session"]["get"]["responses"]["200"]
    assert {ref["$ref"] for ref in session["content"]["application/json"]["schema"]["anyOf"]} == {
        "#/components/schemas/SessionAuthenticated",
        "#/components/schemas/SessionAnonymous",
    }


# ---------------------------------------------------------------- nothing private
def test_the_snapshot_holds_no_machine_specific_value_or_secret(snapshot_text):
    placeholder = str(Path(tempfile.gettempdir()))
    assert placeholder not in snapshot_text and placeholder.replace("\\", "\\\\") not in (
        snapshot_text
    )
    patterns = {
        "drive path": r"[A-Za-z]:[\\/]",
        "home directory": r"(?i)/(home|users)/|appdata|programdata",
        "database file": r"therapy\.db|\.sqlite",
        "AMKA-like number": r"(?<![0-9A-Za-z])[0-9]{11}(?![0-9A-Za-z])",
        "token-like hex": r"[0-9a-f]{32,}",
        "server list": r'"servers"',
        "date or time stamp": r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9]{2}:",
    }
    found = {name for name, pattern in patterns.items() if re.search(pattern, snapshot_text)}
    # the documented expiry example is a fixed sample value, not a timestamp of the generation
    if "date or time stamp" in found:
        stamps = set(re.findall(r"20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9:]+Z", snapshot_text))
        assert stamps == {"2026-01-15T21:00:00Z"}
        found.discard("date or time stamp")
    assert found == set()
