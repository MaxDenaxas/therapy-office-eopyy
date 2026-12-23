import { afterEach, describe, expect, it, vi } from "vitest";
import { createMockApi } from "../test/mockApi";
import { clearCsrfToken, setCsrfToken } from "./csrf";
import { ApiError, InvalidResponseError, NetworkError } from "./errors";
import { fetchHealth } from "./health";

const HEALTH = { status: "ok", version: "0.0.0-test", environment: "development" };

afterEach(() => {
  clearCsrfToken();
});

async function caught(promise: Promise<unknown>): Promise<unknown> {
  try {
    await promise;
  } catch (error) {
    return error;
  }
  throw new Error("expected the promise to reject");
}

describe("fetchHealth", () => {
  it("requests GET /api/health with only an Accept header and resolves with the parsed body", async () => {
    const api = createMockApi().on("GET", "/api/health", { body: HEALTH }).install();
    await expect(fetchHealth()).resolves.toEqual(HEALTH);
    expect(api.requests).toHaveLength(1);
    const [recorded] = api.calls("GET", "/api/health");
    expect(recorded!.query).toEqual({});
    expect(recorded!.headers).toEqual({ accept: "application/json" });
    expect(recorded!.body).toBeUndefined();
    expect(api.violations).toEqual([]);
  });

  it("never sends a CSRF token, even when one is stored", async () => {
    const api = createMockApi().on("GET", "/api/health", { body: HEALTH }).install();
    setCsrfToken("synthetic-token-for-health");
    await fetchHealth();
    const [recorded] = api.calls("GET", "/api/health");
    expect(Object.keys(recorded!.headers)).not.toContain("x-csrf-token");
  });

  it("sends the request with same-origin credentials, no-store caching, redirect error and same-origin mode", async () => {
    const fn = vi.fn(async () => new Response(JSON.stringify(HEALTH), { status: 200 }));
    vi.stubGlobal("fetch", fn);
    await fetchHealth();
    const [url, init] = fn.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe("/api/health");
    expect(init.method).toBe("GET");
    expect(init.credentials).toBe("same-origin");
    expect(init.cache).toBe("no-store");
    expect(init.redirect).toBe("error");
    expect(init.mode).toBe("same-origin");
  });

  it("accepts a JSON body served as text/plain (as the App tests do)", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 200 })));
    await expect(fetchHealth()).resolves.toEqual({});
  });

  // The committed G0 contract (GET /api/health 200): {"type":"object","additionalProperties":{"type":"string"}}
  // with no named or required properties. Nothing else may be required, and nothing less accepted.
  it.each([
    ["an empty object (the contract names no required property)", {}],
    ["the fields the backend currently returns", HEALTH],
    ["a single unknown string field", { anything: "goes" }],
    ["empty-string values", { a: "", b: "" }],
    ["many arbitrary keys", { "x-y": "1", Z: "two", "": "empty key", "with space": "v" }],
    ["an own __proto__ key holding a string", JSON.parse('{"__proto__":"x"}')],
  ])("accepts %s", async (_n, body) => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(body), { status: 200 })));
    await expect(fetchHealth()).resolves.toEqual(body);
  });

  it.each([
    ["an empty body", () => new Response("", { status: 200 })],
    ["a whitespace-only body", () => new Response("  \n ", { status: 200 })],
    ["204 without a body", () => new Response(null, { status: 204 })],
    ["JSON null", () => new Response("null", { status: 200 })],
    ["an empty array", () => new Response("[]", { status: 200 })],
    ["an array of strings", () => new Response('["ok"]', { status: 200 })],
    ["a JSON string", () => new Response('"ok"', { status: 200 })],
    ["a JSON number", () => new Response("5", { status: 200 })],
    ["JSON true", () => new Response("true", { status: 200 })],
    ["JSON false", () => new Response("false", { status: 200 })],
    ["a number value", () => new Response('{"status":1}', { status: 200 })],
    ["a null value", () => new Response('{"status":null}', { status: 200 })],
    ["a boolean value", () => new Response('{"status":true}', { status: 200 })],
    ["a nested object value", () => new Response('{"status":{"a":"b"}}', { status: 200 })],
    ["an array value", () => new Response('{"status":["ok"]}', { status: 200 })],
    ["a valid field next to a numeric one", () => new Response('{"status":"ok","uptime":12}', { status: 200 })],
    ["a valid field next to a null one", () => new Response('{"status":"ok","version":null}', { status: 200 })],
    ["a non-string value as the LAST key", () => new Response('{"a":"x","b":"y","c":"z","d":0}', { status: 200 })],
    ["an own __proto__ key holding an object", () => new Response('{"__proto__":{"a":1}}', { status: 200 })],
    ["201 with an empty body", () => new Response("", { status: 201 })],
  ])("rejects %s with an InvalidResponseError and never reports a healthy server", async (_n, make) => {
    const fn = vi.fn(async () => make());
    vi.stubGlobal("fetch", fn);
    const error = await caught(fetchHealth());
    expect(error).toBeInstanceOf(InvalidResponseError);
    expect((error as Error).message).toBe("Invalid response (HTTP 200)");
    expect(fn).toHaveBeenCalledTimes(1); // no retry
  });

  it("keeps response content out of the validation error", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response('{"status":"SECRET-HEALTH-TEXT","n":1}', { status: 200 })));
    const error = await caught(fetchHealth());
    expect(error).toBeInstanceOf(InvalidResponseError);
    expect([String(error), JSON.stringify(error), (error as Error).stack ?? ""].join("|")).not.toContain("SECRET");
    expect("cause" in (error as Error)).toBe(false);
  });

  it("does not mask transport errors as validation errors (HTTP error with a valid-looking body is still an ApiError)", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response('{"status":"ok"}', { status: 503 })));
    expect(await caught(fetchHealth())).toBeInstanceOf(ApiError);
  });

  it.each([500, 502, 503])("rejects with an ApiError for HTTP %s", async (status) => {
    createMockApi().on("GET", "/api/health", { status, body: { code: "service_unavailable" } }).install();
    const error = await caught(fetchHealth());
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).status).toBe(status);
    expect((error as ApiError).code).toBe("service_unavailable");
  });

  it("rejects with an ApiError (code null) for an HTML error page", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("<html>Bad gateway</html>", { status: 502 })));
    const error = await caught(fetchHealth());
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBeNull();
  });

  it("rejects with a NetworkError when the network fails", async () => {
    vi.stubGlobal("fetch", vi.fn(() => Promise.reject(new TypeError("Failed to fetch"))));
    const error = await caught(fetchHealth());
    expect(error).toBeInstanceOf(NetworkError);
    expect((error as Error).message).toBe("Network request failed");
  });

  it("rejects with an InvalidResponseError when a 200 answer is not JSON", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("OK", { status: 200 })));
    expect(await caught(fetchHealth())).toBeInstanceOf(InvalidResponseError);
  });

  it("passes the signal through and rethrows an abort unchanged", async () => {
    const controller = new AbortController();
    const reason = new DOMException("aborted", "AbortError");
    const fn = vi.fn((_url: string, init: RequestInit) => {
      expect(init.signal).toBe(controller.signal);
      return Promise.reject(reason);
    });
    vi.stubGlobal("fetch", fn);
    controller.abort();
    expect(await caught(fetchHealth(controller.signal))).toBe(reason);
    expect(fn).toHaveBeenCalledTimes(1);
  });

  it("does not retry after a failure", async () => {
    const fn = vi.fn(async () => new Response("{}", { status: 503 }));
    vi.stubGlobal("fetch", fn);
    await caught(fetchHealth());
    expect(fn).toHaveBeenCalledTimes(1);
  });
});
