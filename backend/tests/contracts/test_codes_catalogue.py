"""G0: contracts/codes.md is well formed and matches the implementation in both directions.

* The machine-readable block parses and follows its documented schema.
* Every documented code exists in the implementation (or is a framework fallback code), and every
  code the implementation can return is documented. Codes are collected from the source itself:
  literal codes in ``ApiError``/``error_response``/request-filter calls, service error and warning
  constructors, the ``{"code": ...}`` bodies, the database-error mapping tables and the routes'
  code sets.
* Statuses match: literal statuses in the source, the fallback table and the routes' own
  service-error mappings (``_http``) decide them, never this file.
* Extra fields named by the source (keyword details of each raise) are documented.
* Warning envelopes match the response models, and warning id semantics are consistent.
* The human-readable tables agree with the machine-readable block.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

from app import errors as app_errors
from app.api import assignments as assignments_api
from app.api import reference as reference_api
from app.schemas.assignments import AdvisoryWarning
from app.schemas.patients import PatientWarningOut
from app.schemas.reference import WarningOut
from app.services import assignments as assignment_service
from app.services import patients as patient_service
from app.services import reference as reference_service
from app.services import templates as template_service
from scripts.openapi_contract import REPO_ROOT

CODES_MD = REPO_ROOT / "contracts" / "codes.md"
OPENAPI = REPO_ROOT / "contracts" / "openapi.json"
APP_DIR = Path(app_errors.__file__).resolve().parent

BEGIN, END = "<!-- codes:begin -->", "<!-- codes:end -->"
ORIGINS = {
    "security",
    "auth",
    "infrastructure",
    "framework",
    "reference",
    "patients",
    "assignments",
}
REACHABLE = {"api", "defensive", "reserved", "none"}
TOKENS = {
    "*",
    "api:any",
    "api:unsafe",
    "api:protected",
    "api:unsafe-protected",
    "api:database",
    "api:validated",
}
SAFE_METHODS = ("GET", "HEAD")
ENVELOPES = {
    "WarningOut": WarningOut,
    "PatientWarningOut": PatientWarningOut,
    "AdvisoryWarning": AdvisoryWarning,
}
ID_KINDS = {"assignment", "period", "template", "patient", "therapist", "therapy_type", "none"}
ERROR_KEYS = {"code", "status", "stable", "frontend", "variants"}
ERROR_VARIANT_KEYS = {"origin", "operations", "fields", "headers", "reachable"}
WARNING_VARIANT_KEYS = {
    "origin",
    "operations",
    "envelope",
    "ids",
    "ids_scope",
    "issued_ids",
    "count",
    "on",
    "reasons",
    "mutation_committed",
}
PERSONAL_FIELDS = {
    "amka",
    "first_name",
    "last_name",
    "father_name",
    "notes",
    "username",
    "password",
}

SERVICE_ERRORS = {"AssignmentError", "PatientError", "ReferenceDataError", "TextRuleError"}
SERVICE_WARNINGS = {
    "ReferenceWarning",
    "PatientWarning",
    "TemplateWarning",
    "OpenAssignmentsWarning",
}
HTTP_ERRORS = {"ApiError", "error_response", "refuse"}  # (status, code, ...)
SERVICE_ORIGIN = {
    "reference.py": "reference",
    "patients.py": "patients",
    "assignments.py": "assignments",
}


# ---------------------------------------------------------------- reading the catalogue
def _text() -> str:
    return CODES_MD.read_text(encoding="utf-8").replace("\r\n", "\n")


def _parts(text: str) -> tuple[str, str]:
    """(human-readable part, block): the markers count only alone on their own line."""
    lines = text.split("\n")
    assert lines.count(BEGIN) == 1 and lines.count(END) == 1
    begin, end = lines.index(BEGIN), lines.index(END)
    assert begin < end and not "\n".join(lines[end + 1 :]).strip()
    return "\n".join(lines[:begin]), "\n".join(lines[begin + 1 : end])


def _block(text: str) -> str:
    inner = _parts(text)[1].strip()
    assert inner.startswith("```json\n") and inner.endswith("\n```")
    return inner[len("```json\n") : -len("\n```")]


@pytest.fixture(scope="module")
def catalogue() -> dict:
    return json.loads(_block(_text()))


@pytest.fixture(scope="module")
def human() -> str:
    return _parts(_text())[0]


@pytest.fixture(scope="module")
def errors(catalogue) -> dict[str, dict]:
    return {e["code"]: e for e in catalogue["errors"]}


@pytest.fixture(scope="module")
def warnings(catalogue) -> dict[str, dict]:
    return {w["code"]: w for w in catalogue["warnings"]}


# ---------------------------------------------------------------- reading the implementation
def _name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _str(node: ast.expr | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


class Source:
    """Codes, statuses and detail fields found in ``backend/app``."""

    def __init__(self) -> None:
        self.error_codes: set[str] = set()
        self.warning_codes: set[str] = set()
        self.literal_status: dict[str, set[int]] = {}
        self.fields: dict[tuple[str, str], set[str]] = {}  # (origin, code) -> keyword names
        self.headers: set[str] = set()  # codes raised with headers=
        for path in sorted(APP_DIR.rglob("*.py")):
            self._scan(path)
        self._tables()

    def _scan(self, path: Path) -> None:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        origin = SERVICE_ORIGIN.get(path.name) if path.parent.name == "services" else None
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                self._call(node, origin)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values, strict=True):
                    if _str(key) == "code" and _str(value):
                        self.error_codes.add(_str(value))
            elif isinstance(node, ast.FunctionDef) and node.name == "set_patient_active":
                for loop in (n for n in ast.walk(node) if isinstance(n, ast.For)):
                    for item in getattr(loop.iter, "elts", ()):
                        if isinstance(item, ast.Tuple) and _str(item.elts[0]):
                            self.warning_codes.add(_str(item.elts[0]))

    def _call(self, node: ast.Call, origin: str | None) -> None:
        name = _name(node.func)
        if name in HTTP_ERRORS and len(node.args) >= 2 and _str(node.args[1]):
            code = _str(node.args[1])
            self.error_codes.add(code)
            if isinstance(node.args[0], ast.Constant):
                self.literal_status.setdefault(code, set()).add(node.args[0].value)
            keywords = {k.arg for k in node.keywords if k.arg}
            if "headers" in keywords:
                self.headers.add(code)
            self.fields.setdefault(("http", code), set()).update(keywords - {"headers"})
        elif name in SERVICE_ERRORS and node.args and _str(node.args[0]):
            code = _str(node.args[0])
            self.error_codes.add(code)
            if origin:
                keywords = {k.arg for k in node.keywords if k.arg}
                self.fields.setdefault((origin, code), set()).update(keywords)
        elif name in SERVICE_WARNINGS and node.args and _str(node.args[0]):
            self.warning_codes.add(_str(node.args[0]))

    def _tables(self) -> None:
        self.error_codes |= set(app_errors._DEFAULT_CODES.values())
        assert '"error"' in Path(app_errors.__file__).read_text(encoding="utf-8")
        self.error_codes.add("error")  # _http_error's fallback for unknown statuses
        for module in (reference_service, patient_service, assignment_service):
            self.error_codes |= {code for _needle, code, _msg in module._INTEGRITY_MESSAGES}
        self.error_codes |= set(assignments_api.CONFLICT_CODES)
        self.warning_codes |= set(assignment_service.PERIOD_WARNING_CODES)
        self.warning_codes |= {
            assignment_service.OPEN_ASSIGNMENTS,
            assignments_api.ADVISORY_UNAVAILABLE,
            reference_api.ADVISORY_UNAVAILABLE,
        }


@pytest.fixture(scope="module")
def source() -> Source:
    return Source()


def _route_status(origin: str, code: str) -> int:
    """The status the route's own mapping gives a service error code."""
    if origin == "reference":
        return reference_api._http(reference_service.ReferenceDataError(code, "m")).status_code
    if origin == "patients":
        from app.api import patients as patients_api

        return patients_api._http(patient_service.PatientError(code, "m")).status_code
    if origin == "assignments":
        return assignments_api._http(assignment_service.AssignmentError(code, "m")).status_code
    raise AssertionError(origin)


