import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import { CLEANING, DR_IYER, DR_RAO, booking, changeRequest } from "./data";
import { fakeApi, freezeNow, meAs, renderApp } from "./fakeApi";

const AVAILABILITY = {
  timezone: "Asia/Kolkata",
  first_day: "2026-11-10",
  days: 1,
  duration_minutes: 30,
  slots: [
    {
      staff_id: DR_RAO.id,
      start: "2026-11-10T05:30:00Z",
      end: "2026-11-10T06:00:00Z",
    },
    {
      staff_id: DR_IYER.id,
      start: "2026-11-10T06:00:00Z",
      end: "2026-11-10T06:30:00Z",
    },
  ],
};

function managerApi(extra: Record<string, unknown> = {}) {
  return fakeApi({
    "GET /api/v1/auth/me": meAs("manager"),
    "GET /api/v1/handoffs": [],
    "GET /api/v1/staff": [DR_RAO, DR_IYER],
    "GET /api/v1/services": [CLEANING],
    "GET /api/v1/booking-change-requests": [],
    "GET /api/v1/bookings": [
      booking({ previous_visits: 2 }),
      booking({
        id: "b-2",
        customer_name: null,
        start: "2026-11-10T08:30:00Z",
        end: "2026-11-10T09:00:00Z",
        source: "agent",
      }),
    ],
    "GET /api/v1/availability": AVAILABILITY,
    ...extra,
  });
}

beforeEach(() => {
  freezeNow("2026-11-09T04:30:00Z"); // Monday 9 Nov, 10:00 in Kolkata
});

