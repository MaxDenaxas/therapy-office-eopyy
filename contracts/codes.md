# API error and warning codes

Contract catalogue for the Therapy Office backend (G0). It documents the codes the **current
implementation** returns; it adds nothing that the code does not do. The OpenAPI contract is
[`openapi.json`](openapi.json), which documents every operation's statuses and error bodies
(section 3). This file adds what OpenAPI cannot express: every code with its meaning, the extra
fields per code, the warning codes and the exact meaning of their ids.

- Sources: `backend/app/errors.py`, `app/security.py`, `app/auth/dependencies.py`, `app/api/*.py`
  (the `_http` mappings and advisory helpers), `app/services/{reference,patients,assignments,templates}.py`.
- Checked by `backend/tests/contracts/test_codes_catalogue.py`: the machine-readable section at the
  end parses, matches the human-readable tables, and matches the implementation in both directions
  (every code here exists in the source; every code the source returns is here, with the status
  the source gives it).
- **Never personal data.** No error or warning carries a name, AMKA, note, submitted value, file
  name or path. Ids are database ids. The only free text is `message` (below).

## 1. Error responses

Every error is a JSON object with a `code`:

```json
{ "code": "<code>", "...": "additional fields listed per code" }
```

- `code` is **stable**: it is what the frontend should branch on and map to its own (Greek) text.
- `message` (on service errors: reference data, patients, assignments) is fixed **English**
  developer text chosen by the server. It is **not stable** and not meant to be shown as is. It
  never contains personal data; on reference-data errors it may name templates (template names are
  configuration, not personal data).
- Additional fields carry ids, counts or fixed codes only.

### 1.1 Request filter (`app/security.py`)

Runs on **every** request (API and frontend paths) before routing, in this order; the first
failure answers. Body: `{"code": ...}` only.

| Code | Status | When | Extra fields |
|---|---|---|---|
| `forbidden` | 403 | The TCP peer is not a loopback address. | — |
| `invalid_host` | 400 | The `Host` header does not name a loopback host (DNS-rebinding guard). | — |
| `origin_rejected` | 403 | Unsafe method (not GET/HEAD) without an `Origin` equal to the request's own origin, or with `Sec-Fetch-Site` other than `same-origin`. | — |
| `unsupported_media_type` | 415 | Unsafe `/api` request with a body whose `Content-Type` is not `application/json`. | — |

### 1.2 Authentication (`app/auth/dependencies.py`, `app/api/auth.py`)

| Code | Status | Operations | Meaning | Extra fields |
|---|---|---|---|---|
| `not_authenticated` | 401 | Every protected route (all except `GET /api/health`, `POST /api/auth/login`, `GET /api/auth/session`). | No live session: no cookie, a malformed, unknown, revoked, idle-expired or absolutely-expired session. The frontend should show the login. | — |
| `csrf_failed` | 403 | Every protected route with an unsafe method. | The `X-CSRF-Token` header is missing or does not match the session. Recover with `GET /api/auth/session`, which returns the current token. | — |
| `invalid_credentials` | 401 | `POST /api/auth/login` | Unknown username, wrong password, or no administrator exists — deliberately one answer for all three. | — |
| `login_locked` | 429 | `POST /api/auth/login` | Too many failed attempts (progressive lock). Also sent with a `Retry-After` header carrying the same seconds. | `retry_after` (integer seconds, ≥ 1) |

A failed or locked login leaves an existing session cookie untouched. `GET /api/auth/session`
never answers 401: without a live session it returns `200 {"authenticated": false}`.

### 1.3 Infrastructure and common handling (`app/errors.py`, `app/api/deps.py`)

| Code | Status | Operations | Meaning | Extra fields |
|---|---|---|---|---|
| `validation_error` | 422 | Any route that validates a body, path or query parameter. | The request does not satisfy the schema. | `errors`: list (at most 20) of `{"loc": [string, ...], "msg": string}`; `loc` has at most 6 parts. Submitted values are never echoed, and the unexpected key of an unknown-field error is dropped from `loc`. |
| `unknown_query_parameter` | 422 | Every `/api/patients…` route (including assignments). `GET /api/patients` allows only `active`, `offset`, `limit`; the others allow none. | An unknown or repeated query parameter. Its name is never echoed. | — |
| `service_unavailable` | 503 | Every route that opens the database: all except `GET /api/health`; `GET /api/auth/session` only when it is sent a well-formed session cookie. | The database file is missing, cannot be opened, or is not at the latest migration (fail closed). | — |
| `internal_error` | 500 | Any request. | An unexpected failure. Logged by exception type only. | `request_id` (16 hexadecimal characters; the same id is in the server log) |
| `not_found` | 404 | Unknown path (framework), plus the service cases in 1.4–1.6. | Nothing at this path, or the record does not exist. Framework 404s carry no `message`. | `message` on service 404s only |
| `method_not_allowed` | 405 | Any known path called with a method it does not have (no route has DELETE; reference data and patients have no PUT). | Framework 405 with an `Allow` header (Starlette lists the methods of the first route that matches the path, which may not be all of them). | — |

