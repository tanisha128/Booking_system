import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { summary } from "./data";
import type { Sent } from "./fakeApi";
import { fakeApi, freezeNow, meAs, renderApp } from "./fakeApi";

function overviewApi(data: unknown = summary()) {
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
    const asked = () =>
      api
        .calls("GET", "/api/v1/analytics/summary")
        .map((sent) => [sent.query.get("start"), sent.query.get("end")]);
    // 4 Nov, 00:00 until 11 Nov, 00:00, and the seven days before it to compare with.
    expect(asked()).toContainEqual(["2026-11-03T18:30:00.000Z", "2026-11-10T18:30:00.000Z"]);
    expect(asked()).toContainEqual(["2026-10-27T18:30:00.000Z", "2026-11-03T18:30:00.000Z"]);

    await userEvent.click(screen.getByRole("button", { name: "Last 30 days" }));
    await waitFor(() => {
      expect(asked()).toContainEqual(["2026-10-11T18:30:00.000Z", "2026-11-10T18:30:00.000Z"]);
    });
    expect(asked()).toContainEqual(["2026-09-11T18:30:00.000Z", "2026-10-11T18:30:00.000Z"]);
  });

  it("compares each number with the same number of days just before", async () => {
    freezeNow("2026-11-09T20:00:00Z");
    const earlier = summary({
      calls: 9,
      handoff_rate: 0.4,
      voice_latency: {
        total: { count: 30, median_ms: 2600, p95_ms: 3500 },
        speech_to_text_median_ms: 350,
        agent_median_ms: 1400,
        first_audio_median_ms: 150,
      },
    });
    overviewApi((sent: Sent) =>
      sent.query.get("start") === "2026-10-27T18:30:00.000Z" ? earlier : summary(),
    );
    renderApp("/");

    const tile = (label: string) => screen.getByRole("group", { name: label });
    await waitFor(() => {
      expect(tile("Calls")).toHaveTextContent("3 more than the 7 days before");
    });
    expect(tile("Booked by the agent")).toHaveTextContent("Same as the 7 days before");
    expect(tile("Handed to staff")).toHaveTextContent("Down from 40% in the 7 days before");
    expect(tile("Typical reply time")).toHaveTextContent("300 ms faster than the 7 days before");
  });

  it("shows the busiest hours of the day, and the same as a table", async () => {
    overviewApi();
    renderApp("/");

    const busiest = await screen.findByText("11 AM – 12 PM");
    expect(busiest.parentElement).toHaveTextContent("Busiest 11 AM – 12 PM · 4 calls");

    await userEvent.click(screen.getByRole("button", { name: "Show as table, calls by hour" }));
    const rows = within(screen.getByRole("table", { name: "Calls by hour of the day" })).getAllByRole(
      "row",
    );
    expect(rows).toHaveLength(13); // a header, then 8 AM until 8 PM
    expect(rows[1]).toHaveTextContent(/8 AM – 9 AM\s*0/);
    expect(rows[4]).toHaveTextContent(/11 AM – 12 PM\s*4/);
  });

  it("stretches the hours to take in early and late calls", async () => {
    const hours = Array.from({ length: 24 }, (_, hour) => ({
      hour,
      calls: hour === 6 || hour === 21 ? 1 : 0,
    }));
    overviewApi(summary({ by_hour: hours }));
    renderApp("/");

    await userEvent.click(
      await screen.findByRole("button", { name: "Show as table, calls by hour" }),
    );
    const rows = within(screen.getByRole("table", { name: "Calls by hour of the day" })).getAllByRole(
      "row",
    );
    expect(rows[1]).toHaveTextContent("6 AM – 7 AM");
    expect(rows.at(-1)).toHaveTextContent("9 PM – 10 PM");
  });

  it("shows what callers booked, by service or by doctor", async () => {
    overviewApi();
    renderApp("/");

    const byService = await screen.findByRole("list", { name: "Bookings by service" });
    const services = within(byService).getAllByRole("listitem");
    expect(services).toHaveLength(3);
    // Each row: the name, the share (shown on hover) and the count.
    expect(services.map((row) => row.textContent)).toEqual([
      "Consultation57% · 4",
      "Checkup29% · 2",
      "Name not recorded14% · 1",
    ]);

    await userEvent.click(screen.getByRole("button", { name: "Doctor" }));
    const byDoctor = screen.getByRole("list", { name: "Bookings by doctor" });
    const doctors = within(byDoctor).getAllByRole("listitem");
    expect(doctors.map((row) => row.textContent)).toEqual(["Dr. Rao71% · 5", "Dr. Mehta29% · 2"]);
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
    // The total, in the middle.
    expect(screen.getByText("handoffs").parentElement).toHaveTextContent("4handoffs");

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
        booked_by_agent: 0,
        booked_by_service: [],
        booked_by_staff: [],
      }),
    );
    renderApp("/");

    expect(
      await screen.findByText("No calls in this period."),
    ).toBeInTheDocument();
    expect(
      screen.getByText("No calls were handed to staff."),
    ).toBeInTheDocument();
    expect(screen.getByText("Busy times show up once calls come in.")).toBeInTheDocument();
    expect(
      screen.getByText("The receptionist booked nothing in this period."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Show as table/ })).not.toBeInTheDocument();
  });
});