# ---------------------------------------------------------------- syntax and schema
def test_the_block_parses_and_has_the_documented_top_level(catalogue):
    assert set(catalogue) == {"catalogue_version", "errors", "warnings"}
    assert catalogue["catalogue_version"] == 1


def test_errors_follow_the_schema(catalogue):
    codes = [e["code"] for e in catalogue["errors"]]
    assert codes == sorted(codes) and len(codes) == len(set(codes)), "sorted, one entry per code"
    for entry in catalogue["errors"]:
        assert set(entry) == ERROR_KEYS, entry["code"]
        assert re.fullmatch(r"[a-z][a-z_]*", entry["code"])
        assert entry["status"] is None or isinstance(entry["status"], int)
        assert entry["status"] is not None or entry["code"] == "error"
        assert isinstance(entry["stable"], bool) and isinstance(entry["frontend"], bool)
        assert entry["variants"], entry["code"]
        origins = [v["origin"] for v in entry["variants"]]
        assert len(origins) == len(set(origins)), f"{entry['code']}: one variant per origin"
        for variant in entry["variants"]:
            assert set(variant) == ERROR_VARIANT_KEYS, entry["code"]
            assert variant["origin"] in ORIGINS and variant["reachable"] in REACHABLE
            for key in ("operations", "fields", "headers"):
                assert all(isinstance(x, str) for x in variant[key]), (entry["code"], key)
                assert len(variant[key]) == len(set(variant[key])), (entry["code"], key)
            assert not PERSONAL_FIELDS & set(variant["fields"]), entry["code"]
        # frontend handling is false exactly when no variant is reachable through the API
        reachable = any(v["reachable"] in ("api", "defensive") for v in entry["variants"])
        assert entry["frontend"] is reachable, entry["code"]


