import { describe, expect, it } from "vitest";
import {
  ApiError,
  ClientError,
  InvalidResponseError,
  NetworkError,
  parseErrorResponse,
} from "./errors";

/** Builds a validation envelope around `errors`. */
const validation = (errors: unknown) => JSON.stringify({ code: "validation_error", errors });

describe("error classes", () => {
  it("are plain subclasses of ClientError and Error, with their own names", () => {
    const api = parseErrorResponse(500, "", null);
    const net = new NetworkError();
    const invalid = new InvalidResponseError(200);

    for (const err of [api, net, invalid]) {
      expect(err).toBeInstanceOf(ClientError);
      expect(err).toBeInstanceOf(Error);
    }
    expect(api).toBeInstanceOf(ApiError);
    expect(net).toBeInstanceOf(NetworkError);
    expect(invalid).toBeInstanceOf(InvalidResponseError);

    expect(api).not.toBeInstanceOf(NetworkError);
    expect(net).not.toBeInstanceOf(ApiError);
    expect(invalid).not.toBeInstanceOf(ApiError);
    expect(invalid).not.toBeInstanceOf(NetworkError);

    expect(api.name).toBe("ApiError");
    expect(net.name).toBe("NetworkError");
    expect(invalid.name).toBe("InvalidResponseError");
  });

  it("have fixed messages", () => {
    expect(new NetworkError().message).toBe("Network request failed");
    expect(new InvalidResponseError(200).message).toBe("Invalid response (HTTP 200)");
    expect(new InvalidResponseError(204).status).toBe(204);
    expect(parseErrorResponse(500, "", null).message).toBe("HTTP 500");
    expect(parseErrorResponse(422, '{"code":"validation_error"}', null).message).toBe("HTTP 422 validation_error");
    expect(parseErrorResponse(409, '{"code":"some_unknown_code"}', null).message).toBe("HTTP 409 some_unknown_code");
  });

  it("NetworkError carries no cause and no own data", () => {
    const err = new NetworkError();
    expect("cause" in err).toBe(false);
    expect((err as { cause?: unknown }).cause).toBeUndefined();
    expect(Object.keys(err).filter((k) => k !== "name")).toEqual([]);
  });

  it("InvalidResponseError exposes only the status", () => {
    const err = new InvalidResponseError(201);
    expect(Object.keys(err).filter((k) => k !== "name")).toEqual(["status"]);
    expect("cause" in err).toBe(false);
  });
});

describe("parseErrorResponse: never throws", () => {
  const lone = "\ud800";
  it.each([
    ["empty", ""],
    ["whitespace", "  \n\t "],
    ["null literal", "null"],
    ["empty array", "[]"],
    ["array of objects", '[{"code":"x"}]'],
    ["number", "123"],
    ["string literal", '"validation_error"'],
    ["boolean", "true"],
    ["truncated object", '{"code":"abc'],
    ["NUL characters", "\u0000\u0000"],
    ["lone surrogate", lone],
    ["lone surrogate inside JSON string", `{"code":"${lone}"}`],
    ["HTML page", "<html><body>Bad gateway</body></html>"],
    ["deeply nested arrays", "[".repeat(60000)],
    ["deeply nested objects", '{"a":'.repeat(10000)],
    ["very long non-JSON", "x".repeat(1_000_000)],
  ])("%s", (_name, text) => {
    let err: ApiError | undefined;
    expect(() => {
      err = parseErrorResponse(502, text, null);
    }).not.toThrow();
    expect(err).toBeInstanceOf(ApiError);
    expect(err!.status).toBe(502);
    expect(err!.code).toBeNull();
    expect(err!.fieldErrors).toEqual([]);
    expect(err!.retryAfterSeconds).toBeNull();
  });

  it.each([[0], [-1], [200], [999], [Number.MAX_SAFE_INTEGER]])("stores status %s verbatim", (status) => {
    expect(parseErrorResponse(status, "", null).status).toBe(status);
  });
});

describe("parseErrorResponse: size limit", () => {
  const pad = (n: number) => `{"code":"some_code","pad":"${"x".repeat(n)}"}`;
  const base = pad(0).length;

  it("parses a body of exactly 65536 characters", () => {
    const text = pad(65536 - base);
    expect(text.length).toBe(65536);
    expect(parseErrorResponse(500, text, null).code).toBe("some_code");
  });

  it("treats a body of 65537 characters as unparseable", () => {
    const text = pad(65537 - base);
    expect(text.length).toBe(65537);
    const err = parseErrorResponse(500, text, null);
    expect(err.code).toBeNull();
    expect(err.fieldErrors).toEqual([]);
    expect(err.message).toBe("HTTP 500");
  });

  it("also ignores retry_after and fieldErrors of an oversized body", () => {
    const filler = "x".repeat(70000);
    const text = JSON.stringify({ code: "validation_error", retry_after: 5, errors: [{ loc: ["a"], msg: "m" }], filler });
    const err = parseErrorResponse(422, text, null);
    expect(err.code).toBeNull();
    expect(err.retryAfterSeconds).toBeNull();
    expect(err.fieldErrors).toEqual([]);
  });
});

