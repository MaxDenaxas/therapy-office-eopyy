/**
 * Conformance of the API client to the committed backend contract (`contracts/`).
 *
 * The contract is parsed and drives the real client: every operation is sent through `apiPath`
 * and `request` against the strict fetch mock, and what was sent is compared with the contract.
 * A change of the contract, of the client or of the mock that breaks their agreement fails here.
 *
 * ID policy (deliberate, NOT numeric equivalence): the backend accepts ids up to 2^63 - 1, the
 * frontend only up to 2^31 - 1. JavaScript numbers are exact only up to 2^53 - 1, so the backend
 * range cannot be represented; the frontend refuses what is outside its own range instead of
 * rounding it.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMockApi } from "../test/mockApi";
import { ALLOWED_QUERY_KEYS, apiPath, request, type ApiPath, type Method } from "./client";
import { clearCsrfToken, CSRF_HEADER, setCsrfToken } from "./csrf";
import { ApiError, InvalidResponseError, parseErrorResponse } from "./errors";
import { fetchHealth } from "./health";

// ---------------------------------------------------------------- the contract, parsed

// Read with Node, not imported: Vite refuses files outside frontend/ and its dev server should
// stay that way. The specifier is a variable because the project has no Node type definitions.
const nodeFs: string = "node:fs";
const { readFileSync } = (await import(/* @vite-ignore */ nodeFs)) as {
  readFileSync: (path: string, encoding: "utf8") => string;
};
const { dirname } = import.meta as ImportMeta & { dirname: string };
const readContract = (file: string) =>
  readFileSync(`${dirname}/../../../contracts/${file}`, "utf8");

interface Schema {
  $ref?: string;
  type?: string;
  const?: unknown;
  anyOf?: Schema[];
  items?: Schema;
  maxItems?: number;
  properties?: Record<string, Schema>;
  required?: string[];
  additionalProperties?: boolean | Schema;
  /** A string when the number has 16 digits or more (see `parseExact`). */
  maximum?: number | string;
  minimum?: number;
  description?: string;
}
interface Parameter {
  name: string;
  in: string;
  required: boolean;
  schema: Schema;
}
interface ContractResponse {
  content?: Record<string, { schema: Schema }>;
  headers?: Record<string, unknown>;
}
interface RawOperation {
  parameters?: Parameter[];
  requestBody?: { content: Record<string, unknown> };
  responses: Record<string, ContractResponse>;
}
interface OpenApi {
  paths: Record<string, Record<string, RawOperation>>;
  components: { schemas: Record<string, Schema> };
}
interface CatalogueError {
  code: string;
  status: number | null;
}

/** JSON.parse would round 2^63 - 1, so integers of 16 digits or more are kept as strings. */
function parseExact(text: string): OpenApi {
  return JSON.parse(text.replace(/(:\s*)(\d{16,})(?=\s*[,}])/g, '$1"$2"')) as OpenApi;
}

function parseCatalogue(text: string): CatalogueError[] {
  const block = /<!-- codes:begin -->\s*```json\r?\n([\s\S]*?)```/.exec(text)?.[1];
  if (block === undefined) throw new Error("codes.md has no machine-readable section");
  return (JSON.parse(block) as { errors: CatalogueError[] }).errors;
}

const contract = parseExact(readContract("openapi.json"));
const catalogue = parseCatalogue(readContract("codes.md"));

const operations = Object.entries(contract.paths).flatMap(([template, item]) =>
  Object.entries(item).map(([verb, operation]) => ({
    name: `${verb.toUpperCase()} ${template}`,
    method: verb.toUpperCase() as Method,
    template,
    parameters: operation.parameters ?? [],
    requestBody: operation.requestBody,
    responses: operation.responses,
  })),
);
type Operation = (typeof operations)[number];

const isSafe = (method: string) => method === "GET" || method === "HEAD";
const parametersIn = (where: string) =>
  operations.flatMap((op) =>
    op.parameters.filter((p) => p.in === where).map((p) => ({ op, parameter: p, schema: p.schema })),
  );
