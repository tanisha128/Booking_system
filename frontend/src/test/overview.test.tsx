import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { summary } from "./data";
import { fakeApi, freezeNow, meAs, renderApp } from "./fakeApi";

function overviewApi(data = summary()) {
  return fakeApi({
    "GET /api/v1/auth/me": meAs("owner"),
    "GET /api/v1/handoffs": [],
    "GET /api/v1/analytics/summary": data,
  });
}

describe("the overview", () => {
  it("leads with the numbers that matter", async () => {
    overviewApi();
    renderApp("/");

    await screen.findByRole("group", { name: "Booked by the agent" });
    const tile = (label: string) => screen.getByRole("group", { name: label });
    expect(tile("Calls")).toHaveTextContent("12");
    expect(tile("Calls")).toHaveTextContent("11 finished · 1m 35s on average");
    expect(tile("Booked by the agent")).toHaveTextContent("7");
    expect(tile("Handed to staff")).toHaveTextContent("25%");
    expect(tile("Typical reply time")).toHaveTextContent("2.3 s");
    expect(tile("Typical reply time")).toHaveTextContent("95% within 3.2 s");
  });

  it("asks for whole days on the clinic's calendar", async () => {
    freezeNow("2026-11-09T20:00:00Z"); // already the 10th in Kolkata
    const api = overviewApi();
    renderApp("/");

    await screen.findByRole("group", { name: "Booked by the agent" });
    const [request] = api.calls("GET", "/api/v1/analytics/summary");
    expect(request?.query.get("start")).toBe("2026-11-03T18:30:00.000Z"); // 4 Nov, 00:00
    expect(request?.query.get("end")).toBe("2026-11-10T18:30:00.000Z"); // 11 Nov, 00:00

    await userEvent.click(screen.getByRole("button", { name: "Last 30 days" }));
    const last = api.calls("GET", "/api/v1/analytics/summary").at(-1);
    expect(last?.query.get("start")).toBe("2026-10-11T18:30:00.000Z");
  });

  it("can show the daily chart as a table", async () => {
    overviewApi();
    renderApp("/");

    await userEvent.click(
      await screen.findByRole("button", {
        name: "Show as table, calls per day",
      }),
    );

    const table = screen.getByRole("table", {
      name: "Calls, bookings and handoffs per day",
    });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(8); // a header and seven days, quiet ones included
    expect(rows[3]).toHaveTextContent(/Thu, Nov 5\s*4\s*3\s*0/);
  });

  it("shows why calls went to staff as a pie, with each share written out", async () => {
    overviewApi(
      summary({
        handoffs_by_reason: { caller_request: 2, medical: 1, urgent: 1 },
      }),
    );
    renderApp("/");

    const list = await screen.findByRole("list", {
      name: "Handoffs by reason",
    });
    const rows = within(list).getAllByRole("listitem");
    expect(rows.map((row) => row.textContent)).toEqual([
      "Caller asked for a person250%",
      "Medical or urgent250%",
    ]);
    expect(screen.getByText("4")).toBeInTheDocument(); // the total, in the middle

    await userEvent.click(
      screen.getByRole("button", { name: "Show as table, handoff reasons" }),
    );
    const table = screen.getByRole("table", { name: "Handoffs per reason" });
    expect(
      within(table)
        .getAllByRole("row")
        .map((row) => row.textContent),
    ).toEqual([
      "ReasonCalls",
      "Caller asked for a person2",
      "Medical question1",
      "Urgent1",
    ]);
  });

  it("says so when there were no calls", async () => {
    overviewApi(
      summary({
        calls: 0,
        completed_calls: 0,
        handed_off_calls: 0,
        handoff_rate: null,
        handoffs_by_reason: {},
      }),
    );
    renderApp("/");

    expect(
      await screen.findByText("No calls in this period."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("No calls were handed to staff."),
    ).toBeInTheDocument();
  });
});
