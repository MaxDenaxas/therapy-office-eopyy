"""Response schemas for login and session status (G0, FR-02).

These models **document** the responses of ``POST /api/auth/login`` and ``GET /api/auth/session``
in the OpenAPI contract. The routes still build their ``JSONResponse`` by hand (they set or clear
the session cookie on that response), so the models are attached through ``responses=`` and never
serialise anything at runtime: the bodies, status codes and cookies are exactly as before. A test
(tests/auth/test_auth_response_schemas.py) validates the real responses against these models.

Nothing here is personal: a CSRF token (which is useless without the HttpOnly session cookie), the
session's absolute expiry and the fixed idle timeout.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

_EXPIRES_AT = (
    "When the session expires at the latest (absolute lifetime), in UTC: ISO 8601 with seconds "
    "precision and a 'Z' suffix, e.g. 2026-01-15T21:00:00Z. The idle timeout can end it earlier."
)
_IDLE = "Seconds of inactivity after which the server ends the session."
_CSRF = "Send this value in the X-CSRF-Token header of every unsafe (non-GET/HEAD) request."


class _Response(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginSucceeded(_Response):
    """200 from ``POST /api/auth/login``; the response also sets the HttpOnly session cookie."""

    csrf_token: str = Field(description=_CSRF)
    expires_at: datetime = Field(description=_EXPIRES_AT)
    idle_timeout_seconds: int = Field(description=_IDLE)


class SessionAuthenticated(_Response):
    """200 from ``GET /api/auth/session`` while the session cookie names a live session."""

    authenticated: Literal[True]
    csrf_token: str = Field(description=_CSRF)
    expires_at: datetime = Field(description=_EXPIRES_AT)
    idle_timeout_seconds: int = Field(description=_IDLE)


class SessionAnonymous(_Response):
    """200 from ``GET /api/auth/session`` without a live session (a dead cookie is cleared)."""

    authenticated: Literal[False]


# A plain union (``anyOf``), told apart by the ``authenticated`` literal. No OpenAPI
# ``discriminator``: its mapping keys are strings, and this property is a boolean.
SessionStatus = SessionAuthenticated | SessionAnonymous


class ErrorCode(_Response):
    """An error body that carries only its stable code (see contracts/codes.md)."""

    code: str


class LoginLocked(_Response):
    """429 from ``POST /api/auth/login`` (code ``login_locked``); the ``Retry-After`` header carries
    the same number of seconds."""

    code: Literal["login_locked"]
    retry_after: int = Field(description="Seconds until the next login attempt is accepted.")