**Framework fallback codes (reserved).** `app/errors.py` maps any `HTTPException` that carries no
code of its own to a fixed code by status: `bad_request` (400), `conflict` (409),
`payload_too_large` (413), `too_many_requests` (429), and `error` for any status not in its table
(statuses 401, 403, 404, 405, 415, 422 and 503 map to the codes above). No current route or
middleware produces these five; they are documented so the frontend can treat them generically.

### 1.4 Reference data (`/api/therapy-types`, `/api/therapists`)

Every error here has `message`. Mapping: `not_found` → 404, `invalid_value`/`invalid_field` → 422,
any other service code → 409.

| Code | Status | Operations | Meaning | Extra fields |
|---|---|---|---|---|
| `not_found` | 404 | `GET`/`PATCH /{id}`, `POST /{id}/activate`, `POST /{id}/deactivate` | No therapy type / therapist with that id. | `message` |
| `duplicate_code` | 409 | `POST /api/therapy-types`, `PATCH /api/therapy-types/{type_id}` | Another therapy type has this `code`. | `message` |
| `duplicate_eopyy_code` | 409 | same | Another therapy type has this `eopyy_code`. | `message` |
| `code_locked` | 409 | `PATCH /api/therapy-types/{type_id}` | The code cannot change: records already use the therapy type. | `message`; `referenced_by` (list of table names: `prescription_items`, `period_therapies`, `template_configuration_items`, `therapist_assignments`) — absent if only the database trigger caught it |
| `in_use_by_active_template` | 409 | `POST /api/therapy-types/{type_id}/deactivate`, `POST /api/therapists/{therapist_id}/deactivate` | An active template uses it; deactivate the template first. Checked before any warning. | `message`; `templates` (list of `{"id": int, "name": string}`, the active templates) — absent if only the trigger caught it |
| `identity_locked` | 409 | `PATCH /api/therapists/{therapist_id}` | Identity fields (name, specialty, licence) cannot change while an active template uses the therapist. | `message`; `templates` as above — absent if only the trigger caught it |
| `constraint_violation` | 409 | create, update, activate, deactivate | Another database rule refused the write (generic). | `message` |
| `invalid_value` | 422 | create, update | Defensive: a required field empty or missing. The request schema refuses this first (`validation_error`), so it is not expected through the API. | `message` |
| `invalid_field` | 422 | create, update | Defensive: an unknown field. The request schema refuses it first (`validation_error`). | `message` |

### 1.5 Patients (`/api/patients`)

Every error here has `message`. Mapping: `not_found` → 404; `invalid_value`, `invalid_field`,
`invalid_query` → 422; any other service code → 409.

