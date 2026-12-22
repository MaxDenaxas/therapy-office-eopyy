# Current status

Updated 2026-12-22. Roadmap: `ARCHITECTURE.md` §8. Decisions: `DECISIONS.md`.

**Git baseline:** branch `main` at `719be51` (`Add Athens business date handling`), pushed; `main` = `origin/main` (0 ahead / 0 behind). `792cf2f`, `9f36102`, `7c7fb35`, `9d8770e` and `719be51` are all pushed. The M5.3 API and warnings work below is **uncommitted**.

## Milestones

- **M0–M4 committed** (`aa46d3b`); **M5.0 committed** (`33e4958`); **M5.1 committed** (`2a20cd3`).
- **M5.2 Patients committed** (`3056b41`), followed by two hardening commits: the validation-error key leak (`2f5343e`) and SQLite REPLACE delete guards via `recursive_triggers=ON` (`792cf2f`). Details: `ARCHITECTURE.md` §5.7, §5.10, §5.14, D-36–D-42.
- **M5.3 Therapist assignments:** database foundation (`9f36102`), core service (`7c7fb35`) and void-/date-aware usage and patient matching (`9d8770e`) and the timezone foundation (`719be51`) are **committed and pushed**. The read-only file store, template advisory check, assignment views and period warnings, the assignment API and the deactivation warnings are **implemented and reviewed, not committed** (next section). The M5.3 frontend is **not** implemented. M5.4–M5.7 follow.

## M5.3 assignment API and advisory warnings (uncommitted, awaiting approval)

Implemented in reviewed steps on top of `719be51`. No schema or migration change, no frontend change.

- **Read-only file store** (`app/storage.py`): `FileStore.existing(root)` creates nothing on disk (not even a missing root), keeps the Git-repository refusal and refuses `put_template`, `put_document`, `new_preview_dir` and `cleanup_previews` (`StorageError`). `create_app` stores only `app.state.file_store_root`; `app/api/deps.py` builds one per request (`get_file_store`, `ReadOnlyFileStore`).
- **Template advisory check** (`app/services/templates.py`): `NoMatchingTemplate` / `AmbiguousTemplates` carry `reason` and `template_ids` (messages unchanged); `template_check_for_patient(session, store, patient_id, *, on)` wraps `match_for_patient` and returns a warning code (`template_no_assignments`, `template_no_match`, `template_ambiguous`, `template_configuration_invalid`, `template_file_unusable`) with a fixed reason and template ids, never a message, file name or path.
- **Views and warnings** (`app/services/assignments.py`): `history_view` / `assignment_view` (one joined query; therapy type and therapist names, never patient data; ownership checked) with `status` by precedence voided → ended → upcoming → current on the caller's business date. `periods_overlapping` (inverted range refused). `warnings_for_assign` / `_end` / `_void`: affected range assign D → [D, ∞), end E → [E+1, ∞), void → none; one code per affected period (`period_unassigned` > `period_crosses_assignment_change` > `period_partly_unassigned` > `period_therapist_differs`; none when the stored therapist covers the window); `issued_ids` ⊆ `ids`, reopened draft periods count as not issued; template check on `valid_from` / `valid_to + 1` (skipped at the upper date bound) / the voided row's `valid_from`. Two queries for the period part, whatever the number of periods. No snapshot is changed and nothing is resynchronised.
- **Assignment API** (`app/api/assignments.py`, `app/schemas/assignments.py`): `GET/POST /api/patients/{pid}/assignments`, `POST …/{aid}/end`, `POST …/{aid}/void`; `protected_router`, no query parameters, no PATCH/DELETE; strict bodies (real integers, `YYYY-MM-DD` dates, unknown fields refused without naming them); another patient's assignment is 404. Errors: `not_found` 404, `invalid_value` 422, an explicit set of ten conflict codes 409; any other service code is re-raised (generic 500 via `CrashGuard`).
- **Deactivation warnings** (`app/services/assignments.py`, `app/services/reference.py`, `app/api/reference.py`): deactivating a therapist or therapy type returns `open_assignments` with the ids of its current and upcoming assignments (not voided, `valid_to` open or ≥ the Athens business date; one query). The active-template refusal still comes first; activation never warns; no assignment changes. `set_*_active` no longer takes `today`; `Saved.changed` is False only for an idempotent repeat, which runs no advisory.
- **Advisory isolation:** every route above with warnings commits the primary change itself (`db.commit()`), then computes the warnings in a fresh `Database.transaction(read_only=True)`. Any failure there (including opening the transaction) keeps the change and returns the fixed warning `advisory_unavailable`; only the exception type is logged. Mutation, refusal, unknown-id and commit failures are not caught by it.
- **Tests (new or extended):** `tests/assignments/test_api.py` (64), `test_views.py` (20), `test_warnings.py` (33), `tests/reference/test_open_assignment_warnings.py` (37), `tests/templates/test_template_check.py` (24), `tests/integration/test_file_store_wiring.py` (9), `tests/documents/test_pipeline_and_storage.py` (+8 read-only store tests).
- **Validation (2026-12-22, uncommitted working tree):** backend full suite **1799 passed**, 0 failed, 0 skipped (1604 + 195 new); ruff check clean and format clean (149 files); `check_repo.py --staged`, `--all`, `--history` passed, plus the guard's path and content checks over the 18 modified/untracked files, these two docs included (no problems); spike `test_spike.py` 27 passed; frontend typecheck, tests (4 passed) and build OK.
- **Deferred:** M5.3 frontend; `ARCHITECTURE.md` (§5.1/§5.3/§5.7/§8) and `DECISIONS.md` entries for the warning rules (planned D-44) and read-only store access (planned D-45). Non-blocking review notes: reference routes still accept unknown query parameters (pre-existing); the open-assignment date condition exists in both `open_assignment_ids` and `patient_usage` (a consistency test guards it); the module docstring of `app/services/assignments.py` still says to call `warnings_for_*` "in the same transaction", whereas the API calls them after the commit in a fresh read-only transaction.

