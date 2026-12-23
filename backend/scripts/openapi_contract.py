"""Generate or verify the committed OpenAPI contract (``contracts/openapi.json``), G0.

    cd backend
    .venv/Scripts/python.exe -m scripts.openapi_contract --check   # exit 1 if it drifted
    .venv/Scripts/python.exe -m scripts.openapi_contract --write   # regenerate the snapshot

The schema comes from the real application factory (``app.main.create_app``) and its routers.
Building the application touches nothing on disk: the database is opened lazily and the file store
is never built at startup. The settings are fixed here: every field is given explicitly and the
settings ignore the environment and any ``.env`` file entirely (``_ContractSettings`` keeps only the
values passed in), so no ``THERAPY_*`` variable can change or break the result. The data directory
is a placeholder outside any repository that is never created and never appears in the schema.
The application's own ``Settings`` (and its validation) is unchanged.

Output is deterministic: ``json.dumps`` with sorted keys, two-space indentation, UTF-8 without
ASCII escaping, ``\\n`` line endings and one final newline. Comparison normalises line endings,
because Git may check the file out with CRLF on Windows (``contracts/.gitattributes`` asks for LF).

``--check`` never writes; the drift test (tests/contracts/test_openapi_contract.py) uses the same
functions and never writes either. Only ``--write`` changes the snapshot.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = REPO_ROOT / "contracts" / "openapi.json"


def contract_settings(environment: str = "development"):
    """Fixed, fully explicit settings, validated as usual, read from nothing but this call."""
    from app.config import Settings

    class _ContractSettings(Settings):
        @classmethod
        def settings_customise_sources(cls, settings_cls, init_settings, **_other_sources):
            return (init_settings,)  # no environment variables, no .env file, no secrets dir

    # A path that is never created or opened (the database and file store are lazy); it only
    # satisfies the settings' repository guard. It does not occur in the schema.
    placeholder = Path(tempfile.gettempdir()) / "therapy-office-openapi-contract"
    return _ContractSettings(
        environment=environment,
        data_dir=placeholder,
        host="127.0.0.1",
        port=8000,
        frontend_dist=None,
        log_level="INFO",
        soffice_path=None,
        pdf_timeout_seconds=120,
    )


def build_schema(environment: str = "development") -> dict:
    """The OpenAPI document of the real application, as FastAPI generates it."""
    from app.main import create_app

    return create_app(contract_settings(environment)).openapi()


def render(schema: dict) -> str:
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def generate(environment: str = "development") -> str:
    return render(build_schema(environment))


def read_snapshot(path: Path | None = None) -> str:
    return (path or SNAPSHOT).read_text(encoding="utf-8").replace("\r\n", "\n")


def diff(expected: str, actual: str, limit: int = 80) -> str:
    lines = list(
        difflib.unified_diff(
            expected.splitlines(),
            actual.splitlines(),
            "contracts/openapi.json (committed)",
            "contracts/openapi.json (generated)",
            lineterm="",
        )
    )
    more = f"\n... {len(lines) - limit} more diff lines" if len(lines) > limit else ""
    return "\n".join(lines[:limit]) + more


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="compare; never writes")
    mode.add_argument("--write", action="store_true", help="regenerate contracts/openapi.json")
    args = parser.parse_args(argv)

    generated = generate()
    if args.write:
        SNAPSHOT.parent.mkdir(exist_ok=True)
        with SNAPSHOT.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(generated)
        print(f"wrote {SNAPSHOT.relative_to(REPO_ROOT).as_posix()}")
        return 0
    if not SNAPSHOT.is_file():
        print("contracts/openapi.json is missing; run with --write", file=sys.stderr)
        return 1
    committed = read_snapshot()
    if committed != generated:
        print("OpenAPI contract drift: the application no longer matches", file=sys.stderr)
        print(diff(committed, generated), file=sys.stderr)
        print(
            "Review the change, then run: python -m scripts.openapi_contract --write",
            file=sys.stderr,
        )
        return 1
    print("contracts/openapi.json matches the application.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
