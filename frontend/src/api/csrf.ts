/**
 * The CSRF token of the current session, kept in memory only. It is never
 * written to storage or cookies and never logged; a page reload loses it and
 * `GET /api/auth/session` supplies a new one.
 */

export const CSRF_HEADER = "X-CSRF-Token";

const TOKEN_PATTERN = /^[\x21-\x7E]{1,256}$/;

let currentToken: string | null = null;

/** Replaces any previous token. An invalid token clears the stored one and throws. */
export function setCsrfToken(token: string): void {
  if (typeof token !== "string" || !TOKEN_PATTERN.test(token)) {
    currentToken = null;
    throw new TypeError("Invalid CSRF token");
  }
  currentToken = token;
}

export function getCsrfToken(): string | null {
  return currentToken;
}

export function clearCsrfToken(): void {
  currentToken = null;
}
