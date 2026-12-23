import { afterEach, vi } from "vitest";

/**
 * A strict `fetch` mock for component and integration tests.
 *
 * - Handlers are registered per method and exact path: `api.on("GET", "/api/therapists", {...})`.
 *   A request is answered only by an exact (method, path) match.
 * - Every request is recorded (method, path, query, headers, parsed body).
 * - A request nobody registered, or one that breaks the rules below, is recorded as a violation
 *   and answered with a rejected promise. `src/test/setup.ts` fails the test in `afterEach` when
 *   a violation was recorded, even if the application swallowed the error.
 *
 * What protects URLs, honestly stated:
 * 1. Exact handler matching: a URL carrying a name or AMKA matches no handler, so it is an
 *    "unmatched request" and fails the test.
 * 2. A shape rule as a backstop (below). It is NOT a privacy guarantee on its own: an AMKA is
 *    "just a number" and a lowercase surname is "just a word", so both pass the shape rule.
 * 3. In Step 3 the API client gets a typed path builder that accepts numeric ids only; that is
 *    the real protection in application code. This mock only checks what the client sends.
 *
 * What the violation messages may contain: the method, a *sanitised route* (see
 * `describeRoute`) and a fixed rule name. Never a raw path, query key, query value, origin or
 * body. A path that breaks the shape rule is not described at all.
 *
 * Requests are only accepted for the test origin, without credentials in the URL, and with a
 * method from the allow-list (GET, HEAD, POST, PATCH, PUT, DELETE). `Request` objects are not
 * supported (their headers and body cannot be read synchronously), pass a URL string and an
 * init instead. All of these checks run before the request is recorded or matched to a handler.
 */

export interface RecordedRequest {
  method: string;
  path: string;
  query: Record<string, string>;
  headers: Record<string, string>;
  /** Parsed JSON; `undefined` when absent; `{ nonJsonBody: true }` for any other body. */
  body: unknown;
}

export interface MockReply {
  status?: number;
  body?: unknown;
  headers?: Record<string, string>;
}

type Handler = MockReply | ((request: RecordedRequest) => MockReply | Promise<MockReply>);

const TEST_ORIGIN = "http://127.0.0.1";
const PATH_RULE = /^\/api(\/[a-z][a-z-]*|\/\d+)*$/;
const QUERY_KEYS = new Set(["active", "offset", "limit"]);
const QUERY_VALUE_RULE = /^(true|false|\d{1,7})$/;

/** Route words of the API surface, safe to show in a message. Extend when routes are added. */
const KNOWN_WORDS = new Set([
  "api",
  "auth",
  "login",
  "logout",
  "session",
  "health",
  "therapists",
  "therapy-types",
  "activate",
  "deactivate",
  "patients",
  "search",
  "amka",
  "assignments",
  "end",
  "void",
]);

const ALLOWED_METHODS = new Set(["GET", "HEAD", "POST", "PATCH", "PUT", "DELETE"]);

/**
 * The method in canonical (upper-case) form, or null if it is not an allowed method. Only
 * ASCII letters are upper-cased (as the Fetch standard does), so a look-alike such as the long s
 * in "poſt" is rejected instead of turning into POST. Note: a real `fetch` leaves a lower-case
 * "patch" as it is (only the other methods are normalised) and servers may then refuse it; this
 * mock normalises it like the rest, so it cannot catch that mistake. Application code must send
 * the upper-case constants.
 */
function normalizeMethod(raw: unknown): string | null {
  if (raw === undefined) return "GET";
  if (typeof raw !== "string") return null;
  const method = raw.replace(/[a-z]/g, (letter) => letter.toUpperCase());
  return ALLOWED_METHODS.has(method) ? method : null;
}

const active = new Set<MockApi>();

/**
 * A route description that is safe to print: numeric segments become `:id`; a word is kept only
 * if it is a known API word or appears in a path registered on this mock, otherwise it becomes
 * `:segment` (it could be a surname). Only call it for a path that passed `PATH_RULE`.
 */
function describeRoute(path: string, vocabulary: ReadonlySet<string>): string {
  return path
    .split("/")
    .map((segment) => {
      if (segment === "") return segment;
      if (/^\d+$/.test(segment)) return ":id";
      return KNOWN_WORDS.has(segment) || vocabulary.has(segment) ? segment : ":segment";
    })
    .join("/");
}

export class MockApi {
  readonly requests: RecordedRequest[] = [];
  readonly violations: string[] = [];
  private handlers = new Map<string, Handler[]>();
  private vocabulary = new Set<string>();

  /** Register a handler. Several handlers for one route answer in order; the last one repeats. */
  on(method: string, path: string, handler: Handler): this {
    const key = `${method.toUpperCase()} ${path}`;
    this.handlers.set(key, [...(this.handlers.get(key) ?? []), handler]);
    for (const segment of path.split("/")) if (/^[a-z][a-z-]*$/.test(segment)) this.vocabulary.add(segment);
    return this;
  }