def test_warnings_follow_the_schema(catalogue):
    codes = [w["code"] for w in catalogue["warnings"]]
    assert codes == sorted(codes) and len(codes) == len(set(codes))
    for entry in catalogue["warnings"]:
        assert set(entry) == {"code", "variants"} and entry["variants"]
        for variant in entry["variants"]:
            assert set(variant) == WARNING_VARIANT_KEYS, entry["code"]
            assert variant["origin"] in {"reference", "patients", "assignments"}
            assert variant["envelope"] in ENVELOPES and variant["ids"] in ID_KINDS
            for key in ("issued_ids", "count", "on", "mutation_committed"):
                assert isinstance(variant[key], bool), (entry["code"], key)
            assert variant["operations"] and all(isinstance(o, str) for o in variant["operations"])
            assert all(isinstance(r, str) for r in variant["reasons"])


def test_no_code_is_both_an_error_and_a_warning(errors, warnings):
    assert not set(errors) & set(warnings)


# ---------------------------------------------------------------- operations exist
def _openapi_operations() -> set[str]:
    spec = json.loads(OPENAPI.read_text(encoding="utf-8"))
    return {f"{method.upper()} {path}" for path, item in spec["paths"].items() for method in item}


def test_every_operation_is_a_real_route_or_a_documented_token(catalogue):
    real = _openapi_operations()
    variants = [v for e in catalogue["errors"] + catalogue["warnings"] for v in e["variants"]]
    for variant in variants:
        for operation in variant["operations"]:
            assert operation in real or operation in TOKENS, operation


