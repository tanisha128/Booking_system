import { describe, expect, it } from "vitest";

import { formatMs, formatPercent, formatSeconds, handoffReason } from "./format";
import { normalizePhone } from "./phone";

describe("phone numbers", () => {
  it.each([
    ["+91 98765 43210", "+919876543210"],
    ["+1 (555) 010-0001", "+15550100001"],
    ["+44.20.7946.0958", "+442079460958"],
  ])("accepts %s", (raw, expected) => {
    expect(normalizePhone(raw)).toBe(expected);
  });

  it.each(["98765 43210", "+0 123 4567", "+91 98", "", "+91 98765 4321O"])(
    "refuses %j, which has no usable country code or digits",
    (raw) => {
      expect(normalizePhone(raw)).toBeNull();
    },
  );
});

describe("numbers", () => {
  it("shows short waits in milliseconds and long ones in seconds", () => {
    expect(formatMs(850)).toBe("850 ms");
    expect(formatMs(2300)).toBe("2.3 s");
    expect(formatMs(null)).toBe("–");
  });

  it("shows rates and lengths", () => {
    expect(formatPercent(2 / 3)).toBe("67%");
    expect(formatPercent(null)).toBe("–");
    expect(formatSeconds(90)).toBe("1m 30s");
    expect(formatSeconds(42)).toBe("42s");
  });

  it("names handoff reasons in plain words", () => {
    expect(handoffReason("caller_request")).toBe("Caller asked for a person");
    expect(handoffReason("something_new")).toBe("Something new");
  });
});
