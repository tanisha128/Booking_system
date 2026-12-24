import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { CLEANING, DR_IYER, DR_RAO } from "./data";
import { fakeApi, meAs, renderApp } from "./fakeApi";

const HOURS = {
  staff_id: DR_RAO.id,
  shifts: [{ weekday: 1, start_time: "09:00:00", end_time: "17:00:00" }],
};

function ownerApi(extra: Record<string, unknown> = {}) {
  return fakeApi({
    "GET /api/v1/auth/me": meAs("owner"),
    "GET /api/v1/handoffs": [],
    "GET /api/v1/staff": [DR_RAO, DR_IYER],
    "GET /api/v1/services": [CLEANING],
    [`GET /api/v1/hours/${DR_RAO.id}`]: HOURS,
    [`GET /api/v1/hours/${DR_RAO.id}/time-off`]: [],
    ...extra,
  });
}

describe("settings", () => {
  it("moves between tabs from any settings page", async () => {
    ownerApi();
    renderApp("/settings/hours");

    const tabs = await screen.findByRole("navigation", { name: "Settings" });
    expect(within(tabs).getByRole("link", { name: "Hours" })).toHaveAttribute(
      "aria-current",
      "page",
    );

    await userEvent.click(within(tabs).getByRole("link", { name: "Staff" }));

    expect(
      await screen.findByRole("list", { name: "Staff" }),
    ).toHaveTextContent("Dr. Iyer");
    expect(within(tabs).getByRole("link", { name: "Staff" })).toHaveAttribute(
      "href",
      "/settings/staff",
    );
    expect(within(tabs).getByRole("link", { name: "Staff" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });

  it("saves a staff member's week as edited", async () => {
    const api = ownerApi({ [`PUT /api/v1/hours/${DR_RAO.id}`]: HOURS });
    renderApp("/settings/hours");

    const week = await screen.findByRole("list", { name: "Weekly hours" });
    const sunday = within(week).getAllByRole("listitem")[6] as HTMLElement;
    expect(sunday).toHaveTextContent("Closed");
    await userEvent.click(
      within(sunday).getByRole("button", { name: "Add shift" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Save hours" }));

    await waitFor(() => {
      expect(api.calls("PUT", `/api/v1/hours/${DR_RAO.id}`)[0]?.body).toEqual({
        shifts: [
          { weekday: 1, start_time: "09:00:00", end_time: "17:00:00" },
          { weekday: 7, start_time: "09:00", end_time: "17:00" },
        ],
      });
    });
  });

  it("shows managers the clinic details without letting them change them", async () => {
    fakeApi({
      "GET /api/v1/auth/me": meAs("manager"),
      "GET /api/v1/handoffs": [],
    });
    renderApp("/settings");

    expect(await screen.findByLabelText("Name")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  });
});