def test_unsafe_only_codes_use_the_unsafe_token(errors):
    """``origin_rejected`` and ``unsupported_media_type`` are checked only for unsafe methods
    (``app/security.py``), so they carry ``api:unsafe`` and never a token or an explicit
    operation that would include GET/HEAD."""
    for code in ("origin_rejected", "unsupported_media_type"):
        (variant,) = errors[code]["variants"]
        assert variant["operations"] == ["api:unsafe"], code
    for code, entry in errors.items():
        for variant in entry["variants"]:
            if "api:unsafe" in variant["operations"]:
                assert not {"*", "api:any"} & set(variant["operations"]), code
                assert not [o for o in variant["operations"] if o.startswith(SAFE_METHODS)], code


def test_only_unreachable_errors_have_no_operation(catalogue):
    for entry in catalogue["errors"]:
        for variant in entry["variants"]:
            assert bool(variant["operations"]) is (variant["reachable"] != "none"), entry["code"]


# ---------------------------------------------------------------- documented == implemented
def test_every_documented_code_exists_in_the_implementation(errors, warnings, source):
    assert set(errors) - source.error_codes == set()
    assert set(warnings) - source.warning_codes == set()


def test_every_implemented_code_is_documented(errors, warnings, source):
    assert source.error_codes - set(errors) == set()
    assert source.warning_codes - set(warnings) == set()


def test_literal_statuses_in_the_source_match(errors, source):
    for code, statuses in source.literal_status.items():
        assert statuses == {errors[code]["status"]}, code


def test_framework_fallback_statuses_match(errors):
    for status, code in app_errors._DEFAULT_CODES.items():
        assert errors[code]["status"] == status, code
    reserved = {c for c, e in errors.items() if e["variants"][0]["reachable"] == "reserved"}
    assert reserved == {
        "bad_request",
        "conflict",
        "payload_too_large",
        "too_many_requests",
        "error",
    }
    assert reserved <= set(app_errors._DEFAULT_CODES.values()) | {"error"}


def test_service_error_statuses_match_the_routes_own_mapping(errors):
    for code, entry in errors.items():
        for variant in entry["variants"]:
            if variant["origin"] in ("reference", "patients", "assignments"):
                assert _route_status(variant["origin"], code) == entry["status"], code


def test_unknown_assignment_service_codes_are_not_client_errors():
    """The assignment route re-raises any code it does not classify (a generic 500)."""
    with pytest.raises(assignment_service.AssignmentError):
        assignments_api._http(assignment_service.AssignmentError("unclassified", "m"))


def test_detail_fields_named_by_the_source_are_documented(errors, source):
    for (origin, code), keywords in source.fields.items():
        if origin == "http":
            documented = set().union(*(set(v["fields"]) for v in errors[code]["variants"]))
        else:
            (variant,) = [v for v in errors[code]["variants"] if v["origin"] == origin]
            documented = set(variant["fields"])
            assert "message" in documented, (origin, code)
        assert keywords <= documented, (origin, code, keywords - documented)
    for code in source.headers:
        assert any(v["headers"] for v in errors[code]["variants"]), code


def test_service_error_variants_all_carry_a_message(errors):
    for code, entry in errors.items():
        for variant in entry["variants"]:
            if variant["origin"] in ("reference", "patients", "assignments"):
                assert "message" in variant["fields"], code


def test_reference_templates_detail_is_documented(errors):
    """``templates`` is passed through a helper with a variable code, so name it explicitly."""
    for code in ("in_use_by_active_template", "identity_locked"):
        assert "templates" in errors[code]["variants"][0]["fields"]


# ---------------------------------------------------------------- warning semantics
def test_warning_envelopes_match_the_response_models(human):
    for name, model in ENVELOPES.items():
        row = next(line for line in human.splitlines() if line.startswith(f"| `{name}` |"))
        described = re.sub(r"\([^)]*\)", "", row.split(" | ")[1])  # drop the type notes
        assert re.findall(r"`(\w+)`", described) == list(model.model_fields), name


