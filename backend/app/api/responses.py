"""OpenAPI documentation of the error responses (G0). Documentation only.

``error_responses`` builds the ``responses=`` argument of a route from the facts that decide which
errors the operation can really return. It adds nothing at runtime: the bodies come from
``app/errors.py``, ``app/security.py`` and the routes themselves, and FastAPI never validates or
serialises a response through a ``responses=`` model. ``contracts/codes.md`` is the full catalogue;
``tests/contracts/test_openapi_error_responses.py`` checks, operation by operation, that what is
documented here equals what that catalogue says is reachable.

What is documented, and why:

* every operation: 400 ``invalid_host``, 403 ``forbidden`` and 500 ``internal_error``. The request
  filter and the crash guard run before and around every route.
* unsafe methods (anything but GET/HEAD): 415 ``unsupported_media_type`` (a body that is not JSON)
  and ``origin_rejected`` under 403.
* protected routes: 401 ``not_authenticated``; with an unsafe method also ``csrf_failed`` under 403.
* operations that open the database: 503 ``service_unavailable``. Only ``GET /api/health`` does not.
* 404 / 409 / 422 only where the operation's own code can return them, with those codes named.

Deliberately **not** listed per operation: the framework's 404 for an unknown path and 405 for a
known path with another method. They are not an outcome of any one operation (an operation exists
because its method is allowed); ``info.description`` and ``contracts/codes.md`` cover them.
"""

from __future__ import annotations

from typing import Any

from app.schemas.auth import ErrorCode
from app.schemas.errors import ApiValidationError, InternalError, ServiceError

Responses = dict[int | str, dict[str, Any]]

# 422 codes that carry a ``message`` (service errors) rather than only a code
_MESSAGE_422 = frozenset({"invalid_value", "invalid_query"})


def _entry(model: Any, description: str) -> dict[str, Any]:
    return {"model": model, "description": description}


def error_responses(
    *,
    unsafe: bool,
    protected: bool = True,
    database: bool = True,
    not_found: bool = False,
    conflicts: tuple[str, ...] = (),
    validated: bool = False,
    unprocessable: tuple[str, ...] = (),
) -> Responses:
    """The error responses of one operation.

    ``unsafe``: the method is not GET/HEAD. ``protected``: behind the administrator session.
    ``database``: the operation opens the database. ``not_found``: the operation can answer a
    service ``not_found`` (404, with ``message``). ``conflicts``: the 409 codes it can return.
    ``validated``: it takes a body, path or query parameters, so 422 ``validation_error`` is
    possible. ``unprocessable``: further 422 codes, besides ``validation_error``."""
    forbidden = ["forbidden"] + (["origin_rejected"] if unsafe else [])
    if protected and unsafe:
        forbidden.append("csrf_failed")
    out: Responses = {
        400: _entry(ErrorCode, "invalid_host: the Host header is not a loopback host."),
        403: _entry(ErrorCode, ": ".join([", ".join(forbidden), "refused before the route runs."])),
        500: _entry(InternalError, "internal_error: an unexpected failure."),
    }
    if unsafe:
        out[415] = _entry(
            ErrorCode, "unsupported_media_type: a request body must be application/json."
        )
    if protected:
        out[401] = _entry(ErrorCode, "not_authenticated: no live administrator session.")
    if database:
        out[503] = _entry(
            ErrorCode,
            "service_unavailable: the database is missing or not at the latest migration.",
        )
    if not_found:
        out[404] = _entry(ServiceError, "not_found: the record does not exist.")
    if conflicts:
        out[409] = _entry(ServiceError, ", ".join(conflicts) + ".")
    if validated or unprocessable:
        models: list[Any] = [ApiValidationError]
        if "unknown_query_parameter" in unprocessable:
            models.append(ErrorCode)
        if _MESSAGE_422.intersection(unprocessable):
            models.append(ServiceError)
        codes = ["validation_error", *unprocessable]
        out[422] = _entry(
            models[0] if len(models) == 1 else _union(models),
            ", ".join(codes) + ". The code tells the cases apart.",
        )
    return out


def _union(models: list[Any]) -> Any:
    union = models[0]
    for model in models[1:]:
        union = union | model
    return union
