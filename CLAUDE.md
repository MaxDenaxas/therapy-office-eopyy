# CLAUDE.md

Guide for Claude Code sessions. Keep it short; details live in `docs/`.

## Project

Therapy Office: a local-first application for **one** Greek special-therapy center. The administrator (the only user) registers patients and prescriptions, plans therapy dates, and generates the monthly **EOPYY attestation documents** (DOCX + PDF) from predefined DOCX templates, preserving layout, signatures and stamps. Therapists have **no accounts**. Current center: three therapies, one therapist each, seven templates (one per combination, matched **exactly**) — all of this is data, never hard-coded.

## Stack (verified in `backend/pyproject.toml`, `frontend/package.json`)

- Backend: Python 3.12, FastAPI, Pydantic v2, SQLite + SQLAlchemy 2.x + Alembic, argon2-cffi, python-docx + lxml, pypdf, `holidays`, `tzdata`, LibreOffice headless (PDF). Tests: pytest (`httpx2` test client), ruff.
- Frontend: React 19, Vite, Tailwind 4, TypeScript, Vitest. Only a shell exists so far.

## Architecture (full detail: `docs/ARCHITECTURE.md`)

- `backend/app/models`, `migrations/`: schema, constraints and immutability triggers (the database enforces the rules, not only services).
- `app/documents/`: field-map driven DOCX rendering, byte-level integrity checks, PDF conversion. `app/storage.py`: content-addressed read-only file store.
- `app/scheduling/` (pure rules + solver) and `app/services/` (scheduling, templates): the caller owns the transaction.
- `app/auth/`, `app/api/`, `app/security.py`, `app/errors.py`: authentication, routes, request filter, privacy-safe errors (M5.0, `ARCHITECTURE.md` §5.10). `app/services/reference.py`, `app/api/reference.py`, `app/schemas/`: therapy types and therapists (M5.1, §5.12). `app/services/patients.py`, `app/api/patients.py`, `app/schemas/patients.py`, `app/text.py`: patients (M5.2, §5.14); patient search uses `ReadDbSession`, never combined with `DbSession`. `app/services/assignments.py`, `app/api/assignments.py`, `app/schemas/assignments.py`: therapist assignments (M5.3).
- **Advisory isolation (M5.3):** routes that return advisory warnings (assignment create/end/void, therapist and therapy-type deactivation) commit the primary change with `db.commit()` themselves, then compute warnings in a fresh `Database.transaction(read_only=True)`; any failure there becomes the fixed warning `advisory_unavailable` and only the exception type is logged. Services never catch broadly. Routes read files only through `ReadOnlyFileStore` (`FileStore.existing`: no mkdir, every write refused).
- **Time:** timestamps are UTC (the injected clock returns naive UTC); business dates are `Europe/Athens` calendar dates. Never take "today" from a UTC date (`now.date()`, `clock().date()`, `date.today()`): use `app.clock.business_date(now)` in services and the `BusinessToday` dependency in routes; services that work on dates take them as explicit arguments. Missing zone data fails closed (`tzdata` is required; Windows has no system zone database). See `ARCHITECTURE.md` §5.15.
- Every API router except the public allow-list in `app/main.py` must be built with `protected_router()`; `tests/auth/test_route_protection.py` fails otherwise. Routes get a DB session through `DbSession`.

## Rules

- **Never modify `spike/`** (frozen) unless explicitly told to.
- **No real data in the repo**: no real patient data, AMKA, templates, signatures, stamps, therapist licence details. Tests use synthetic fixtures built in code. Real files stay outside Git (`THERAPY_DATA_DIR` is refused inside a repo).
- Do not weaken database constraints, security checks, privacy protections or the repository guard without explicit approval. No passwords, tokens, AMKAs or names in logs, audit entries or error bodies; validation errors never echo values.
- No cloud infrastructure, no multi-user/therapist authentication, no LAN access, no unnecessary dependencies or infrastructure.
- Planned session dates are **not** proof that sessions occurred. Never claim EOPYY compliance. Quantities come only from the prescription, entered by the administrator.
- Issued documents are immutable (snapshot + template version kept; corrections are new versions).

## Workflow

Inspect before changing; follow existing conventions; make focused changes; add/update tests; run the checks below and report exact counts; do not fix unrelated issues. **Never commit or push without explicit approval after review.** Never discard or overwrite uncommitted user changes.

Checks (from `README.md` and the repo):

```bash
cd backend && .venv/Scripts/python.exe -m pytest        # full suite takes ~6 min
cd backend && ruff check . && ruff format --check .
cd frontend && npm run typecheck && npm test && npm run build
python tools/check_repo.py --staged     # repository safety guard (also run by the pre-commit hook)
python tools/check_repo.py --all
python tools/check_repo.py --history
cd spike && ../backend/.venv/Scripts/python.exe -m pytest test_spike.py
```

Environment notes: system `python` lacks the dependencies, use `backend/.venv`. If Vitest fails with "reading 'config'", `ELECTRON_RUN_AS_NODE` is set: run frontend commands from a normal shell. Long Bash heredocs may fail; write a script file instead. The hook is enabled with `git config core.hooksPath .githooks`.

## Git

Verify the branch and `git status` at session start; do not assume. At the time of writing: branch `main`, last commit `719be51` (`Add Athens business date handling`), **pushed**; local `main` = `origin/main` (0 ahead / 0 behind). `792cf2f`, `9f36102`, `7c7fb35`, `9d8770e` and `719be51` are all pushed. The rest of M5.3 (API, schemas, warnings, read-only file store) is **uncommitted** in the working tree, awaiting approval.

## Status

M0–M5.2 done and committed (M5.2 patients: `3056b41`), plus two hardening commits: the validation-error key leak (`2f5343e`) and SQLite REPLACE delete guards (`792cf2f`). M5.3 (therapist assignments): the **database foundation** (migration `0006_assignment_voids`: `voided_at` with CHECK, recreated partial unique index, four triggers, overlap preflight) is **committed** (`9f36102`). The **core service** (`app/services/assignments.py`: assign/reassign, end, void, `assignment_for_window`) is **committed** (`7c7fb35`). The void-/date-aware `patient_usage(…, *, today)` and `match_for_patient(…, *, on)` are **committed** (`9d8770e`). The **timezone foundation** (`app/clock.py`, `BusinessToday`, `tzdata`) is **committed and pushed** (`719be51`). The remaining M5.3 backend work is **implemented and reviewed, uncommitted**: read-only `FileStore.existing`, template advisory check (`template_check_for_patient`), assignment views/status and period warnings, the assignment API (`/api/patients/{pid}/assignments`: list, create, end, void), and the `open_assignments` deactivation warnings with post-commit advisory isolation. Not done: the M5.3 frontend, and the `ARCHITECTURE.md`/`DECISIONS.md` updates for the warning rules and read-only store access. M5.4–M5.7 remain. See `docs/current-status.md`.

## What to read

- Any milestone work: `docs/current-status.md`, then the milestone table in `docs/ARCHITECTURE.md` §8.
- Product or architecture change: `docs/ARCHITECTURE.md`, `docs/DECISIONS.md` (decisions D-, proposals P-, open questions Q-/U-), `docs/PRODUCT_REQUIREMENTS.md`.
- Security or auth: `ARCHITECTURE.md` §5.10, D-29–D-33 / P-46–P-52, then `app/auth/`, `app/security.py`, `app/api/deps.py`.
- Documents/templates/scheduling: the matching `ARCHITECTURE.md` section (§5) and the module's tests.
- Setup and commands: `README.md`. Do not load everything by default.
