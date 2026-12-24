import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { changeRequest, event, handoff } from "./data";
import { fakeApi, meAs, renderApp } from "./fakeApi";

const CALL = {
  id: "call-1",
  phone_number_id: null,
  customer_id: "c-1",
  caller_phone: "+919876543210",
  channel: "webrtc",
  status: "completed",
  provider_call_id: null,
  started_at: "2026-11-09T04:30:00Z",
  ended_at: "2026-11-09T04:32:05Z",
  summary: null,
};

const EVENTS = [
  event(0, "call_started", {}),
  event(1, "caller_turn", {
    text: "I'd like a cleaning tomorrow <script>alert(1)</script>",
  }),
  event(
    2,
    "tool_call",
    { tool: "check_availability", args: { day: "2026-11-10" } },
    600,
  ),
  event(
    3,
    "tool_result",
    { tool: "check_availability", result: { ok: true, slots: [] } },
    40,
  ),
  event(
    4,
    "agent_turn",
    { text: "I have 11 AM tomorrow. Shall I book it?" },
    900,
  ),
  event(
    5,
    "voice_turn",
    { stt_ms: 300, agent_ms: 1200, tts_first_audio_ms: 150 },
    2250,
  ),
  event(6, "barge_in", { heard: "I have 11" }),
  event(
    7,
    "voice_turn",
    { stt_ms: 280, agent_ms: 900, tts_first_audio_ms: null },
    null,
  ),
  event(8, "handoff", { reason: "caller_request" }),
  event(9, "call_ended", {}),
];

function managerApi(extra: Record<string, unknown> = {}) {
  return fakeApi({
    "GET /api/v1/auth/me": meAs("manager"),
    "GET /api/v1/handoffs": [],
    "GET /api/v1/calls/call-1": CALL,
    "GET /api/v1/calls/call-1/events": EVENTS,
    ...extra,
  });
}

describe("replaying a call", () => {
  it("shows the conversation, with the system's own steps on request", async () => {
    managerApi();
    renderApp("/calls/call-1");

    const replay = await screen.findByRole("list", { name: "Call events" });
    expect(
      screen.getByRole("heading", { name: "+919876543210" }),
    ).toBeInTheDocument();
    expect(
      within(replay).getByText("I have 11 AM tomorrow. Shall I book it?"),
    ).toBeInTheDocument();
    expect(
      within(replay).getByText("Handed to staff: Caller asked for a person"),
    ).toBeInTheDocument();
    expect(
      within(replay).getByText(
        /talked over the receptionist after hearing “I have 11”/,
      ),
    ).toBeInTheDocument();
    expect(within(replay).queryByText(/Asked the calendar/)).toBeNull();

    await userEvent.click(
      screen.getByRole("button", { name: "Show technical detail" }),
    );

    expect(
      within(replay).getByText("Asked the calendar: Check availability"),
    ).toBeInTheDocument();
    expect(
      within(replay).getByText(/Reply started 2.3 s after the caller stopped/),
    ).toBeInTheDocument();
    expect(
      within(replay).getByText(/The caller didn't hear this reply/),
    ).toBeInTheDocument();
  });

  it("shows what callers said as text, never as page content", async () => {
    managerApi();
    const { container } = renderApp("/calls/call-1");

    expect(
      await screen.findByText(/<script>alert\(1\)<\/script>/),
    ).toBeInTheDocument();
    expect(container.querySelector("script")).toBeNull();
  });
});

describe("the handoff queue", () => {
  it("lets a manager claim a waiting caller and mark it done", async () => {
    const api = managerApi({
      "GET /api/v1/handoffs": [handoff()],
      "POST /api/v1/handoffs/h-1/claim": handoff({
        status: "claimed",
        assigned_user_id: "u-1",
      }),
      "POST /api/v1/handoffs/h-1/resolve": handoff({ status: "resolved" }),
    });
    renderApp("/handoffs");

    const list = await screen.findByRole("list", { name: "Handoffs" });
    expect(await within(list).findByText("+919876543210")).toBeInTheDocument();
    expect(within(list).getByText("Medical question")).toBeInTheDocument();

    await userEvent.click(within(list).getByRole("button", { name: "Claim" }));
    await waitFor(() => {
      expect(api.calls("POST", "/api/v1/handoffs/h-1/claim")).toHaveLength(1);
    });

    await userEvent.click(
      within(list).getByRole("button", { name: "Mark as done" }),
    );
    const dialog = screen.getByRole("dialog", { name: "Mark as done" });
    await userEvent.type(
      within(dialog).getByLabelText("What happened? (optional)"),
      "Booked an emergency slot",
    );
    await userEvent.click(within(dialog).getByRole("button", { name: "Done" }));
    await waitFor(() => {
      expect(
        api.calls("POST", "/api/v1/handoffs/h-1/resolve")[0]?.body,
      ).toEqual({
        notes: "Booked an emergency slot",
      });
    });
  });
});

describe("change requests", () => {
  it("shows the booking a request is about and records the decision", async () => {
    const api = fakeApi({
      "GET /api/v1/auth/me": meAs("manager"),
      "GET /api/v1/handoffs": [],
      "GET /api/v1/staff": [],
      "GET /api/v1/services": [],
      "GET /api/v1/booking-change-requests": [changeRequest()],
      "POST /api/v1/booking-change-requests/cr-1/approve": changeRequest({
        status: "approved",
      }),
    });
    renderApp("/requests");

    const list = await screen.findByRole("list", { name: "Change requests" });
    expect(list).toHaveTextContent("Move Asha Verma's");
    expect(list).toHaveTextContent(
      "Booked for Tue, Nov 10, 10:00 AM → Tue, Nov 10, 12:00 PM",
    );
    expect(list).toHaveTextContent("“Clinic training”");

    await userEvent.click(
      within(list).getByRole("button", { name: "Approve" }),
    );
    const dialog = screen.getByRole("dialog", {
      name: "Approve this request?",
    });
    await userEvent.type(
      within(dialog).getByLabelText("Note for the staff member (optional)"),
      "Fine",
    );
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Approve" }),
    );

    await waitFor(() => {
      expect(
        api.calls("POST", "/api/v1/booking-change-requests/cr-1/approve")[0]
          ?.body,
      ).toEqual({ note: "Fine" });
    });
  });
});