describe("the bookings page", () => {
  it("lists who each booking is for, at clinic times", async () => {
    managerApi();
    renderApp("/bookings?day=2026-11-10");

    const list = await screen.findByRole("list", { name: "Bookings" });
    const [first, second] = within(list).getAllByRole("listitem");
    expect(first).toHaveTextContent("10:00 AM – 10:30 AM");
    expect(first).toHaveTextContent("Asha Verma");
    expect(first).toHaveTextContent("+919876543210");
    expect(first).toHaveTextContent("Cleaning · Dr. Rao");
    expect(second).toHaveTextContent("No name given");
    expect(second).toHaveTextContent("By phone agent");
  });

  it("says whether each patient has been in before", async () => {
    managerApi();
    renderApp("/bookings?day=2026-11-10");

    const list = await screen.findByRole("list", { name: "Bookings" });
    const [returning, firstTime] = within(list).getAllByRole("listitem");
    expect(returning).toHaveTextContent("Returning · 2 visits");
    expect(firstTime).toHaveTextContent("New patient");
    expect(firstTime).not.toHaveTextContent("Returning");
  });

  it("asks for the clinic's day, not the browser's", async () => {
    const api = managerApi();
    renderApp("/bookings?day=2026-11-10");

    await screen.findByRole("list", { name: "Bookings" });
    const request = api.calls("GET", "/api/v1/bookings")[0];
    expect(request?.query.get("start")).toBe("2026-11-09T18:30:00.000Z");
    expect(request?.query.get("end")).toBe("2026-11-10T18:30:00.000Z");
    expect(request?.query.get("status")).toBe("confirmed");
  });

  it("cancels only after asking", async () => {
    const api = managerApi({
      "POST /api/v1/bookings/b-1/cancel": booking({ status: "cancelled" }),
    });
    renderApp("/bookings?day=2026-11-10");

    const [first] = within(
      await screen.findByRole("list", { name: "Bookings" }),
    ).getAllByRole("listitem");
    await userEvent.click(
      within(first as HTMLElement).getByRole("button", { name: "Cancel" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Cancel booking?" });
    expect(dialog).toHaveTextContent("No message is sent to the customer");
    expect(api.calls("POST", "/api/v1/bookings/b-1/cancel")).toHaveLength(0);

    await userEvent.click(
      within(dialog).getByRole("button", { name: "Cancel booking" }),
    );

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).toBeNull();
    });
    expect(api.calls("POST", "/api/v1/bookings/b-1/cancel")).toHaveLength(1);
    expect(api.calls("GET", "/api/v1/bookings").length).toBeGreaterThan(1); // the list was refreshed
  });

  it("books a free time with a properly written phone number, once", async () => {
    const api = managerApi({
      "POST /api/v1/bookings": booking({ id: "b-new" }),
    });
    renderApp("/bookings?day=2026-11-10");

    await userEvent.click(
      await screen.findByRole("button", { name: "New booking" }),
    );
    const dialog = screen.getByRole("dialog", { name: "New booking" });
    await userEvent.click(
      await within(dialog).findByRole("button", {
        name: "11:30 AM with Dr. Iyer",
      }),
    );
    await userEvent.type(within(dialog).getByLabelText("Phone"), "98765 43210");
    await userEvent.click(within(dialog).getByRole("button", { name: "Book" }));

    expect(within(dialog).getByRole("alert")).toHaveTextContent("country code");
    expect(api.calls("POST", "/api/v1/bookings")).toHaveLength(0);

    await userEvent.clear(within(dialog).getByLabelText("Phone"));
    await userEvent.type(
      within(dialog).getByLabelText("Phone"),
      "+91 98765 43210",
    );
    await userEvent.type(
      within(dialog).getByLabelText("Name (optional)"),
      "Ravi",
    );
    await userEvent.click(within(dialog).getByRole("button", { name: "Book" }));

    await waitFor(() => {
      expect(api.calls("POST", "/api/v1/bookings")).toHaveLength(1);
    });
    const [sent] = api.calls("POST", "/api/v1/bookings");
    expect(sent?.body).toEqual({
      service_id: CLEANING.id,
      staff_id: DR_IYER.id,
      start: "2026-11-10T06:00:00Z",
      customer: { phone: "+919876543210", name: "Ravi" },
      notes: null,
    });
    expect(sent?.headers.get("Idempotency-Key")).toMatch(/^[0-9a-f-]{36}$/);
  });

  it("moves a booking to a free time", async () => {
    const api = managerApi({
      "POST /api/v1/bookings/b-1/reschedule": booking(),
    });
    renderApp("/bookings?day=2026-11-10");

    const [first] = within(
      await screen.findByRole("list", { name: "Bookings" }),
    ).getAllByRole("listitem");
    await userEvent.click(
      within(first as HTMLElement).getByRole("button", { name: "Move" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Move booking" });
    await userEvent.click(
      await within(dialog).findByRole("button", { name: "11:00 AM" }),
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: /^Move to/ }),
    );

    await waitFor(() => {
      expect(
        api.calls("POST", "/api/v1/bookings/b-1/reschedule")[0]?.body,
      ).toEqual({
        start: "2026-11-10T05:30:00Z",
        staff_id: DR_RAO.id,
      });
    });
    const availability = api.calls("GET", "/api/v1/availability")[0];
    expect(availability?.query.get("staff_id")).toBe(DR_RAO.id);
  });

  it("lets staff ask for a change instead of making it", async () => {
    const api = fakeApi({
      "GET /api/v1/auth/me": meAs("staff", DR_RAO.id),
      "GET /api/v1/staff": [DR_RAO],
      "GET /api/v1/services": [CLEANING],
      "GET /api/v1/booking-change-requests": [],
      "GET /api/v1/bookings": [booking()],
      "POST /api/v1/bookings/b-1/change-requests": changeRequest({
        kind: "cancel",
        new_start: null,
      }),
    });
    renderApp("/bookings?day=2026-11-10");

    const [row] = within(
      await screen.findByRole("list", { name: "Bookings" }),
    ).getAllByRole("listitem");
    expect(
      within(row as HTMLElement).queryByRole("button", { name: "Cancel" }),
    ).toBeNull();
    await userEvent.click(
      within(row as HTMLElement).getByRole("button", {
        name: "Ask for a change",
      }),
    );
    const dialog = screen.getByRole("dialog", { name: "Ask for a change" });
    await userEvent.selectOptions(
      within(dialog).getByLabelText("What should happen?"),
      "cancel",
    );
    await userEvent.type(
      within(dialog).getByLabelText("Reason (optional)"),
      "Patient called",
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Ask to cancel" }),
    );

    await waitFor(() => {
      expect(
        api.calls("POST", "/api/v1/bookings/b-1/change-requests")[0]?.body,
      ).toEqual({
        kind: "cancel",
        start: null,
        reason: "Patient called",
      });
    });
    expect(api.calls("GET", "/api/v1/bookings")[0]?.query.get("staff_id")).toBe(
      DR_RAO.id,
    );
  });

  it("does not offer changes to bookings that have already started", async () => {
    managerApi({
      "GET /api/v1/bookings": [
        booking({ start: "2026-11-09T04:00:00Z", end: "2026-11-09T04:30:00Z" }),
      ],
    });
    renderApp("/bookings");

    const [row] = within(
      await screen.findByRole("list", { name: "Bookings" }),
    ).getAllByRole("listitem");
    expect(
      within(row as HTMLElement).queryByRole("button", { name: "Move" }),
    ).toBeNull();
  });
});

describe("the week view", () => {
  it("shows the whole week, each booking on its day", async () => {
    const api = managerApi();
    renderApp("/bookings?day=2026-11-10&view=week");

    const week = await screen.findByRole("list", { name: "Week" });
    const days = within(week).getAllByRole("listitem", { name: /day,/ });
    expect(days).toHaveLength(7);
    expect(days[0]).toHaveAccessibleName("Monday, November 9");
    expect(days[1]).toHaveTextContent("10:00 AM");
    expect(days[1]).toHaveTextContent("Asha Verma");
    expect(days[1]).toHaveTextContent("Cleaning · Dr. Rao");
    expect(days[2]).toHaveTextContent("Free");
    const request = api.calls("GET", "/api/v1/bookings")[0];
    expect(request?.query.get("start")).toBe("2026-11-08T18:30:00.000Z"); // Mon 9 Nov
    expect(request?.query.get("end")).toBe("2026-11-15T18:30:00.000Z"); // Mon 16 Nov
  });

  it("moves a week at a time, and opens a day from its heading", async () => {
    const api = managerApi();
    renderApp("/bookings?day=2026-11-10&view=week");

    await userEvent.click(
      await screen.findByRole("button", { name: "Next week" }),
    );
    await waitFor(() => {
      expect(
        api.calls("GET", "/api/v1/bookings").at(-1)?.query.get("start"),
      ).toBe("2026-11-15T18:30:00.000Z");
    });
    await userEvent.click(screen.getByRole("button", { name: "Day" }));
    await waitFor(() => {
      expect(
        api.calls("GET", "/api/v1/bookings").at(-1)?.query.get("end"),
      ).toBe("2026-11-17T18:30:00.000Z");
    });
  });

  it("shows who is on leave, on the day and across the week, without the reason", async () => {
    const api = managerApi({
      "GET /api/v1/time-off": [
        // Dr. Iyer: all of Tue 10 and Wed 11 Nov. Dr. Rao: Tue 10 Nov, 2 to 6 PM.
        { id: "t-1", staff_id: DR_IYER.id, start: "2026-11-09T18:30:00Z", end: "2026-11-11T18:30:00Z", reason: "Wedding" },
        { id: "t-2", staff_id: DR_RAO.id, start: "2026-11-10T08:30:00Z", end: "2026-11-10T12:30:00Z", reason: null },
      ],
    });
    renderApp("/bookings?day=2026-11-10");

    const away = await screen.findByRole("list", { name: "On leave" });
    expect(away).toHaveTextContent("Dr. Iyer is on leave all day");
    expect(away).toHaveTextContent("Dr. Rao is on leave 2:00 PM – 6:00 PM");
    expect(away).not.toHaveTextContent("Wedding");
    expect(api.calls("GET", "/api/v1/time-off")[0]?.query.get("start")).toBe(
      "2026-11-09T18:30:00.000Z",
    );

    await userEvent.click(screen.getByRole("button", { name: "Week" }));
    const week = await screen.findByRole("list", { name: "Week" });
    const days = within(week).getAllByRole("listitem", { name: /day,/ });
    await waitFor(() => {
      expect(days[2]).toHaveTextContent("Dr. Iyer · on leave");
    });
    expect(days[1]).toHaveTextContent("Dr. Rao · on leave 2:00 PM – 6:00 PM");
    expect(days[3]).not.toHaveTextContent("on leave");
  });

  it("counts the bookings on the day", async () => {
    managerApi();
    renderApp("/bookings?day=2026-11-10");

    expect(await screen.findByText("2 bookings")).toBeInTheDocument();
  });
});
