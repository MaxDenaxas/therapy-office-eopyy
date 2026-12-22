# ruff: noqa: F811  (imported fixtures are re-used as parameters, the pytest idiom)
"""Application wiring of the read-only file store (M5.3, step 3).

``create_app`` keeps only the configured root path; ``get_file_store`` builds a read-only
``FileStore.existing`` view per request. Nothing is created at startup, the normal (writable)
constructor is never used, the Git-repository refusal applies, and the file store's root is the
one configured data directory (no second setting).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import Depends

from app.api.deps import ReadOnlyFileStore, get_file_store
from app.config import Settings
from app.documents import StorageError
from app.main import create_app
from app.storage import FileStore
from tests.auth.conftest import auth_db_template, clock, data_dir, settings  # noqa: F401
from tests.conftest import REPO_ROOT
from tests.local_http import local_client


def tree(root):
    """Every entry under ``root`` with size and modification time (None if it does not exist)."""
    if not root.exists():
        return None
    return sorted(
        (p.relative_to(root).as_posix(), p.stat().st_size, p.stat().st_mtime_ns)
        for p in root.rglob("*")
    )


@pytest.fixture()
def no_writable_store(monkeypatch):
    """Any use of the normal constructor (which creates folders) fails the test."""

    def refuse(self, *_a, **_k):
        raise AssertionError("the writable FileStore must not be constructed")

    monkeypatch.setattr(FileStore, "__init__", refuse)


def test_the_root_is_the_configured_data_directory(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    app = create_app(settings)
    assert app.state.file_store_root == settings.data_dir  # one path setting, no duplicate


def test_creating_and_running_the_app_leaves_an_existing_data_directory_untouched(
    data_dir, settings, clock, no_writable_store
):
    before = tree(data_dir)
    assert not any(
        name.split("/")[0] in {"templates", "documents", "previews"} for name, *_ in before
    )
    app = create_app(settings, clock=clock)
    with local_client(app) as client:  # startup and shutdown (lifespan) included
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/auth/session").status_code == 200
    assert tree(data_dir) == before  # not one byte or timestamp changed
    with local_client(app) as client:  # a request that opens the database (WAL side files)
        assert client.get("/api/patients").status_code == 401
    for folder in ("templates", "documents", "previews"):
        assert not (data_dir / folder).exists()  # the store layout is still not prepared


def test_creating_the_app_creates_nothing_for_a_missing_data_directory(tmp_path, no_writable_store):
    missing = tmp_path / "not-yet"
    app = create_app(Settings(data_dir=missing))
    with local_client(app) as client:
        assert client.get("/api/health").status_code == 200
    assert not missing.exists()


def test_creating_the_app_does_not_populate_an_empty_data_directory(tmp_path, no_writable_store):
    data = tmp_path / "empty"
    data.mkdir()
    create_app(Settings(data_dir=data))
    assert list(data.iterdir()) == []


# ---------------------------------------------------------------- the dependency
def probe_app(settings):
    """The real app plus a throw-away route using the dependency (test only)."""
    app = create_app(settings)

    @app.get("/probe-store")
    def probe(store: ReadOnlyFileStore, same: FileStore = Depends(get_file_store)):
        return {
            "read_only": store.read_only,
            "root": str(store.root),
            "fresh_each_time": store is not same,  # one per request, but shared inside it
        }

    return app


def test_the_dependency_gives_a_read_only_store_on_the_configured_root(tmp_path, no_writable_store):
    data = tmp_path / "data"
    settings = Settings(data_dir=data)
    with local_client(probe_app(settings)) as client:
        body = client.get("/probe-store").json()
    assert body["read_only"] is True
    assert body["root"] == str(data.resolve())
    assert body["fresh_each_time"] is False  # FastAPI caches it within one request
    assert not data.exists()


def test_the_store_is_new_for_each_request(tmp_path):
    seen = []
    app = create_app(Settings(data_dir=tmp_path / "data"))

    @app.get("/probe-id")
    def probe(store: ReadOnlyFileStore):
        seen.append(id(store))
        return {}

    with local_client(app) as client:
        client.get("/probe-id")
        client.get("/probe-id")
    assert len(seen) == 2  # no module-level or app-level instance is shared


def test_the_dependency_store_refuses_writes(tmp_path):
    app = create_app(Settings(data_dir=tmp_path / "data"))
    store = get_file_store(SimpleNamespace(app=app))
    assert store.read_only is True
    with pytest.raises(StorageError, match="read-only"):
        store.new_preview_dir()
    assert not (tmp_path / "data").exists()


def test_the_dependency_keeps_the_git_repository_refusal(tmp_path):
    app = create_app(Settings(data_dir=tmp_path / "data"))
    app.state.file_store_root = REPO_ROOT / "storage"  # settings would refuse it; the store too
    with pytest.raises(StorageError, match="inside a Git repository"):
        get_file_store(SimpleNamespace(app=app))
    assert not (REPO_ROOT / "storage").exists()


def test_the_normal_file_store_is_unchanged(tmp_path):
    store = FileStore(tmp_path / "data")
    assert store.read_only is False
    assert {p.name for p in store.root.iterdir()} == {"templates", "documents", "previews"}
