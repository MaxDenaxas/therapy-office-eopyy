import { afterEach, describe, expect, it, vi } from "vitest";
import {
  athensToday,
  compareIso,
  formatEl,
  isValidIso,
  parseEl,
  parseIso,
  type IsoDate,
} from "./plainDate";

const iso = (s: string) => s as IsoDate;

describe("isValidIso / parseIso", () => {
  it.each(["2024-02-29", "2000-02-29", "2026-12-31", "1000-01-01", "9999-12-31"])(
    "accepts %s",
    (s) => {
      expect(isValidIso(s)).toBe(true);
      expect(parseIso(s)).toBe(s);
    },
  );

  it.each([
    ["29 February in a non-leap year", "2025-02-29"],
    ["29 February 1900 (century, not leap)", "1900-02-29"],
    ["31 February", "2026-02-31"],
    ["31 April", "2026-04-31"],
    ["month 13", "2026-13-01"],
    ["month 00", "2026-00-10"],
    ["day 00", "2026-01-00"],
    ["missing zero padding", "2026-1-5"],
    ["empty string", ""],
    ["ISO datetime", "2026-03-05T10:00:00Z"],
    ["datetime with space", "2026-03-05 10:00"],
    ["surrounding whitespace", " 2026-03-05"],
    ["trailing newline", "2026-03-05\n"],
    ["slashes", "2026/03/05"],
    ["year below 1000", "0999-12-31"],
    ["five-digit year", "10000-01-01"],
    ["Arabic-Indic digits", "٢٠٢٦-٠٣-٠٥"],
    ["fullwidth digits", "２０２６-０３-０５"],
  ])("rejects %s", (_name, s) => {
    expect(isValidIso(s)).toBe(false);
    expect(parseIso(s)).toBeNull();
  });

  it.each(["2026-06-31", "2026-09-31", "2026-11-31"])(
    "rejects day 31 in the 30-day month of %s",
    (s) => {
      expect(isValidIso(s)).toBe(false);
      expect(parseIso(s)).toBeNull();
      expect(parseEl(`31/${s.slice(5, 7)}/2026`)).toBeNull();
    },
  );

  it("accepts day 30 and rejects day 31 in every 30-day month", () => {
    for (const month of ["04", "06", "09", "11"]) {
      expect(isValidIso(`2026-${month}-30`)).toBe(true);
      expect(isValidIso(`2026-${month}-31`)).toBe(false);
    }
  });

  it("applies the leap-year rule", () => {
    expect(isValidIso("2000-02-29")).toBe(true); // divisible by 400
    expect(isValidIso("2100-02-29")).toBe(false); // century, not by 400
    expect(isValidIso("2024-02-29")).toBe(true);
    expect(isValidIso("2023-02-29")).toBe(false);
  });
});

