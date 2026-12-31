import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { Message, Sender } from "../api/types";
import { fakeApi, meAs, renderApp } from "./fakeApi";

function message(overrides: Partial<Message> = {}): Message {
  return {
    id: "m-1",
    booking_id: "b-1",
    kind: "booking_confirmed",
    to_phone: "+919876543210",
    recipient_name: "Priya",
    body: "Hi Priya, your Consultation with Dr. Mehta at Sunrise Dental is booked for Wed 23 Dec at 4:30 PM.",
    appointment_at: "2026-12-23T11:00:00Z",
    status: "delivered",
    error: null,
    attempts: 1,
    created_at: "2026-12-20T05:00:00Z",
    updated_at: "2026-12-20T05:00:20Z",
    sent_at: "2026-12-20T05:00:10Z",
    ...overrides,
  };
}

const OUTBOX: Sender = {
  provider: "outbox",
  sends: false,
  reachable: null,
  detail: "Messages are saved here but not sent. Connect an Android phone to send them.",
  battery_percent: null,
};

const PHONE: Sender = {
  provider: "android",
  sends: true,
  reachable: true,
  detail: "The phone is ready to send.",
  battery_percent: 76,
};

function managerApi(extra: Record<string, unknown> = {}) {
  return fakeApi({
    "GET /api/v1/auth/me": meAs("manager"),
    "GET /api/v1/handoffs": [],
    "GET /api/v1/messages/sender": OUTBOX,
    "GET /api/v1/messages": [message()],
    ...extra,
  });
}

describe("Messages page", () => {
  it("shows texts with what they were about and how far they got", async () => {
    managerApi({
      "GET /api/v1/messages": [
        message(),
        message({
          id: "m-2",
          kind: "reminder",
          status: "failed",
          error: "Number not in service",
          attempts: 3,
          sent_at: null,
        }),
      ],
    });
    renderApp("/messages");

    const list = await screen.findByRole("list", { name: "Messages" });
    const [first, second] = within(list).getAllByRole("listitem");
    expect(first).toHaveTextContent("Booking confirmed");
    expect(first).toHaveTextContent("Delivered");
    expect(first).toHaveTextContent("booked for Wed 23 Dec at 4:30 PM");
    expect(second).toHaveTextContent("Reminder");
    expect(second).toHaveTextContent("Failed");
    expect(second).toHaveTextContent("Number not in service");
    expect(second).toHaveTextContent("3 tries");
  });

  it("explains how to connect a phone while sending is off, and offers no resend", async () => {
    managerApi({
      "GET /api/v1/messages": [message({ status: "not_sent", sent_at: null })],
    });
    renderApp("/messages");

    expect(await screen.findByText("Sending is off")).toBeInTheDocument();
    expect(screen.getByText("Outbox only")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "SMS Gateway for Android" })).toHaveAttribute(
      "href",
      "https://github.com/capcom6/android-sms-gateway",
    );
    const list = await screen.findByRole("list", { name: "Messages" });
    expect(within(list).getByText("Not sent")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Send again" })).not.toBeInTheDocument();
  });

  it("shows the connected phone and resends a failed text", async () => {
    const user = userEvent.setup();
    const api = managerApi({
      "GET /api/v1/messages/sender": PHONE,
      "GET /api/v1/messages": [message({ status: "failed", error: "Timed out" })],
      "POST /api/v1/messages/m-1/retry": message({ status: "queued", error: null }),
    });
    renderApp("/messages");

    expect(await screen.findByText("Connected")).toBeInTheDocument();
    expect(screen.getByText("Battery 76%")).toBeInTheDocument();
    expect(screen.queryByText("Sending is off")).not.toBeInTheDocument();

    await user.click(await screen.findByRole("button", { name: "Send again" }));
    await waitFor(() => {
      expect(api.calls("POST", "/api/v1/messages/m-1/retry")).toHaveLength(1);
    });
  });

  it("says so when the phone can't be reached", async () => {
    managerApi({
      "GET /api/v1/messages/sender": {
        ...PHONE,
        reachable: false,
        detail: "Can't reach the phone. Is it on the same Wi-Fi?",
        battery_percent: null,
      },
    });
    renderApp("/messages");

    expect(await screen.findByText("Can't reach the phone")).toBeInTheDocument();
    expect(screen.getByText("Can't reach the phone. Is it on the same Wi-Fi?")).toBeInTheDocument();
  });

  it("sends a test text to a number written with spaces", async () => {
    const user = userEvent.setup();
    const api = managerApi({
      "GET /api/v1/messages/sender": PHONE,
      "POST /api/v1/messages/test": message({ id: "m-9", kind: "test", status: "queued" }),
    });
    renderApp("/messages");

    const box = await screen.findByLabelText("Phone number");
    await user.type(box, "98765 43210");
    await user.click(screen.getByRole("button", { name: "Send test" }));
    expect(screen.getByRole("alert")).toHaveTextContent("country code");
    expect(api.calls("POST", "/api/v1/messages/test")).toHaveLength(0);

    await user.clear(box);
    await user.type(box, "+91 98765 43210");
    await user.click(screen.getByRole("button", { name: "Send test" }));
    await screen.findByText("Added to the list below.");
    expect(api.calls("POST", "/api/v1/messages/test")[0]?.body).toEqual({
      phone: "+919876543210",
    });
    expect(box).toHaveValue("");
  });

  it("asks the server for one status at a time", async () => {
    const user = userEvent.setup();
    const api = managerApi();
    renderApp("/messages");

    await screen.findByRole("list", { name: "Messages" });
    expect(api.calls("GET", "/api/v1/messages")[0]?.query.get("status")).toBeNull();

    await user.selectOptions(screen.getByRole("combobox", { name: "Show" }), "failed");
    await waitFor(() => {
      expect(
        api.calls("GET", "/api/v1/messages").some((sent) => sent.query.get("status") === "failed"),
      ).toBe(true);
    });
  });

  it("is in the managers' menu but not the staff's", async () => {
    managerApi();
    const { unmount } = renderApp("/messages");
    const nav = await screen.findByRole("navigation");
    expect(within(nav).getByRole("link", { name: "Messages" })).toBeInTheDocument();
    unmount();

    fakeApi({
      "GET /api/v1/auth/me": meAs("staff", "s-1"),
      "GET /api/v1/bookings": [],
      "GET /api/v1/change-requests": [],
    });
    renderApp("/bookings");
    const staffNav = await screen.findByRole("navigation");
    expect(within(staffNav).queryByRole("link", { name: "Messages" })).not.toBeInTheDocument();
  });
});