def test_warning_id_semantics_are_consistent(catalogue):
    for entry in catalogue["warnings"]:
        code = entry["code"]
        for v in entry["variants"]:
            fields = set(ENVELOPES[v["envelope"]].model_fields)
            assert v["mutation_committed"] is True, code
            assert bool(v["ids_scope"].strip()) is (v["ids"] != "none"), code
            if v["issued_ids"]:
                assert v["ids"] == "period" and "issued_ids" in fields, code
            if v["count"]:
                assert "count" in fields and v["ids"] == "none", code
            if v["on"]:
                assert "on" in fields, code
            if v["reasons"]:
                assert "reason" in fields and v["reasons"] == sorted(v["reasons"]), code
            if v["envelope"] == "AdvisoryWarning":
                assert v["origin"] == "assignments", code
            if code.startswith("period_"):
                assert (v["ids"], v["issued_ids"], v["on"]) == ("period", True, False), code
            if code.startswith("template_"):
                assert v["on"] is True and not v["issued_ids"], code
                assert v["ids"] in ("template", "none"), code


def test_template_reasons_match_the_service():
    """Each template warning lists exactly the fixed reasons the advisory check can give it."""
    catalogue = json.loads(_block(_text()))
    reasons = {w["code"]: w["variants"][0]["reasons"] for w in catalogue["warnings"]}
    assert set(reasons["template_configuration_invalid"]) == template_service._CONFIGURATION_REASONS
    assert set(reasons["template_file_unusable"]) == template_service._FILE_REASONS
    for code in ("template_ambiguous", "template_no_match", "template_no_assignments"):
        assert reasons[code] == []


def test_period_warnings_are_exactly_the_service_codes(warnings):
    period = {c for c in warnings if c.startswith("period_")}
    assert period == set(assignment_service.PERIOD_WARNING_CODES)


def test_open_assignments_has_one_variant_per_shape(warnings):
    variants = {v["origin"]: v for v in warnings["open_assignments"]["variants"]}
    assert set(variants) == {"reference", "patients"}
    assert (variants["reference"]["ids"], variants["reference"]["count"]) == ("assignment", False)
    assert (variants["patients"]["ids"], variants["patients"]["count"]) == ("none", True)


def test_advisory_unavailable_covers_every_isolated_advisory(warnings):
    operations = {o for v in warnings["advisory_unavailable"]["variants"] for o in v["operations"]}
    assert operations == {
        "POST /api/therapy-types/{type_id}/deactivate",
        "POST /api/therapists/{therapist_id}/deactivate",
        "POST /api/patients/{patient_id}/assignments",
        "POST /api/patients/{patient_id}/assignments/{assignment_id}/end",
        "POST /api/patients/{patient_id}/assignments/{assignment_id}/void",
    }
    for v in warnings["advisory_unavailable"]["variants"]:
        assert v["ids"] == "none" and not (v["count"] or v["on"] or v["reasons"])


# ---------------------------------------------------------------- human-readable == machine
def _table_rows(section: str) -> list[list[str]]:
    rows = []
    for line in section.splitlines():
        if line.startswith("| `"):
            rows.append([cell.strip() for cell in line.strip().strip("|").split(" | ")])
    return rows


def test_the_human_tables_agree_with_the_machine_block(human, errors, warnings):
    error_part, warning_part = human.split("## 2. Warnings", 1)
    warning_part = warning_part.split("## 3.", 1)[0]
    for cells in _table_rows(error_part):
        code = cells[0].strip("`")
        assert code in errors, code
        assert cells[1] == str(errors[code]["status"]), code
    table_warnings = {
        cells[0].strip("`")
        for cells in _table_rows(warning_part)
        if cells[0].strip("`") not in ENVELOPES
    }
    assert table_warnings == set(warnings)
    for code in errors:
        assert f"`{code}`" in error_part, f"{code} is not described in section 1"
