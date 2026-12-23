/**
 * The one place that talks to the same-origin `/api`.
 *
 * Privacy rules: URLs are built only from fixed route words and numeric ids
 * (`apiPath`) plus an allow-list of non-personal query keys; no error message
 * contains the offending value, a URL, a header or any response content; the
 * CSRF token is sent only on unsafe methods; nothing is logged or stored.
 * There is no retry and no replay of a mutation.
 */

import { CSRF_HEADER, getCsrfToken } from "./csrf";
import { InvalidResponseError, NetworkError, parseErrorResponse } from "./errors";

export type Method = "GET" | "HEAD" | "POST" | "PATCH" | "PUT" | "DELETE";

export type ApiPath = string & { readonly __brand: "ApiPath" };

const METHODS: ReadonlySet<string> = new Set(["GET", "HEAD", "POST", "PATCH", "PUT", "DELETE"]);
const SEGMENT_PATTERN = /^[a-z][a-z-]*$/;
// One shared definition of a valid path: `/api` followed by route words and ids
// (1..10 digits, no leading zero, capped at MAX_ID). Used by apiPath() and request().
const API_PATH_PATTERN = /^\/api(\/[a-z][a-z-]*|\/[1-9]\d{0,9})*$/;
const NUMERIC_SEGMENT_PATTERN = /^\/[1-9]\d{0,9}$/;
const MAX_ID = 2147483647;
const MAX_QUERY_NUMBER = 9999999;

/**
 * Runtime check of a path before anything is sent. A TypeScript `as ApiPath`
 * cast proves nothing, so `request()` calls this on every path it receives.
 */
function isValidApiPath(path: unknown): boolean {
  if (typeof path !== "string" || !API_PATH_PATTERN.test(path)) return false;
  for (const part of path.split("/").slice(2)) {
    if (NUMERIC_SEGMENT_PATTERN.test(`/${part}`) && Number(part) > MAX_ID) return false;
  }
  return true;
}

/**
 * `apiPath("therapists", 12, "activate")` -> `/api/therapists/12/activate`.
 * Strings are fixed route words, never data; numbers are positive ids.
 */
export function apiPath(...segments: ReadonlyArray<string | number>): ApiPath {
  let path = "/api";
  for (const segment of segments) {
    if (typeof segment === "string" && SEGMENT_PATTERN.test(segment)) {
      path += `/${segment}`;
    } else if (
      typeof segment === "number" &&
      Number.isInteger(segment) &&
      segment >= 1 &&
      segment <= MAX_ID
    ) {
      path += `/${segment}`;
    } else {
      throw new TypeError("Invalid API path segment");
    }
  }
  if (!isValidApiPath(path)) throw new TypeError("Invalid API path segment");
  return path as ApiPath;
}

export const ALLOWED_QUERY_KEYS: ReadonlySet<string> = new Set(["active", "offset", "limit"]);

export type QueryParams = Readonly<Record<string, boolean | number | undefined>>;

export interface RequestOptions {
  query?: QueryParams;
  body?: unknown;
  signal?: AbortSignal;
}

function buildQueryString(query: QueryParams | undefined): string {
  if (query === undefined) return "";
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (!ALLOWED_QUERY_KEYS.has(key)) throw new TypeError("Query key is not allowed");
    if (value === undefined) continue;
    if (typeof value === "boolean") {
      params.append(key, value ? "true" : "false");
    } else if (
      typeof value === "number" &&
      Number.isInteger(value) &&
      value >= 0 &&
      value <= MAX_QUERY_NUMBER
    ) {
      params.append(key, String(value));
    } else {
      throw new TypeError("Invalid query value");
    }
  }
  const text = params.toString();
  return text === "" ? "" : `?${text}`;
}

function serialiseBody(body: unknown): string {
  let json: string | undefined;
  try {
    json = JSON.stringify(body);
  } catch {
    json = undefined;
  }
  if (typeof json !== "string") {
    throw new TypeError("Request body is not JSON-serialisable");
  }
  return json;
}

/**
 * True only for a genuine abort: an `AbortError` DOMException (what an abort
 * without a reason produces, as React Query does) or the very reason the
 * supplied signal was aborted with (fetch and body reads reject with it). An
 * unrelated error is not an abort just because the signal happens to be aborted.
 */
function isAbort(error: unknown, signal: AbortSignal | undefined): boolean {
  if (error instanceof DOMException && error.name === "AbortError") return true;
  return signal?.aborted === true && error === signal.reason;
}

/**
 * Sends one request and returns the parsed JSON body.
 *
 * The parsed body is cast to `T` WITHOUT any runtime validation: `T` is only a
 * promise by the caller. An empty body (204 or blank text) resolves to
 * `undefined`, which is NOT a `T`; callers that can see an empty body must
 * declare `T | undefined`, or use `unknown` and check the value themselves.
 * Conformance of responses to the backend contract is checked separately
 * (Step 10), not here.
 *
 * The path is validated at runtime before anything is read or sent; an invalid
 * one rejects with a TypeError that does not contain it. The API never
 * redirects, so `redirect: "error"` makes any redirect a failed request and
 * `mode: "same-origin"` refuses any cross-origin target; both surface as a
 * NetworkError, so no token follows a redirect to another URL.
 *
 * Rejects with ApiError (HTTP error), NetworkError (fetch failed),
 * InvalidResponseError (2xx with an unreadable body), TypeError (invalid
 * arguments) or, unchanged, the abort error when the request was aborted
 * (during fetch or while the body is read).
 */
export async function request<T = void>(
  method: Method,
  path: ApiPath,
  options: RequestOptions = {},
): Promise<T> {
  if (!isValidApiPath(path)) throw new TypeError("Invalid API path");
  if (typeof method !== "string" || !METHODS.has(method)) {
    throw new TypeError("Invalid HTTP method");
  }
  const safe = method === "GET" || method === "HEAD";
  const hasBody = options.body !== undefined;
  if (hasBody && safe) throw new TypeError("GET and HEAD requests cannot have a body");

  const url = `${path}${buildQueryString(options.query)}`;
  const headers: Record<string, string> = { Accept: "application/json" };
  const init: RequestInit = {
    method,
    credentials: "same-origin",
    cache: "no-store",
    redirect: "error",
    mode: "same-origin",
    headers,
  };
  if (hasBody) {
    init.body = serialiseBody(options.body);
    headers["Content-Type"] = "application/json";
  }
  if (!safe) {
    const token = getCsrfToken();
    if (token !== null) headers[CSRF_HEADER] = token;
  }
  const { signal } = options;
  if (signal !== undefined) init.signal = signal;

  let response: Response;
  try {
    response = await fetch(url, init);
  } catch (error) {
    if (isAbort(error, signal)) throw error;
    throw new NetworkError();
  }

  if (!response.ok) {
    let errorText = "";
    try {
      errorText = await response.text();
    } catch (error) {
      if (isAbort(error, signal)) throw error;
    }
    throw parseErrorResponse(response.status, errorText, response.headers.get("Retry-After"));
  }
  if (response.status === 204) return undefined as T;

  let text: string;
  try {
    text = await response.text();
  } catch (error) {
    if (isAbort(error, signal)) throw error;
    throw new InvalidResponseError(response.status);
  }
  if (text.trim() === "") return undefined as T;
  try {
    return JSON.parse(text) as T;
  } catch {
    throw new InvalidResponseError(response.status);
  }
}
