import { describe, expect, it } from "vitest";

import { addDays, clinicClock, clinicDay, clinicTime, dayWindow, isoWeekday, today } from "./time";

describe("clinic time", () => {
  it("finds midnight in a zone ahead of UTC", () => {
    expect(clinicTime("2026-03-01", "00:00", "Asia/Kolkata").toISOString()).toBe(
      "2026-02-28T18:30:00.000Z",
    );
  });

  it("finds a time in a zone behind UTC", () => {
    expect(clinicTime("2026-07-04", "09:15", "America/New_York").toISOString()).toBe(
      "2026-07-04T13:15:00.000Z",
    );
  });

  it("reads a time skipped by spring-forward as the clock after the jump", () => {
    // 02:30 never happens in New York on 8 March 2026; the clock goes 01:59 → 03:00.
    const instant = clinicTime("2026-03-08", "02:30", "America/New_York");
    expect(clinicClock(instant, "America/New_York")).toBe("03:30");
  });

  it.each([
    ["America/New_York", "2026-11-01", "2026-11-01T05:30:00.000Z"],
    ["Europe/London", "2026-10-25", "2026-10-25T00:30:00.000Z"],
  ])("takes the first of a repeated fall-back time in %s", (zone, day, expected) => {
    expect(clinicTime(day, "01:30", zone).toISOString()).toBe(expected);
  });

  it.each([
    ["2026-03-08", 23],
    ["2026-11-01", 25],
    ["2026-06-15", 24],
  ])("a day is as long as the clinic's clock says (%s)", (day, hours) => {
    const window = dayWindow(day, "America/New_York");
    expect((Date.parse(window.end) - Date.parse(window.start)) / 3_600_000).toBe(hours);
  });

  it("knows the clinic's date when the browser's would differ", () => {
    // 20:00 UTC on the 1st is already the 2nd in Kolkata.
    expect(clinicDay("2026-03-01T20:00:00Z", "Asia/Kolkata")).toBe("2026-03-02");
    expect(today("Asia/Kolkata", new Date("2026-03-01T20:00:00Z"))).toBe("2026-03-02");
  });

  it("covers several days in one window", () => {
    expect(dayWindow("2026-03-01", "Asia/Kolkata", 7)).toEqual({
      start: "2026-02-28T18:30:00.000Z",
      end: "2026-03-07T18:30:00.000Z",
    });
  });

  it("counts days across months and years", () => {
    expect(addDays("2026-12-31", 1)).toBe("2027-01-01");
    expect(addDays("2026-03-01", -1)).toBe("2026-02-28");
    expect(addDays("2028-03-01", -1)).toBe("2028-02-29");
  });

  it("numbers weekdays the ISO way", () => {
    expect(isoWeekday("2026-11-09")).toBe(1); // a Monday
    expect(isoWeekday("2026-11-08")).toBe(7); // a Sunday
  });
});
