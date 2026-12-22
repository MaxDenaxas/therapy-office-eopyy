"""Request-scoped database access.

The database is opened lazily and never created by the web application: if the
file is missing or its schema is not at the latest migration, every route that
needs it answers 503 (fail closed). ``python -m app.cli db init`` creates it.

Transactions
  * ``DbSession`` is one session per request. GET/HEAD get a read-only session
    (deferred BEGIN + ``query_only``); other methods get a write session
    (``BEGIN IMMEDIATE``). ``ReadDbSession`` is read-only for any method (M5.2).
  * The dependency uses ``scope="function"``: it commits right after the route
    function returns and *before* the response is sent, so a failed commit
    becomes a 500 instead of a silently lost write. Any exception, including an
    ``HTTPException``, rolls the whole request back.
  * Work that must persist even though the request fails (a failed login's
    counter) is returned as a normal response, never raised.

Files: ``get_file_store`` gives a **read-only** view of the file store (``FileStore.existing``)
rooted at ``app.state.file_store_root`` (the configured data directory). Building it touches
nothing on disk, and it refuses every write; routes that need to write files must construct the
normal ``FileStore`` themselves (none does yet).

Time: ``get_clock`` gives the injected clock (naive UTC timestamps); ``BusinessToday`` gives
today's ``Europe/Athens`` business date derived from it (``app.clock``). A route never takes a
business date from ``clock().date()``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

from alembic.runtime.migration import MigrationContext
from fastapi import Depends, Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.clock import business_date
from app.db import best_effort_engine, make_engine, make_session_factory, read_only_engine
from app.errors import ApiError
from app.storage import FileStore

SAFE_METHODS = frozenset({"GET", "HEAD"})


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class DatabaseUnavailable(Exception):
    pass


class Database:
    """Lazy, thread-safe holder of the engine and the two session factories."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._engine: Engine | None = None
        self._write: sessionmaker[Session] | None = None
        self._read: sessionmaker[Session] | None = None
        self._touch: sessionmaker[Session] | None = None

    def _ensure_ready(self) -> None:
        if self._engine is not None:
            return
        with self._lock:
            if self._engine is not None:
                return
            if not self.path.is_file():  # never let SQLite create an empty database
                raise DatabaseUnavailable("database file not found")
            from app.migrate import head_revision

            engine = make_engine(self.path)
            try:
                with read_only_engine(engine).connect() as conn:  # never waits for writers
                    current = MigrationContext.configure(conn).get_current_revision()
            except Exception as exc:
                engine.dispose()
                raise DatabaseUnavailable("database cannot be opened") from exc
            if current != head_revision():
                engine.dispose()
                raise DatabaseUnavailable("database schema is not at the latest revision")
            self._write = make_session_factory(engine)
            self._read = make_session_factory(read_only_engine(engine))
            self._touch = make_session_factory(best_effort_engine(engine))
            self._engine = engine

    def factory(self, read_only: bool) -> sessionmaker[Session]:
        self._ensure_ready()
        factory = self._read if read_only else self._write
        assert factory is not None
        return factory

    @contextmanager
    def transaction(self, read_only: bool = False) -> Iterator[Session]:
        """A short unit of work outside the request session (used by authentication)."""
        session = self.factory(read_only)()
        try:
            yield session
            if read_only:
                session.rollback()
            else:
                session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    @contextmanager
    def best_effort_write(self) -> Iterator[Session]:
        """A short write transaction that fails fast when the database is locked (the caller
        decides whether that matters). Used for the optional session-activity update."""
        self._ensure_ready()
        assert self._touch is not None
        session = self._touch()
        try:
            yield session
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        with self._lock:
            if self._engine is not None:
                self._engine.dispose()
            self._engine = self._write = self._read = self._touch = None


def get_database(request: Request) -> Database:
    database: Database = request.app.state.database
    try:
        database.factory(read_only=True)
    except DatabaseUnavailable as exc:
        raise ApiError(503, "service_unavailable") from exc
    return database


def get_file_store(request: Request) -> FileStore:
    """A read-only ``FileStore`` on the configured root, built per request: nothing is created,
    cached or shared, and the Git-repository refusal applies. A missing root or file shows up
    as a failed ``verify`` ("missing"), never as a side effect."""
    return FileStore.existing(request.app.state.file_store_root)


def get_clock(request: Request) -> Callable[[], datetime]:
    return request.app.state.clock


def get_business_today(clock: Callable[[], datetime] = Depends(get_clock)) -> date:
    """Today's business date: the injected clock's instant as an ``Europe/Athens`` calendar date
    (``app.clock.business_date``), never the UTC date. FastAPI caches the dependency, so it is
    evaluated once per request however often it is used, and all users in that request see the
    same date. The application clock itself may still be read elsewhere in the same request
    (authentication reads it too), so a timestamp taken from ``clock()`` in a route is a separate
    reading."""
    return business_date(clock())


def _request_session(request: Request, read_only: bool) -> Iterator[Session]:
    database = get_database(request)
    session = database.factory(read_only)()
    try:
        yield session
        if read_only:
            session.rollback()
        else:
            session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def get_db(request: Request) -> Iterator[Session]:
    yield from _request_session(request, request.method in SAFE_METHODS)


def get_read_db(request: Request) -> Iterator[Session]:
    """A read-only session whatever the method (M5.2: ``POST /api/patients/search``, whose
    personal search values must travel in a body). Deferred ``BEGIN`` + ``query_only``: it never
    takes the write lock, and SQLite refuses any write inside it. The session is created lazily,
    so nothing is locked before the route's first statement either way; what decides the lock is
    the engine the session is bound to. A route using it must not also use ``get_db`` anywhere in
    its dependency tree (that session would take ``BEGIN IMMEDIATE``): a structural test
    (tests/auth/test_read_sessions.py) enforces this. Authentication, CSRF and the request filter
    are unaffected (they do not depend on this session)."""
    yield from _request_session(request, True)


DbSession = Annotated[Session, Depends(get_db, scope="function")]
ReadDbSession = Annotated[Session, Depends(get_read_db, scope="function")]
BusinessToday = Annotated[date, Depends(get_business_today)]
ReadOnlyFileStore = Annotated[FileStore, Depends(get_file_store)]


def allow_query(*names: str) -> Callable[[Request], None]:
    """A route dependency refusing unknown or repeated query parameters with
    ``422 unknown_query_parameter``. The parameter names are never echoed: a name could itself be
    personal data. Personal search values are accepted only in POST bodies (M5.2, decision T)."""
    allowed = frozenset(names)

    def check_query(request: Request) -> None:
        keys = [key for key, _ in request.query_params.multi_items()]
        if len(keys) != len(set(keys)) or not set(keys) <= allowed:
            raise ApiError(422, "unknown_query_parameter")

    return check_query