## Timezone foundation: Europe/Athens business dates (committed `719be51`)

Approved convention (design review completed before implementation): **timestamps stay UTC; business calendar dates are `Europe/Athens`; no business operation derives "today" from a UTC date; Windows supported; `tzdata` required; fail closed if the zone cannot be loaded.** Details: `ARCHITECTURE.md` §5.15, D-43.

- `app/clock.py` (new): `business_date(moment) -> date` converts an instant to its Athens calendar date (naive = UTC by convention, as the application clock returns; aware values converted from their own offset; a plain `date` or anything else is a `TypeError`). Pure: never reads the system clock. `business_timezone()` loads `Europe/Athens` once (cached on success only) and raises `BusinessTimezoneUnavailable` if the zone is missing or broken; there is no fallback to UTC or local time.
- `app/api/deps.py`: `get_business_today` / `BusinessToday = Annotated[date, Depends(get_business_today)]`, the injected clock's instant as a business date (the dependency is evaluated once per request however often it is used; the application clock may still be read elsewhere in the same request, e.g. by authentication).
- `app/main.py`: `create_app` calls `business_timezone()` first: the application refuses to start without the zone.
- `backend/pyproject.toml`: runtime dependency `tzdata>=2024.1` (installed: 2026.6). **Existing environments must reinstall:** `python -m pip install -e ".[dev]"`.
- The three UTC-date sites are replaced: patient detail route (`clock().date()` → `BusinessToday`), `correct_amka` and `set_patient_active` (`now.date()` → `business_date(now)`). No service signature changed: `patient_usage(…, *, today)` and `match_for_patient(…, *, on)` are untouched.
- Unchanged: timestamp storage and serialisation (`updated_at`, `voided_at`, sessions, audit stay naive UTC), schema, migrations, data, assignment service, `spike/`.
- Tests: `tests/unit/test_clock.py` (31: UTC/Athens date differences, midnight boundaries in EET and EEST, 2026 DST days of 23/25 hours, spring-forward/fall-back boundaries and the repeated hour, aware/naive/no-offset inputs, fixed injected clocks, `tzdata` alone without a system database, load failures fail closed and are not cached, the app refuses to start, and an AST guard that no application code calls `.date()` on a clock value or `date.today()`), `tests/patients/test_business_dates.py` (14: deactivation warnings and `correct_amka`/`set_patient_active` use the Athens date, timestamps stay UTC, `BusinessToday` on fixed clocks including across midnight and DST, `BusinessToday` evaluated once per request when reused, the patient detail across Athens midnight in one live session, and a generic 500 without leaking anything if the zone disappears after startup).

