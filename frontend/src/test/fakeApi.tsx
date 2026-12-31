/**
 * A stand-in for the backend: routes answer with canned JSON, and every request is kept so
 * a test can check what the dashboard actually sent.
 */
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { vi } from "vitest";

import { createQueryClient } from "../api/queryClient";
import type { Me } from "../api/types";
import { AppRoutes, Providers } from "../App";
import { setToken } from "../auth/token";

export interface Sent {
  method: string;
  path: string;
  query: URLSearchParams;
  headers: Headers;
  body: unknown;
}

/** A JSON body, a `reply(...)`, or a function of the request that returns either. */
type Answer = unknown;

/** `{ status, body }` answers with that status; anything else is a 200 with it as the body. */
export function reply(status: number, body: unknown) {
  return { __reply: true as const, status, body };
}

export function fakeApi(routes: Record<string, Answer>) {
  const sent: Sent[] = [];

  async function handle(request: Request): Promise<Response> {
    const url = new URL(request.url);
    const text = await request.text();
    const entry: Sent = {
      method: request.method,
      path: url.pathname,
      query: url.searchParams,
      headers: request.headers,
      body: text === "" ? undefined : (JSON.parse(text) as unknown),
    };
    sent.push(entry);
    const key = `${request.method} ${url.pathname}`;
    if (!(key in routes)) {
      return Response.json(
        { error: { code: "not_faked", message: `No fake for ${key}` } },
        { status: 501 },
      );
    }
    const answer = routes[key];
    const result =
      typeof answer === "function"
        ? (answer as (sent: Sent) => unknown)(entry)
        : answer;
    if (typeof result === "object" && result !== null && "__reply" in result) {
      const { status, body } = result as ReturnType<typeof reply>;
      return status === 204
        ? new Response(null, { status })
        : Response.json(body, { status });
    }
    return Response.json(result);
  }

  vi.stubGlobal("fetch", vi.fn(handle));
  return {
    sent,
    calls: (method: string, path: string) =>
      sent.filter((entry) => entry.method === method && entry.path === path),
  };
}

export const TENANT = {
  id: "t-1",
  name: "Sunrise Dental",
  timezone: "Asia/Kolkata",
  guest_until: null as string | null,
};

export function meAs(role: Me["role"], staffId: string | null = null): Me {
  return {
    user_id: "u-1",
    email: `${role}@sunrise.example`,
    role,
    staff_id: staffId,
    tenant: TENANT,
  };
}

/** The app at `path`, logged in unless `token` is null. */
export function renderApp(
  path: string,
  { token = "a-token" }: { token?: string | null } = {},
) {
  if (token !== null) setToken(token);
  const client = createQueryClient();
  client.setDefaultOptions({ queries: { retry: false } });
  return render(
    <Providers client={client}>
      <MemoryRouter initialEntries={[path]}>
        <AppRoutes />
      </MemoryRouter>
    </Providers>,
  );
}

/** Freeze "now" without freezing timers, so queries and clicks still run. */
export function freezeNow(iso: string) {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(iso));
}