| Code | Status | Operations | Meaning | Extra fields |
|---|---|---|---|---|
| `not_found` | 404 | `GET`/`PATCH /api/patients/{patient_id}`, `POST …/amka`, `POST …/activate`, `POST …/deactivate` | No patient with that id. | `message` |
| `duplicate_amka` | 409 | `POST /api/patients`, `POST /api/patients/{patient_id}/amka` | Another patient already has this AMKA. | `message`; `patient_id` (the **other** patient's id), `active` (boolean, whether that patient is active) — both absent if only the unique index caught it |
| `amka_change_needs_confirmation` | 409 | `POST /api/patients/{patient_id}/amka` | Issued documents show the current AMKA; repeat with `acknowledge_issued_documents: true`. | `message`; `issued_documents` (integer count) |
| `constraint_violation` | 409 | create, update, AMKA correction, activate, deactivate | Another database rule refused the write (generic). | `message` |
| `invalid_query` | 422 | `POST /api/patients/search` | The name query has no letters or digits, or too many words. | `message` |
| `invalid_value` | 422 | create, update, AMKA correction, search | Defensive: the schema applies the same text rules first (`validation_error`). | `message` |
| `invalid_field` | 422 | create, update | Defensive: an unknown field (the schema refuses it first, without naming it). | `message` |
| `patient_not_deletable` | 409 | none | Defined in the service (database trigger mapping) but **not reachable**: there is no DELETE route. | `message` |

### 1.6 Therapist assignments (`/api/patients/{patient_id}/assignments`)

Every error here has `message`. Mapping: `not_found` → 404, `invalid_value` → 422, the ten codes
below → 409. Any other service code is a defect and becomes `internal_error` (500). An assignment
of another patient is `not_found`.

| Code | Status | Operations | Meaning | Extra fields |
|---|---|---|---|---|
| `not_found` | 404 | list, create, end, void | Unknown patient; on create also unknown therapy type or therapist; on end/void unknown assignment (or one of another patient). | `message` |
| `invalid_value` | 422 | create, end | A date outside 2000-01-01 – 2100-12-31, or an end date before the start date. | `message` |
| `inactive_patient` | 409 | create | The patient is inactive. | `message` |
| `inactive_therapy_type` | 409 | create | The therapy type is inactive. | `message` |
| `inactive_therapist` | 409 | create | The therapist is inactive. | `message` |
| `already_assigned` | 409 | create | This therapist already holds the open assignment of this therapy. | `message`; `assignment_id` (the open assignment) |
| `overlapping_assignment` | 409 | create | The dates overlap another assignment of this therapy, or a reassignment does not start after the open assignment's start. | `message`; `assignment_ids` (the conflicting assignments) — absent if only the database caught it |
| `not_open` | 409 | end | The assignment is already closed. | `message` |
| `voided` | 409 | end | The assignment is voided. | `message` |
| `already_voided` | 409 | void | The assignment is already voided. | `message` |
| `assignment_in_use` | 409 | void | A document period (any status) overlaps the assignment; it cannot be voided. | `message`; `period_ids` (those periods) — absent if only the trigger caught it |
| `constraint_violation` | 409 | create, end, void | Another database rule refused the write (generic). | `message` |

## 2. Warnings

Warnings ride on **successful** responses (`200`/`201`) in a `warnings` list. A warning never means
the change failed: **the mutation is committed** when a warning is returned. Lists may be empty.
Three envelopes exist, one per area:

| Envelope | Fields | Used by |
|---|---|---|
| `WarningOut` | `code`, `ids` (list of int, default `[]`) | reference data |
| `PatientWarningOut` | `code`, `ids` (list of int, default `[]`), `count` (int or null) | patients |
| `AdvisoryWarning` | `code`, `ids` (list of int), `issued_ids` (list of int), `on` (date or null), `reason` (string or null) | assignments |

### 2.1 Reference data (`WarningOut`)

| Code | Operations | Meaning | `ids` |
|---|---|---|---|
| `duplicate_name` | `POST /api/therapy-types`, `PATCH /api/therapy-types/{type_id}` | Another therapy type has the same Greek name (ignoring case, accents and spacing). | **therapy type** ids of the *other* therapy types with that name |
| `duplicate_full_name` | `POST /api/therapists`, `PATCH /api/therapists/{therapist_id}` | Another therapist has the same full name (ignoring case, accents and spacing). | **therapist** ids of the other therapists |
| `duplicate_license_no` | same | Another therapist has the same licence number (same folding). | **therapist** ids of the other therapists |
| `open_assignments` | `POST /api/therapy-types/{type_id}/deactivate`, `POST /api/therapists/{therapist_id}/deactivate` | The deactivated record still has open assignments (deactivation is allowed; nothing is changed on them). | **assignment** ids, across all patients: not voided and `valid_to` open or on/after today's Athens business date (statuses `current` and `upcoming`), ascending |
| `advisory_unavailable` | same | The deactivation was committed, but computing `open_assignments` failed. | always `[]` |

Deactivation warnings are computed **after** the deactivation is committed, in a separate
read-only transaction ("advisory isolation"); they are computed only when the record actually
changed (repeating a deactivation returns no warnings). Activation never warns. `GET` by id
always returns `warnings: []`.

### 2.2 Patients (`PatientWarningOut`)

Patient warnings are computed in the request's own transaction (no advisory isolation and no
`advisory_unavailable` here).

