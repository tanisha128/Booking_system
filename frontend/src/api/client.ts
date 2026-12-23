import createClient from "openapi-fetch";

import { getToken, setToken } from "../auth/token";
import type { paths } from "./schema";

/** An error the API explained, with its machine-readable code. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;

  constructor(status: number, code: string, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

export const api = createClient<paths>({
  baseUrl: globalThis.location.origin,
  // Looked up on each call, so tests can stand in for the network.
  fetch: (request) => globalThis.fetch(request),
});

api.use({
  onRequest({ request }) {
    const token = getToken();
    if (token !== null) request.headers.set("Authorization", `Bearer ${token}`);
    return request;
  },
});

interface Envelope {
  error?: { code?: string; message?: string };
  detail?: unknown;
}

function toApiError(response: Response, body: unknown): ApiError {
  const envelope = (body ?? {}) as Envelope;
  const code = envelope.error?.code ?? `http_${response.status}`;
  const message = envelope.error?.message ?? "Something went wrong. Please try again.";
  return new ApiError(response.status, code, message);
}

/**
 * The data from an API call, or an ApiError. A 401 means the login is no longer valid, so
 * it signs the user out everywhere rather than leaving each page to notice.
 */
export async function unwrap<T>(
  call: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await call;
  if (!response.ok) {
    if (response.status === 401 && getToken() !== null) setToken(null);
    throw toApiError(response, error);
  }
  return data as T;
}

/** A message fit to show a person, whatever went wrong. */
export function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  return "Could not reach the server. Check your connection and try again.";
}
