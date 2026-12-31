import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { getToken } from "../auth/token";
import { summary } from "./data";
import { TENANT, fakeApi, freezeNow, meAs, renderApp, reply } from "./fakeApi";

const ISSUED_TO_GUEST = {
  access_token: "guest-token",
  token_type: "bearer",
  expires_in: 3600,
  user_id: "u-guest",
  tenant_id: "t-guest",
  role: "owner",
  staff_id: null,
};

function guestMe() {
  return {
    ...meAs("owner"),
    email: "guest-0123456789abcdef@guest.invalid",
    tenant: {
      ...TENANT,
      name: "Sample Family Clinic",
      guest_until: "2026-11-10T20:00:00Z",
    },
  };
}

function guestApi(visit: unknown = ISSUED_TO_GUEST) {
  return fakeApi({
    "POST /api/v1/auth/guest": visit,
    "GET /api/v1/auth/me": guestMe(),
    "GET /api/v1/analytics/summary": summary(),
    "GET /api/v1/handoffs": [],
    "GET /api/v1/bookings": [],
    "GET /api/v1/staff": [],
    "GET /api/v1/services": [],
  });
}

describe("visiting as a guest", () => {
  it("opens a sample clinic from the login page, with no account", async () => {
    freezeNow("2026-11-09T20:00:00Z");
    const api = guestApi();
    renderApp("/login", { token: null });

    await userEvent.click(
      await screen.findByRole("button", { name: "Explore a sample clinic" }),
    );

    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(api.calls("POST", "/api/v1/auth/guest")).toHaveLength(1);
    expect(getToken()).toBe("guest-token");
    const banner = screen.getByRole("note", { name: "Sample clinic" });
    expect(banner).toHaveTextContent("You're exploring a sample clinic.");
    expect(banner).toHaveTextContent("made up");
    expect(banner).toHaveTextContent("deleted in about 24 hours");
    // The made-up login address isn't shown.
    expect(screen.queryByText(/guest\.invalid/)).not.toBeInTheDocument();
    expect(screen.getByText("Guest visitor")).toBeInTheDocument();
  });

  it("is offered on the sign-up page and the front page too", async () => {
    guestApi();
    const { unmount } = renderApp("/signup", { token: null });
    expect(
      await screen.findByRole("button", { name: "Explore a sample clinic" }),
    ).toBeInTheDocument();
    unmount();

    renderApp("/", { token: null });
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Just looking? Explore a sample clinic, no sign-up",
      }),
    );
    expect(await screen.findByRole("note", { name: "Sample clinic" })).toBeInTheDocument();
  });

  it("says why when a visit can't start", async () => {
    guestApi(
      reply(429, {
        error: {
          code: "too_many_requests",
          message: "The demo has too many visitors right now. Try again in a little while.",
        },
      }),
    );
    renderApp("/login", { token: null });

    await userEvent.click(
      await screen.findByRole("button", { name: "Explore a sample clinic" }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent("too many visitors");
    expect(getToken()).toBeNull();
  });

  it("leaves the sample clinic to set up a real one", async () => {
    guestApi();
    renderApp("/");

    const banner = await screen.findByRole("note", { name: "Sample clinic" });
    await userEvent.click(within(banner).getByRole("button", { name: "Set up your own clinic" }));

    await waitFor(() => {
      expect(getToken()).toBeNull();
    });
    expect(await screen.findByRole("button", { name: "Create my clinic" })).toBeInTheDocument();
  });

  it("shows no banner in a real clinic", async () => {
    fakeApi({
      "GET /api/v1/auth/me": meAs("owner"),
      "GET /api/v1/analytics/summary": summary(),
      "GET /api/v1/handoffs": [],
    });
    renderApp("/");

    expect(await screen.findByRole("heading", { name: "Overview" })).toBeInTheDocument();
    expect(screen.queryByRole("note", { name: "Sample clinic" })).not.toBeInTheDocument();
    expect(screen.getByText("owner@sunrise.example")).toBeInTheDocument();
  });
});