describe("formatEl / parseEl", () => {
  it("formats ISO as dd/mm/yyyy", () => {
    expect(formatEl(iso("2026-03-05"))).toBe("05/03/2026");
    expect(formatEl(iso("1000-01-01"))).toBe("01/01/1000");
  });

  it("refuses to format an unvalidated value", () => {
    expect(() => formatEl(iso("2026-02-31"))).toThrow(RangeError);
    expect(() => formatEl(iso("nonsense"))).toThrow(RangeError);
  });

  it.each([
    ["05/03/2026", "2026-03-05"],
    ["5/3/2026", "2026-03-05"],
    ["05/3/2026", "2026-03-05"],
    ["  5/3/2026  ", "2026-03-05"],
    ["\t29/02/2024\n", "2024-02-29"],
    ["31/12/9999", "9999-12-31"],
  ])("parses %j", (input, expected) => {
    expect(parseEl(input)).toBe(expected);
  });

  it.each([
    "29/02/2025",
    "31/02/2026",
    "31/04/2026",
    "00/01/2026",
    "01/00/2026",
    "32/01/2026",
    "01/13/2026",
    "5/3/26",
    "05/03/226",
    "05/03/02026",
    "05/03/0999",
    "05-03-2026",
    "05.03.2026",
    "05 03 2026",
    "2026-03-05",
    "5//2026",
    "",
    "   ",
    "05/03/2026/",
    "005/03/2026",
    "٠٥/٠٣/٢٠٢٦",
  ])("rejects %j", (input) => {
    expect(parseEl(input)).toBeNull();
  });

  it("round-trips every day of a leap year and a century year", () => {
    for (const year of [2024, 1900]) {
      const months = [31, year === 2024 ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
      months.forEach((length, m) => {
        for (let d = 1; d <= length; d += 1) {
          const value = `${year}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
          expect(isValidIso(value)).toBe(true);
          expect(parseEl(formatEl(iso(value)))).toBe(value);
        }
      });
    }
  });
});

describe("athensToday", () => {
  const at = (s: string) => athensToday(new Date(s));

  it("handles the winter midnight boundary (UTC+2)", () => {
    expect(at("2026-01-15T21:59:00Z")).toBe("2026-01-15");
    expect(at("2026-01-15T22:00:00Z")).toBe("2026-01-16");
  });

  it("handles the summer midnight boundary (UTC+3)", () => {
    expect(at("2026-07-15T20:59:00Z")).toBe("2026-07-15");
    expect(at("2026-07-15T21:00:00Z")).toBe("2026-07-16");
  });

  it("handles the 2026 spring DST change (29 March)", () => {
    expect(at("2026-03-28T21:59:00Z")).toBe("2026-03-28"); // still UTC+2
    expect(at("2026-03-28T22:00:00Z")).toBe("2026-03-29");
    expect(at("2026-03-29T20:59:00Z")).toBe("2026-03-29"); // now UTC+3
    expect(at("2026-03-29T21:00:00Z")).toBe("2026-03-30");
  });

  it("handles the 2026 autumn DST change (25 October)", () => {
    expect(at("2026-10-24T20:59:00Z")).toBe("2026-10-24"); // still UTC+3
    expect(at("2026-10-24T21:00:00Z")).toBe("2026-10-25");
    expect(at("2026-10-25T21:59:00Z")).toBe("2026-10-25"); // now UTC+2
    expect(at("2026-10-25T22:00:00Z")).toBe("2026-10-26");
  });

  it("gives 1 January in Athens on New Year's Eve at 22:30Z", () => {
    expect(at("2026-12-31T21:59:00Z")).toBe("2026-12-31");
    expect(at("2026-12-31T22:30:00Z")).toBe("2027-01-01");
  });

  it("returns the Athens date, not the UTC date, late in the evening UTC", () => {
    expect(at("2026-06-30T23:30:00Z")).toBe("2026-07-01");
  });

  it("rejects an invalid Date with a RangeError", () => {
    expect(() => athensToday(new Date(Number.NaN))).toThrow(RangeError);
    expect(() => athensToday(new Date("not a date"))).toThrow(/invalid Date/);
  });

  it("rejects instants outside the supported year range", () => {
    expect(() => athensToday(new Date(Date.UTC(9999, 11, 31, 22, 30)))).toThrow(RangeError);
    expect(() => athensToday(new Date(Date.UTC(999, 11, 31, 12, 0)))).toThrow(RangeError);
    expect(() => athensToday(new Date(8.64e15))).toThrow(RangeError);
  });

  it("rejects BCE instants instead of reading them as AD years", () => {
    // Without the era, these format as ordinary positive years in 1000-9999.
    const bce = (year: number): Date => {
      const d = new Date(Date.UTC(2000, 5, 15, 12));
      d.setUTCFullYear(year);
      return d;
    };
    for (const year of [-2000, -999, -1000, -5000, -8998, 0, -1, -998]) {
      expect(() => athensToday(bce(year))).toThrow(RangeError);
      expect(() => athensToday(bce(year))).toThrow(/AD era/);
    }
    // Year 1 AD is in the AD era but below the supported range.
    expect(() => athensToday(bce(1))).toThrow(/supported year range/);
  });

  it("keeps error messages free of the input date", () => {
    for (const d of [new Date(Date.UTC(-2000, 5, 15)), new Date(8.64e15)]) {
      let caught: unknown = undefined;
      try {
        athensToday(d);
      } catch (error) {
        caught = error;
      }
      // Asserted outside the try block, so these cannot be swallowed.
      expect(caught).toBeInstanceOf(RangeError);
      expect((caught as RangeError).message).not.toMatch(/\d{3,}/);
    }
  });

  it("still returns ordinary AD dates unchanged", () => {
    expect(athensToday(new Date("2026-06-15T12:00:00Z"))).toBe("2026-06-15");
    expect(athensToday(new Date("2026-01-15T22:00:00Z"))).toBe("2026-01-16");
  });

  it("accepts the edges of the supported range", () => {
    expect(athensToday(new Date(Date.UTC(9999, 11, 31, 12, 0)))).toBe("9999-12-31");
    expect(athensToday(new Date(Date.UTC(1000, 0, 1, 12, 0)))).toBe("1000-01-01");
  });

  describe("without an argument", () => {
    afterEach(() => {
      vi.useRealTimers();
    });

    it("uses the current instant", () => {
      vi.useFakeTimers();
      vi.setSystemTime(new Date("2026-12-31T22:30:00Z"));
      expect(athensToday()).toBe("2027-01-01");
      vi.setSystemTime(new Date("2026-12-31T21:30:00Z"));
      expect(athensToday()).toBe("2026-12-31");
    });
  });
});

describe("compareIso", () => {
  it("orders dates and returns exactly -1, 0 or 1", () => {
    expect(compareIso(iso("2026-03-05"), iso("2026-03-06"))).toBe(-1);
    expect(compareIso(iso("2026-03-06"), iso("2026-03-05"))).toBe(1);
    expect(compareIso(iso("2026-03-05"), iso("2026-03-05"))).toBe(0);
  });

  it("orders across month, year and padding boundaries", () => {
    expect(compareIso(iso("2026-02-28"), iso("2026-10-01"))).toBe(-1);
    expect(compareIso(iso("2027-01-01"), iso("2026-12-31"))).toBe(1);
    expect(compareIso(iso("1000-01-01"), iso("9999-12-31"))).toBe(-1);
  });

  it("sorts consistently with Array.sort", () => {
    const dates = ["2026-10-01", "2024-02-29", "2026-02-28", "1999-12-31"].map(iso);
    expect([...dates].sort(compareIso)).toEqual([
      "1999-12-31",
      "2024-02-29",
      "2026-02-28",
      "2026-10-01",
    ]);
  });
});

/*
 * Source guard (decision E).
 *
 * A lightweight heuristic against parsing business dates through `Date`. It
 * is NOT static analysis. It strips comments and then looks for:
 *   - `Date.parse(`;
 *   - `new Date(` (also `new globalThis.Date(`, `window.`, `self.`) whose first
 *     argument is a string/template literal;
 *   - `new Date(` whose first argument is a plain identifier or property chain
 *     (also `a["b"]`, `x!`, `x as T`, and each side of `??` / `||`) whose last
 *     name has a word like iso, date, valid or on (snake_case or camelCase)
 *     and does not end in a numeric word (ms, timestamp, epoch, time, at, ...).
 *
 * Limitations:
 *   - Comment stripping is regex-based and does not understand strings,
 *     template literals or regex literals. A comment-like sequence inside one
 *     (e.g. "a//b", or "/*" in one string and "*" + "/" in a later one) can
 *     delete real code, and that code is then HIDDEN from the guard.
 *   - It cannot see through aliases, helper functions, computed or
 *     parenthesised arguments, or values fetched elsewhere; names that do not
 *     look like dates pass, and a deliberately obfuscated call passes.
 * The branded IsoDate type is the primary protection; this only catches the
 * obvious slip. Scans non-test files under src/ (src/test/ is excluded).
 */
const DATE_WORDS = new Set(["iso", "date", "valid", "on"]);
const NUMERIC_WORDS = new Set([
  "ms",
  "millis",
  "milliseconds",
  "timestamp",
  "epoch",
  "time",
  "at",
]);

function nameWords(name: string): string[] {
  return name
    .replace(/([A-Z]+)([A-Z][a-z])/g, "$1_$2")
    .replace(/([a-z0-9])([A-Z])/g, "$1_$2")
    .toLowerCase()
    .split("_")
    .filter(Boolean);
}

function looksLikeBusinessDateName(name: string): boolean {
  const words = nameWords(name);
  if (words.length === 0 || NUMERIC_WORDS.has(words[words.length - 1])) return false;
  return words.some((word) => DATE_WORDS.has(word));
}

function stripComments(source: string): string {
  return source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:"'`])\/\/.*$/gm, "$1");
}

function findUnsafeDateUse(source: string): string[] {
  const code = stripComments(source);
  const findings: string[] = [];
  if (/\bDate\s*\.\s*parse\s*\(/.test(code)) findings.push("Date.parse(...)");
  const call = /\bnew\s+(?:(?:globalThis|window|self)\s*\.\s*)?Date\s*\(\s*([^)]*)/g;
  for (const match of code.matchAll(call)) {
    const firstArgument = match[1].split(",")[0];
    for (const rawOperand of firstArgument.split(/\?\?|\|\|/)) {
      const operand = rawOperand
        .trim()
        .replace(/\s+as\s+[\w$.<>[\]| ]+$/, "")
        .replace(/!+$/, "")
        .replace(/\[\s*["'`]([^"'`]+)["'`]\s*\]/g, ".$1")
        .trim();
      if (/^["'`]/.test(operand)) {
        findings.push("new Date(<string literal>)");
        continue;
      }
      const chain = /^([A-Za-z_$][\w$]*(?:\s*\??\.\s*[A-Za-z_$][\w$]*)*)$/.exec(operand);
      if (!chain) continue;
      const last = chain[1].split(/\??\./).pop()!.trim();
      if (looksLikeBusinessDateName(last)) findings.push(`new Date(${chain[1]})`);
    }
  }
  return findings;
}

describe("source guard: no business dates through Date", () => {
  it("detects the unsafe patterns it is meant to catch", () => {
    expect(findUnsafeDateUse(`Date.parse(x)`)).toHaveLength(1);
    expect(findUnsafeDateUse(`new Date("2026-03-05")`)).toHaveLength(1);
    expect(findUnsafeDateUse("new Date(`${y}-${m}-${d}`)")).toHaveLength(1);
    expect(findUnsafeDateUse(`new Date(valid_from)`)).toHaveLength(1);
    expect(findUnsafeDateUse(`new Date(row.valid_to)`)).toHaveLength(1);
    expect(findUnsafeDateUse(`new Date(isoDate)`)).toHaveLength(1);
    expect(findUnsafeDateUse(`new Date(license_date)`)).toHaveLength(1);
  });

  it("detects common TypeScript forms around business-date names", () => {
    for (const code of [
      `new Date(row.valid_from!)`,
      `new Date(valid_from as string)`,
      `new Date(row.valid_from as string | null)`,
      `new Date(row["valid_from"])`,
      `new Date(row['valid_from'])`,
      `new Date(d.date ?? "")`,
      `new Date(x || issuedOn)`,
      `new Date(issuedOn)`,
      `new Date(ISODate)`,
      `new Date(validTo)`,
      `new Date(row?.licenseDate)`,
      `new globalThis.Date("2026-01-01")`,
      `new window.Date(valid_from)`,
      `Date.parse(globalThis.Date.parse)`,
    ]) {
      expect(findUnsafeDateUse(code), code).not.toEqual([]);
    }
  });

  it("leaves legitimate usage alone", () => {
    expect(findUnsafeDateUse(`new Date()`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(Date.UTC(2026, 0, 1))`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(timestampMs)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(epoch)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(now.getTime() + 1000)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(Number.NaN)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(row.valid_from_ms)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(dateMs)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(row.created_at)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(updated_at)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(ts ?? 0)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(row["timestamp"]!)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(comparison)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(candidate)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(validated)`)).toEqual([]);
    expect(findUnsafeDateUse(`new Date(now as number)`)).toEqual([]);
    expect(findUnsafeDateUse(`// new Date("2026-03-05") in a comment`)).toEqual([]);
    expect(findUnsafeDateUse(`/* Date.parse(x) */ const a = 1;`)).toEqual([]);
  });

  it("finds nothing in the application sources", () => {
    const sources = import.meta.glob(
      ["/src/**/*.{ts,tsx}", "!/src/**/*.test.{ts,tsx}", "!/src/test/**"],
      { query: "?raw", import: "default", eager: true },
    ) as Record<string, string>;
    const files = Object.keys(sources);
    expect(files.length).toBeGreaterThan(0);
    expect(files).toContain("/src/lib/plainDate.ts");
    const offenders = files.flatMap((file) =>
      findUnsafeDateUse(sources[file]).map((finding) => `${file}: ${finding}`),
    );
    expect(offenders).toEqual([]);
  });
});