Verified in the implementation session (2026-12-01): backend full suite **1604 passed**, 0 failed, 0 skipped (45 of them new); ruff check and format clean (141 files); `check_repo.py --staged`, `--all`, `--history` passed (plus the guard's path checks over the 3 untracked new files: no problems); spike `test_spike.py` 27 passed; frontend not run (no frontend file changed).

## M5.3 void-/date-aware usage and patient matching (committed `9d8770e`)

- `patients.patient_usage(session, patient_id, *, today)`: `today` is a **required** keyword (no default). `open_assignments` now counts non-voided assignments that are current or upcoming on `today` (`voided_at IS NULL AND (valid_to IS NULL OR valid_to >= today)`): ended and voided ones are not counted, future ones and those ending on `today` are. Every other count and the response shape are unchanged. Callers (since the timezone foundation): the patient detail route passes `BusinessToday`; `correct_amka` and `set_patient_active` pass `business_date(now)` from the `now` they already receive. The service never reads the system clock.
- `templates.match_for_patient(session, store, patient_id, *, on)`: `on` is a **required** keyword. It selects the assignments effective on that date (`voided_at IS NULL`, `valid_from <= on`, `valid_to` open or `>= on`) and then calls the unchanged `match_template`; `match_for_period` is unchanged; the no-assignment error text is unchanged. No application code calls it yet (only tests).
- As committed in `9d8770e`, "today" was the UTC date of the application clock (an interim step); the timezone foundation above replaces it with the `Europe/Athens` business date.
- No schema, migration, assignment-service or `match_template` change. Tests: `tests/assignments/test_patient_usage.py` (12), `tests/templates/test_match_for_patient.py` (13), one API test in `tests/patients/test_api.py`; the existing callers in `tests/patients/test_service.py`, `tests/templates/test_matching.py` and `tests/reference/test_service.py` now pass explicit dates.

## M5.3 core assignment service (`app/services/assignments.py`, committed `7c7fb35`)

- `assign(patient, therapy_type, therapist, valid_from)`: active patient, therapist and therapy type required (`not_found` / `inactive_*`). With an open-ended assignment: same therapist -> `already_assigned`; a start on or before its start -> `overlapping_assignment`; otherwise it is closed the day before the new start and the new one created, **atomically in a SAVEPOINT** inside the caller's `BEGIN IMMEDIATE` transaction (close flushed before the insert; a failed insert undoes the close at once). Without one, any overlap with non-voided history (including rows closed in the future) is refused; gaps are never filled. Past, current and future dates allowed within the approved range **2000-01-01 – 2100-12-31** (inclusive; out-of-range or non-date values are `invalid_value`, never clamped), enforced in the service for every date it accepts.
- `end(assignment, valid_to, *, patient_id)`: the owning patient is a **required** keyword and must be a real `int` (`None`, `bool` or any other value is `invalid_value`, checked before the lookup, so it can never switch the ownership check off; another patient's assignment is `not_found`); open, non-voided rows only (`not_open` / `voided`), `valid_to >= valid_from` (`invalid_value`); works for since-deactivated records; period snapshots untouched.
- `void(assignment, now, *, patient_id)`: owning patient required and validated as for `end`; a `now` with a UTC offset is converted to UTC, one without (naive, or a `tzinfo` whose `utcoffset()` is `None`) is UTC by convention and never shifted, microseconds kept; refused when already voided (`already_voided`) or used by any overlapping document period of that patient and therapy, any status (`assignment_in_use`, period ids). The row is kept; nothing else is reopened or rewritten.
- `assignment_for_window(patient, therapy_type, start, end)`: read-only; `covered` / `none` / `gap` / `changed` (changed wins over gap); `has_gap` = at least one day of the window is uncovered (always true for `none`); voided rows invisible; the sweep tracks "open-ended" separately from any real date. `history()` and `get_assignment()` (optional owning-patient check) are reads too.
- Errors carry stable codes and ids only; database refusals are mapped by fixed trigger text. Audit: `assignment.created` / `assignment.ended` (reason `reassigned` / `ended`) / `assignment.voided`, entity `therapist_assignments`, ids only; reads write nothing.
- Tests: `backend/tests/assignments/test_service.py` (104, real database: incl. the date bounds, the upper-boundary window, UTC conversion, mandatory ownership, the table-specific close-before-insert order, a SAVEPOINT-rollback proof and threaded `BEGIN IMMEDIATE` races checked against the no-overlap / one-open invariants).

## M5.3 database foundation (migration `0006_assignment_voids`)

- Additive, no table rebuild: column `therapist_assignments.voided_at` (nullable DATETIME) with CHECK `ck_therapist_assignments_voided_at_datetime`: NULL, or text of exactly 19 or 26 bytes shaped `YYYY-MM-DD HH:MM:SS` (as `CURRENT_TIMESTAMP` writes) or `YYYY-MM-DD HH:MM:SS.ffffff` (as SQLAlchemy writes: always six fraction digits), with a real calendar date (year ≥ 0001: SQLite's `date()` accepts year 0000, Python's `datetime` cannot read it), hour 00–23 and minute/second 00–59. `datetime()` is deliberately not applied to the whole value: on SQLite 3.45.3 it rolls `23:59:59.9995`+ on some 29th–31st days over to the next day (refusing legitimate SQLAlchemy timestamps) and accepts hour 24; byte length refuses hidden NUL-terminated data; `typeof` refuses numbers and BLOBs (a deterministic 2026–2028 sweep through the real table CHECK covers it). Existing rows get `voided_at = NULL`.
- The partial unique index `uq_therapist_assignments_one_open` is recreated `WHERE valid_to IS NULL AND voided_at IS NULL`: a voided open row no longer occupies the slot.
- Four triggers (intervals inclusive, `valid_to IS NULL` open-ended): `therapist_assignments_insert_check`, `therapist_assignments_fixed`, `therapist_assignments_void_unused`, `therapist_assignments_no_delete` (ARCHITECTURE §5.7). An earlier design note said five; the final rules need exactly these four (no UPDATE overlap check: the only allowed updates shrink an interval or void it).
- **Downgrade refusal:** downgrading `0006` refuses, before changing anything, while any assignment is voided (dropping `voided_at` would turn voided rows back into live, possibly overlapping history). Assignment ids only; nothing is modified. Without voided rows the downgrade works as before.
- **Atomicity:** the migration environment runs a whole upgrade in one transaction (`transactional_ddl`), so a `0006` preflight refusal during e.g. `0004` → head also rolls back `0005` (tested).
- **Preflight:** the upgrade refuses, before changing anything, if existing assignments of one patient and therapy already overlap. This was possible before `0006` (only the one-open-row index and `valid_to >= valid_from` existed). The error lists assignment ids only; nothing is repaired automatically.
- Tests: `backend/tests/db/test_assignment_guards.py` (raw SQL against the real schema), plus the trigger list in `test_engine_and_migrations.py`.
- **Void-aware reads:** `patient_usage` and `match_for_patient` exclude voided rows and apply dates since the usage/matching slice (see above).

## Latest verified results (M5.2, run in the implementation session)

| Check | Result |
|---|---|
| Backend pytest, full suite | 1304 passed, 0 failed, 0 skipped (1016 before M5.2 + 288 new, incl. the review fixes) |
| ruff check and format | clean (128 files) |
| `check_repo.py --staged`, `--all`, `--history` | passed (plus the guard's checks run over the 18 untracked new files: no problems) |
| Spike `test_spike.py` | 27 passed |
| Frontend | not run (no frontend file changed) |

## M5.2 in short

- Migration `0005_patient_guards`: one trigger (`patients_no_delete`), no table change. API: `/api/patients` (list, search via POST body, create, get, patch, AMKA correction, activate, deactivate; no DELETE), all protected.
- Lists and search results never contain a full AMKA (`PatientSummary` has no `amka` field). Search runs in a read-only transaction (`ReadDbSession`); a lock-contention test with a stale `last_seen_at` shows it answers while another connection holds `BEGIN IMMEDIATE`. `app.cli serve` turns off uvicorn's access log.
- Review fixes applied: lone surrogates refused (422, was a 500); list/search default to active patients (`active=false` for inactive); names need at least one letter (any script); the service's unknown-field error names no field.
- Open points: M5.3/M5.4/M6 must refuse new assignments, prescriptions and periods for inactive patients (D-41); M7's preview hash must include the patient fields.
- Known limitation (Decision W): names containing U+200C ZERO WIDTH NON-JOINER or U+200D ZERO WIDTH JOINER — used in some Persian and Indic spellings — are currently rejected with other Cf format characters. Supporting them between letters would require a separate explicit design decision.

## Privacy follow-up: unknown JSON keys echoed in validation errors (fixed, committed `2f5343e`)

**History.** Pre-existing (M5.0/M5.1), found during the M5.2 review and not part of M5.2. A request body with an unknown **key** got a 422 whose `loc` contained that key (Pydantic `extra_forbidden`; `app/errors.py` passed `loc` through), and a key could be personal data such as an AMKA. It affected the M5.1 therapy-type and therapist endpoints (`/api/therapy-types`, `/api/therapists`) and the M5.0 **public** `POST /api/auth/login`; the patient routes were not affected (their request schemas refuse unknown keys without naming them).

**Fix (committed in `2f5343e`).** Central, in `backend/app/errors.py` (`_safe_loc`): for `extra_forbidden` errors the last `loc` element, the unexpected key, is dropped *before* the existing 6-element cut, so `["body", "<key>"]` becomes `["body"]`. The response shape, status, messages, the 20-error cap and the locations of every other error (known fields, missing fields, query, path, JSON decode) are unchanged; no request schema changed.

**Tests.** `backend/tests/auth/test_validation_key_privacy.py` (13 tests): synthetic AMKA and Greek-name keys on therapy types and therapists (POST and PATCH), the public login and the patient routes (their own protection, unchanged) are never echoed and give `["body"]`; known-field errors keep their location; nested keys, deep locations and the error cap are covered through test-only routes. Run against the old behaviour, 8 of them fail. Full backend suite with the fix: **1317 passed**, 0 failed; ruff, `check_repo.py --all`/`--history` and the 27 spike tests pass.

**Status.** Committed (`2f5343e`). Remaining caveat: the guarantee covers keys as error *locations*. A future request model with a free-form `dict[str, X]` field could still put a client key in `loc` when a *value* fails validation; no schema has one today.

## Latest verified results (M5.1, run in the implementation session)

| Check | Result |
|---|---|
| Backend pytest, full suite | 1016 passed, 0 failed, 0 skipped (822 before M5.1 + 194 new, incl. the audit follow-ups) |
| ruff check and format | clean |
| `check_repo.py --all` and `--history` | passed |
| Spike `test_spike.py` | 27 passed |
| Frontend | not rerun (no frontend file changed in M5.1); M5.0 results: typecheck/build OK, 4 tests passed |

## M5.1 in short

- Migration `0004_reference_data_guards`: four triggers, no table change. API: `/api/therapy-types` and `/api/therapists` (list, create, get, patch, activate, deactivate; no DELETE), all protected.
- A therapy type or therapist used by an active template cannot be deactivated; therapist identity fields cannot change while an active template uses them; a therapy type's `code` is immutable once referenced; template matching refuses inactive types/therapists.
- Duplicate therapist names / licence numbers and duplicate therapy-type names are warnings.
- Open points for later milestones: whether M5.3/M6 services must also refuse inactive therapists/types (planned: yes); Q-05 (therapist change mid-period); U-05 (several EOPYY codes per therapy type, additive mapping table if needed). The permanent OCR/AI requirement is recorded as D-35.

## Required before the F2 template-library screens: a Template Management API

A **protected Template Management API must be implemented before the F2 template-library frontend screens.** It should support listing templates, registering templates, uploading new template versions, activating templates and deactivating templates, built on the existing `app/services/templates.py` lifecycle (no parallel workflow), on `protected_router()`, with the same conventions as M5.1 (JSON bodies rejecting unknown fields, stable error codes, audit entries with ids only, upload size/type limits from P-30). It is **not** part of M5.1 and is not yet scheduled as its own M5.x step: it must be planned before F2.

Until then there is **no HTTP or command-line way to manage templates**: `python -m app.cli` has only the `db`, `admin` and `serve` commands. Templates are managed by calling the Python services directly (`register_template`, `add_version`, `activate_template`, `deactivate_template` in `app/services/templates.py`; the tests under `backend/tests/templates/` show the calls). The M5.1 errors that say "deactivate the template first" therefore describe the Python workflow until that API exists.

## Accepted raw-database inconsistency (M5.1 audit)

The database does not stop a raw write from switching a template back on while one of its therapists or therapy types is inactive (there is deliberately **no fifth trigger**). The authoritative paths refuse it: `activate_template` ("… is inactive") and `match_template` / `match_for_period` / `match_for_patient` (`NoMatchingTemplate`). Documented by a test, `test_a_raw_reactivation_of_a_template_with_an_inactive_record_is_allowed_but_never_matched`.

## Known limitations (M5.0)

- A hand-started `uvicorn --host 0.0.0.0` cannot be refused at startup; non-loopback clients still get 403. Use `python -m app.cli serve`.
- Anyone on the machine can lock the login for up to 15 min by failing it; `admin set-password` clears it.
- Session lifetimes are constants, not settings. Individual failed logins are not audited (lockouts are).
- Database constraint errors outside the reference-data routes still give a generic 500 (M5.1 maps them for its own routes only).
- No login screen yet (F1). Response-time equality for unknown usernames is not measured by a test.

## Open questions still relevant

Q-03 (fewer dates than authorized: blocks issuing), Q-01/Q-06 (before real use), U-01–U-04 (before prescriptions, M5.4–M5.5). See `DECISIONS.md`.

## M5.0 review fixes (committed with M5.0, `33e4958`)

1. **Server log privacy:** an outermost `CrashGuard` (`app/errors.py`) answers unexpected errors itself, so uvicorn never logs the traceback and exception message; logs carry the exception type and a request id. Verified with a real uvicorn subprocess.
2. **No write lock for authenticated reads:** session checks run read-only; the once-a-minute `last_seen_at` refresh is a separate best-effort write (200 ms lock wait, skipped when busy).
3. **Route protection:** the structural test inspects every route, not only `/api`.
4. **Failed re-login keeps the session:** the old session is revoked only after the new one is created.

Still open (review Low findings, intentionally not fixed): interactive docs on by default (`THERAPY_ENVIRONMENT` defaults to `development`); CLI tracebacks on EOF/Ctrl-C and on a concurrent `admin create`; length check before NFC normalisation in `verify_password`.

## Required before M7 downloads or any WebSocket support

**Convert `app/security.py` from `BaseHTTPMiddleware` to a pure ASGI middleware before implementing M7 document downloads or any WebSocket support.** Two reasons:

- **WebSockets:** Starlette's `BaseHTTPMiddleware` passes every non-HTTP scope straight through (`scope["type"] != "http"`), so a WebSocket would skip the loopback-client, Host and Origin checks as well as the security headers. The application is and stays **HTTP-only**; the route-protection test reports any route without HTTP methods (the allow-list for them is empty). Supporting a WebSocket means rebuilding those checks for the `websocket` scope first.
- **Streaming:** `BaseHTTPMiddleware` ends a *streamed* response normally when its generator fails mid-way, so a client cannot tell the body was cut. No endpoint streams today. Issued PDFs/DOCX must not be streamed through this middleware; after the conversion this must be re-verified with a test. (A length-declared `FileResponse` may make truncation detectable, but that has not been verified.)