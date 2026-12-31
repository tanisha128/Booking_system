import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { CLEANING, DR_IYER, DR_RAO, booking } from "./data";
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
  afterEach(() => {
    vi.restoreAllMocks();
  });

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

  it("adds a second shift after the first, and says when the week is saved", async () => {
    const api = ownerApi({ [`PUT /api/v1/hours/${DR_RAO.id}`]: HOURS });
    renderApp("/settings/hours");

    const week = await screen.findByRole("list", { name: "Weekly hours" });
    const monday = within(week).getAllByRole("listitem")[0] as HTMLElement;
    await userEvent.click(within(monday).getByRole("button", { name: "Add shift" }));
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Save hours" }));

    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
    expect(api.calls("PUT", `/api/v1/hours/${DR_RAO.id}`)[0]?.body).toEqual({
      shifts: [
        { weekday: 1, start_time: "09:00:00", end_time: "17:00:00" },
        { weekday: 1, start_time: "18:00", end_time: "22:00" },
      ],
    });
  });

  it("says what is wrong instead of sending a week the server would refuse", async () => {
    const api = ownerApi();
    renderApp("/settings/hours");

    const week = await screen.findByRole("list", { name: "Weekly hours" });
    const days = within(week).getAllByRole("listitem");
    const monday = days[0] as HTMLElement;
    const sunday = days[6] as HTMLElement;
    await userEvent.click(within(sunday).getByRole("button", { name: "Add shift" }));
    fireEvent.change(screen.getByLabelText("Sunday end"), { target: { value: "01:00" } });
    await userEvent.click(within(monday).getByRole("button", { name: "Add shift" }));
    fireEvent.change(screen.getAllByLabelText("Monday start")[1] as HTMLElement, {
      target: { value: "16:00" },
    });

    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      "Sunday: 9:00 AM – 1:00 AM ends before it starts. Check AM/PM on the end time.",
    );
    expect(alert).toHaveTextContent(
      "Monday: 9:00 AM – 5:00 PM and 4:00 PM – 10:00 PM overlap. Change or remove one.",
    );
    expect(screen.getByRole("button", { name: "Save hours" })).toBeDisabled();

    fireEvent.change(screen.getByLabelText("Sunday end"), { target: { value: "13:00" } });
    await userEvent.click(screen.getAllByRole("button", { name: "Remove Monday shift" })[1] as HTMLElement);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save hours" })).toBeEnabled();
    expect(api.calls("PUT", `/api/v1/hours/${DR_RAO.id}`)).toHaveLength(0);
  });

  it("asks before switching staff would lose unsaved hours", async () => {
    ownerApi({
      [`GET /api/v1/hours/${DR_IYER.id}`]: { staff_id: DR_IYER.id, shifts: [] },
      [`GET /api/v1/hours/${DR_IYER.id}/time-off`]: [],
    });
    const ask = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
    renderApp("/settings/hours");

    const week = await screen.findByRole("list", { name: "Weekly hours" });
    const sunday = within(week).getAllByRole("listitem")[6] as HTMLElement;
    await userEvent.click(within(sunday).getByRole("button", { name: "Add shift" }));
    const picker = screen.getByRole("combobox", { name: "Staff member" });

    await userEvent.selectOptions(picker, DR_IYER.id);
    expect(ask).toHaveBeenCalledTimes(1);
    expect(ask.mock.calls[0]?.[0]).toContain(`The hours for ${DR_RAO.display_name} aren't saved`);
    expect(picker).toHaveValue(DR_RAO.id);
    expect(screen.getByText("Unsaved changes")).toBeInTheDocument();

    await userEvent.selectOptions(picker, DR_IYER.id);
    expect(picker).toHaveValue(DR_IYER.id);
    await waitFor(() => {
      expect(screen.queryByText("Unsaved changes")).not.toBeInTheDocument();
    });

    // With nothing left unsaved, switching back doesn't ask.
    await userEvent.selectOptions(picker, DR_RAO.id);
    expect(ask).toHaveBeenCalledTimes(2);
  });

  it("adds whole days of leave, from the first midnight to the one after the last day", async () => {
    const api = ownerApi({
      [`POST /api/v1/hours/${DR_RAO.id}/time-off`]: (sent: { body: unknown }) => ({
        id: "t-1",
        staff_id: DR_RAO.id,
        reason: null,
        ...(sent.body as object),
      }),
    });
    renderApp("/settings/hours");

    expect(await screen.findByRole("checkbox", { name: "Whole days" })).toBeChecked();
    expect(screen.queryByLabelText("at")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("First day"), { target: { value: "2030-01-08" } });
    fireEvent.change(screen.getByLabelText("Last day"), { target: { value: "2030-01-07" } });
    // The date box itself refuses a last day before the first, so nothing is sent.
    expect(screen.getByLabelText("Last day")).toBeInvalid();
    await userEvent.click(screen.getByRole("button", { name: "Add time off" }));
    expect(api.calls("POST", `/api/v1/hours/${DR_RAO.id}/time-off`)).toHaveLength(0);

    fireEvent.change(screen.getByLabelText("Last day"), { target: { value: "2030-01-10" } });
    await userEvent.click(screen.getByRole("button", { name: "Add time off" }));
    await waitFor(() => {
      expect(api.calls("POST", `/api/v1/hours/${DR_RAO.id}/time-off`)[0]?.body).toEqual({
        start: "2030-01-07T18:30:00.000Z", // Tue 8 Jan, midnight in Kolkata
        end: "2030-01-10T18:30:00.000Z", // the midnight after Thu 10 Jan
        reason: null,
      });
    });
  });

  it("warns about appointments already booked during a leave", async () => {
    ownerApi({
      [`GET /api/v1/hours/${DR_RAO.id}/time-off`]: [
        {
          id: "t-1",
          staff_id: DR_RAO.id,
          start: "2030-01-07T18:30:00Z",
          end: "2030-01-09T18:30:00Z",
          reason: "Wedding",
        },
      ],
      "GET /api/v1/bookings": [
        booking({ id: "b-9", start: "2030-01-08T04:30:00Z", end: "2030-01-08T05:00:00Z" }),
      ],
    });
    renderApp("/settings/hours");

    const leave = await screen.findByRole("list", { name: "Time off" });
    await within(leave).findByText(/\(2 days\)/);
    expect(leave).toHaveTextContent("Wedding");
    const warning = await within(leave).findByRole("alert");
    expect(warning).toHaveTextContent("1 appointment is booked during this leave");
    expect(warning).toHaveTextContent("Asha Verma · Cleaning");
    expect(within(warning).getByRole("link")).toHaveAttribute(
      "href",
      `/bookings?day=2030-01-08&staff=${DR_RAO.id}`,
    );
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