const schemaNamed = (name: string): Schema => {
  const schema = contract.components.schemas[name];
  if (schema === undefined) throw new Error(`the contract has no schema ${name}`);
  return schema;
};

/** The path of an operation as application code builds it: route words and numeric ids. */
function clientPath(op: Operation, id = 1): ApiPath {
  return apiPath(
    ...op.template
      .split("/")
      .slice(2)
      .map((segment) => (segment.startsWith("{") ? id : segment)),
  );
}
const filled = (op: Operation, id = 1) => op.template.replace(/\{[^}]+\}/g, String(id));

function successStatus(op: Operation): number {
  const statuses = Object.keys(op.responses).filter((status) => status.startsWith("2"));
  expect(statuses).toHaveLength(1);
  return Number(statuses[0]);
}

/** Sends one contract operation through the real client and returns what reached fetch. */
async function send(op: Operation, id = 1, query?: Record<string, boolean | number>) {
  const status = successStatus(op);
  const api = createMockApi().install();
  api.on(op.method, filled(op, id), status === 204 ? { status } : { status, body: { ok: true } });
  const result = await request<unknown>(op.method, clientPath(op, id), {
    query,
    body: op.requestBody === undefined ? undefined : {},
  });
  expect(api.requests).toHaveLength(1);
  return { sent: api.requests[0]!, result, status };
}

// ---------------------------------------------------------------- a small schema interpreter

const ANNOTATIONS = new Set(["title", "description"]);
const SUPPORTED = new Set([
  "$ref", "type", "const", "anyOf", "items", "maxItems", "properties", "required",
  "additionalProperties",
]);

/** Follows `$ref`; throws on a keyword this file does not interpret, so none is ignored. */
function resolve(schema: Schema): Schema {
  for (const keyword of Object.keys(schema)) {
    if (!SUPPORTED.has(keyword) && !ANNOTATIONS.has(keyword)) {
      throw new Error(`schema keyword not supported by this test: ${keyword}`);
    }
  }
  return schema.$ref === undefined ? schema : resolve(schemaNamed(schema.$ref.split("/").pop()!));
}

function conforms(raw: Schema, value: unknown): boolean {
  const schema = resolve(raw);
  if (schema.anyOf !== undefined) return schema.anyOf.some((option) => conforms(option, value));
  if ("const" in schema && value !== schema.const) return false;
  switch (schema.type) {
    case "string":
      return typeof value === "string";
    case "boolean":
      return typeof value === "boolean";
    case "integer":
      return Number.isInteger(value);
    case "array":
      return (
        Array.isArray(value) &&
        value.length <= (schema.maxItems ?? Infinity) &&
        value.every((item) => schema.items === undefined || conforms(schema.items, item))
      );
    case "object": {
      if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
      const record = value as Record<string, unknown>;
      const extra = schema.additionalProperties ?? true;
      return (
        (schema.required ?? []).every((key) => key in record) &&
        Object.entries(record).every(([key, item]) => {
          const property = schema.properties?.[key];
          if (property !== undefined) return conforms(property, item);
          return typeof extra === "boolean" ? extra : conforms(extra, item);
        })
      );
    }
    default:
      throw new Error("schema type not supported by this test");
  }
}

/** The largest value a schema describes: every property, and arrays filled to `maxItems`. */
function sample(raw: Schema): unknown {
  const schema = resolve(raw);
  if (schema.anyOf !== undefined) return sample(schema.anyOf[0]!);
  if ("const" in schema) return schema.const;
  switch (schema.type) {
    case "string":
      return "text";
    case "boolean":
      return true;
    case "integer":
      return 7;
    case "array":
      return Array.from({ length: schema.maxItems ?? 1 }, () => sample(schema.items!));
    case "object":
      return Object.fromEntries(
        Object.entries(schema.properties ?? {}).map(([key, item]) => [key, sample(item)]),
      );
    default:
      throw new Error("schema type not supported by this test");
  }
}

beforeEach(() => clearCsrfToken());

// ---------------------------------------------------------------- tests