describe("parseErrorResponse: envelope shape", () => {
  it.each([
    ["null", "null"],
    ["array", '[{"code":"x_y"}]'],
    ["string", '"x_y"'],
    ["number", "7"],
    ["boolean", "false"],
  ])("a %s is not an envelope", (_n, text) => {
    expect(parseErrorResponse(400, text, null).code).toBeNull();
  });

  it("reads the code of an object envelope", () => {
    expect(parseErrorResponse(403, '{"code":"csrf_failed"}', null).code).toBe("csrf_failed");
  });

  it("ignores everything other than the documented fields", () => {
    const err = parseErrorResponse(400, '{"code":"bad_thing","message":"nope","detail":{"x":1}}', null);
    expect(err.code).toBe("bad_thing");
    expect(err.fieldErrors).toEqual([]);
    expect(err.retryAfterSeconds).toBeNull();
  });
});

describe("parseErrorResponse: code validation", () => {
  it.each([
    "a",
    "csrf_failed",
    "validation_error",
    "login_locked",
    "service_unavailable",
    "http_404",
    "a1_b2_c3",
    "a".repeat(64),
    "totally_unknown_code",
  ])("accepts and keeps %s", (code) => {
    expect(parseErrorResponse(400, JSON.stringify({ code }), null).code).toBe(code);
  });

  it.each([
    ["empty", ""],
    ["65 characters", "a".repeat(65)],
    ["upper case", "Csrf_failed"],
    ["all upper case", "CSRF"],
    ["leading digit", "1abc"],
    ["leading underscore", "_abc"],
    ["hyphen", "csrf-failed"],
    ["space", "csrf failed"],
    ["trailing newline", "csrf_failed\n"],
    ["leading space", " csrf_failed"],
    ["dot", "a.b"],
    ["slash", "a/b"],
    ["unicode letters", "κωδικός"],
    ["full-width letters", "ａｂｃ"],
    ["markup", "<script>"],
  ])("rejects a code that is %s", (_n, code) => {
    const err = parseErrorResponse(400, JSON.stringify({ code }), null);
    expect(err.code).toBeNull();
    expect(err.message).toBe("HTTP 400");
  });

  it.each([
    ["number", "5"],
    ["null", "null"],
    ["true", "true"],
    ["array", '["csrf_failed"]'],
    ["object", '{"x":1}'],
  ])("rejects a non-string code (%s)", (_n, raw) => {
    expect(parseErrorResponse(400, `{"code":${raw}}`, null).code).toBeNull();
  });

  it("rejects an envelope without a code", () => {
    expect(parseErrorResponse(400, "{}", null).code).toBeNull();
  });

  it("never lets a rejected code reach the message", () => {
    const err = parseErrorResponse(400, JSON.stringify({ code: "Jane Doe 00000000000" }), null);
    expect(err.message).toBe("HTTP 400");
  });
});

