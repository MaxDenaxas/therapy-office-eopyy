import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as csrf from "./csrf";
import { CSRF_HEADER, clearCsrfToken, getCsrfToken, setCsrfToken } from "./csrf";

const asToken = (value: unknown) => value as string;

beforeEach(() => {
  clearCsrfToken();
});

afterEach(() => {
  clearCsrfToken();
});

describe("CSRF_HEADER", () => {
  it("is the header name the backend expects", () => {
    expect(CSRF_HEADER).toBe("X-CSRF-Token");
  });
});

describe("token lifecycle", () => {
  it("starts empty", () => {
    expect(getCsrfToken()).toBeNull();
  });

  it("stores and returns a token", () => {
    setCsrfToken("token-one");
    expect(getCsrfToken()).toBe("token-one");
    expect(getCsrfToken()).toBe("token-one"); // reading does not consume it
  });

  it("replaces the previous token", () => {
    setCsrfToken("token-one");
    setCsrfToken("token-two");
    expect(getCsrfToken()).toBe("token-two");
  });

  it("replaces with the same value", () => {
    setCsrfToken("same");
    setCsrfToken("same");
    expect(getCsrfToken()).toBe("same");
  });

  it("clears the token, repeatedly", () => {
    setCsrfToken("token-one");
    clearCsrfToken();
    expect(getCsrfToken()).toBeNull();
    clearCsrfToken();
    expect(getCsrfToken()).toBeNull();
  });

  it("can be set again after clearing", () => {
    setCsrfToken("a");
    clearCsrfToken();
    setCsrfToken("b");
    expect(getCsrfToken()).toBe("b");
  });

  it("returns a primitive string (not a wrapper that could be mutated)", () => {
    setCsrfToken("abc");
    expect(typeof getCsrfToken()).toBe("string");
  });
});

describe("valid tokens", () => {
  const allPrintable = Array.from({ length: 0x7e - 0x21 + 1 }, (_, i) => String.fromCharCode(0x21 + i)).join("");

  it.each([
    ["one character", "x"],
    ["the first printable character", "!"],
    ["the last printable character", "~"],
    ["exactly 256 characters", "a".repeat(256)],
    ["every printable ASCII character", allPrintable],
    ["URL-safe base64", "AbC_dEf-123"],
    ["base64 with padding and slashes", "ab+/cd=="],
    ["quotes and brackets", "\"'<>[]{}"],
  ])("accepts %s", (_n, token) => {
    setCsrfToken(token);
    expect(getCsrfToken()).toBe(token);
  });
});

describe("invalid tokens", () => {
  it.each([
    ["empty string", ""],
    ["257 characters", "a".repeat(257)],
    ["very long", "a".repeat(100_000)],
    ["a space", " "],
    ["a space inside", "abc def"],
    ["a leading space", " abc"],
    ["a trailing space", "abc "],
    ["a tab", "abc\tdef"],
    ["a newline", "abc\ndef"],
    ["a trailing newline", "abc\n"],
    ["a carriage return", "abc\rdef"],
    ["a NUL character", "abc\u0000"],
    ["DEL (0x7F)", "abc\u007f"],
    ["a control character", "abc\u001f"],
    ["0x20 only", "\u0020"],
    ["a non-ASCII letter", "tokén"],
    ["a Greek letter", "τοκεν"],
    ["an emoji", "abc\u{1F600}"],
    ["a non-breaking space", "abc\u00a0def"],
    ["a zero-width space", "abc\u200bdef"],
    ["a line separator", "abc\u2028def"],
    ["a lone surrogate", "abc\ud800"],
    ["a full-width character", "ａｂｃ"],
  ])("rejects %s with a TypeError", (_n, token) => {
    expect(() => setCsrfToken(token)).toThrow(TypeError);
    expect(getCsrfToken()).toBeNull();
  });

  it.each([
    ["null", null],
    ["undefined", undefined],
    ["a number", 123],
    ["NaN", Number.NaN],
    ["a boolean", true],
    ["an object", { toString: () => "abc" }],
    ["a String object", new String("abc")],
    ["an array of one string", ["abc"]],
    ["a function", () => "abc"],
    ["a bigint", 10n],
  ])("rejects %s", (_n, value) => {
    expect(() => setCsrfToken(asToken(value))).toThrow(TypeError);
    expect(getCsrfToken()).toBeNull();
  });

  it("throws the fixed message", () => {
    expect(() => setCsrfToken("")).toThrow("Invalid CSRF token");
    expect(() => setCsrfToken(asToken(null))).toThrow("Invalid CSRF token");
  });

  it("clears a previously valid token before throwing", () => {
    setCsrfToken("valid-token");
    expect(() => setCsrfToken("not valid")).toThrow(TypeError);
    expect(getCsrfToken()).toBeNull();
  });

  it("a rejected token does not become the token, and a later valid one works", () => {
    setCsrfToken("first");
    expect(() => setCsrfToken("a".repeat(257))).toThrow(TypeError);
    setCsrfToken("second");
    expect(getCsrfToken()).toBe("second");
  });

  it("never echoes the rejected value", () => {
    const secretish = ["SECRET token with space", "SECRET\u0000TOKEN", "SECRET".repeat(100)];
    for (const bad of secretish) {
      let error: unknown;
      try {
        setCsrfToken(bad);
      } catch (e) {
        error = e;
      }
      expect(error).toBeInstanceOf(TypeError);
      const err = error as TypeError;
      expect(err.message).toBe("Invalid CSRF token");
      expect(err.message).not.toContain("SECRET");
      expect("cause" in err).toBe(false);
      expect(JSON.stringify(Object.getOwnPropertyNames(err).map((k) => k === "stack" ? "" : (err as unknown as Record<string, unknown>)[k]))).not.toContain("SECRET");
    }
  });

  it("never echoes a non-string value either", () => {
    let error: unknown;
    try {
      setCsrfToken(asToken({ secret: "SECRET-VALUE" }));
    } catch (e) {
      error = e;
    }
    expect((error as TypeError).message).not.toContain("SECRET");
    expect((error as TypeError).message).not.toContain("object");
  });
});

describe("no persistence and no exposure", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
    window.sessionStorage.clear();
  });

  it("writes to neither web storage nor cookies, whatever happens", () => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    const setItem = vi.spyOn(Storage.prototype, "setItem");
    const cookieBefore = document.cookie;

    setCsrfToken("persist-me-not");
    setCsrfToken("replaced-token");
    expect(() => setCsrfToken("bad token")).toThrow(TypeError);
    setCsrfToken("again-valid");
    clearCsrfToken();

    expect(setItem).not.toHaveBeenCalled();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
    expect(document.cookie).toBe(cookieBefore);
    expect(document.cookie).not.toContain("persist-me-not");
  });

  it("does not log", () => {
    const spies = (["log", "info", "warn", "error", "debug", "trace"] as const).map((m) =>
      vi.spyOn(console, m).mockImplementation(() => undefined),
    );
    setCsrfToken("quiet-token");
    expect(() => setCsrfToken("")).toThrow(TypeError);
    clearCsrfToken();
    for (const spy of spies) expect(spy).not.toHaveBeenCalled();
  });

  it("exports exactly the documented API (the token variable is not exported)", () => {
    expect(Object.keys(csrf).sort()).toEqual(["CSRF_HEADER", "clearCsrfToken", "getCsrfToken", "setCsrfToken"]);
  });

  it("the token is not reachable through the module namespace values", () => {
    setCsrfToken("hidden-token-value");
    expect(JSON.stringify(Object.values(csrf).filter((v) => typeof v !== "function"))).not.toContain("hidden-token-value");
  });
});