describe("operations", () => {
  it("the contract was read", () => {
    expect(operations.length).toBeGreaterThan(0);
    expect(catalogue.length).toBeGreaterThan(0);
  });

  it.each(operations)("$name: the client can send it as documented", async (op) => {
    const { sent, result, status } = await send(op);
    expect(sent.method).toBe(op.method);
    expect(sent.path).toBe(filled(op));
    expect(sent.query).toEqual({});
    if (op.requestBody === undefined) {
      expect(sent.body).toBeUndefined();
      expect(sent.headers).not.toHaveProperty("content-type");
    } else {
      expect(Object.keys(op.requestBody.content)).toEqual([sent.headers["content-type"]]);
      expect(sent.body).toEqual({});
    }
    expect(result).toEqual(status === 204 ? undefined : { ok: true });
  });

  // The endpoint functions that exist. A new module in src/api must be added here (or, if it
  // calls no endpoint, to `infrastructure`), so no endpoint escapes the comparison.
  const infrastructure = ["client", "csrf", "errors"];
  const endpoints = [
    { module: "health", operation: "GET /api/health", body: {}, call: () => fetchHealth() },
  ];

  it("every API module is covered", () => {
    const modules = Object.keys(import.meta.glob("./*.ts"))
      .filter((file) => !file.endsWith(".test.ts"))
      .map((file) => file.slice(2, -3));
    const covered = new Set([...infrastructure, ...endpoints.map((e) => e.module)]);
    expect(modules.sort()).toEqual([...covered].sort());
  });

  it.each(endpoints)("$module calls $operation of the contract", async (endpoint) => {
    const op = operations.find((candidate) => candidate.name === endpoint.operation);
    expect(op).toBeDefined();
    const api = createMockApi().on(op!.method, filled(op!), { body: endpoint.body }).install();
    await endpoint.call();
    expect(api.requests.map((r) => `${r.method} ${r.path}`)).toEqual([`${op!.method} ${filled(op!)}`]);
  });
});

describe("query parameters", () => {
  const queries = parametersIn("query");
  const isBoolean = (schema: Schema) =>
    schema.type === "boolean" || (schema.anyOf?.some((option) => option.type === "boolean") ?? false);

  it("the allow-list is exactly the set of query parameters in the contract", () => {
    expect([...ALLOWED_QUERY_KEYS].sort()).toEqual(
      [...new Set(queries.map((q) => q.parameter.name))].sort(),
    );
  });

  it.each(queries)("$op.name ?$parameter.name: the documented values are sent unchanged", async (q) => {
    const { name, schema, required } = q.parameter;
    expect(required).toBe(false); // the client never requires one
    let values: (boolean | number)[];
    if (isBoolean(schema)) {
      values = [true, false];
    } else {
      expect(schema.type).toBe("integer");
      expect(schema.minimum).toBeTypeOf("number");
      expect(schema.maximum).toBeTypeOf("number");
      values = [schema.minimum!, schema.maximum as number];
    }
    for (const value of values) {
      expect((await send(q.op, 1, { [name]: value })).sent.query).toEqual({ [name]: String(value) });
    }
  });

  it.each(queries.filter((q) => q.schema.type === "integer"))(
    "$op.name ?$parameter.name: a value above the documented maximum is not clamped",
    async (q) => {
      // The client has one generic cap; the limit per parameter is the backend's to enforce (422).
      const above = (q.schema.maximum as number) + 1;
      const { sent } = await send(q.op, 1, { [q.parameter.name]: above });
      expect(sent.query).toEqual({ [q.parameter.name]: String(above) });
    },
  );
});

describe("CSRF", () => {
  // OpenAPI does not declare the header as a parameter; the contract names it in the description
  // of the two `csrf_token` properties, which is where the token comes from.
  it.each(["LoginSucceeded", "SessionAuthenticated"])("%s names the header the client uses", (name) => {
    const description = schemaNamed(name).properties?.csrf_token?.description ?? "";
    expect(description.match(/\bX-[A-Za-z-]+/g)).toEqual([CSRF_HEADER]);
  });

  it("the contract has both safe and unsafe operations", () => {
    expect(new Set(operations.map((op) => isSafe(op.method)))).toEqual(new Set([true, false]));
  });

  it.each(operations)("$name: the token is sent only if the method is unsafe", async (op) => {
    const header = CSRF_HEADER.toLowerCase();
    expect((await send(op)).sent.headers).not.toHaveProperty(header); // no token yet

    setCsrfToken("synthetic-token");
    const { headers } = (await send(op)).sent;
    if (isSafe(op.method)) {
      expect(headers).not.toHaveProperty(header);
      expect(Object.values(headers)).not.toContain("synthetic-token");
    } else {
      expect(headers[header]).toBe("synthetic-token");
    }
  });
});