describe("parseErrorResponse: fieldErrors", () => {
  it("parses a typical validation response", () => {
    const err = parseErrorResponse(
      422,
      validation([
        { loc: ["body", "name"], msg: "Field required" },
        { loc: ["query", "limit"], msg: "bad" },
      ]),
      null,
    );
    expect(err.code).toBe("validation_error");
    expect(err.fieldErrors).toEqual([
      { loc: ["body", "name"], msg: "Field required" },
      { loc: ["query", "limit"], msg: "bad" },
    ]);
  });

  it("produces entries with exactly loc and msg", () => {
    const err = parseErrorResponse(422, validation([{ loc: ["a"], msg: "m", type: "x", input: "leak", ctx: {} }]), null);
    expect(Object.keys(err.fieldErrors[0]!).sort()).toEqual(["loc", "msg"]);
  });

  it.each([
    ["another code", JSON.stringify({ code: "bad_thing", errors: [{ loc: ["a"], msg: "m" }] })],
    ["no code", JSON.stringify({ errors: [{ loc: ["a"], msg: "m" }] })],
    ["a rejected code", JSON.stringify({ code: "Validation_Error", errors: [{ loc: ["a"], msg: "m" }] })],
    ["no errors key", '{"code":"validation_error"}'],
    ["errors as object", '{"code":"validation_error","errors":{"loc":["a"],"msg":"m"}}'],
    ["errors as string", '{"code":"validation_error","errors":"oops"}'],
    ["errors as null", '{"code":"validation_error","errors":null}'],
    ["errors as number", '{"code":"validation_error","errors":3}'],
    ["empty errors", '{"code":"validation_error","errors":[]}'],
  ])("is empty for %s", (_n, text) => {
    expect(parseErrorResponse(422, text, null).fieldErrors).toEqual([]);
  });

  it("takes at most the first 20 entries", () => {
    const entries = Array.from({ length: 25 }, (_, i) => ({ loc: ["body", `f${i}`], msg: `m${i}` }));
    const err = parseErrorResponse(422, validation(entries), null);
    expect(err.fieldErrors).toHaveLength(20);
    expect(err.fieldErrors[0]!.msg).toBe("m0");
    expect(err.fieldErrors[19]!.msg).toBe("m19");
  });

  it("keeps exactly 20 when exactly 20 are sent, and 1 when 1 is sent", () => {
    const twenty = Array.from({ length: 20 }, (_, i) => ({ loc: ["f"], msg: `m${i}` }));
    expect(parseErrorResponse(422, validation(twenty), null).fieldErrors).toHaveLength(20);
    expect(parseErrorResponse(422, validation(twenty.slice(0, 1)), null).fieldErrors).toHaveLength(1);
  });

  it("cuts to the first 20 entries before skipping invalid ones (never reads beyond index 19)", () => {
    const entries = [
      ...Array.from({ length: 5 }, () => "invalid"),
      ...Array.from({ length: 25 }, (_, i) => ({ loc: ["f"], msg: `m${i}` })),
    ];
    const err = parseErrorResponse(422, validation(entries), null);
    expect(err.fieldErrors.length).toBeLessThanOrEqual(20);
    // entries[20] and later are m15.. and must not appear
    expect(err.fieldErrors.map((e) => e.msg)).not.toContain("m15");
    expect(err.fieldErrors[0]!.msg).toBe("m0");
  });

  it("keeps at most 6 loc elements", () => {
    const err = parseErrorResponse(422, validation([{ loc: ["a", "b", "c", "d", "e", "f", "g", "h"], msg: "m" }]), null);
    expect(err.fieldErrors[0]!.loc).toEqual(["a", "b", "c", "d", "e", "f"]);
  });

  it("keeps only string loc elements (numbers, null, booleans, objects, nested arrays dropped)", () => {
    const err = parseErrorResponse(
      422,
      validation([{ loc: [0, "body", null, "items", 3, true, { a: 1 }, ["x"], "name"], msg: "m" }]),
      null,
    );
    expect(err.fieldErrors[0]!.loc).toEqual(["body", "items", "name"]);
  });

  it("never exceeds 6 loc elements when non-strings are interleaved", () => {
    const loc = [1, "a", 2, "b", 3, "c", 4, "d", 5, "e", 6, "f", 7, "g", 8, "h"];
    const got = parseErrorResponse(422, validation([{ loc, msg: "m" }]), null).fieldErrors[0]!.loc;
    expect(got.length).toBeLessThanOrEqual(6);
    expect(got.every((s) => typeof s === "string")).toBe(true);
    expect(got.slice(0, 3)).toEqual(["a", "b", "c"]);
  });

  it("allows an empty loc and a loc without string elements", () => {
    const err = parseErrorResponse(422, validation([{ loc: [], msg: "m" }, { loc: [1, 2], msg: "n" }]), null);
    expect(err.fieldErrors).toEqual([
      { loc: [], msg: "m" },
      { loc: [], msg: "n" },
    ]);
  });

  it("cuts each loc element to 64 characters", () => {
    const err = parseErrorResponse(422, validation([{ loc: ["x".repeat(100), "y".repeat(64), "z".repeat(63)], msg: "m" }]), null);
    expect(err.fieldErrors[0]!.loc).toEqual(["x".repeat(64), "y".repeat(64), "z".repeat(63)]);
  });

  it("cuts msg to 200 characters", () => {
    const err = parseErrorResponse(422, validation([{ loc: ["a"], msg: "m".repeat(500) }, { loc: ["a"], msg: "n".repeat(200) }]), null);
    expect(err.fieldErrors[0]!.msg).toBe("m".repeat(200));
    expect(err.fieldErrors[1]!.msg).toBe("n".repeat(200));
  });

  it.each([
    ["number", "5"],
    ["null", "null"],
    ["boolean", "true"],
    ["object", '{"x":1}'],
    ["array", '["m"]'],
  ])("replaces a non-string msg (%s) with an empty string", (_n, raw) => {
    const err = parseErrorResponse(422, `{"code":"validation_error","errors":[{"loc":["a"],"msg":${raw}}]}`, null);
    expect(err.fieldErrors).toEqual([{ loc: ["a"], msg: "" }]);
  });

  it("uses an empty msg when msg is missing", () => {
    expect(parseErrorResponse(422, validation([{ loc: ["a"] }]), null).fieldErrors).toEqual([{ loc: ["a"], msg: "" }]);
  });

  it.each([
    ["null", null],
    ["string", "oops"],
    ["number", 4],
    ["array", [["a"], "m"]],
    ["no loc", { msg: "m" }],
    ["loc as string", { loc: "body", msg: "m" }],
    ["loc as object", { loc: { 0: "body" }, msg: "m" }],
    ["loc null", { loc: null, msg: "m" }],
  ])("skips an entry that is %s", (_n, bad) => {
    const err = parseErrorResponse(422, validation([bad, { loc: ["ok"], msg: "kept" }]), null);
    expect(err.fieldErrors).toEqual([{ loc: ["ok"], msg: "kept" }]);
  });

  it("fieldErrors is a real array of fresh objects (not the parsed JSON)", () => {
    const err = parseErrorResponse(422, validation([{ loc: ["a"], msg: "m", extra: "x" }]), null);
    expect(Array.isArray(err.fieldErrors)).toBe(true);
    expect(Array.isArray(err.fieldErrors[0]!.loc)).toBe(true);
  });
});

