import { describe, expect, it, vi } from "vitest";
import { assertNoMockApiViolations, createMockApi } from "./mockApi";

// These tests provoke violations on purpose, so each one disposes its mock before ending
// (otherwise setup.ts would, correctly, fail the test).

describe("mockApi", () => {
  it("answers registered routes and records method, path, query, headers and body", async () => {
    const api = createMockApi()
      .on("POST", "/api/therapists", { status: 201, body: { item: { id: 1 } } })
      .install();

    const response = await fetch("/api/therapists?active=true", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": "t" },
      body: JSON.stringify({ full_name: "Θεραπευτής Δοκιμής Α" }),
    });

    expect(response.status).toBe(201);
    expect(await response.json()).toEqual({ item: { id: 1 } });
    expect(api.requests).toEqual([
      {
        method: "POST",
        path: "/api/therapists",
        query: { active: "true" },
        headers: { "content-type": "application/json", "x-csrf-token": "t" },
        body: { full_name: "Θεραπευτής Δοκιμής Α" },
      },
    ]);
    expect(api.violations).toEqual([]);
    expect(api.calls("post", "/api/therapists")).toHaveLength(1);
  });

  it("answers 204 and bodyless replies without a body", async () => {
    createMockApi().on("POST", "/api/auth/logout", { status: 204 }).install();
    const response = await fetch("/api/auth/logout", { method: "POST" });
    expect(response.status).toBe(204);
    expect(await response.text()).toBe("");
  });

  it("supports function handlers and a sequence of replies (the last one repeats)", async () => {
    createMockApi()
      .on("GET", "/api/therapists", { status: 503, body: { code: "service_unavailable" } })
      .on("GET", "/api/therapists", (request) => ({ body: { items: [], seen: request.method } }))
      .install();

    expect((await fetch("/api/therapists")).status).toBe(503);
    expect(await (await fetch("/api/therapists")).json()).toEqual({ items: [], seen: "GET" });
    expect((await fetch("/api/therapists")).status).toBe(200);
  });

  it("rejects an unmatched request and records a violation", async () => {
    const api = createMockApi().install();
    await expect(fetch("/api/therapists")).rejects.toThrow(TypeError);
    expect(api.violations).toEqual(["unmatched request: GET /api/therapists"]);
    api.dispose();
  });

  it("flags URLs that could carry personal data, without repeating them", async () => {
    const api = createMockApi()
      .on("GET", "/api/patients/search", { body: {} })
      .on("GET", "/api/patients", { body: {} })
      .install();

    await fetch("/api/patients/search"); // allowed
    expect(api.violations).toEqual([]);

    await fetch("/api/patients?query=Παπαδοπούλου"); // personal text in the query
    await fetch("/api/patients?active=maybe"); // value outside the rule
    await expect(fetch("/api/patients/12345678901x")).rejects.toThrow(); // personal text in the path

    expect(api.violations).toEqual([
      "GET /api/patients: query breaks the URL privacy rule",
      "GET /api/patients: query breaks the URL privacy rule",
      "GET: path breaks the URL privacy rule",
    ]);
    expect(api.violations.join("\n")).not.toContain("Παπαδοπούλου");
    expect(api.violations.join("\n")).not.toContain("12345678901");
    api.dispose();
  });

  it("M1: an invalid path with an invalid query prints neither the path nor the query", async () => {
    const api = createMockApi().on("GET", "/api/patients", { body: {} }).install();

    await expect(fetch("/api/patients/Παπαδοπούλου-Γιώργος?name=Παπαδοπούλου&active=maybe")).rejects.toThrow();

    // the path is not described at all (not even the known word "patients")
    expect(api.violations).toEqual([
      "GET: path breaks the URL privacy rule",
      "GET: query breaks the URL privacy rule",
    ]);
    const output = api.violations.join("\n");
    for (const forbidden of ["Παπαδοπούλου", "Γιώργος", encodeURIComponent("Παπαδοπούλου"), "name=", "maybe"]) {
      expect(output).not.toContain(forbidden);
    }
    api.dispose();
  });

  it("M2: an unmatched AMKA-shaped path and a lowercase-name path are never printed raw", async () => {
    const api = createMockApi().on("GET", "/api/patients", { body: {} }).install();

    // allowed shape, no handler: numeric segments are masked
    await expect(fetch("/api/patients/12345678901")).rejects.toThrow();
    await expect(fetch("/api/patients/12345678901/assignments/7")).rejects.toThrow();
    // allowed shape (lowercase words), no handler: unknown words are masked
    await expect(fetch("/api/papadopoulou")).rejects.toThrow();
    await expect(fetch("/api/patients/papadopoulou-giorgos")).rejects.toThrow();
    // masked in the query message too
    await expect(fetch("/api/papadopoulou?active=maybe")).rejects.toThrow();

    expect(api.violations).toEqual([
      "unmatched request: GET /api/patients/:id",
      "unmatched request: GET /api/patients/:id/assignments/:id",
      "unmatched request: GET /api/:segment",
      "unmatched request: GET /api/patients/:segment",
      "GET /api/:segment: query breaks the URL privacy rule",
      "unmatched request: GET /api/:segment",
    ]);
    const output = api.violations.join("\n");
    for (const forbidden of ["12345678901", "papadopoulou", "giorgos"]) {
      expect(output).not.toContain(forbidden);
    }
    api.dispose();
  });

  it("M2: a word registered on a handler path is allowed in descriptions", async () => {
    const api = createMockApi().on("GET", "/api/widgets", { body: {} }).install();
    await expect(fetch("/api/widgets/5")).rejects.toThrow();
    expect(api.violations).toEqual(["unmatched request: GET /api/widgets/:id"]);
    api.dispose();
  });

  it("M3: an absolute cross-origin URL never reaches a same-path local handler", async () => {
    const handler = vi.fn(() => ({ body: { items: [] } }));
    const api = createMockApi().on("GET", "/api/therapists", handler).install();

    await expect(fetch("http://evil.example/api/therapists?token=secret#frag")).rejects.toThrow(TypeError);
    await expect(fetch("http://127.0.0.1:9999/api/therapists")).rejects.toThrow(TypeError); // other port
    await expect(fetch("https://127.0.0.1/api/therapists")).rejects.toThrow(TypeError); // other scheme

    expect(handler).not.toHaveBeenCalled();
    expect(api.requests).toEqual([]);
    expect(api.violations).toEqual([
      "GET: request to another origin",
      "GET: request to another origin",
      "GET: request to another origin",
    ]);
    const output = api.violations.join("\n");
    for (const forbidden of ["evil", "secret", "frag", "9999", "https"]) {
      expect(output).not.toContain(forbidden);
    }
    api.dispose();
  });

  it("M3: an absolute URL for the test origin is accepted", async () => {
    const api = createMockApi().on("GET", "/api/therapists", { body: { items: [] } }).install();
    expect((await fetch("http://127.0.0.1/api/therapists")).status).toBe(200);
    expect((await fetch(new URL("http://127.0.0.1/api/therapists"))).status).toBe(200); // URL input
    expect(api.violations).toEqual([]);
  });

  it("Low 1: a Request object is refused explicitly, its headers are never treated as absent", async () => {
    const handler = vi.fn(() => ({ body: {} }));
    const api = createMockApi().on("POST", "/api/therapists", handler).install();
    const request = new Request("http://127.0.0.1/api/therapists", {
      method: "POST",
      headers: { "X-CSRF-Token": "t" },
      body: JSON.stringify({ full_name: "Θεραπευτής Δοκιμής Α" }),
    });

    await expect(fetch(request)).rejects.toThrow(TypeError);

    expect(handler).not.toHaveBeenCalled();
    expect(api.requests).toEqual([]);
    expect(api.violations).toEqual(["GET: Request objects are not supported by mockApi"]);
    expect(api.violations.join("\n")).not.toContain("Δοκιμής");
    api.dispose();
  });

  it("Low 2: non-JSON bodies are recorded as a marker, distinct from an absent body", async () => {
    const api = createMockApi()
      .on("POST", "/api/therapists", { status: 201, body: {} })
      .install();

    const form = new FormData();
    form.append("full_name", "Θεραπευτής Δοκιμής Α");
    await fetch("/api/therapists", { method: "POST", body: form });
    await fetch("/api/therapists", { method: "POST", body: new Blob(["Θεραπευτής"]) });
    await fetch("/api/therapists", { method: "POST", body: "not json: Θεραπευτής" });
    await fetch("/api/therapists", { method: "POST", body: "{\"a\":1}" });
    await fetch("/api/therapists", { method: "POST" });

    expect(api.requests.map((r) => r.body)).toEqual([
      { nonJsonBody: true },
      { nonJsonBody: true },
      { nonJsonBody: true },
      { a: 1 },
      undefined,
    ]);
    // the content of a non-JSON body is not kept anywhere
    expect(JSON.stringify(api.requests)).not.toContain("Θεραπευτής");
  });

  it("Low 3: a repeated query parameter is a violation, reported once per request", async () => {
    const api = createMockApi().on("GET", "/api/therapists", { body: { items: [] } }).install();

    await fetch("/api/therapists?active=true&active=false");
    await fetch("/api/therapists?limit=1&limit=2&limit=3");
    await fetch("/api/therapists?active=true&limit=5"); // distinct keys are fine

    expect(api.violations).toEqual([
      "GET /api/therapists: query repeats a parameter",
      "GET /api/therapists: query repeats a parameter",
    ]);
    api.dispose();
  });

  it("L1: URLs with credentials are rejected before recording or matching, whatever the origin", async () => {
    const handler = vi.fn(() => ({ body: { items: [] } }));
    const api = createMockApi().on("GET", "/api/therapists", handler).install();

    await expect(fetch("http://tester@127.0.0.1/api/therapists")).rejects.toThrow(TypeError); // user only
    await expect(fetch("http://:s3cret@127.0.0.1/api/therapists")).rejects.toThrow(TypeError); // password only
    await expect(fetch("http://tester:s3cret@127.0.0.1/api/therapists")).rejects.toThrow(TypeError); // both
    await expect(fetch(new URL("http://tester:s3cret@127.0.0.1/api/therapists"))).rejects.toThrow(TypeError);
    // credentials on another origin: still reported as credentials, never echoing the host
    await expect(fetch("http://tester:s3cret@evil.example/api/therapists")).rejects.toThrow(TypeError);

    expect(handler).not.toHaveBeenCalled();
    expect(api.requests).toEqual([]);
    expect(api.violations).toEqual(Array(5).fill("GET: URL contains credentials"));
    const output = api.violations.join("\n");
    for (const forbidden of ["tester", "s3cret", "evil", "127.0.0.1"]) {
      expect(output).not.toContain(forbidden);
    }
    api.dispose();
  });

  it("L1: empty credentials (http://@host) are not credentials", async () => {
    const api = createMockApi().on("GET", "/api/therapists", { body: { items: [] } }).install();
    expect((await fetch("http://@127.0.0.1/api/therapists")).status).toBe(200);
    expect(api.violations).toEqual([]);
  });

  it("L2: every allowed method is accepted, recorded in upper case, and answered", async () => {
    const methods = ["GET", "HEAD", "POST", "PATCH", "PUT", "DELETE"];
    const api = createMockApi();
    for (const method of methods) api.on(method, "/api/therapists", { status: 204 });
    api.install();

    for (const method of methods) {
      expect((await fetch("/api/therapists", { method })).status).toBe(204);
      expect((await fetch("/api/therapists", { method: method.toLowerCase() })).status).toBe(204);
    }
    expect((await fetch("/api/therapists")).status).toBe(204); // no method means GET

    expect(api.requests.map((r) => r.method)).toEqual([
      ...methods.flatMap((method) => [method, method]),
      "GET",
    ]);
    expect(api.violations).toEqual([]);
  });

  it("L2: unknown, malformed or look-alike methods are rejected and never echoed", async () => {
    const handler = vi.fn(() => ({ body: {} }));
    const api = createMockApi().on("GET", "/api/therapists", handler).install();
    const bad = [
      "TRACE",
      "OPTIONS", // a real method, but not on the allow-list
      "CONNECT",
      "ΠΑΠΑΔΟΠΟΥΛΟΥ", // personal-looking text
      "GET ", // trailing space
      " GET",
      "GE\nT",
      "G\u0000ET",
      "", // empty
      "poſt", // U+017F: toUpperCase() would turn it into POST
      "ıf", // U+0131
      "12345678901",
    ];
    for (const method of bad) await expect(fetch("/api/therapists", { method })).rejects.toThrow(TypeError);
    // not even a string
    await expect(fetch("/api/therapists", { method: 5 as unknown as string })).rejects.toThrow(TypeError);
    await expect(fetch("/api/therapists", { method: null as unknown as string })).rejects.toThrow(TypeError);

    expect(handler).not.toHaveBeenCalled();
    expect(api.requests).toEqual([]);
    expect(api.violations).toEqual(Array(bad.length + 2).fill("request method is not allowed"));
    const output = api.violations.join("\n");
    for (const forbidden of ["TRACE", "OPTIONS", "ΠΑΠΑΔΟΠΟΥΛΟΥ", "12345678901", "poſt"]) {
      expect(output).not.toContain(forbidden);
    }
    api.dispose();
  });

  it("L2: the method is checked before any other rule, and a Request input still prints only a valid method", async () => {
    const api = createMockApi().on("GET", "/api/therapists", { body: {} }).install();
    // invalid method together with a cross-origin URL: only the method violation is reported
    await expect(fetch("http://evil.example/api/x", { method: "TRACE" })).rejects.toThrow();
    // Request input with an untrusted init.method: not echoed
    const request = new Request("http://127.0.0.1/api/therapists");
    await expect(fetch(request, { method: "Παπαδοπούλου" })).rejects.toThrow();
    await expect(fetch(request, { method: "post" })).rejects.toThrow();

    expect(api.violations).toEqual([
      "request method is not allowed",
      "request method is not allowed",
      "POST: Request objects are not supported by mockApi",
    ]);
    expect(api.violations.join("\n")).not.toContain("Παπαδοπούλου");
    api.dispose();
  });

  it("assertNoMockApiViolations throws while a violation is pending, then resets", async () => {
    const api = createMockApi().install();
    await expect(fetch("/api/therapists")).rejects.toThrow();
    expect(() => assertNoMockApiViolations()).toThrow(/mockApi violations/);
    expect(() => assertNoMockApiViolations()).not.toThrow();
    api.dispose();
  });
});