describe("health", () => {
  const schema = contract.paths["/api/health"]!.get!.responses["200"]!.content!["application/json"]!
    .schema;

  // The guard must agree with the schema on every value, in both directions.
  it.each<[string, unknown, boolean]>([
    ["the current body", { status: "ok", version: "0.1.0", environment: "test" }, true],
    ["an empty object", {}, true],
    ["an unknown string field", { anything: "text" }, true],
    ["a number value", { status: 1 }, false],
    ["a null value", { status: null }, false],
    ["a boolean value", { status: true }, false],
    ["a nested object", { status: { text: "ok" } }, false],
    ["one bad value among good ones", { status: "ok", version: 1 }, false],
    ["null", null, false],
    ["an array", [], false],
    ["an array of strings", ["ok"], false],
    ["a string", "ok", false],
    ["a number", 1, false],
  ])("%s: the guard and the schema agree", async (_name, body, valid) => {
    expect(conforms(schema, body)).toBe(valid);
    createMockApi().on("GET", "/api/health", { body }).install();
    if (valid) await expect(fetchHealth()).resolves.toEqual(body);
    else await expect(fetchHealth()).rejects.toBeInstanceOf(InvalidResponseError);
  });
});

describe("errors", () => {
  const errorResponses = operations.flatMap((op) =>
    Object.entries(op.responses)
      .filter(([status]) => !status.startsWith("2"))
      .map(([status, response]) => ({ name: `${op.name} ${status}`, status: Number(status), response })),
  );

  it("every documented error body is JSON whose code the client reads", () => {
    expect(errorResponses.length).toBeGreaterThan(0);
    for (const { name, status, response } of errorResponses) {
      expect(Object.keys(response.content ?? {}), name).toEqual(["application/json"]);
      const schema = response.content!["application/json"]!.schema;
      for (const variant of schema.anyOf ?? [schema]) {
        expect(resolve(variant).required, name).toContain("code");
        const body = sample(variant) as { code: string };
        expect(conforms(variant, body), name).toBe(true);
        const error = parseErrorResponse(status, JSON.stringify(body), null);
        expect([error.status, error.code], name).toEqual([status, body.code]);
      }
    }
  });

  it.each(catalogue)("$code: a catalogued code reaches the caller", async ({ code, status }) => {
    // `status` is null only for the generic fallback code, which has no fixed status.
    const sentStatus = status ?? 418;
    createMockApi().on("GET", "/api/health", { status: sentStatus, body: { code } }).install();
    const error: unknown = await fetchHealth().catch((reason: unknown) => reason);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: sentStatus, code });
  });

  it("validation_error: the largest documented body is kept completely", () => {
    const body = sample(schemaNamed("ApiValidationError")) as { code: string; errors: unknown[] };
    const { errors } = schemaNamed("ApiValidationError").properties!;
    expect(body.errors).toHaveLength(errors!.maxItems!);
    const error = parseErrorResponse(422, JSON.stringify(body), null);
    expect(error.code).toBe("validation_error");
    expect(error.fieldErrors).toEqual(body.errors);
  });

  it("login_locked: the seconds are read from the documented field or header", async () => {
    const locked = operations.find((op) => op.name === "POST /api/auth/login")!.responses["429"]!;
    const schema = locked.content!["application/json"]!.schema;
    const [header] = Object.keys(locked.headers ?? {});
    const body = sample(schema) as Record<string, unknown>;
    expect(body.code).toBe("login_locked");

    // The field alone, then the header alone.
    for (const reply of [{ body }, { body: { code: body.code }, headers: { [header!]: "7" } }]) {
      createMockApi().on("POST", "/api/auth/login", { status: 429, ...reply }).install();
      const error: unknown = await request("POST", apiPath("auth", "login"), { body: {} }).catch(
        (reason: unknown) => reason,
      );
      expect(error).toMatchObject({ status: 429, code: "login_locked", retryAfterSeconds: 7 });
    }
  });
});