| Code | Operations | Meaning | `ids` | `count` |
|---|---|---|---|---|
| `possible_duplicate` | `POST /api/patients`, `PATCH /api/patients/{patient_id}` | Other patients have the same first, last and father's name (folded). | **patient** ids of the *other* patients, ascending | null |
| `issued_documents_show_previous_details` | `POST /api/patients/{patient_id}/amka` | The AMKA was corrected (confirmed); issued documents still show the previous one. | `[]` | number of issued documents |
| `open_assignments` | `POST /api/patients/{patient_id}/deactivate` | The deactivated patient still has open assignments (statuses `current`/`upcoming` on today's Athens business date). | `[]` | number of those assignments |
| `draft_prescriptions` | same | The deactivated patient has draft prescriptions. | `[]` | number of draft prescriptions |
| `unissued_periods` | same | The deactivated patient has document periods that are not issued. | `[]` | number of those periods |

Deactivation warnings appear only when the patient actually changed from active to inactive, in
the order `open_assignments`, `draft_prescriptions`, `unissued_periods`, each only when its count
is above zero.

> **Same code, two shapes.** `open_assignments` on a therapist/therapy-type deactivation carries
> assignment **ids** (`WarningOut`); on a patient deactivation it carries a **count** and empty
> `ids` (`PatientWarningOut`). Interpret it by the operation that returned it.

### 2.3 Therapist assignments (`AdvisoryWarning`)

Computed **after** the change is committed, in a separate read-only transaction. Order: period
warnings first, in the fixed order below, then at most one template warning.

**Period warnings** (`on` and `reason` are null). Returned by create and end, never by void (a void
is refused while any period overlaps). The affected range is `[valid_from, ∞)` for create and
`[valid_to + 1 day, ∞)` for end; the periods considered are the document periods (any status) of
**this patient** with **this therapy type** that overlap that range. One warning per code, listing
every period it applies to; each period gets at most one code, by precedence
`period_unassigned` > `period_crosses_assignment_change` > `period_partly_unassigned` >
`period_therapist_differs`, and none when one assignment covers the whole period with the
therapist stored in the period.

| Code | Meaning | `ids` | `issued_ids` |
|---|---|---|---|
| `period_therapist_differs` | The period is covered by one therapist, but not the one stored in the period. | **period** ids | subset of `ids` whose status is `issued` |
| `period_crosses_assignment_change` | More than one therapist covers the period's window. | **period** ids | same |
| `period_partly_unassigned` | One therapist, but some days of the window are uncovered. | **period** ids | same |
| `period_unassigned` | No assignment covers any day of the window. | **period** ids | same |

Ids not in `issued_ids` are periods that are not issued (`draft`, including reopened periods, or
`schedule_approved`). No stored period or document is changed.

**Template warnings** (`issued_ids` is `[]`; `on` is the date checked). Returned by create, end and
void. The check asks whether the patient's assignments effective on `on` match exactly one usable
template. `on` is `valid_from` (create), `valid_to + 1 day` (end; skipped when `valid_to` is
2100-12-31), or the voided assignment's `valid_from` (void). No warning when exactly one usable
template matches.

| Code | Meaning | `ids` | `reason` |
|---|---|---|---|
| `template_no_assignments` | The patient has no assignment effective on `on`. | `[]` | null |
| `template_no_match` | No active template matches the combination exactly. | `[]` | null |
| `template_ambiguous` | Several active templates match. | **template** ids of the matching templates | null |
| `template_configuration_invalid` | The matching template cannot be used. | **template** id of that template (one), or `[]` if its stored field map no longer parses | `inconsistent_configuration`, `inactive_record`, `invalid_version` or `map_mismatch` |
| `template_file_unusable` | The matching template's file cannot be used. | **template** id (one), or `[]` if the file could not be read at all | `missing`, `altered` or `unreadable` |

**Advisory failure.**

| Code | Meaning | Fields |
|---|---|---|
| `advisory_unavailable` | The change was committed, but computing the warnings failed (logged by exception type only). It replaces the whole warning list. | `ids` `[]`, `issued_ids` `[]`, `on` null, `reason` null |

## 3. What OpenAPI documents, and what it does not

- **Error statuses and bodies are documented per operation** (`openapi.json`), by
  `app/api/responses.py`. Each operation lists only the statuses it can return: 400, 403 and 500 for
  every operation; 415 for unsafe methods; 401 for protected routes; 503 for every operation that
  opens the database (all but `GET /api/health`); 404, 409 and 422 only where the operation can
  answer them, with the codes named in the status description. `tests/contracts/` checks this,
  operation by operation, against the catalogue below. The bodies are `ErrorCode` (`{"code"}`),
  `ServiceError` (`code`, `message` and the optional detail fields), `ApiValidationError`,
  `InternalError` and, for login, `LoginLocked`.
- **422 is the application's `validation_error` body**, `{"code", "errors": [{"loc", "msg"}]}`, not
  FastAPI's default `{"detail": [...]}`. It is a union where other 422 codes are reachable
  (`unknown_query_parameter`, `invalid_query`, `invalid_value`); the `code` tells the cases apart.
- **Not listed per operation:** 404 `not_found` for an unknown path and 405 `method_not_allowed`
  for a known path with another method. They are framework answers, not an outcome of one
  operation; `info.description` says so. The reserved fallback codes (`bad_request`, `conflict`,
  `payload_too_large`, `too_many_requests`, `error`) and the defensive codes (`invalid_field`, and
  `invalid_value` on reference data and patients) are never documented as responses, because
  nothing returns them through the API.
- **Documentation only.** These declarations change no status, header or body at runtime.
- **Warning codes** are typed as plain strings in OpenAPI (`code: string`), not enums.

## 4. Machine-readable catalogue

The JSON block between the two markers below is the machine-readable form of sections 1 and 2.
Parse it by taking the text between `<!-- codes:begin -->` and `<!-- codes:end -->` and removing
the ```` ```json ```` fence.

Schema (`catalogue_version` 1):

- `errors`: list, sorted by `code`, one entry per code (a code has exactly one HTTP status).
  - `code` (string), `status` (integer; `null` only for the fallback `error`, which is used for
    any status the fallback table does not name), `stable` (boolean: the code is part of the contract),
    `frontend` (boolean: intended for frontend handling; false only for reserved and
    unreachable codes).
  - `variants`: list of `{origin, operations, fields, headers, reachable}`:
    - `origin`: `security`, `auth`, `infrastructure`, `framework`, `reference`, `patients`,
      `assignments`.
    - `operations`: `"METHOD /path"` strings exactly as in `openapi.json`, or a token:
      `*` (every request, any path, before routing), `api:any` (any `/api` request),
      `api:unsafe` (every operation with an unsafe method, i.e. not GET/HEAD; never a safe one),
      `api:protected` (every route except the public allow-list), `api:unsafe-protected`
      (protected routes with an unsafe method), `api:database` (every route that opens the
      database), `api:validated` (every route that validates input).
    - `fields`: additional body fields besides `code` (names only; a field that can be absent is
      still listed).
    - `headers`: response headers that are part of the error.
    - `reachable`: `api` (returned through the HTTP API), `defensive` (mapped, but another check
      answers first), `reserved` (framework fallback, nothing produces it), `none` (defined, no
      route can reach it).
- `warnings`: list, sorted by `code`, one entry per code.
  - `code` (string), `variants`: list of `{origin, operations, envelope, ids, ids_scope,
    issued_ids, count, on, reasons, mutation_committed}`:
    - `envelope`: `WarningOut`, `PatientWarningOut` or `AdvisoryWarning`.
    - `ids`: the kind of id in `ids` — `assignment`, `period`, `template`, `patient`,
      `therapist`, `therapy_type`, or `none` (always empty).
    - `ids_scope`: one sentence on exactly which records the ids are (empty when `ids` is `none`).
    - `issued_ids`: true when `issued_ids` is used (a subset of `ids`).
    - `count`: true when `count` carries a number.
    - `on`: true when `on` carries the checked date.
    - `reasons`: the possible `reason` values (empty when `reason` is null).
    - `mutation_committed`: true — the warning accompanies a committed change.

<!-- codes:begin -->
```json
{
  "catalogue_version": 1,
  "errors": [
    {
      "code": "already_assigned",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments"], "fields": ["message", "assignment_id"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "already_voided",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "amka_change_needs_confirmation",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "patients", "operations": ["POST /api/patients/{patient_id}/amka"], "fields": ["message", "issued_documents"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "assignment_in_use",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "fields": ["message", "period_ids"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "bad_request",
      "status": 400,
      "stable": true,
      "frontend": false,
      "variants": [
        {"origin": "framework", "operations": ["api:any"], "fields": [], "headers": [], "reachable": "reserved"}
      ]
    },
    {
      "code": "code_locked",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "reference", "operations": ["PATCH /api/therapy-types/{type_id}"], "fields": ["message", "referenced_by"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "conflict",
      "status": 409,
      "stable": true,
      "frontend": false,
      "variants": [
        {"origin": "framework", "operations": ["api:any"], "fields": [], "headers": [], "reachable": "reserved"}
      ]
    },
    {
      "code": "constraint_violation",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapy-types", "PATCH /api/therapy-types/{type_id}", "POST /api/therapy-types/{type_id}/activate", "POST /api/therapy-types/{type_id}/deactivate", "POST /api/therapists", "PATCH /api/therapists/{therapist_id}", "POST /api/therapists/{therapist_id}/activate", "POST /api/therapists/{therapist_id}/deactivate"], "fields": ["message"], "headers": [], "reachable": "api"},
        {"origin": "patients", "operations": ["POST /api/patients", "PATCH /api/patients/{patient_id}", "POST /api/patients/{patient_id}/amka", "POST /api/patients/{patient_id}/activate", "POST /api/patients/{patient_id}/deactivate"], "fields": ["message"], "headers": [], "reachable": "api"},
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end", "POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "csrf_failed",
      "status": 403,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "auth", "operations": ["api:unsafe-protected"], "fields": [], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "duplicate_amka",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "patients", "operations": ["POST /api/patients", "POST /api/patients/{patient_id}/amka"], "fields": ["message", "patient_id", "active"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "duplicate_code",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapy-types", "PATCH /api/therapy-types/{type_id}"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "duplicate_eopyy_code",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapy-types", "PATCH /api/therapy-types/{type_id}"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "error",
      "status": null,
      "stable": true,
      "frontend": false,
      "variants": [
        {"origin": "framework", "operations": ["api:any"], "fields": [], "headers": [], "reachable": "reserved"}
      ]
    },
    {
      "code": "forbidden",
      "status": 403,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "security", "operations": ["*"], "fields": [], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "identity_locked",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "reference", "operations": ["PATCH /api/therapists/{therapist_id}"], "fields": ["message", "templates"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "in_use_by_active_template",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapy-types/{type_id}/deactivate", "POST /api/therapists/{therapist_id}/deactivate"], "fields": ["message", "templates"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "inactive_patient",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "inactive_therapist",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "inactive_therapy_type",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "internal_error",
      "status": 500,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "infrastructure", "operations": ["*"], "fields": ["request_id"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "invalid_credentials",
      "status": 401,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "auth", "operations": ["POST /api/auth/login"], "fields": [], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "invalid_field",
      "status": 422,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapy-types", "PATCH /api/therapy-types/{type_id}", "POST /api/therapists", "PATCH /api/therapists/{therapist_id}"], "fields": ["message"], "headers": [], "reachable": "defensive"},
        {"origin": "patients", "operations": ["POST /api/patients", "PATCH /api/patients/{patient_id}"], "fields": ["message"], "headers": [], "reachable": "defensive"}
      ]
    },
    {
      "code": "invalid_host",
      "status": 400,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "security", "operations": ["*"], "fields": [], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "invalid_query",
      "status": 422,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "patients", "operations": ["POST /api/patients/search"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "invalid_value",
      "status": 422,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapy-types", "PATCH /api/therapy-types/{type_id}", "POST /api/therapists", "PATCH /api/therapists/{therapist_id}"], "fields": ["message"], "headers": [], "reachable": "defensive"},
        {"origin": "patients", "operations": ["POST /api/patients", "PATCH /api/patients/{patient_id}", "POST /api/patients/{patient_id}/amka", "POST /api/patients/search"], "fields": ["message"], "headers": [], "reachable": "defensive"},
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "login_locked",
      "status": 429,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "auth", "operations": ["POST /api/auth/login"], "fields": ["retry_after"], "headers": ["Retry-After"], "reachable": "api"}
      ]
    },
    {
      "code": "method_not_allowed",
      "status": 405,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "framework", "operations": ["api:any"], "fields": [], "headers": ["Allow"], "reachable": "api"}
      ]
    },
    {
      "code": "not_authenticated",
      "status": 401,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "auth", "operations": ["api:protected"], "fields": [], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "not_found",
      "status": 404,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "framework", "operations": ["api:any"], "fields": [], "headers": [], "reachable": "api"},
        {"origin": "reference", "operations": ["GET /api/therapy-types/{type_id}", "PATCH /api/therapy-types/{type_id}", "POST /api/therapy-types/{type_id}/activate", "POST /api/therapy-types/{type_id}/deactivate", "GET /api/therapists/{therapist_id}", "PATCH /api/therapists/{therapist_id}", "POST /api/therapists/{therapist_id}/activate", "POST /api/therapists/{therapist_id}/deactivate"], "fields": ["message"], "headers": [], "reachable": "api"},
        {"origin": "patients", "operations": ["GET /api/patients/{patient_id}", "PATCH /api/patients/{patient_id}", "POST /api/patients/{patient_id}/amka", "POST /api/patients/{patient_id}/activate", "POST /api/patients/{patient_id}/deactivate"], "fields": ["message"], "headers": [], "reachable": "api"},
        {"origin": "assignments", "operations": ["GET /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end", "POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "not_open",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments/{assignment_id}/end"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "origin_rejected",
      "status": 403,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "security", "operations": ["api:unsafe"], "fields": [], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "overlapping_assignment",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments"], "fields": ["message", "assignment_ids"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "patient_not_deletable",
      "status": 409,
      "stable": true,
      "frontend": false,
      "variants": [
        {"origin": "patients", "operations": [], "fields": ["message"], "headers": [], "reachable": "none"}
      ]
    },
    {
      "code": "payload_too_large",
      "status": 413,
      "stable": true,
      "frontend": false,
      "variants": [
        {"origin": "framework", "operations": ["api:any"], "fields": [], "headers": [], "reachable": "reserved"}
      ]
    },
    {
      "code": "service_unavailable",
      "status": 503,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "infrastructure", "operations": ["api:database"], "fields": [], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "too_many_requests",
      "status": 429,
      "stable": true,
      "frontend": false,
      "variants": [
        {"origin": "framework", "operations": ["api:any"], "fields": [], "headers": [], "reachable": "reserved"}
      ]
    },
    {
      "code": "unknown_query_parameter",
      "status": 422,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "infrastructure", "operations": ["GET /api/patients", "POST /api/patients", "POST /api/patients/search", "GET /api/patients/{patient_id}", "PATCH /api/patients/{patient_id}", "POST /api/patients/{patient_id}/amka", "POST /api/patients/{patient_id}/activate", "POST /api/patients/{patient_id}/deactivate", "GET /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end", "POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "fields": [], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "unsupported_media_type",
      "status": 415,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "security", "operations": ["api:unsafe"], "fields": [], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "validation_error",
      "status": 422,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "infrastructure", "operations": ["api:validated"], "fields": ["errors"], "headers": [], "reachable": "api"}
      ]
    },
    {
      "code": "voided",
      "status": 409,
      "stable": true,
      "frontend": true,
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments/{assignment_id}/end"], "fields": ["message"], "headers": [], "reachable": "api"}
      ]
    }
  ],
  "warnings": [
    {
      "code": "advisory_unavailable",
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapy-types/{type_id}/deactivate", "POST /api/therapists/{therapist_id}/deactivate"], "envelope": "WarningOut", "ids": "none", "ids_scope": "", "issued_ids": false, "count": false, "on": false, "reasons": [], "mutation_committed": true},
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end", "POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "envelope": "AdvisoryWarning", "ids": "none", "ids_scope": "", "issued_ids": false, "count": false, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "draft_prescriptions",
      "variants": [
        {"origin": "patients", "operations": ["POST /api/patients/{patient_id}/deactivate"], "envelope": "PatientWarningOut", "ids": "none", "ids_scope": "", "issued_ids": false, "count": true, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "duplicate_full_name",
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapists", "PATCH /api/therapists/{therapist_id}"], "envelope": "WarningOut", "ids": "therapist", "ids_scope": "The other therapists whose full name folds to the same text.", "issued_ids": false, "count": false, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "duplicate_license_no",
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapists", "PATCH /api/therapists/{therapist_id}"], "envelope": "WarningOut", "ids": "therapist", "ids_scope": "The other therapists whose licence number folds to the same text.", "issued_ids": false, "count": false, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "duplicate_name",
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapy-types", "PATCH /api/therapy-types/{type_id}"], "envelope": "WarningOut", "ids": "therapy_type", "ids_scope": "The other therapy types whose Greek name folds to the same text.", "issued_ids": false, "count": false, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "issued_documents_show_previous_details",
      "variants": [
        {"origin": "patients", "operations": ["POST /api/patients/{patient_id}/amka"], "envelope": "PatientWarningOut", "ids": "none", "ids_scope": "", "issued_ids": false, "count": true, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "open_assignments",
      "variants": [
        {"origin": "reference", "operations": ["POST /api/therapy-types/{type_id}/deactivate", "POST /api/therapists/{therapist_id}/deactivate"], "envelope": "WarningOut", "ids": "assignment", "ids_scope": "Assignments of the deactivated therapist or therapy type, across all patients, not voided and with valid_to open or on/after today's Athens business date (current and upcoming), ascending.", "issued_ids": false, "count": false, "on": false, "reasons": [], "mutation_committed": true},
        {"origin": "patients", "operations": ["POST /api/patients/{patient_id}/deactivate"], "envelope": "PatientWarningOut", "ids": "none", "ids_scope": "", "issued_ids": false, "count": true, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "period_crosses_assignment_change",
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end"], "envelope": "AdvisoryWarning", "ids": "period", "ids_scope": "Document periods (any status) of this patient with this therapy type overlapping the affected range, whose window is covered by more than one therapist.", "issued_ids": true, "count": false, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "period_partly_unassigned",
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end"], "envelope": "AdvisoryWarning", "ids": "period", "ids_scope": "Document periods (any status) of this patient with this therapy type overlapping the affected range, covered by one therapist with some days uncovered.", "issued_ids": true, "count": false, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "period_therapist_differs",
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end"], "envelope": "AdvisoryWarning", "ids": "period", "ids_scope": "Document periods (any status) of this patient with this therapy type overlapping the affected range, fully covered by one therapist other than the one stored in the period.", "issued_ids": true, "count": false, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "period_unassigned",
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end"], "envelope": "AdvisoryWarning", "ids": "period", "ids_scope": "Document periods (any status) of this patient with this therapy type overlapping the affected range, with no day of their window covered by an assignment.", "issued_ids": true, "count": false, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "possible_duplicate",
      "variants": [
        {"origin": "patients", "operations": ["POST /api/patients", "PATCH /api/patients/{patient_id}"], "envelope": "PatientWarningOut", "ids": "patient", "ids_scope": "The other patients whose first, last and father's names all fold to the same text, ascending.", "issued_ids": false, "count": false, "on": false, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "template_ambiguous",
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end", "POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "envelope": "AdvisoryWarning", "ids": "template", "ids_scope": "The active templates that all match the patient's assignments effective on the date in on.", "issued_ids": false, "count": false, "on": true, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "template_configuration_invalid",
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end", "POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "envelope": "AdvisoryWarning", "ids": "template", "ids_scope": "The one matching template that cannot be used; empty when its stored field map no longer parses.", "issued_ids": false, "count": false, "on": true, "reasons": ["inactive_record", "inconsistent_configuration", "invalid_version", "map_mismatch"], "mutation_committed": true}
      ]
    },
    {
      "code": "template_file_unusable",
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end", "POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "envelope": "AdvisoryWarning", "ids": "template", "ids_scope": "The one matching template whose file cannot be used; empty when the file could not be read at all.", "issued_ids": false, "count": false, "on": true, "reasons": ["altered", "missing", "unreadable"], "mutation_committed": true}
      ]
    },
    {
      "code": "template_no_assignments",
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end", "POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "envelope": "AdvisoryWarning", "ids": "none", "ids_scope": "", "issued_ids": false, "count": false, "on": true, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "template_no_match",
      "variants": [
        {"origin": "assignments", "operations": ["POST /api/patients/{patient_id}/assignments", "POST /api/patients/{patient_id}/assignments/{assignment_id}/end", "POST /api/patients/{patient_id}/assignments/{assignment_id}/void"], "envelope": "AdvisoryWarning", "ids": "none", "ids_scope": "", "issued_ids": false, "count": false, "on": true, "reasons": [], "mutation_committed": true}
      ]
    },
    {
      "code": "unissued_periods",
      "variants": [
        {"origin": "patients", "operations": ["POST /api/patients/{patient_id}/deactivate"], "envelope": "PatientWarningOut", "ids": "none", "ids_scope": "", "issued_ids": false, "count": true, "on": false, "reasons": [], "mutation_committed": true}
      ]
    }
  ]
}
```
<!-- codes:end -->
