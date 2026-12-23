/**
 * The access token, kept so a page refresh doesn't log the user out.
 *
 * Storage can be missing or throw (private windows, blocked site data), so every access is
 * guarded and the app still works for the length of the tab without it.
 */
const KEY = "receptionist.token";

let current: string | null = read();
const listeners = new Set<() => void>();

function read(): string | null {
  try {
    return globalThis.localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function getToken(): string | null {
  return current;
}

export function setToken(token: string | null): void {
  current = token;
  try {
    if (token === null) globalThis.localStorage.removeItem(KEY);
    else globalThis.localStorage.setItem(KEY, token);
  } catch {
    // Kept in memory only.
  }
  listeners.forEach((listener) => {
    listener();
  });
}

/** Called whenever the token changes, including when the API says it is no longer valid. */
export function onTokenChange(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
