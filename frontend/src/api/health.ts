import { apiPath, request } from "./client";
import { InvalidResponseError } from "./errors";

/** The contract's schema for GET /api/health: an object whose values are all strings. */
export type Health = Readonly<Record<string, string>>;

function isHealth(value: unknown): value is Health {
  return (
    typeof value === "object" &&
    value !== null &&
    !Array.isArray(value) &&
    Object.values(value).every((item) => typeof item === "string")
  );
}

/**
 * GET /api/health. Rejects when the backend is unreachable or answers with an error.
 * A success body is accepted only if it matches the committed contract schema
 * (`{"type":"object","additionalProperties":{"type":"string"}}`) and nothing more:
 * no field names or values are required. Anything else (empty body, null, array,
 * non-string value) is an InvalidResponseError, never a healthy result.
 */
export async function fetchHealth(signal?: AbortSignal): Promise<Health> {
  const body = await request<unknown>("GET", apiPath("health"), { signal });
  if (!isHealth(body)) throw new InvalidResponseError(200);
  return body;
}
