/**
 * Error types of the API client.
 *
 * What an `ApiError` retains of an error response, and nothing else of the body:
 * `status`; `code` (only if it matches the 1..64 char snake_case pattern);
 * `retryAfterSeconds` (an integer 1..86400); `fieldErrors` (only for
 * `validation_error`: at most 20 entries, each `loc` at most 6 strings of at
 * most 64 chars, and `msg` at most 200 chars). `msg` is backend-authored text
 * kept as received (truncated); it is safe only because the backend promises
 * that validation messages never echo submitted values. No URL, header value,
 * token or request data is kept. Every `message` is fixed text (status and a
 * validated code at most), and `NetworkError` carries no `cause` because the
 * underlying error can contain the request URL.
 */

export interface FieldError {
  readonly loc: readonly string[];
  readonly msg: string;
}

const MAX_BODY_CHARS = 65536;
const CODE_PATTERN = /^[a-z][a-z0-9_]{0,63}$/;
const HEADER_SECONDS_PATTERN = /^\d{1,6}$/;
const MAX_RETRY_SECONDS = 86400;
const MAX_FIELD_ERRORS = 20;
const MAX_LOC_ITEMS = 6;
const MAX_LOC_CHARS = 64;
const MAX_MSG_CHARS = 200;

export class ClientError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ClientError";
  }
}

/** An HTTP error response was received. */
export class ApiError extends ClientError {
  readonly status: number;
  /** Open string from the backend envelope; null when absent or malformed. */
  readonly code: string | null;
  readonly retryAfterSeconds: number | null;
  /** Empty unless `code` is "validation_error". */
  readonly fieldErrors: readonly FieldError[];

  constructor(
    status: number,
    code: string | null,
    retryAfterSeconds: number | null,
    fieldErrors: readonly FieldError[],
  ) {
    super(code === null ? `HTTP ${status}` : `HTTP ${status} ${code}`);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.retryAfterSeconds = retryAfterSeconds;
    this.fieldErrors = fieldErrors;
  }
}

/** fetch rejected for a reason other than an abort. */
export class NetworkError extends ClientError {
  constructor() {
    super("Network request failed");
    this.name = "NetworkError";
  }
}

/** A 2xx response whose body could not be read as JSON. */
export class InvalidResponseError extends ClientError {
  readonly status: number;

  constructor(status: number) {
    super(`Invalid response (HTTP ${status})`);
    this.name = "InvalidResponseError";
    this.status = status;
  }
}

function asRecord(value: unknown): Record<string, unknown> | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  return value as Record<string, unknown>;
}

function parseEnvelope(bodyText: string): Record<string, unknown> | null {
  if (typeof bodyText !== "string" || bodyText.length > MAX_BODY_CHARS) return null;
  try {
    return asRecord(JSON.parse(bodyText));
  } catch {
    return null;
  }
}

function isRetrySeconds(value: number): boolean {
  return Number.isInteger(value) && value >= 1 && value <= MAX_RETRY_SECONDS;
}

function parseRetryAfter(
  envelope: Record<string, unknown> | null,
  header: string | null,
): number | null {
  const fromBody = envelope?.retry_after;
  if (typeof fromBody === "number" && isRetrySeconds(fromBody)) return fromBody;
  if (typeof header === "string" && HEADER_SECONDS_PATTERN.test(header)) {
    const seconds = Number(header);
    if (isRetrySeconds(seconds)) return seconds;
  }
  return null;
}

function parseFieldErrors(errors: unknown): FieldError[] {
  if (!Array.isArray(errors)) return [];
  const result: FieldError[] = [];
  for (const entry of errors.slice(0, MAX_FIELD_ERRORS)) {
    const item = asRecord(entry);
    if (item === null || !Array.isArray(item.loc)) continue;
    const loc = item.loc
      .filter((part): part is string => typeof part === "string")
      .slice(0, MAX_LOC_ITEMS)
      .map((part) => part.slice(0, MAX_LOC_CHARS));
    const msg = typeof item.msg === "string" ? item.msg.slice(0, MAX_MSG_CHARS) : "";
    result.push({ loc, msg });
  }
  return result;
}

/** Builds an ApiError from an error response. Never throws, whatever the input. */
export function parseErrorResponse(
  status: number,
  bodyText: string,
  retryAfterHeader: string | null,
): ApiError {
  const envelope = parseEnvelope(bodyText);
  const rawCode = envelope?.code;
  const code = typeof rawCode === "string" && CODE_PATTERN.test(rawCode) ? rawCode : null;
  const fieldErrors = code === "validation_error" ? parseFieldErrors(envelope?.errors) : [];
  return new ApiError(status, code, parseRetryAfter(envelope, retryAfterHeader), fieldErrors);
}
