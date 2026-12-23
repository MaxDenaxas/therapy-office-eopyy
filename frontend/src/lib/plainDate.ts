/**
 * Business dates ("plain dates"): calendar dates in Europe/Athens, carried as
 * `YYYY-MM-DD` strings exactly as the backend sends and expects them.
 *
 * A business date is never converted through a JavaScript `Date`, because that
 * shifts the day depending on the machine's time zone. The only `Date` in this
 * module is the *instant* given to `athensToday`.
 */

export type IsoDate = string & { readonly __brand: "IsoDate" };

const MIN_YEAR = 1000;
const MAX_YEAR = 9999;

const ISO_PATTERN = /^(\d{4})-(\d{2})-(\d{2})$/;
const EL_PATTERN = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/;

const DAYS_IN_MONTH = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];

function isLeapYear(year: number): boolean {
  return (year % 4 === 0 && year % 100 !== 0) || year % 400 === 0;
}

function isRealDate(year: number, month: number, day: number): boolean {
  if (year < MIN_YEAR || year > MAX_YEAR) return false;
  if (month < 1 || month > 12) return false;
  const length = month === 2 && isLeapYear(year) ? 29 : DAYS_IN_MONTH[month - 1];
  return day >= 1 && day <= length;
}

function pad(value: number, width: number): string {
  return String(value).padStart(width, "0");
}

/** Strict ASCII `YYYY-MM-DD` that names a real calendar date in 1000-9999. */
export function isValidIso(s: string): s is IsoDate {
  const match = ISO_PATTERN.exec(s);
  if (!match) return false;
  return isRealDate(Number(match[1]), Number(match[2]), Number(match[3]));
}

export function parseIso(s: string): IsoDate | null {
  return isValidIso(s) ? s : null;
}

/** `2026-03-05` -> `05/03/2026`. */
export function formatEl(d: IsoDate): string {
  const match = ISO_PATTERN.exec(d);
  if (!match || !isRealDate(Number(match[1]), Number(match[2]), Number(match[3]))) {
    throw new RangeError("formatEl: not a valid business date");
  }
  return `${match[3]}/${match[2]}/${match[1]}`;
}

/**
 * `d/m/yyyy` or `dd/mm/yyyy` (surrounding whitespace allowed) -> normalised
 * ISO, or null. Two-digit years and other separators are rejected.
 */
export function parseEl(s: string): IsoDate | null {
  const match = EL_PATTERN.exec(s.trim());
  if (!match) return null;
  const day = Number(match[1]);
  const month = Number(match[2]);
  const year = Number(match[3]);
  if (!isRealDate(year, month, day)) return null;
  return `${pad(year, 4)}-${pad(month, 2)}-${pad(day, 2)}` as IsoDate;
}

const athensFormatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: "Europe/Athens",
  era: "short",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/**
 * The calendar date in Athens at the given instant (default: now). A display
 * default only; the backend's business date is authoritative.
 */
export function athensToday(now: Date = new Date()): IsoDate {
  if (Number.isNaN(now.getTime())) {
    throw new RangeError("athensToday: invalid Date");
  }
  const parts = athensFormatter.formatToParts(now);
  const part = (type: string): string =>
    parts.find((p) => p.type === type)?.value ?? "";
  // Without the era, a BCE year would be read as the same positive year.
  // Anything but "AD" (including an unexpected label) fails closed.
  if (part("era") !== "AD") {
    throw new RangeError("athensToday: instant is not in the AD era");
  }
  const candidate = `${part("year").padStart(4, "0")}-${part("month")}-${part("day")}`;
  if (!isValidIso(candidate)) {
    throw new RangeError("athensToday: date outside the supported year range");
  }
  return candidate;
}

/** Order of two validated dates (zero-padded ISO sorts lexicographically). */
export function compareIso(a: IsoDate, b: IsoDate): -1 | 0 | 1 {
  if (a === b) return 0;
  return a < b ? -1 : 1;
}
