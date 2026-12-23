import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createMockApi } from "../test/mockApi";
import { CSRF_HEADER, clearCsrfToken, setCsrfToken } from "./csrf";
import { ALLOWED_QUERY_KEYS, apiPath, request, type ApiPath, type Method, type QueryParams } from "./client";
import { ApiError, ClientError, InvalidResponseError, NetworkError } from "./errors";

// ---------------------------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------------------------

type Init = RequestInit & { headers: Record<string, string> };

const TOKEN = "tok_SYNTHETIC-0123456789";
const OBVIOUSLY_FAKE_AMKA = 12345678901; // 11 digits, must never become a path segment

function jsonResponse(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(body), { status, headers });
}

function textResponse(text: string, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(text, { status, headers });
}

/** Stubs `fetch` with a spy; the default answer is `{}` with status 200. */
function stubFetch(impl?: (url: string, init: Init) => Promise<Response> | Response) {
  const fn = vi.fn(async (url: string, init: Init) => (impl ? impl(url, init) : jsonResponse({})));
  vi.stubGlobal("fetch", fn);
  return fn;
}

function call(fn: ReturnType<typeof stubFetch>, index = 0): { url: string; init: Init } {
  const args = fn.mock.calls[index];
  if (!args) throw new Error(`fetch was not called ${index + 1} time(s)`);
  return { url: args[0], init: args[1] };
}

async function caught(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  throw new Error("expected the promise to reject");
}

function thrown(fn: () => unknown): unknown {
  try {
    fn();
  } catch (error) {
    return error;
  }
  throw new Error("expected the function to throw");
}

const lowerKeys = (headers: Record<string, string>) => Object.keys(headers).map((k) => k.toLowerCase()).sort();
const P = apiPath("therapists");

// ---------------------------------------------------------------------------------------------
// guards: no logging, no storage, token reset, for EVERY test in this file
// ---------------------------------------------------------------------------------------------

const consoleMethods = ["log", "info", "warn", "error", "debug", "trace", "dir", "table"] as const;
let consoleSpies: ReturnType<typeof vi.spyOn>[] = [];
let setItem: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  clearCsrfToken();
  window.localStorage.clear();
  window.sessionStorage.clear();
  consoleSpies = consoleMethods.map((m) => vi.spyOn(console, m).mockImplementation(() => undefined));
  setItem = vi.spyOn(Storage.prototype, "setItem");
});

afterEach(() => {
  const logged = consoleSpies.filter((spy) => spy.mock.calls.length > 0).length;
  const stored = setItem.mock.calls.length + window.localStorage.length + window.sessionStorage.length;
  const cookie = document.cookie;
  vi.restoreAllMocks();
  clearCsrfToken();
  expect(logged, "console.* must never be called by the client").toBe(0);
  expect(stored, "nothing may be written to web storage").toBe(0);
  expect(cookie, "no cookie may be written").toBe("");
});

// ---------------------------------------------------------------------------------------------
// apiPath
// ---------------------------------------------------------------------------------------------

describe("apiPath", () => {
  it.each([
    [[], "/api"],
    [["health"], "/api/health"],
    [["therapists"], "/api/therapists"],
    [["therapy-types"], "/api/therapy-types"],
    [["therapists", 12, "activate"], "/api/therapists/12/activate"],
    [["patients", 1, "assignments", 2147483647, "void"], "/api/patients/1/assignments/2147483647/void"],
    [["auth", "login"], "/api/auth/login"],
    [[1], "/api/1"],
  ] as const)("builds %j as %s", (segments, expected) => {
    expect(apiPath(...(segments as ReadonlyArray<string | number>))).toBe(expected);
  });

  it("builds a plain string that fetch can use", () => {
    expect(typeof apiPath("health")).toBe("string");
  });

  it.each([
    ["empty string", ""],
    ["upper case", "Therapists"],
    ["inner upper case", "therApists"],
    ["digits in a string", "ther4pists"],
    ["a numeric string", "12"],
    ["an AMKA-like numeric string", "00000000000"],
    ["a slash", "a/b"],
    ["a leading slash", "/therapists"],
    ["a trailing slash", "therapists/"],
    ["double slash", "therapists//activate"],
    ["a dot", "."],
    ["dot dot", ".."],
    ["a dot inside", "a.b"],
    ["traversal", "../auth"],
    ["encoded slash", "a%2fb"],
    ["encoded dot dot", "%2e%2e"],
    ["percent", "%"],
    ["question mark", "a?x=1"],
    ["hash", "a#frag"],
    ["backslash", "a\\b"],
    ["underscore", "a_b"],
    ["leading hyphen", "-a"],
    ["a lone hyphen", "-"],
    ["a space", "a b"],
    ["a leading space", " a"],
    ["a trailing space", "a "],
    ["a trailing newline", "abc\n"],
    ["a tab", "a\tb"],
    ["a NUL", "a\u0000"],
    ["Greek letters", "θεραπευτές"],
    ["accented letter", "café"],
    ["full-width letters", "ａｂｃ"],
    ["a colon", "http:"],
    ["an at sign", "a@b"],
  ])("rejects a segment with %s", (_n, segment) => {
    const error = thrown(() => apiPath("therapists", segment));
    expect(error).toBeInstanceOf(TypeError);
    if (segment.length >= 3) expect((error as Error).message).not.toContain(segment);
  });

  it.each([
    ["zero", 0],
    ["negative zero", -0],
    ["negative", -1],
    ["a fraction", 1.5],
    ["a tiny fraction", 0.1],
    ["NaN", Number.NaN],
    ["Infinity", Number.POSITIVE_INFINITY],
    ["-Infinity", Number.NEGATIVE_INFINITY],
    ["2^31", 2147483648],
    ["an 11-digit number such as an AMKA", OBVIOUSLY_FAKE_AMKA],
    ["MAX_SAFE_INTEGER", Number.MAX_SAFE_INTEGER],
    ["1e21", 1e21],
    ["MIN_SAFE_INTEGER", Number.MIN_SAFE_INTEGER],
  ])("rejects the number %s", (_n, value) => {
    const error = thrown(() => apiPath("therapists", value));
    expect(error).toBeInstanceOf(TypeError);
    const text = String(value);
    if (text.length >= 3) expect((error as Error).message).not.toContain(text);
  });

  it.each([
    ["null", null],
    ["undefined", undefined],
    ["true", true],
    ["an object", {}],
    ["an array", ["a"]],
    ["a bigint", 5n],
    ["a Number object", new Number(5)],
    ["a String object", new String("abc")],
  ])("rejects a runtime value of the wrong type (%s)", (_n, value) => {
    expect(thrown(() => apiPath(...([value] as unknown as string[])))).toBeInstanceOf(TypeError);
  });

  it("rejects when ANY segment is bad, wherever it is", () => {
    expect(() => apiPath("Bad", 1)).toThrow(TypeError);
    expect(() => apiPath("therapists", 0)).toThrow(TypeError);
    expect(() => apiPath("therapists", 1, "Bad")).toThrow(TypeError);
  });

  it("keeps a personal-looking string out of the error message", () => {
    const message = (thrown(() => apiPath("patients", "Papadopoulos")) as Error).message;
    expect(message).not.toContain("Papadopoulos");
    expect(message).not.toContain("papadopoulos");
  });

  it("never throws anything but TypeError", () => {
    for (const bad of ["x/y", 0, -5, 3.3, Number.NaN, "", "..", null]) {
      expect(thrown(() => apiPath(bad as unknown as string))).toBeInstanceOf(TypeError);
    }
  });
});

describe("ALLOWED_QUERY_KEYS", () => {
  it("is exactly active, offset, limit", () => {
    expect([...ALLOWED_QUERY_KEYS].sort()).toEqual(["active", "limit", "offset"]);
    expect(ALLOWED_QUERY_KEYS.size).toBe(3);
  });
});

// ---------------------------------------------------------------------------------------------
// request: argument validation (nothing may reach fetch)
// ---------------------------------------------------------------------------------------------

