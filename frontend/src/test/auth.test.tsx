import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { getToken } from "../auth/token";
import { DR_RAO, summary, handoff } from "./data";
import { fakeApi, freezeNow, meAs, renderApp, reply } from "./fakeApi";

const LANDING = "The AI receptionist for clinics";

const ISSUED_TO_OWNER = {
  access_token: "new-owner",
  token_type: "bearer",
  expires_in: 3600,
  user_id: "u-9",
  tenant_id: "t-9",
  role: "owner",
  staff_id: null,
};

const MANAGER_ROUTES = {
  "GET /api/v1/auth/me": meAs("manager"),
  "GET /api/v1/analytics/summary": summary(),
  "GET /api/v1/handoffs": [],
  "GET /api/v1/bookings": [],
  "GET /api/v1/staff": [],
  "GET /api/v1/services": [],
};

describe("signing in", () => {
  it("shows visitors the product, then logs them in to the overview", async () => {
    const api = fakeApi({
      ...MANAGER_ROUTES,
      "POST /api/v1/auth/login": {
        access_token: "issued",
        token_type: "bearer",
        expires_in: 3600,
        user_id: "u-1",
        tenant_id: "t-1",
        role: "manager",
        staff_id: null,
      },
    });
    renderApp("/", { token: null });

    expect(
      await screen.findByRole("heading", { level: 1, name: LANDING }),
    ).toBeInTheDocument();
    await userEvent.click(
      within(screen.getByRole("banner")).getByRole("link", { name: "Log in" }),
    );
    await userEvent.type(
      await screen.findByLabelText("Email"),
      "manager@sunrise.example",
    );
    await userEvent.type(
      screen.getByLabelText("Password"),
      "a-long-enough-password",
    );
    await userEvent.click(screen.getByRole("button", { name: "Log in" }));

    expect(
      await screen.findByRole("heading", { name: "Overview" }),
    ).toBeInTheDocument();
    expect(api.calls("POST", "/api/v1/auth/login")[0]?.body).toEqual({
      email: "manager@sunrise.example",
      password: "a-long-enough-password",
    });
    expect(
      api.calls("GET", "/api/v1/auth/me")[0]?.headers.get("Authorization"),
    ).toBe("Bearer issued");
  });

  it("says what was wrong when the login is refused", async () => {
    fakeApi({
      "POST /api/v1/auth/login": reply(401, {
        error: {
          code: "invalid_credentials",
          message: "The email or password is incorrect.",
        },
      }),
    });
    renderApp("/login", { token: null });

    await userEvent.type(
      await screen.findByLabelText("Email"),
      "someone@sunrise.example",
    );
    await userEvent.type(screen.getByLabelText("Password"), "wrong-password");
    await userEvent.click(screen.getByRole("button", { name: "Log in" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The email or password is incorrect.",
    );
    expect(getToken()).toBeNull();
  });

  it("goes back to the login when the API stops accepting the token", async () => {
    fakeApi({
      ...MANAGER_ROUTES,
      "GET /api/v1/analytics/summary": reply(401, {
        error: {
          code: "unauthenticated",
          message: "Authentication is required.",
        },
      }),
    });
    renderApp("/");

    expect(
      await screen.findByRole("heading", { level: 1, name: LANDING }),
    ).toBeInTheDocument();
    expect(getToken()).toBeNull();
  });

  it("asks for a login on any other page", async () => {
    fakeApi(MANAGER_ROUTES);
    renderApp("/calls", { token: null });

    expect(
      await screen.findByRole("button", { name: "Log in" }),
    ).toBeInTheDocument();
  });

  it("signs out to the front page", async () => {
    fakeApi(MANAGER_ROUTES);
    renderApp("/");

    await userEvent.click(
      await screen.findByRole("button", { name: "Sign out" }),
    );

    expect(
      await screen.findByRole("heading", { level: 1, name: LANDING }),
    ).toBeInTheDocument();
    expect(getToken()).toBeNull();
  });
});

describe("signing up", () => {
  it("is offered on the front page, top right and in the hero", async () => {
    fakeApi({});
    renderApp("/", { token: null });

    const nav = await screen.findByRole("banner");
    expect(within(nav).getByRole("link", { name: "Log in" })).toHaveAttribute(
      "href",
      "/login",
    );
    expect(within(nav).getByRole("link", { name: "Sign up" })).toHaveAttribute(
      "href",
      "/signup",
    );
    expect(screen.getByRole("link", { name: /Get started/ })).toHaveAttribute(
      "href",
      "/signup",
    );
    expect(
      screen.getByRole("heading", { name: "One call, fully handled" }),
    ).toBeInTheDocument();
  });

  it("makes the clinic, signs its owner in and opens settings", async () => {
    const api = fakeApi({
      "POST /api/v1/auth/signup": reply(201, ISSUED_TO_OWNER),
      "GET /api/v1/auth/me": meAs("owner"),
      "GET /api/v1/handoffs": [],
      "GET /api/v1/staff": [],
      "GET /api/v1/services": [],
    });
    renderApp("/signup", { token: null });

    await userEvent.type(
      await screen.findByLabelText("Clinic name"),
      "  Green Leaf Clinic ",
    );
    await userEvent.type(
      screen.getByLabelText("Email"),
      "owner@greenleaf.example",
    );
    await userEvent.type(
      screen.getByLabelText("Password"),
      "a-long-enough-password",
    );
    await userEvent.selectOptions(
      screen.getByLabelText("Time zone"),
      "Europe/London",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Create my clinic" }),
    );

    expect(await screen.findByLabelText("Name")).toBeInTheDocument();
    expect(api.calls("POST", "/api/v1/auth/signup")[0]?.body).toEqual({
      clinic_name: "Green Leaf Clinic",
      email: "owner@greenleaf.example",
      password: "a-long-enough-password",
      timezone: "Europe/London",
    });
    expect(getToken()).toBe("new-owner");
  });

  it("says when the email is already registered", async () => {
    fakeApi({
      "POST /api/v1/auth/signup": reply(409, {
        error: {
          code: "conflict",
          message: "That email is already registered.",
        },
      }),
    });
    renderApp("/signup", { token: null });

    await userEvent.type(
      await screen.findByLabelText("Clinic name"),
      "Green Leaf Clinic",
    );
    await userEvent.type(
      screen.getByLabelText("Email"),
      "owner@greenleaf.example",
    );
    await userEvent.type(
      screen.getByLabelText("Password"),
      "a-long-enough-password",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Create my clinic" }),
    );

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That email is already registered.",
    );
    expect(getToken()).toBeNull();
  });
});

describe("sharing a computer", () => {
  it("shows the next person nothing that was loaded for the last one", async () => {
    freezeNow("2026-11-09T04:30:00Z");
    const api = fakeApi({
      ...MANAGER_ROUTES,
      "GET /api/v1/auth/me": (sent: { headers: Headers }) =>
        sent.headers.get("Authorization") === "Bearer staff-token"
          ? meAs("staff", DR_RAO.id)
          : meAs("manager"),
      "POST /api/v1/auth/login": {
        access_token: "staff-token",
        token_type: "bearer",
        expires_in: 3600,
        user_id: "u-2",
        tenant_id: "t-1",
        role: "staff",
        staff_id: DR_RAO.id,
      },
      "GET /api/v1/bookings": [],
      "GET /api/v1/staff": [DR_RAO],
      "GET /api/v1/services": [],
      "GET /api/v1/booking-change-requests": [],
    });
    renderApp("/");
    await userEvent.click(
      await screen.findByRole("button", { name: "Sign out" }),
    );
    const banner = await screen.findByRole("banner");
    await userEvent.click(within(banner).getByRole("link", { name: "Log in" }));

    await userEvent.type(
      await screen.findByLabelText("Email"),
      "staff@sunrise.example",
    );
    await userEvent.type(
      screen.getByLabelText("Password"),
      "a-long-enough-password",
    );
    await userEvent.click(screen.getByRole("button", { name: "Log in" }));

    expect(
      await screen.findByRole("heading", { name: "My schedule" }),
    ).toBeInTheDocument();
    expect(screen.getByText("staff@sunrise.example")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Overview" })).toBeNull();
    expect(
      api.calls("GET", "/api/v1/auth/me").at(-1)?.headers.get("Authorization"),
    ).toBe("Bearer staff-token");
  });
});

describe("what each role sees", () => {
  it("gives managers the whole clinic", async () => {
    fakeApi(MANAGER_ROUTES);
    renderApp("/");

    const nav = await screen.findByRole("navigation", { name: "Main" });
    for (const page of [
      "Overview",
      "Bookings",
      "Calls",
      "Handoffs",
      "Change requests",
      "Settings",
    ]) {
      expect(within(nav).getByRole("link", { name: page })).toBeInTheDocument();
    }
  });

  it("gives staff their own schedule and keeps them out of the rest", async () => {
    freezeNow("2026-11-09T04:30:00Z");
    fakeApi({
      "GET /api/v1/auth/me": meAs("staff", DR_RAO.id),
      "GET /api/v1/bookings": [],
      "GET /api/v1/staff": [DR_RAO],
      "GET /api/v1/services": [],
      "GET /api/v1/booking-change-requests": [],
    });
    renderApp("/calls");

    expect(
      await screen.findByRole("heading", { name: "My schedule" }),
    ).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).queryByRole("link", { name: "Calls" })).toBeNull();
    expect(within(nav).queryByRole("link", { name: "Overview" })).toBeNull();
    expect(screen.queryByRole("button", { name: "New booking" })).toBeNull();
  });

  it("shows how many callers are waiting for a person", async () => {
    fakeApi({
      ...MANAGER_ROUTES,
      "GET /api/v1/handoffs": [handoff(), handoff({ id: "h-2" })],
    });
    renderApp("/");

    const link = await screen.findByRole("link", { name: /Handoffs/ });
    await waitFor(() => {
      expect(link).toHaveTextContent("2 waiting");
    });
  });
});