const LISTED = [
  {
    ...CALL,
    caller_name: "Asha Verma",
    booked: 1,
    moved: 0,
    cancelled: 0,
    handed_off: false,
  },
  {
    ...CALL,
    id: "call-2",
    customer_id: null,
    caller_phone: "+919800000002",
    started_at: "2026-11-09T05:30:00Z",
    ended_at: "2026-11-09T05:31:00Z",
    caller_name: null,
    booked: 0,
    moved: 0,
    cancelled: 0,
    handed_off: true,
  },
  {
    ...CALL,
    id: "call-3",
    caller_phone: "+919800000003",
    started_at: "2026-11-09T03:30:00Z",
    ended_at: "2026-11-09T03:30:20Z",
    caller_name: "Ravi",
    booked: 0,
    moved: 0,
    cancelled: 0,
    handed_off: false,
  },
];

describe("the calls list", () => {
  it("says who rang and what came of each call, newest first", async () => {
    managerApi({ "GET /api/v1/calls": LISTED });
    renderApp("/calls");

    const list = await screen.findByRole("list", { name: "Calls" });
    const [handedOff, booked, nothing] = within(list).getAllByRole("listitem");
    expect(handedOff).toHaveTextContent("Unknown caller");
    expect(handedOff).toHaveTextContent("Handed to staff");
    expect(booked).toHaveTextContent("Asha Verma");
    expect(booked).toHaveTextContent("+919876543210");
    expect(booked).toHaveTextContent("Booked");
    expect(nothing).toHaveTextContent("Ravi");
    expect(nothing).toHaveTextContent("No booking");
  });

  it("finds calls by name or by phone number", async () => {
    managerApi({ "GET /api/v1/calls": LISTED });
    renderApp("/calls");

    const list = await screen.findByRole("list", { name: "Calls" });
    const search = screen.getByRole("searchbox", { name: "Search calls" });
    await userEvent.type(search, "asha");
    expect(within(list).getAllByRole("listitem")).toHaveLength(1);
    await userEvent.clear(search);
    await userEvent.type(search, "98000 00003");
    expect(within(list).getAllByRole("listitem")).toHaveLength(1);
    expect(list).toHaveTextContent("Ravi");
    await userEvent.clear(search);
    await userEvent.type(search, "nobody");
    expect(screen.getByText("No calls match “nobody”.")).toBeInTheDocument();
  });
});