describe("request: runtime validation happens before fetch", () => {
  it.each([
    ["lower case get", "get"],
    ["lower case post", "post"],
    ["lower case patch", "patch"],
    ["mixed case", "Post"],
    ["TRACE", "TRACE"],
    ["OPTIONS", "OPTIONS"],
    ["CONNECT", "CONNECT"],
    ["an empty string", ""],
    ["a leading space", " GET"],
    ["a trailing space", "GET "],
    ["a trailing newline", "POST\n"],
    ["a look-alike letter", "POST\u017f"],
    ["a custom word", "SECRET-METHOD"],
    ["undefined", undefined],
    ["null", null],
    ["a number", 1],
    ["an object", {}],
  ])("rejects the method %s", async (_n, method) => {
    const fn = stubFetch();
    const error = await caught(request(method as unknown as Method, P));
    expect(error).toBeInstanceOf(TypeError);
    expect((error as Error).message).not.toContain("SECRET-METHOD");
    if (typeof method === "string" && method.length >= 5) expect((error as Error).message).not.toContain(method);
    expect(fn).not.toHaveBeenCalled();
  });

  it.each([["GET"], ["HEAD"]] as const)("rejects any body with %s", async (method) => {
    const fn = stubFetch();
    for (const body of [{ a: 1 }, [], null, 0, "", false, "text", 42]) {
      const error = await caught(request(method, P, { body }));
      expect(error).toBeInstanceOf(TypeError);
    }
    expect(fn).not.toHaveBeenCalled();
  });

  it.each([["GET"], ["HEAD"]] as const)("accepts an explicitly undefined body with %s", async (method) => {
    const fn = stubFetch();
    await request(method, P, { body: undefined });
    const { init } = call(fn);
    expect("body" in init).toBe(false);
  });

  it.each([
    ["a function", () => 1],
    ["a symbol", Symbol("secret")],
    ["undefined-returning toJSON", { toJSON: () => undefined }],
  ])("rejects a body that serialises to nothing (%s)", async (_n, body) => {
    const fn = stubFetch();
    const error = await caught(request("POST", P, { body }));
    expect(error).toBeInstanceOf(TypeError);
    expect((error as Error).message).toBe("Request body is not JSON-serialisable");
    expect(fn).not.toHaveBeenCalled();
  });

  it("rejects bodies whose serialisation throws, without echoing content", async () => {
    const fn = stubFetch();
    const circular: Record<string, unknown> = { secret: "SECRET-CONTENT" };
    circular.self = circular;
    const throwing = {
      toJSON() {
        throw new Error("SECRET-CONTENT");
      },
    };
    for (const body of [circular, { big: 10n }, throwing]) {
      const error = await caught(request("POST", P, { body }));
      expect(error).toBeInstanceOf(TypeError);
      expect((error as Error).message).toBe("Request body is not JSON-serialisable");
      expect((error as Error).message).not.toContain("SECRET");
      expect("cause" in (error as Error)).toBe(false);
    }
    expect(fn).not.toHaveBeenCalled();
  });

  it.each([
    ["an unknown key", { name: 1 }],
    ["an AMKA-like key", { amka: 1 }],
    ["a capitalised key", { Active: true }],
    ["a key with a space", { "active ": true }],
    ["an empty key", { "": 1 }],
    ["constructor", JSON.parse('{"constructor":1}')],
    ["__proto__ as an own key", JSON.parse('{"__proto__":1}')],
    ["toString", JSON.parse('{"toString":1}')],
    ["hasOwnProperty", JSON.parse('{"hasOwnProperty":1}')],
  ])("rejects %s in the query", async (_n, query) => {
    const fn = stubFetch();
    const error = await caught(request("GET", P, { query: query as QueryParams }));
    expect(error).toBeInstanceOf(TypeError);
    for (const key of Object.keys(query)) {
      if (key.length >= 4) expect((error as Error).message).not.toContain(key);
    }
    expect(fn).not.toHaveBeenCalled();
  });

  it("skips undefined entries but still rejects an unknown key next to valid ones", async () => {
    const fn = stubFetch();
    // a key with `undefined` is skipped as an entry; the contract only speaks of "undefined entries are skipped"
    await request("GET", P, { query: { limit: 5, active: undefined } });
    expect(call(fn).url).toBe("/api/therapists?limit=5");
    const error = await caught(request("GET", P, { query: { limit: 5, ...JSON.parse('{"name":1}') } }));
    expect(error).toBeInstanceOf(TypeError);
  });

  it.each([
    ["negative", -1],
    ["a fraction", 1.5],
    ["above 9999999", 10_000_000],
    ["NaN", Number.NaN],
    ["Infinity", Number.POSITIVE_INFINITY],
    ["a string number", "10"],
    ["a string", "true"],
    ["null", null],
    ["an object", {}],
    ["an array", [1]],
  ])("rejects the query value %s", async (_n, value) => {
    const fn = stubFetch();
    const error = await caught(request("GET", P, { query: { limit: value } as unknown as QueryParams }));
    expect(error).toBeInstanceOf(TypeError);
    expect(fn).not.toHaveBeenCalled();
  });

  it("does not reach fetch for a cast, never-validated personal string in the query", async () => {
    const fn = stubFetch();
    const error = await caught(request("GET", P, { query: { limit: "Maria" } as unknown as QueryParams }));
    expect(error).toBeInstanceOf(TypeError);
    expect((error as Error).message).not.toContain("Maria");
    expect(fn).not.toHaveBeenCalled();
  });
});

// ---------------------------------------------------------------------------------------------
// request: runtime path validation (a TypeScript cast must not bypass it)
// ---------------------------------------------------------------------------------------------

const asPath = (value: unknown) => value as ApiPath;

const INVALID_PATHS: Array<[string, unknown]> = [
  ["an absolute https URL", "https://evil.example/api/health"],
  ["an absolute http URL to an /api path", "http://localhost/api/health"],
  ["a protocol-relative URL", "//evil.example/api/health"],
  ["a slash-backslash host", "/\\evil.example"],
  ["a backslash inside", "/api\\health"],
  ["a backslash segment", "/api/a\\b"],
  ["a scheme-like prefix", "http:/api/health"],
  ["a dot dot segment", "/api/.."],
  ["a traversal out of /api", "/api/../auth"],
  ["a dot segment", "/api/."],
  ["an encoded dot dot", "/api/%2e%2e"],
  ["an upper-case encoded dot", "/api/%2E"],
  ["an encoded slash", "/api/a%2fb"],
  ["a bare percent segment", "/api/%2f"],
  ["an encoded NUL", "/api/x%00"],
  ["a query on /api", "/api?x=1"],
  ["a query on a segment", "/api/health?x=1"],
  ["an allowed-looking query", "/api/therapists?active=true"],
  ["a bare question mark", "/api/health?"],
  ["a fragment on /api", "/api#x"],
  ["a fragment on a segment", "/api/health#x"],
  ["an empty segment in the middle", "/api//health"],
  ["an empty first segment", "/api//"],
  ["a trailing slash", "/api/"],
  ["a trailing slash after a word", "/api/health/"],
  ["a trailing slash after an id", "/api/patients/1/"],
  ["a leading space", " /api/health"],
  ["a trailing space", "/api/health "],
  ["a trailing newline", "/api/health\n"],
  ["a trailing newline after /api", "/api\n"],
  ["a trailing carriage return", "/api/health\r"],
  ["an embedded newline", "/api/he\nalth"],
  ["a leading newline", "\n/api/health"],
  ["a tab", "/api/\thealth"],
  ["a NUL", "/api/health\u0000"],
  ["an upper-case prefix", "/API/health"],
  ["an upper-case word", "/api/Health"],
  ["an inner upper-case letter", "/api/hEalth"],
  ["a digit inside a word", "/api/health2"],
  ["an underscore", "/api/health_check"],
  ["a leading hyphen", "/api/-health"],
  ["a dot inside a word", "/api/a.b"],
  ["Greek letters", "/api/\u03b8\u03b5\u03c1"],
  ["an accented letter", "/api/caf\u00e9"],
  ["full-width letters", "/api/\uff48\uff45\uff41\uff4c\uff54\uff48"],
  ["a Cyrillic look-alike", "/api/h\u0435alth"], // Cyrillic small ie
  ["a full-width slash", "/api\uff0fhealth"],
  ["a leading-zero id", "/api/patients/01"],
  ["a double-zero id", "/api/patients/00"],
  ["a zero id", "/api/patients/0"],
  ["a negative id", "/api/patients/-1"],
  ["a plus-signed id", "/api/patients/+1"],
  ["a fractional id", "/api/patients/1.5"],
  ["an exponent id", "/api/patients/1e3"],
  ["a hex id", "/api/patients/0x10"],
  ["a mixed id", "/api/patients/12abc"],
  ["an 11-digit AMKA-like id", `/api/patients/${OBVIOUSLY_FAKE_AMKA}`],
  ["a 12-digit id", "/api/patients/123456789012"],
  ["a 10-digit id above 2147483647", "/api/patients/9999999999"],
  ["2147483648", "/api/patients/2147483648"],
  ["a too-large id in the middle", "/api/patients/2147483648/assignments"],
  ["a too-large id at the end", "/api/patients/1/assignments/2147483648"],
  ["an Arabic-Indic-digit id", "/api/patients/\u0661\u0662"], // Arabic-Indic digits
  ["a prefix miss: /ap", "/ap"],
  ["a prefix miss: /api2", "/api2"],
  ["a prefix miss: /apix", "/apix"],
  ["a prefix miss: /apix/health", "/apix/health"],
  ["a missing leading slash", "api/health"],
  ["a bare slash", "/"],
  ["an empty string", ""],
  ["a path outside /api", "/health"],
  ["a doubled prefix with a slash", "//api/health"],
  ["a word", "health"],
];

const NON_STRING_PATHS: Array<[string, unknown]> = [
  ["a number", 12],
  ["null", null],
  ["undefined", undefined],
  ["an object", {}],
  ["an array holding a valid path", ["/api/health"]],
  ["a String object", new String("/api/health")],
  ["an object whose toString looks valid", { toString: () => "/api/health" }],
  ["an object whose toString and valueOf look valid", { toString: () => "/api/health", valueOf: () => "/api/health" }],
  ["a symbol", Symbol("/api/health")],
  ["a function", () => "/api/health"],
  ["a boolean", true],
  ["a bigint", 5n],
  ["a URL object", new URL("https://evil.example/api/health")],
];