describe("parseErrorResponse: hostile input", () => {
  it("ignores a __proto__ key carrying a code", () => {
    const err = parseErrorResponse(400, '{"__proto__":{"code":"polluted"}}', null);
    expect(err.code).toBeNull();
    expect(({} as Record<string, unknown>).code).toBeUndefined();
  });

  it("does not pollute Object.prototype through entries, loc or msg", () => {
    const text =
      '{"code":"validation_error","__proto__":{"polluted":"yes"},"errors":[{"__proto__":{"loc":["x"]},"msg":"m"},' +
      '{"loc":["a"],"msg":"m","__proto__":{"polluted":"yes"}},{"loc":["__proto__","constructor","prototype"],"msg":"__proto__"}]}';
    const err = parseErrorResponse(422, text, null);
    expect(({} as Record<string, unknown>).polluted).toBeUndefined();
    expect(Object.prototype.hasOwnProperty.call(Object.prototype, "polluted")).toBe(false);
    // the first entry has no own loc and must be skipped
    expect(err.fieldErrors.map((e) => e.msg)).not.toContain("");
    expect(err.fieldErrors).toContainEqual({ loc: ["a"], msg: "m" });
    expect(err.fieldErrors).toContainEqual({ loc: ["__proto__", "constructor", "prototype"], msg: "__proto__" });
  });

  it("treats toString / constructor style keys as data", () => {
    const err = parseErrorResponse(400, '{"toString":"x","constructor":"y","code":"fine"}', null);
    expect(err.code).toBe("fine");
  });

  it("handles a very long errors array", () => {
    const text = validation(Array.from({ length: 1000 }, () => ({ loc: ["a"], msg: "m" })));
    expect(text.length).toBeLessThanOrEqual(65536);
    expect(parseErrorResponse(422, text, null).fieldErrors).toHaveLength(20);
  });

  it("accepts messages with markup or newlines as plain data", () => {
    const err = parseErrorResponse(422, validation([{ loc: ["a"], msg: "<img src=x onerror=alert(1)>\n" }]), null);
    expect(err.fieldErrors[0]!.msg).toBe("<img src=x onerror=alert(1)>\n");
  });
});