describe("id policy: the frontend range is deliberately narrower than the backend's", () => {
  const FRONTEND_MAX_ID = 2 ** 31 - 1;
  const BACKEND_MAX_ID = 2n ** 63n - 1n;
  const ids = parametersIn("path");
  const withId = operations.filter((op) => op.template.includes("{"));

  it("the backend maximum is 2^63 - 1 for every id in a path", () => {
    expect(ids.length).toBeGreaterThan(0);
    for (const { op, parameter, schema } of ids) {
      expect(schema.type, op.name).toBe("integer");
      expect(schema.minimum, op.name).toBe(1);
      expect(schema.maximum, `${op.name} ${parameter.name}`).toBe(String(BACKEND_MAX_ID));
    }
  });

  it("frontend maximum < largest exact JavaScript integer < backend maximum", () => {
    expect(FRONTEND_MAX_ID).toBeLessThan(Number.MAX_SAFE_INTEGER);
    expect(BigInt(Number.MAX_SAFE_INTEGER) < BACKEND_MAX_ID).toBe(true);
    // Why the backend range cannot simply be adopted: its maximum is not a JavaScript number.
    expect(BigInt(Number(BACKEND_MAX_ID))).not.toBe(BACKEND_MAX_ID);
  });

  it.each(withId)("$name: the first and last supported id are sent exactly", async (op) => {
    for (const id of [1, FRONTEND_MAX_ID]) {
      expect((await send(op, id)).sent.path).toBe(filled(op, id));
    }
  });

  const unsupported: [string, string][] = [
    ["0", "0"],
    ["one above the frontend maximum", "2147483648"],
    ["2^53 - 1, the last exact integer", "9007199254740991"],
    ["2^53, the first unsafe integer", "9007199254740992"],
    ["2^53 + 1, which JavaScript rounds", "9007199254740993"],
    ["2^63 - 1, the backend maximum", String(BACKEND_MAX_ID)],
  ];

  it.each(unsupported)("%s is refused by the path builder and by request()", async (_name, digits) => {
    const api = createMockApi().install();
    for (const op of withId) {
      expect(() => clientPath(op, Number(digits)), op.name).toThrow(TypeError);
      const forged = op.template.replace(/\{[^}]+\}/g, digits) as ApiPath;
      await expect(request(op.method, forged), op.name).rejects.toBeInstanceOf(TypeError);
    }
    expect(api.requests).toEqual([]); // refused, not rounded, truncated or sent
  });

  it.each([-1, 1.5, NaN, Infinity])("%s is not an id", (value) => {
    expect(() => apiPath("patients", value)).toThrow(TypeError);
  });

  it("an id that JSON.parse rounded in a response cannot address a record", async () => {
    // request() does not validate bodies, so the rounded number does reach the caller. The path
    // builder is what stops it from naming another record.
    vi.stubGlobal("fetch", vi.fn(async () => new Response('{"id":9007199254740993}')));
    const { id } = await request<{ id: number }>("GET", apiPath("patients", 1));
    expect(Number.isSafeInteger(id)).toBe(false);
    expect(() => apiPath("patients", id)).toThrow(TypeError);
  });
});

describe("the fetch mock", () => {
  it.each(operations)("$name: the mock knows every word of the route", async (op) => {
    // Nothing is registered, so the mock describes the request; a word it does not know would
    // appear as ":segment".
    const api = createMockApi().install();
    await expect(request(op.method, clientPath(op))).rejects.toThrow();
    api.dispose(); // the violation is intended here
    expect(api.violations).toEqual([
      `unmatched request: ${op.method} ${op.template.replace(/\{[^}]+\}/g, ":id")}`,
    ]);
  });
});