/** Runs `request` with a cast path and proves: TypeError, fixed message, nothing sent, no CSRF header. */
async function expectPathRejected(method: Method, path: unknown, label: string): Promise<void> {
  const fn = stubFetch();
  setCsrfToken(TOKEN);
  const promise = request(method, asPath(path)); // must not throw synchronously
  const error = await caught(promise);
  expect(error, label).toBeInstanceOf(TypeError);
  expect((error as Error).message, label).toBe("Invalid API path");
  expect(error, label).not.toBeInstanceOf(ClientError);
  if (typeof path === "string" && path.length >= 4) expect((error as Error).message).not.toContain(path);
  expect(fn, `${label}: fetch must not be called`).not.toHaveBeenCalled();
  // the token cannot have been transmitted anywhere: nothing was sent, and it is not in the error
  expect(JSON.stringify([fn.mock.calls, String(error), (error as Error).stack ?? ""])).not.toContain(TOKEN);
}

describe("request: runtime path validation", () => {
  it.each(INVALID_PATHS)("rejects %s before fetch (cast to ApiPath), without sending any CSRF token", async (label, path) => {
    for (const method of ["GET", "POST", "DELETE"] as const) await expectPathRejected(method, path, `${method} ${label}`);
  });

  it.each(NON_STRING_PATHS)("rejects %s as a path before fetch", async (label, path) => {
    for (const method of ["GET", "POST"] as const) await expectPathRejected(method, path, `${method} ${label}`);
  });

  it("rejects every invalid path for every one of the six methods", async () => {
    for (const method of ["GET", "HEAD", "POST", "PATCH", "PUT", "DELETE"] as const) {
      await expectPathRejected(method, "//evil.example/api", method);
    }
  });

  it("does not echo the path or its parts, even a personal-looking one", async () => {
    stubFetch();
    const error = await caught(request("GET", asPath("/api/patients/Papadopoulos?amka=00000000000")));
    expect((error as Error).message).toBe("Invalid API path");
    expect(String(error)).not.toMatch(/Papadopoulos|amka|0000/i);
    expect("cause" in (error as Error)).toBe(false);
  });

  it("validates the path before reading or serialising anything else (body, query, signal)", async () => {
    const fn = stubFetch();
    setCsrfToken(TOKEN);
    const touched: string[] = [];
    const options = {
      get body() {
        touched.push("body");
        return { toJSON: () => (touched.push("toJSON"), { a: 1 }) };
      },
      get query() {
        touched.push("query");
        return { limit: 1 };
      },
      get signal() {
        touched.push("signal");
        return undefined;
      },
    };
    const error = await caught(request("POST", asPath("/api/../auth"), options as never));
    expect((error as Error).message).toBe("Invalid API path");
    expect(touched).toEqual([]);
    expect(fn).not.toHaveBeenCalled();
  });

  it("still rejects an invalid path when the options and method are invalid too (no fetch)", async () => {
    const fn = stubFetch();
    expect(await caught(request("TRACE" as Method, asPath("/x"), { body: {} }))).toBeInstanceOf(TypeError);
    expect(await caught(request("GET", asPath("/x"), { query: JSON.parse('{"bad":1}') as QueryParams }))).toBeInstanceOf(TypeError);
    expect(fn).not.toHaveBeenCalled();
  });

  it("rejects the promise, it does not throw synchronously", () => {
    stubFetch();
    let promise: Promise<unknown> | undefined;
    expect(() => {
      promise = request("GET", asPath("//evil.example"));
    }).not.toThrow();
    expect(promise).toBeInstanceOf(Promise);
    return expect(promise).rejects.toBeInstanceOf(TypeError);
  });

  it.each([
    ["/api"],
    ["/api/health"],
    ["/api/therapy-types"],
    ["/api/therapists/12/activate"],
    ["/api/patients/1"],
    ["/api/patients/2147483647"],
    ["/api/patients/1/assignments/2147483647/void"],
    ["/api/a-b/9"],
    ["/api/1"],
  ])("accepts the well-formed path %s even when written as a plain cast string", async (path) => {
    const fn = stubFetch();
    await request("GET", asPath(path));
    expect(fn).toHaveBeenCalledTimes(1);
    expect(call(fn).url).toBe(path);
  });

  it("keeps the exact upper bound: 2147483647 passes, 2147483648 does not", async () => {
    const fn = stubFetch();
    await request("GET", asPath("/api/patients/2147483647"));
    expect(fn).toHaveBeenCalledTimes(1);
    expect(await caught(request("GET", asPath("/api/patients/2147483648")))).toBeInstanceOf(TypeError);
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("an invalid cast path never reaches the strict mock either (no violation recorded)", async () => {
    const api = createMockApi().on("GET", "/api/health", { body: {} }).install();
    await caught(request("GET", asPath("/api/health?x=1")));
    await caught(request("GET", asPath("https://evil.example/api/health")));
    expect(api.requests).toEqual([]);
    expect(api.violations).toEqual([]);
  });
});

describe("apiPath and request share one validator", () => {
  // Pool of segments; every combination of up to two of them is tried in both directions.
  const POOL: Array<string | number> = [
    "health",
    "therapy-types",
    "a-b",
    "x-",
    "-x",
    "Bad",
    "a1",
    "",
    "..",
    "a/b",
    "%2e",
    "\u03b8",
    "01",
    0,
    1,
    12,
    2147483647,
    2147483648,
    9999999999,
    OBVIOUSLY_FAKE_AMKA,
    1.5,
    -1,
    Number.NaN,
  ];
  const combos: Array<Array<string | number>> = [[]];
  for (const a of POOL) {
    combos.push([a]);
    for (const b of POOL) combos.push([a, b]);
  }

  function tryApiPath(segments: ReadonlyArray<string | number>): string | null {
    try {
      return apiPath(...segments);
    } catch {
      return null;
    }
  }

  async function requestAccepts(path: string): Promise<boolean> {
    const fn = stubFetch();
    try {
      await request("GET", asPath(path));
    } catch (error) {
      expect(error).toBeInstanceOf(TypeError);
      expect(fn).not.toHaveBeenCalled();
      return false;
    }
    expect(fn).toHaveBeenCalledTimes(1);
    expect(call(fn).url).toBe(path);
    return true;
  }

  it("every path apiPath builds is accepted by request", async () => {
    let built = 0;
    for (const segments of combos) {
      const path = tryApiPath(segments);
      if (path === null) continue;
      built += 1;
      expect(await requestAccepts(path), path).toBe(true);
    }
    expect(built).toBeGreaterThan(20); // the pool really produced valid paths
  });

  it("request accepts a joined path exactly when apiPath accepts the same segments", async () => {
    let accepted = 0;
    let rejected = 0;
    for (const segments of combos) {
      const raw = `/api${segments.map((s) => `/${String(s)}`).join("")}`;
      // re-parse the raw text into the segments a router would see; ids are digit-only, no leading zero
      const parsed = raw === "/api" ? [] : raw.slice(5).split("/").map((s) => (/^[1-9]\d*$/.test(s) ? Number(s) : s));
      const fromApiPath = tryApiPath(parsed);
      const ok = await requestAccepts(raw);
      expect(ok, raw).toBe(fromApiPath !== null);
      if (ok) {
        expect(fromApiPath, raw).toBe(raw);
        accepted += 1;
      } else {
        rejected += 1;
      }
    }
    expect(accepted).toBeGreaterThan(20);
    expect(rejected).toBeGreaterThan(20);
  });
});

// ---------------------------------------------------------------------------------------------
// request: what is sent
// ---------------------------------------------------------------------------------------------

describe("request: query and URL", () => {
  it.each([
    [undefined, "/api/therapists"],
    [{}, "/api/therapists"],
    [{ active: undefined }, "/api/therapists"],
    [{ active: undefined, limit: undefined, offset: undefined }, "/api/therapists"],
    [{ active: true }, "/api/therapists?active=true"],
    [{ active: false }, "/api/therapists?active=false"],
    [{ limit: 0 }, "/api/therapists?limit=0"],
    [{ limit: 9999999 }, "/api/therapists?limit=9999999"],
    [{ limit: 25, offset: 50 }, "/api/therapists?limit=25&offset=50"],
    [{ offset: 50, limit: 25 }, "/api/therapists?offset=50&limit=25"],
    [{ active: true, offset: 0, limit: 10 }, "/api/therapists?active=true&offset=0&limit=10"],
    [{ limit: undefined, active: true }, "/api/therapists?active=true"],
  ] as Array<[QueryParams | undefined, string]>)("query %j => %s", async (query, expected) => {
    const fn = stubFetch();
    await request("GET", P, { query });
    expect(call(fn).url).toBe(expected);
  });

  it("sends the path as a relative string, with no origin, double slash or hash", async () => {
    const fn = stubFetch();
    await request("GET", apiPath("patients", 7, "assignments"));
    const { url } = call(fn);
    expect(typeof url).toBe("string");
    expect(url).toBe("/api/patients/7/assignments");
    expect(url).not.toMatch(/^[a-z]+:/i);
    expect(url).not.toContain("//");
    expect(url).not.toContain("#");
    expect(url).not.toContain("?");
  });

  it("has a single question mark and no trailing ampersand", async () => {
    const fn = stubFetch();
    await request("GET", P, { query: { active: true, limit: 5 } });
    const { url } = call(fn);
    expect(url.split("?")).toHaveLength(2);
    expect(url.endsWith("&")).toBe(false);
  });

  it("builds the URL for a bare /api path", async () => {
    const fn = stubFetch();
    await request("GET", apiPath());
    expect(call(fn).url).toBe("/api");
  });
});

describe("request: fetch init", () => {
  it("uses same-origin credentials, no-store cache, redirect error, same-origin mode and exactly the documented keys", async () => {
    const fn = stubFetch();
    await request("GET", P);
    const { init } = call(fn);
    expect(init.method).toBe("GET");
    expect(init.credentials).toBe("same-origin");
    expect(init.cache).toBe("no-store");
    expect(init.redirect).toBe("error");
    expect(init.mode).toBe("same-origin");
    const keys = Object.keys(init).filter((k) => (init as unknown as Record<string, unknown>)[k] !== undefined);
    expect(keys.sort()).toEqual(["cache", "credentials", "headers", "method", "mode", "redirect"]);
  });

  it.each(["GET", "HEAD", "POST", "PATCH", "PUT", "DELETE"] as const)(
    "%s always sets redirect error and same-origin mode (body, token and signal only add their own keys)",
    async (method) => {
      const fn = stubFetch();
      setCsrfToken(TOKEN);
      const signal = new AbortController().signal;
      const safe = method === "GET" || method === "HEAD";
      await request(method, P, safe ? { signal } : { signal, body: { a: 1 } });
      const { init } = call(fn);
      expect(init.redirect).toBe("error");
      expect(init.mode).toBe("same-origin");
      const keys = Object.keys(init).filter((k) => (init as unknown as Record<string, unknown>)[k] !== undefined);
      expect(keys.sort()).toEqual(
        safe
          ? ["cache", "credentials", "headers", "method", "mode", "redirect", "signal"]
          : ["body", "cache", "credentials", "headers", "method", "mode", "redirect", "signal"],
      );
    },
  );

  it("uses a plain header object (not a Headers instance)", async () => {
    const fn = stubFetch();
    await request("GET", P);
    const { init } = call(fn);
    expect(init.headers).not.toBeInstanceOf(Headers);
    expect(Array.isArray(init.headers)).toBe(false);
    expect(Object.getPrototypeOf(init.headers)).toBe(Object.prototype);
  });

  it.each(["GET", "HEAD"] as const)("%s sends only Accept", async (method) => {
    const fn = stubFetch();
    await request(method, P);
    const { init } = call(fn);
    expect(init.method).toBe(method);
    expect(init.headers).toEqual({ Accept: "application/json" });
    expect("body" in init).toBe(false);
  });

  it.each(["POST", "PATCH", "PUT", "DELETE"] as const)("%s without body and without token sends only Accept", async (method) => {
    const fn = stubFetch();
    await request(method, P);
    const { init } = call(fn);
    expect(init.method).toBe(method);
    expect(init.headers).toEqual({ Accept: "application/json" });
    expect("body" in init).toBe(false);
    expect(lowerKeys(init.headers)).not.toContain("content-type");
  });

  it.each(["POST", "PATCH", "PUT", "DELETE"] as const)("%s with a body sends Content-Type and the JSON text", async (method) => {
    const fn = stubFetch();
    await request(method, P, { body: { a: 1 } });
    const { init } = call(fn);
    expect(init.headers).toEqual({ Accept: "application/json", "Content-Type": "application/json" });
    expect(init.body).toBe('{"a":1}');
  });

  it.each([
    ["an object", { name: "Ένα", n: [1, 2] }],
    ["an array", [1, "two", null]],
    ["a string", "text"],
    ["a number", 42],
    ["zero", 0],
    ["the empty string", ""],
    ["false", false],
    ["null", null],
    ["true", true],
    ["an empty object", {}],
    ["an empty array", []],
    ["a Date", new Date(0)],
  ])("JSON-encodes the body %s", async (_n, body) => {
    const fn = stubFetch();
    await request("POST", P, { body });
    const { init } = call(fn);
    expect(init.body).toBe(JSON.stringify(body));
    expect(lowerKeys(init.headers)).toContain("content-type");
  });

  it("treats an undefined body as no body", async () => {
    const fn = stubFetch();
    await request("POST", P, { body: undefined });
    const { init } = call(fn);
    expect("body" in init).toBe(false);
    expect(lowerKeys(init.headers)).not.toContain("content-type");
  });

  it("body-less POST has no body and no Content-Type even with a token and a signal", async () => {
    const fn = stubFetch();
    setCsrfToken(TOKEN);
    await request("POST", apiPath("therapists", 3, "deactivate"), { signal: new AbortController().signal });
    const { init } = call(fn);
    expect("body" in init).toBe(false);
    expect(lowerKeys(init.headers)).toEqual(["accept", "x-csrf-token"]);
  });

  it("does not mutate the options object or the body it was given", async () => {
    stubFetch();
    const body = { a: [1, 2, { b: 3 }] };
    const options = Object.freeze({ body, query: Object.freeze({ limit: 1 }) });
    const snapshot = JSON.stringify(body);
    await request("POST", P, options);
    expect(JSON.stringify(body)).toBe(snapshot);
  });

  it("does not leak the signal when none is given", async () => {
    const fn = stubFetch();
    await request("GET", P);
    expect(call(fn).init.signal).toBeUndefined();
  });

  it("passes the very same AbortSignal through", async () => {
    const fn = stubFetch();
    const controller = new AbortController();
    await request("GET", P, { signal: controller.signal });
    expect(call(fn).init.signal).toBe(controller.signal);
  });
});

// ---------------------------------------------------------------------------------------------
// request: CSRF
// ---------------------------------------------------------------------------------------------

describe("request: CSRF header", () => {
  it.each(["GET", "HEAD"] as const)("never sends the token on %s", async (method) => {
    const fn = stubFetch();
    setCsrfToken(TOKEN);
    await request(method, P);
    await request(method, P, { query: { active: true } });
    for (const i of [0, 1]) {
      const { init, url } = call(fn, i);
      expect(lowerKeys(init.headers)).not.toContain("x-csrf-token");
      expect(JSON.stringify(init)).not.toContain(TOKEN);
      expect(url).not.toContain(TOKEN);
    }
  });

  it.each(["POST", "PATCH", "PUT", "DELETE"] as const)("%s carries the current token, with and without a body", async (method) => {
    const fn = stubFetch();
    setCsrfToken(TOKEN);
    await request(method, P);
    await request(method, P, { body: { a: 1 } });
    for (const i of [0, 1]) {
      const { init } = call(fn, i);
      expect(init.headers[CSRF_HEADER]).toBe(TOKEN);
    }
    expect(lowerKeys(call(fn, 0).init.headers)).toEqual(["accept", "x-csrf-token"]);
    expect(lowerKeys(call(fn, 1).init.headers)).toEqual(["accept", "content-type", "x-csrf-token"]);
  });

  it.each(["POST", "PATCH", "PUT", "DELETE"] as const)("%s is still sent, without the header, when there is no token", async (method) => {
    const fn = stubFetch();
    await expect(request(method, P, { body: { a: 1 } })).resolves.toEqual({});
    expect(fn).toHaveBeenCalledTimes(1);
    expect(lowerKeys(call(fn).init.headers)).toEqual(["accept", "content-type"]);
  });

  it("uses the exported header name with exact casing", async () => {
    const fn = stubFetch();
    setCsrfToken(TOKEN);
    await request("POST", P);
    expect(Object.keys(call(fn).init.headers)).toContain(CSRF_HEADER);
    expect(CSRF_HEADER).toBe("X-CSRF-Token");
  });

  it("reads the token at call time: replaced, then cleared", async () => {
    const fn = stubFetch();
    setCsrfToken("first-token");
    await request("POST", P);
    setCsrfToken("second-token");
    await request("POST", P);
    clearCsrfToken();
    await request("POST", P);
    setCsrfToken("third-token");
    await request("POST", P);
    expect(call(fn, 0).init.headers[CSRF_HEADER]).toBe("first-token");
    expect(call(fn, 1).init.headers[CSRF_HEADER]).toBe("second-token");
    expect(lowerKeys(call(fn, 2).init.headers)).not.toContain("x-csrf-token");
    expect(call(fn, 3).init.headers[CSRF_HEADER]).toBe("third-token");
  });

  it("does not send a stale token after an invalid replacement cleared it", async () => {
    const fn = stubFetch();
    setCsrfToken("valid-token");
    expect(() => setCsrfToken("not valid")).toThrow(TypeError);
    await request("POST", P);
    expect(lowerKeys(call(fn).init.headers)).not.toContain("x-csrf-token");
  });

  it("does not send the token to anything but the header", async () => {
    const fn = stubFetch();
    setCsrfToken(TOKEN);
    await request("POST", P, { body: { a: 1 }, query: { limit: 3 } });
    const { url, init } = call(fn);
    expect(url).not.toContain(TOKEN);
    expect(init.body).not.toContain(TOKEN);
    const others = Object.entries(init.headers).filter(([k]) => k !== CSRF_HEADER);
    expect(JSON.stringify(others)).not.toContain(TOKEN);
  });
});

// ---------------------------------------------------------------------------------------------
// request: successful responses
// ---------------------------------------------------------------------------------------------

describe("request: successful responses", () => {
  it.each([
    ["an object", { a: 1, b: [1, 2] }],
    ["an array", [1, 2, 3]],
    ["a string", "text"],
    ["a number", 5],
    ["zero", 0],
    ["true", true],
    ["false", false],
    ["null", null],
    ["an empty object", {}],
  ])("returns %s unchanged", async (_n, body) => {
    stubFetch(() => jsonResponse(body));
    await expect(request("GET", P)).resolves.toEqual(body);
  });

  it("does not validate the shape of the body", async () => {
    stubFetch(() => jsonResponse({ unexpected: "shape" }));
    await expect(request<{ expected: number }>("GET", P)).resolves.toEqual({ unexpected: "shape" });
  });

  it("parses JSON whatever the content type says (text/plain, none, html)", async () => {
    for (const headers of [{ "Content-Type": "text/plain" }, { "Content-Type": "text/html" }, {}] as Array<Record<string, string>>) {
      stubFetch(() => textResponse('{"a":1}', 200, headers));
      await expect(request("GET", P)).resolves.toEqual({ a: 1 });
    }
  });

  it("accepts JSON with surrounding whitespace", async () => {
    stubFetch(() => textResponse('  \n{"a":1}\n  '));
    await expect(request("GET", P)).resolves.toEqual({ a: 1 });
  });

  it.each([
    ["204 without a body", () => new Response(null, { status: 204 })],
    ["200 with an empty body", () => textResponse("")],
    ["200 with spaces only", () => textResponse("   ")],
    ["200 with whitespace and newlines", () => textResponse(" \n\t\r\n ")],
    ["201 with an empty body", () => textResponse("", 201)],
    ["202 with an empty body", () => textResponse("", 202)],
  ])("resolves undefined for %s", async (_n, make) => {
    stubFetch(make);
    await expect(request("POST", P)).resolves.toBeUndefined();
  });

  it("resolves undefined for 204 even when the (fake) response claims text", async () => {
    stubFetch(
      () =>
        ({
          ok: true,
          status: 204,
          headers: new Headers(),
          text: () => Promise.resolve("not json at all"),
        }) as unknown as Response,
    );
    await expect(request("POST", P)).resolves.toBeUndefined();
  });

  it.each([
    ["plain words", "not json"],
    ["an unterminated object", "{"],
    ["HTML", "<html><body>OK</body></html>"],
    ["the word undefined", "undefined"],
    ["single quotes", "{'a':1}"],
    ["a trailing comma", '{"a":1,}'],
    ["two documents", '{"a":1}{"b":2}'],
    ["NaN", "NaN"],
  ])("rejects a 2xx body that is %s with InvalidResponseError", async (_n, text) => {
    stubFetch(() => textResponse(text, 200));
    const error = await caught(request("GET", P));
    expect(error).toBeInstanceOf(InvalidResponseError);
    expect(error).toBeInstanceOf(ClientError);
    expect(error).not.toBeInstanceOf(ApiError);
    expect((error as InvalidResponseError).status).toBe(200);
    expect((error as Error).message).toBe("Invalid response (HTTP 200)");
    expect((error as Error).message).not.toContain(text);
  });

  it("reports the real 2xx status in InvalidResponseError", async () => {
    stubFetch(() => textResponse("nope", 201));
    const error = await caught(request("POST", P));
    expect((error as InvalidResponseError).status).toBe(201);
    expect((error as Error).message).toBe("Invalid response (HTTP 201)");
  });

  it("maps a failing body read of a 2xx response to InvalidResponseError, without leaking", async () => {
    stubFetch(
      () =>
        ({
          ok: true,
          status: 200,
          headers: new Headers(),
          text: () => Promise.reject(new TypeError("SECRET https://example.invalid/?amka=0")),
        }) as unknown as Response,
    );
    const error = await caught(request("GET", P));
    expect(error).toBeInstanceOf(InvalidResponseError);
    expect((error as Error).message).not.toContain("SECRET");
    expect("cause" in (error as Error)).toBe(false);
  });
});

// ---------------------------------------------------------------------------------------------
// request: HTTP errors
// ---------------------------------------------------------------------------------------------

describe("request: HTTP errors", () => {
  it.each([400, 401, 403, 404, 405, 409, 415, 422, 429, 500, 502, 503])("status %s becomes an ApiError", async (status) => {
    const fn = stubFetch(() => jsonResponse({ code: "some_code" }, status));
    const error = await caught(request("POST", P, { body: { a: 1 } }));
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(status);
    expect((error as ApiError).code).toBe("some_code");
    expect((error as Error).message).toBe(`HTTP ${status} some_code`);
    expect(fn).toHaveBeenCalledTimes(1); // no retry, no replay of a mutation
  });

  it("does not treat 401 specially (no refresh, no redirect, no clearing of the token)", async () => {
    const fn = stubFetch(() => jsonResponse({ code: "not_authenticated" }, 401));
    setCsrfToken(TOKEN);
    const error = await caught(request("GET", apiPath("auth", "session")));
    expect(error).toBeInstanceOf(ApiError);
    expect(fn).toHaveBeenCalledTimes(1);
    await request("POST", P).catch(() => undefined);
    expect(call(fn, 1).init.headers[CSRF_HEADER]).toBe(TOKEN);
  });

  it("does not retry GET either", async () => {
    const fn = stubFetch(() => jsonResponse({ code: "service_unavailable" }, 503));
    await caught(request("GET", P));
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("treats a non-ok 3xx as an error response", async () => {
    stubFetch(() => new Response(null, { status: 304 }));
    const error = await caught(request("GET", P));
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(304);
  });

  it("keeps an unknown code as-is and is open to new ones", async () => {
    stubFetch(() => jsonResponse({ code: "brand_new_code_2027" }, 409));
    expect(((await caught(request("POST", P))) as ApiError).code).toBe("brand_new_code_2027");
  });

  it("parses a validation error with field errors", async () => {
    stubFetch(() =>
      jsonResponse({ code: "validation_error", errors: [{ loc: ["body", "name"], msg: "Field required" }] }, 422),
    );
    const error = (await caught(request("POST", P, { body: {} }))) as ApiError;
    expect(error.code).toBe("validation_error");
    expect(error.fieldErrors).toEqual([{ loc: ["body", "name"], msg: "Field required" }]);
  });

  it("reads retry_after from the body", async () => {
    stubFetch(() => jsonResponse({ code: "login_locked", retry_after: 120 }, 429));
    const error = (await caught(request("POST", apiPath("auth", "login"), { body: {} }))) as ApiError;
    expect(error.retryAfterSeconds).toBe(120);
  });

  it.each([["Retry-After"], ["retry-after"], ["RETRY-AFTER"]])("reads the %s header", async (name) => {
    stubFetch(() => jsonResponse({ code: "login_locked" }, 429, { [name]: "45" }));
    const error = (await caught(request("POST", apiPath("auth", "login"), { body: {} }))) as ApiError;
    expect(error.retryAfterSeconds).toBe(45);
  });

  it("ignores an HTTP-date Retry-After", async () => {
    stubFetch(() => jsonResponse({ code: "service_unavailable" }, 503, { "Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT" }));
    const error = (await caught(request("GET", P))) as ApiError;
    expect(error.retryAfterSeconds).toBeNull();
  });

  it.each([
    ["an HTML page", "<html>502 Bad Gateway</html>"],
    ["an empty body", ""],
    ["plain text", "Internal Server Error"],
    ["a JSON array", '[{"code":"x"}]'],
    ["JSON null", "null"],
    ["a JSON string", '"oops"'],
    ["a truncated envelope", '{"code":"abc'],
    ["an uppercase code", '{"code":"CSRF"}'],
    ["a numeric code", '{"code":403}'],
    ["a body over 65536 characters", `{"code":"too_big","pad":"${"x".repeat(70000)}"}`],
  ])("gives code null for %s", async (_n, text) => {
    stubFetch(() => textResponse(text, 502));
    const error = (await caught(request("GET", P))) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(502);
    expect(error.code).toBeNull();
    expect(error.fieldErrors).toEqual([]);
    expect(error.message).toBe("HTTP 502");
  });

  it("swallows a failing body read of an error response", async () => {
    stubFetch(
      () =>
        ({
          ok: false,
          status: 500,
          headers: new Headers({ "Retry-After": "9" }),
          text: () => Promise.reject(new TypeError("SECRET-READ-FAILURE")),
        }) as unknown as Response,
    );
    const error = (await caught(request("GET", P))) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(500);
    expect(error.code).toBeNull();
    expect(error.retryAfterSeconds).toBe(9);
    expect(error.message).not.toContain("SECRET");
  });

  it("exposes no response content on the error", async () => {
    stubFetch(() =>
      jsonResponse({ code: "some_code", message: "SECRET-MESSAGE", detail: "Jane Doe", amka: "00000000000" }, 400, {
        "X-Secret": "SECRET-HEADER",
      }),
    );
    const error = (await caught(request("POST", P, { body: { name: "SECRET-REQUEST-BODY" } }))) as ApiError;
    const dump = [error.message, String(error), JSON.stringify(Object.getOwnPropertyNames(error).filter((k) => k !== "stack").map((k) => (error as unknown as Record<string, unknown>)[k]))].join("|");
    for (const secret of ["SECRET-MESSAGE", "Jane Doe", "00000000000", "SECRET-HEADER", "SECRET-REQUEST-BODY"]) {
      expect(dump).not.toContain(secret);
    }
  });
});

// ---------------------------------------------------------------------------------------------
// request: network failures and aborts
// ---------------------------------------------------------------------------------------------

describe("request: network failures", () => {
  it("wraps a fetch rejection in a fresh NetworkError without cause or URL", async () => {
    const original = new TypeError("Failed to fetch https://example.invalid/api/patients?amka=00000000000");
    stubFetch(() => Promise.reject(original));
    const error = await caught(request("GET", P));
    expect(error).toBeInstanceOf(NetworkError);
    expect(error).not.toBe(original);
    expect(error).toBeInstanceOf(ClientError);
    expect((error as Error).message).toBe("Network request failed");
    expect("cause" in (error as Error)).toBe(false);
    expect(String((error as Error).stack)).not.toContain("example.invalid");
    expect(JSON.stringify(error)).not.toContain("example.invalid");
  });

  it.each([
    ["a string", "SECRET boom"],
    ["undefined", undefined],
    ["null", null],
    ["a plain object", { message: "SECRET" }],
    ["a number", 7],
    ["a generic Error", new Error("SECRET generic")],
    ["a RangeError", new RangeError("SECRET")],
    ["a DOMException NetworkError", new DOMException("SECRET", "NetworkError")],
    ["a DOMException TimeoutError", new DOMException("SECRET", "TimeoutError")],
    ["a plain Error merely named AbortError", Object.assign(new Error("SECRET"), { name: "AbortError" })],
    ["an object merely named AbortError", { name: "AbortError", message: "SECRET" }],
  ])("maps a rejection with %s to NetworkError", async (_n, reason) => {
    stubFetch(() => Promise.reject(reason));
    const error = await caught(request("POST", P, { body: { a: 1 } }));
    expect(error).toBeInstanceOf(NetworkError);
    expect((error as Error).message).toBe("Network request failed");
    expect("cause" in (error as Error)).toBe(false);
  });

  it("does not retry a network failure", async () => {
    const fn = stubFetch(() => Promise.reject(new TypeError("Failed to fetch")));
    await caught(request("POST", P));
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("maps a synchronous fetch throw to a NetworkError and leaks nothing", async () => {
    const original = new TypeError("SECRET synchronous failure https://example.invalid/?amka=00000000000");
    const fn = vi.fn(() => {
      throw original;
    });
    vi.stubGlobal("fetch", fn);
    setCsrfToken(TOKEN);
    const error = await caught(request("POST", P, { body: { a: 1 } }));
    expect(fn).toHaveBeenCalledTimes(1);
    expect(error).toBeInstanceOf(NetworkError);
    expect(error).not.toBe(original);
    expect((error as Error).message).toBe("Network request failed");
    expect("cause" in (error as Error)).toBe(false);
    const dump = [String(error), (error as Error).stack ?? "", JSON.stringify(error), ...Object.getOwnPropertyNames(error).map((k) => String((error as unknown as Record<string, unknown>)[k]))].join("|");
    for (const secret of ["SECRET", "example.invalid", "amka", TOKEN]) expect(dump).not.toContain(secret);
  });
});

describe("request: redirects and same-origin", () => {
  /** A fetch that behaves like a browser asked not to follow redirects: a redirect rejects with a URL-bearing TypeError. */
  function redirectingFetch() {
    return stubFetch((_url, init) => {
      if (init.redirect === "error") {
        return Promise.reject(new TypeError(`Failed to fetch: redirect to https://evil.example/steal?token=${TOKEN}&amka=00000000000`));
      }
      return Promise.resolve(new Response(null, { status: 302, headers: { Location: `https://evil.example/steal?token=${TOKEN}` } }));
    });
  }

  it.each(["GET", "POST", "DELETE"] as const)("%s: a redirect becomes a fixed NetworkError with no cause, no URL, no token", async (method) => {
    const fn = redirectingFetch();
    setCsrfToken(TOKEN);
    const error = await caught(request(method, P));
    expect(error).toBeInstanceOf(NetworkError);
    expect((error as Error).message).toBe("Network request failed");
    expect("cause" in (error as Error)).toBe(false);
    const dump = [String(error), (error as Error).stack ?? "", JSON.stringify(error), ...Object.getOwnPropertyNames(error).map((k) => String((error as unknown as Record<string, unknown>)[k]))].join("|");
    for (const secret of ["evil.example", "steal", "amka", "00000000000", TOKEN]) expect(dump).not.toContain(secret);
    expect(fn).toHaveBeenCalledTimes(1); // the client never follows or re-sends anywhere else
    expect(call(fn).url).toBe("/api/therapists");
  });

  it("a redirect rejection is not an abort, even while the signal is live", async () => {
    redirectingFetch();
    const error = await caught(request("GET", P, { signal: new AbortController().signal }));
    expect(error).toBeInstanceOf(NetworkError);
  });

  it("a stub that honours init.redirect only rejects because redirect is 'error'", async () => {
    const fn = redirectingFetch();
    await caught(request("GET", P));
    expect(call(fn).init.redirect).toBe("error");
    expect(call(fn).init.mode).toBe("same-origin");
  });

  it("a redirect-status response that does get through is an ApiError without the Location or body", async () => {
    const fn = stubFetch(
      () => new Response("SECRET-REDIRECT-BODY", { status: 302, headers: { Location: "https://evil.example/x?t=SECRET" } }),
    );
    const error = (await caught(request("POST", P, { body: { a: 1 } }))) as ApiError;
    expect(error).toBeInstanceOf(ApiError);
    expect(error.status).toBe(302);
    expect(error.code).toBeNull();
    expect([String(error), JSON.stringify(error)].join("|")).not.toMatch(/SECRET|evil\.example/);
    expect(fn).toHaveBeenCalledTimes(1);
  });
});

describe("request: abort", () => {
  it("rethrows the very same AbortError when the signal was aborted", async () => {
    const controller = new AbortController();
    const abortError = new DOMException("The operation was aborted.", "AbortError");
    stubFetch(() => Promise.reject(abortError));
    controller.abort();
    const error = await caught(request("GET", P, { signal: controller.signal }));
    expect(error).toBe(abortError);
    expect(error).not.toBeInstanceOf(NetworkError);
  });

  it("rethrows a DOMException AbortError even when the signal says nothing", async () => {
    const abortError = new DOMException("aborted elsewhere", "AbortError");
    stubFetch(() => Promise.reject(abortError));
    expect(await caught(request("GET", P))).toBe(abortError);
    const controller = new AbortController();
    expect(await caught(request("GET", P, { signal: controller.signal }))).toBe(abortError);
  });

  it.each([
    ["a generic Error", new Error("SECRET generic")],
    ["a TypeError with a URL", new TypeError("Failed to fetch https://example.invalid/api?amka=00000000000")],
    ["a string", "a string"],
    ["a plain object", { odd: true }],
    ["undefined", undefined],
    ["null", null],
    ["a DOMException TimeoutError", new DOMException("SECRET", "TimeoutError")],
    ["a plain Error merely named AbortError", Object.assign(new Error("SECRET"), { name: "AbortError" })],
  ])("a non-abort error (%s) while the signal is already aborted is a NetworkError", async (_n, original) => {
    const controller = new AbortController();
    controller.abort();
    const fn = stubFetch(() => Promise.reject(original));
    const error = await caught(request("GET", P, { signal: controller.signal }));
    expect(fn).toHaveBeenCalledTimes(1);
    expect(error).toBeInstanceOf(NetworkError);
    expect(error).not.toBe(original);
    expect((error as Error).message).toBe("Network request failed");
    expect("cause" in (error as Error)).toBe(false);
    expect(String(error)).not.toMatch(/SECRET|example\.invalid|amka/);
  });

  it("a non-abort error is a NetworkError when the signal was aborted with a custom reason too", async () => {
    const controller = new AbortController();
    controller.abort(new Error("the real reason"));
    stubFetch(() => Promise.reject(new TypeError("Failed to fetch")));
    expect(await caught(request("GET", P, { signal: controller.signal }))).toBeInstanceOf(NetworkError);
  });

  it.each([
    ["an Error", new Error("custom reason")],
    ["a string", "stop"],
    ["an empty string", ""],
    ["zero", 0],
    ["a plain object", { why: "x" }],
    ["a DOMException TimeoutError", new DOMException("timed out", "TimeoutError")],
    ["a DOMException AbortError with a custom message", new DOMException("custom text", "AbortError")],
  ])("an abort with a custom reason (%s) is rethrown as that very reason when fetch rejects with it", async (_n, reason) => {
    const controller = new AbortController();
    stubFetch((_url, init) => Promise.reject(init.signal!.reason));
    controller.abort(reason);
    const error = await caught(request("GET", P, { signal: controller.signal }));
    expect(error).toBe(reason);
    expect(error).not.toBeInstanceOf(NetworkError);
  });

  it("an error other than the signal's reason is not an abort, even if the signal was aborted with a reason", async () => {
    const controller = new AbortController();
    controller.abort("stop");
    stubFetch(() => Promise.reject("something else"));
    expect(await caught(request("GET", P, { signal: controller.signal }))).toBeInstanceOf(NetworkError);
  });

  it("a live signal never makes a failure an abort: even `undefined` (== signal.reason before aborting) is a NetworkError", async () => {
    const controller = new AbortController();
    expect(controller.signal.reason).toBeUndefined();
    for (const original of [undefined, new Error("x"), new TypeError("Failed to fetch")]) {
      stubFetch(() => Promise.reject(original));
      const error = await caught(request("GET", P, { signal: controller.signal }));
      expect(error).toBeInstanceOf(NetworkError);
      expect("cause" in (error as Error)).toBe(false);
    }
  });

  it("an ordinary network failure with no signal at all is a NetworkError", async () => {
    stubFetch(() => Promise.reject(new TypeError("Failed to fetch")));
    expect(await caught(request("GET", P))).toBeInstanceOf(NetworkError);
  });

  it("keeps React Query's abort recognisable: abort() without a reason gives a DOMException named AbortError", async () => {
    const controller = new AbortController();
    stubFetch((_url, init) => Promise.reject(init.signal!.reason));
    controller.abort();
    const error = await caught(request("GET", P, { signal: controller.signal }));
    // not `instanceof DOMException`: jsdom and Node's AbortController use different DOMException classes
    expect((error as DOMException).name).toBe("AbortError");
  });

  it("passes an already-aborted signal to fetch and does not swallow the abort", async () => {
    const controller = new AbortController();
    controller.abort();
    const fn = stubFetch((_url, init) => Promise.reject(init.signal!.reason));
    const error = await caught(request("GET", P, { signal: controller.signal }));
    expect(call(fn).init.signal).toBe(controller.signal);
    expect(error).toBe(controller.signal.reason);
  });

  it("aborting while the request is in flight rejects with the abort reason", async () => {
    const controller = new AbortController();
    stubFetch(
      (_url, init) =>
        new Promise<Response>((_resolve, reject) => {
          init.signal!.addEventListener("abort", () => reject(init.signal!.reason));
        }),
    );
    const pending = caught(request("GET", P, { signal: controller.signal }));
    controller.abort();
    const error = await pending;
    expect(error).toBe(controller.signal.reason);
    expect(error).not.toBeInstanceOf(NetworkError);
  });

  it("a signal aborted AFTER a successful response leaves the result alone and is passed on, unchanged, to the next request", async () => {
    const controller = new AbortController();
    const fn = stubFetch((_url, init) => (init.signal?.aborted ? Promise.reject(init.signal.reason) : Promise.resolve(jsonResponse({ ok: 1 }))));
    const result = await request<{ ok: number }>("GET", P, { signal: controller.signal });
    controller.abort();
    expect(result).toEqual({ ok: 1 });
    expect(fn).toHaveBeenCalledTimes(1); // aborting later triggers no refetch or retry
    // the client must not swallow, replace or drop the aborted signal afterwards
    const error = await caught(request("GET", P, { signal: controller.signal }));
    expect(fn).toHaveBeenCalledTimes(2);
    expect(call(fn, 1).init.signal).toBe(controller.signal);
    expect(error).toBe(controller.signal.reason);
    expect(error).not.toBeInstanceOf(NetworkError);
  });
});

describe("request: abort and failures while the body is read", () => {
  type BodyInit2 = { ok: boolean; status: number; text: () => Promise<string>; headers?: Headers };
  const fake = (init: BodyInit2) => ({ headers: new Headers(), ...init }) as unknown as Response;
  const BODY_CASES = [
    ["a 2xx response", true, 200],
    ["a 201 response", true, 201],
    ["a 4xx response", false, 409],
    ["a 5xx response", false, 503],
  ] as const;

  /** A response whose body only ends when `signal` aborts: text() then rejects with the signal's reason. */
  function responseWaitingForAbort(signal: AbortSignal, ok: boolean, status: number): { response: Response; started: Promise<void> } {
    let markStarted!: () => void;
    const started = new Promise<void>((resolve) => (markStarted = resolve));
    const response = fake({
      ok,
      status,
      text: () =>
        new Promise<string>((_resolve, reject) => {
          signal.addEventListener("abort", () => reject(signal.reason));
          markStarted();
        }),
    });
    return { response, started };
  }

  it.each(BODY_CASES)("aborting while the body of %s is read rethrows the very same abort error", async (_n, ok, status) => {
    const controller = new AbortController();
    const { response, started } = responseWaitingForAbort(controller.signal, ok, status);
    stubFetch(() => response);
    const pending = caught(request("POST", P, { body: { a: 1 }, signal: controller.signal }));
    await started; // headers arrived, the body is being read
    controller.abort();
    const error = await pending;
    expect(error).toBe(controller.signal.reason);
    // not `instanceof DOMException`: jsdom and Node's AbortController use different DOMException classes
    expect((error as DOMException).name).toBe("AbortError");
    expect(error).not.toBeInstanceOf(ClientError);
  });

  it.each(BODY_CASES)("%s: a custom abort reason during body reading is rethrown unchanged", async (_n, ok, status) => {
    const controller = new AbortController();
    const reason = new Error("custom body abort");
    const { response, started } = responseWaitingForAbort(controller.signal, ok, status);
    stubFetch(() => response);
    const pending = caught(request("GET", P, { signal: controller.signal }));
    await started;
    controller.abort(reason);
    expect(await pending).toBe(reason);
  });

  it.each(BODY_CASES)("%s: a DOMException AbortError from text() is rethrown even without a signal", async (_n, ok, status) => {
    const abortError = new DOMException("body aborted elsewhere", "AbortError");
    stubFetch(() => fake({ ok, status, text: () => Promise.reject(abortError) }));
    expect(await caught(request("GET", P))).toBe(abortError);
  });

  it.each([
    ["a 2xx response", 200],
    ["a 4xx response", 422],
  ] as const)("a real Response whose body stream errors with the abort reason rejects with it (%s)", async (_n, status) => {
    const controller = new AbortController();
    const stream = new ReadableStream<Uint8Array>({
      start(streamController) {
        controller.signal.addEventListener("abort", () => streamController.error(controller.signal.reason));
      },
    });
    stubFetch(() => new Response(stream, { status }));
    const pending = caught(request("GET", P, { signal: controller.signal }));
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 0)); // let request() reach response.text()
    controller.abort();
    const error = await pending;
    expect(error).toBe(controller.signal.reason);
    expect(error).not.toBeInstanceOf(ClientError);
  });

  it("a 2xx body read that fails for another reason is an InvalidResponseError, with the signal live, aborted, or absent", async () => {
    const aborted = new AbortController();
    aborted.abort();
    const withReason = new AbortController();
    withReason.abort(new Error("the abort reason"));
    for (const signal of [undefined, new AbortController().signal, aborted.signal, withReason.signal]) {
      stubFetch(() => fake({ ok: true, status: 200, text: () => Promise.reject(new TypeError("SECRET https://example.invalid/?amka=0")) }));
      const error = await caught(request("GET", P, { signal }));
      expect(error).toBeInstanceOf(InvalidResponseError);
      expect((error as InvalidResponseError).status).toBe(200);
      expect((error as Error).message).toBe("Invalid response (HTTP 200)");
      expect("cause" in (error as Error)).toBe(false);
      expect(String(error)).not.toMatch(/SECRET|example\.invalid|amka/);
    }
  });

  it("an error response whose body read fails for another reason is an ApiError with code null, with the signal live, aborted, or absent", async () => {
    const aborted = new AbortController();
    aborted.abort();
    for (const signal of [undefined, new AbortController().signal, aborted.signal]) {
      stubFetch(() =>
        fake({ ok: false, status: 500, headers: new Headers({ "Retry-After": "7" }), text: () => Promise.reject(new TypeError("SECRET read failure")) }),
      );
      const error = (await caught(request("GET", P, { signal }))) as ApiError;
      expect(error).toBeInstanceOf(ApiError);
      expect(error.status).toBe(500);
      expect(error.code).toBeNull();
      expect(error.retryAfterSeconds).toBe(7);
      expect(String(error)).not.toContain("SECRET");
    }
  });

  it.each([
    ["a plain Error merely named AbortError", Object.assign(new Error("SECRET"), { name: "AbortError" })],
    ["a DOMException TimeoutError", new DOMException("SECRET", "TimeoutError")],
    ["an unrelated value while the signal is aborted with another reason", "unrelated"],
  ])("%s during body reading is not an abort", async (_n, failure) => {
    const controller = new AbortController();
    controller.abort("the real reason");
    stubFetch(() => fake({ ok: true, status: 200, text: () => Promise.reject(failure) }));
    expect(await caught(request("GET", P, { signal: controller.signal }))).toBeInstanceOf(InvalidResponseError);
    stubFetch(() => fake({ ok: false, status: 400, text: () => Promise.reject(failure) }));
    expect(await caught(request("GET", P, { signal: controller.signal }))).toBeInstanceOf(ApiError);
  });

  it("a live signal whose reason is undefined does not turn an `undefined` body failure into an abort", async () => {
    const controller = new AbortController();
    stubFetch(() => fake({ ok: true, status: 200, text: () => Promise.reject(undefined) }));
    expect(await caught(request("GET", P, { signal: controller.signal }))).toBeInstanceOf(InvalidResponseError);
    stubFetch(() => fake({ ok: false, status: 500, text: () => Promise.reject(undefined) }));
    expect(await caught(request("GET", P, { signal: controller.signal }))).toBeInstanceOf(ApiError);
  });

  it("JSON parse failures stay InvalidResponseError even when the signal is aborted", async () => {
    const controller = new AbortController();
    controller.abort();
    stubFetch(() => textResponse("not json", 200));
    expect(await caught(request("GET", P, { signal: controller.signal }))).toBeInstanceOf(InvalidResponseError);
  });
});

// ---------------------------------------------------------------------------------------------
// request: privacy, end to end
// ---------------------------------------------------------------------------------------------

describe("request: the token and personal data never leak", () => {
  it("keeps the token out of every error, whatever failed", async () => {
    setCsrfToken(TOKEN);
    const scenarios: Array<() => Response | Promise<Response>> = [
      () => jsonResponse({ code: "csrf_failed" }, 403),
      () => jsonResponse({ code: "validation_error", errors: [{ loc: ["body"], msg: "x" }] }, 422),
      () => textResponse("<html>", 500),
      () => textResponse("not json", 200),
      () => Promise.reject(new TypeError(`Failed to fetch ?token=${TOKEN}`)),
      () => Promise.reject(new DOMException(TOKEN, "NetworkError")),
    ];
    for (const scenario of scenarios) {
      const fn = stubFetch(scenario);
      const error = (await caught(request("POST", P, { body: { a: 1 } }))) as Error;
      const own = Object.getOwnPropertyNames(error).map((k) => String((error as unknown as Record<string, unknown>)[k]));
      expect([error.message, String(error), ...own].join("|")).not.toContain(TOKEN);
      expect(call(fn).url).not.toContain(TOKEN);
      expect(String(call(fn).init.body)).not.toContain(TOKEN);
    }
  });

  it("keeps the token out of errors thrown by validation", async () => {
    setCsrfToken(TOKEN);
    stubFetch();
    const errors = [
      await caught(request("TRACE" as Method, P)),
      await caught(request("GET", P, { body: {} })),
      await caught(request("POST", P, { body: () => 1 })),
      await caught(request("GET", P, { query: JSON.parse('{"bad":1}') as QueryParams })),
      thrown(() => apiPath("Bad")),
    ];
    for (const error of errors) expect((error as Error).message).not.toContain(TOKEN);
  });

  it("an AMKA-like number can never become part of a path or query", async () => {
    const fn = stubFetch();
    expect(thrown(() => apiPath("patients", OBVIOUSLY_FAKE_AMKA))).toBeInstanceOf(TypeError);
    expect(thrown(() => apiPath("patients", String(OBVIOUSLY_FAKE_AMKA)))).toBeInstanceOf(TypeError);
    expect(
      await caught(request("GET", apiPath("patients"), { query: { limit: OBVIOUSLY_FAKE_AMKA } })),
    ).toBeInstanceOf(TypeError);
    expect(fn).not.toHaveBeenCalled();
  });

  it("does not put the request body into the URL, the headers or the error", async () => {
    const fn = stubFetch(() => jsonResponse({ code: "some_code" }, 400));
    const error = (await caught(request("POST", P, { body: { name: "SECRET-NAME" } }))) as Error;
    const { url, init } = call(fn);
    expect(url).not.toContain("SECRET-NAME");
    expect(JSON.stringify(init.headers)).not.toContain("SECRET-NAME");
    expect(error.message).not.toContain("SECRET-NAME");
  });

  it("logs and stores nothing across a mix of failures (also checked after every test)", async () => {
    const answers: Array<() => Response | Promise<Response>> = [
      () => jsonResponse({ code: "some_code" }, 500),
      () => Promise.reject(new TypeError("Failed to fetch")),
      () => textResponse("garbage", 200),
      () => jsonResponse({ ok: true }),
    ];
    setCsrfToken(TOKEN);
    for (const answer of answers) {
      stubFetch(answer);
      await request("POST", P, { body: { a: 1 } }).catch(() => undefined);
    }
    for (const spy of consoleSpies) expect(spy).not.toHaveBeenCalled();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    expect(document.cookie).toBe("");
  });
});

// ---------------------------------------------------------------------------------------------
// request through MockApi (strict URL/header rules enforced by the mock itself)
// ---------------------------------------------------------------------------------------------

describe("request through MockApi", () => {
  it("GET with a full query matches the mock's strict URL rules and sends no token", async () => {
    const api = createMockApi().on("GET", "/api/therapists", { body: [{ id: 1 }] }).install();
    setCsrfToken(TOKEN);
    const result = await request("GET", apiPath("therapists"), { query: { active: true, limit: 10, offset: 0 } });
    expect(result).toEqual([{ id: 1 }]);
    const [recorded] = api.calls("GET", "/api/therapists");
    expect(recorded!.query).toEqual({ active: "true", limit: "10", offset: "0" });
    expect(recorded!.headers).toEqual({ accept: "application/json" });
    expect(api.violations).toEqual([]);
  });

  it("body-less POST sends the token and no body or content type", async () => {
    const api = createMockApi().on("POST", "/api/therapists/12/deactivate", { status: 200, body: { id: 12 } }).install();
    setCsrfToken(TOKEN);
    await request("POST", apiPath("therapists", 12, "deactivate"));
    const [recorded] = api.calls("POST", "/api/therapists/12/deactivate");
    expect(recorded!.headers).toEqual({ accept: "application/json", "x-csrf-token": TOKEN });
    expect(recorded!.body).toBeUndefined();
    expect(api.violations).toEqual([]);
  });

  it("login-style POST sends a JSON body, no token (none yet) and returns the parsed answer", async () => {
    const api = createMockApi().on("POST", "/api/auth/login", { body: { csrf_token: "synthetic" } }).install();
    const result = await request<{ csrf_token: string }>("POST", apiPath("auth", "login"), {
      body: { username: "synthetic-user", password: "synthetic-pass" },
    });
    expect(result).toEqual({ csrf_token: "synthetic" });
    const [recorded] = api.calls("POST", "/api/auth/login");
    expect(recorded!.headers).toEqual({ accept: "application/json", "content-type": "application/json" });
    expect(recorded!.body).toEqual({ username: "synthetic-user", password: "synthetic-pass" });
  });

  it("maps a mocked 422 and 429 to ApiError values", async () => {
    createMockApi()
      .on("POST", "/api/patients", { status: 422, body: { code: "validation_error", errors: [{ loc: ["body", "x"], msg: "bad" }] } })
      .on("POST", "/api/auth/login", { status: 429, body: { code: "login_locked", retry_after: 30 }, headers: { "Retry-After": "30" } })
      .install();
    const invalid = (await caught(request("POST", apiPath("patients"), { body: {} }))) as ApiError;
    expect(invalid.fieldErrors).toEqual([{ loc: ["body", "x"], msg: "bad" }]);
    const locked = (await caught(request("POST", apiPath("auth", "login"), { body: {} }))) as ApiError;
    expect(locked.status).toBe(429);
    expect(locked.retryAfterSeconds).toBe(30);
  });

  it("a mocked answer without body (204-like) resolves undefined", async () => {
    createMockApi().on("POST", "/api/auth/logout", { status: 204 }).on("DELETE", "/api/patients/5", {}).install();
    await expect(request("POST", apiPath("auth", "logout"))).resolves.toBeUndefined();
    await expect(request("DELETE", apiPath("patients", 5))).resolves.toBeUndefined();
  });

  it("every well-formed route the client can build passes the mock's path rule", async () => {
    const api = createMockApi()
      .on("GET", "/api/health", { body: {} })
      .on("GET", "/api/therapy-types", { body: [] })
      .on("PATCH", "/api/patients/2147483647/assignments/1", { body: {} })
      .install();
    await request("GET", apiPath("health"));
    await request("GET", apiPath("therapy-types"), { query: { active: false } });
    await request("PATCH", apiPath("patients", 2147483647, "assignments", 1), { body: { a: 1 } });
    expect(api.violations).toEqual([]);
    expect(api.requests.map((r) => r.method)).toEqual(["GET", "GET", "PATCH"]);
  });

  it("an unregistered route is a violation and surfaces as NetworkError (the mock rejects)", async () => {
    const api = createMockApi().install();
    const error = await caught(request("GET", apiPath("health")));
    expect(error).toBeInstanceOf(NetworkError);
    expect(api.violations.length).toBeGreaterThan(0);
    api.violations.length = 0; // expected here; keep the suite-wide violation check green
  });
});

// compile-time sanity: ApiPath is a branded string and Method is the six-value union
const _typeChecks = (path: ApiPath, method: Method) => [path.length, method.length];
void _typeChecks;