describe("parseErrorResponse: retryAfterSeconds", () => {
  const body = (retry: unknown) => JSON.stringify({ code: "login_locked", retry_after: retry });

  it.each([1, 30, 900, 86400])("accepts body retry_after %s", (n) => {
    expect(parseErrorResponse(429, body(n), null).retryAfterSeconds).toBe(n);
  });

  it.each([
    ["zero", 0],
    ["negative", -5],
    ["above 86400", 86401],
    ["fraction", 1.5],
    ["string number", "30"],
    ["null", null],
    ["true", true],
    ["array", [30]],
    ["object", { v: 30 }],
  ])("ignores an invalid body retry_after (%s)", (_n, v) => {
    expect(parseErrorResponse(429, body(v), null).retryAfterSeconds).toBeNull();
  });

  it("rejects non-finite numbers that JSON cannot carry (huge exponent => Infinity)", () => {
    expect(parseErrorResponse(429, '{"code":"login_locked","retry_after":1e999}', null).retryAfterSeconds).toBeNull();
  });

  it.each([
    ["1", 1],
    ["30", 30],
    ["86400", 86400],
    ["000030", 30],
    ["999999", null],
    ["86401", null],
    ["0", null],
    ["000000", null],
    ["1234567", null],
    ["", null],
    [" 30", null],
    ["30 ", null],
    ["30\n", null],
    ["-5", null],
    ["+5", null],
    ["3.5", null],
    ["1e3", null],
    ["0x10", null],
    ["Wed, 21 Oct 2026 07:28:00 GMT", null],
    ["abc", null],
    ["３０", null],
    ["٣٠", null],
  ])("header %j gives %s when the body has no retry_after", (header, expected) => {
    expect(parseErrorResponse(429, '{"code":"login_locked"}', header).retryAfterSeconds).toBe(expected);
  });

  it("falls back to the header when the body value is invalid", () => {
    expect(parseErrorResponse(429, body(0), "45").retryAfterSeconds).toBe(45);
    expect(parseErrorResponse(429, body("12"), "45").retryAfterSeconds).toBe(45);
    expect(parseErrorResponse(429, body(86401), "45").retryAfterSeconds).toBe(45);
  });

  it("prefers a valid body value over the header", () => {
    expect(parseErrorResponse(429, body(10), "45").retryAfterSeconds).toBe(10);
  });

  it("uses the header when the body is not JSON or not an envelope", () => {
    expect(parseErrorResponse(503, "<html>", "7").retryAfterSeconds).toBe(7);
    expect(parseErrorResponse(503, "[]", "7").retryAfterSeconds).toBe(7);
    expect(parseErrorResponse(503, "", "7").retryAfterSeconds).toBe(7);
  });

  it("is null when neither side is valid, and with a null header", () => {
    expect(parseErrorResponse(429, body(0), "0").retryAfterSeconds).toBeNull();
    expect(parseErrorResponse(429, "{}", null).retryAfterSeconds).toBeNull();
  });

  it("does not depend on the status", () => {
    expect(parseErrorResponse(500, body(5), null).retryAfterSeconds).toBe(5);
    expect(parseErrorResponse(503, "{}", "9").retryAfterSeconds).toBe(9);
  });

  it("reads retry_after from a body whose code is rejected", () => {
    const err = parseErrorResponse(429, JSON.stringify({ code: "BAD", retry_after: 5 }), null);
    expect(err.code).toBeNull();
    expect(err.retryAfterSeconds).toBe(5);
  });
});

describe("errors never carry response content", () => {
  const secrets = ["SECRET-DETAIL-xyz", "Jane Doe", "00000000000", "Bearer abc.def.ghi", "https://example.invalid/leak?x=1"];

  const everyString = (err: Error): string[] => {
    const out: string[] = [err.message, String(err), err.name];
    for (const key of Object.getOwnPropertyNames(err)) {
      if (key === "stack") continue;
      out.push(JSON.stringify((err as unknown as Record<string, unknown>)[key]) ?? "");
    }
    return out;
  };

  it("an ApiError built from a body full of personal-looking data exposes none of it", () => {
    const text = JSON.stringify({
      code: "some_error",
      message: secrets[0],
      detail: secrets[1],
      amka: secrets[2],
      authorization: secrets[3],
      url: secrets[4],
      nested: { everything: secrets },
    });
    const err = parseErrorResponse(400, text, "12");
    for (const s of everyString(err)) for (const secret of secrets) expect(s).not.toContain(secret);
    expect(err.message).toBe("HTTP 400 some_error");
  });

  it("has only the documented own properties", () => {
    const err = parseErrorResponse(422, validation([{ loc: ["a"], msg: "m" }]), null);
    const own = Object.keys(err).filter((k) => k !== "name").sort();
    expect(own).toEqual(["code", "fieldErrors", "retryAfterSeconds", "status"]);
    expect("cause" in err).toBe(false);
  });

  it("rejected codes and unparseable bodies never reach any property", () => {
    const err = parseErrorResponse(500, `not json ${secrets.join(" ")}`, secrets[3]!);
    for (const s of everyString(err)) for (const secret of secrets) expect(s).not.toContain(secret);
    const err2 = parseErrorResponse(500, JSON.stringify({ code: secrets[1] }), null);
    for (const s of everyString(err2)) for (const secret of secrets) expect(s).not.toContain(secret);
  });
});