  /** Requests recorded for one route. */
  calls(method: string, path: string): RecordedRequest[] {
    return this.requests.filter((r) => r.method === method.toUpperCase() && r.path === path);
  }

  install(): this {
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, init?: RequestInit) => this.handle(input, init)));
    active.add(this);
    return this;
  }

  private async handle(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
    // L2: the method is checked first because every message below prints it. Only a value from
    // the allow-list is ever printed; an unknown one is reported generically and not echoed.
    const method = normalizeMethod(init?.method);
    if (method === null) {
      this.violations.push("request method is not allowed");
      throw new TypeError("mockApi: method not allowed");
    }

    // Low 1: a Request carries its own headers/body, which would be silently ignored below.
    if (typeof input !== "string" && !(input instanceof URL)) {
      this.violations.push(`${method}: Request objects are not supported by mockApi`);
      throw new TypeError("mockApi: unsupported input");
    }

    let url: URL;
    try {
      url = new URL(typeof input === "string" ? input : input.href, TEST_ORIGIN);
    } catch {
      this.violations.push(`${method}: URL cannot be parsed`);
      throw new TypeError("mockApi: invalid URL");
    }

    // L1: credentials do not change `origin`, so they are checked on their own. A browser's
    // fetch refuses such URLs. Neither the user name nor the password is recorded or printed.
    if (url.username !== "" || url.password !== "") {
      this.violations.push(`${method}: URL contains credentials`);
      throw new TypeError("mockApi: URL with credentials");
    }

    // M3: an absolute URL for another origin must never reach a same-path local handler. Nothing
    // of that URL (host, path, query) is recorded or printed.
    if (url.origin !== TEST_ORIGIN) {
      this.violations.push(`${method}: request to another origin`);
      throw new TypeError("mockApi: cross-origin request");
    }

    const entries = [...url.searchParams.entries()];
    const request: RecordedRequest = {
      method,
      path: url.pathname,
      query: Object.fromEntries(entries),
      headers: normalizeHeaders(init?.headers),
      body: parseBody(init?.body),
    };
    this.requests.push(request);

    // M1/M2: a raw path is never printed. A path that breaks the shape rule is not described.
    const pathAllowed = PATH_RULE.test(url.pathname);
    const route = pathAllowed ? ` ${describeRoute(url.pathname, this.vocabulary)}` : "";
    if (!pathAllowed) this.violations.push(`${method}: path breaks the URL privacy rule`);

    const keys = entries.map(([key]) => key);
    if (entries.some(([key, value]) => !QUERY_KEYS.has(key) || !QUERY_VALUE_RULE.test(value))) {
      this.violations.push(`${method}${route}: query breaks the URL privacy rule`);
    }
    if (new Set(keys).size !== keys.length) {
      // Low 3: the backend refuses repeated parameters; collapsing them would hide that
      this.violations.push(`${method}${route}: query repeats a parameter`);
    }

    const queue = this.handlers.get(`${method} ${url.pathname}`);
    if (!queue) {
      if (pathAllowed) this.violations.push(`unmatched request: ${method}${route}`);
      throw new TypeError("mockApi: no handler registered");
    }
    const handler = queue.length > 1 ? queue.shift()! : queue[0]!;
    const reply = typeof handler === "function" ? await handler(request) : handler;
    return toResponse(reply);
  }

  dispose(): void {
    active.delete(this);
  }
}

export function createMockApi(): MockApi {
  return new MockApi();
}

/** Called by `src/test/setup.ts` after every test. */
export function assertNoMockApiViolations(): void {
  const problems: string[] = [];
  for (const api of active) problems.push(...api.violations);
  active.clear();
  if (problems.length > 0) {
    throw new Error(`mockApi violations:\n${problems.join("\n")}`);
  }
}

function normalizeHeaders(headers: HeadersInit | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  new Headers(headers).forEach((value, key) => {
    out[key.toLowerCase()] = value;
  });
  return out;
}

/** Low 2: absent → undefined; JSON text → parsed; anything else (FormData, Blob, plain text …)
 *  → a marker. The content of a non-JSON body is never read or kept. */
function parseBody(body: BodyInit | null | undefined): unknown {
  if (body === undefined || body === null) return undefined;
  if (typeof body === "string") {
    try {
      return JSON.parse(body);
    } catch {
      return { nonJsonBody: true };
    }
  }
  return { nonJsonBody: true };
}

function toResponse(reply: MockReply): Response {
  const status = reply.status ?? 200;
  const headers = new Headers(reply.headers);
  if (status === 204 || status === 304 || reply.body === undefined) {
    return new Response(null, { status, headers });
  }
  headers.set("content-type", "application/json");
  return new Response(JSON.stringify(reply.body), { status, headers });
}

/** Vitest hook used by setup.ts (kept here so the mock owns its own cleanup rule). */
export function registerMockApiCleanup(): void {
  afterEach(() => assertNoMockApiViolations());
}
