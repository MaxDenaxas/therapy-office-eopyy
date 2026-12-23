# API contracts

Version-controlled contract of the backend API as it is implemented (G0). The backend owns this
folder; the frontend reads it.

| File | What it is | Kept in step by |
|---|---|---|
| [`openapi.json`](openapi.json) | OpenAPI 3.1 document generated from the real FastAPI application (`app.main.create_app`): every route, request and response schema. | `backend/tests/contracts/test_openapi_contract.py` (drift test), `test_openapi_error_responses.py` (error statuses and bodies per operation, checked against `codes.md` and real responses) |
| [`codes.md`](codes.md) | Every error and warning code the API returns, with statuses, extra fields and id semantics, plus a machine-readable JSON block. | `backend/tests/contracts/test_codes_catalogue.py` |

`openapi.json` documents each operation's error statuses and bodies (see `codes.md` §3);
`codes.md` adds every code's meaning, extra fields and the warning id semantics.

## Verify

From `backend/` (the project virtual environment has the dependencies):

```bash
.venv/Scripts/python.exe -m scripts.openapi_contract --check    # exit 1 + diff on drift; never writes
.venv/Scripts/python.exe -m pytest tests/contracts tests/auth/test_auth_response_schemas.py
```

Both also run in the full backend suite (`python -m pytest`).

## Regenerate after an intended API change

```bash
cd backend
.venv/Scripts/python.exe -m scripts.openapi_contract --write
git diff ../contracts/openapi.json     # review: every change must be intended
```

Then update `codes.md` if codes, statuses, fields or warnings changed (its test names what is
missing), and commit the snapshot together with the code change. Tests never rewrite the snapshot.

## Determinism

The generator builds the application with fixed settings (no `.env`, a placeholder data directory
that is never created and never appears in the output), so neither the machine nor the
environment changes the result; `production` and `development` give the same document. Output:
sorted keys, two-space indentation, UTF-8, LF line endings, final newline. `.gitattributes` here
keeps LF on checkout; the comparison also ignores CRLF.
