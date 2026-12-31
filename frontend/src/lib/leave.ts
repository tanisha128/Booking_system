/** Staff leave, as people say it: "Mon, Jan 5 – Wed, Jan 7 (3 days)", "away 2:00 PM – 5:00 PM". */
import type { TimeOff } from "../api/types";
import { addDays, clinicDay, clinicTime, formatDateTime, formatDay, formatTime } from "./time";

const DAY_MS = 24 * 60 * 60 * 1000;

function atMidnight(instant: string, zone: string): boolean {
  return clinicTime(clinicDay(instant, zone), "00:00", zone).getTime() === Date.parse(instant);
}

/** Leave that starts and ends at midnight: whole days off, shown without clock times. */
export function isWholeDays(item: TimeOff, zone: string): boolean {
  return atMidnight(item.start, zone) && atMidnight(item.end, zone);
}

export function leaveLabel(item: TimeOff, zone: string): string {
  if (!isWholeDays(item, zone)) {
    return `${formatDateTime(item.start, zone)} – ${formatDateTime(item.end, zone)}`;
  }
  const first = clinicDay(item.start, zone);
  const last = addDays(clinicDay(item.end, zone), -1);
  const days = Math.round((clinicTime(last, "00:00", zone).getTime() - clinicTime(first, "00:00", zone).getTime()) / DAY_MS) + 1;
  const short = { year: undefined, month: "short" } as const;
  if (days <= 1) return `${formatDay(first, short)} (all day)`;
  return `${formatDay(first, short)} – ${formatDay(last, short)} (${String(days)} days)`;
}

export interface AwayOnDay {
  item: TimeOff;
  staffId: string;
  /** Away from the clinic's midnight to midnight; otherwise `from` and `to` say when. */
  allDay: boolean;
  from: string;
  to: string;
}

/** Who is away on one clinic day, and for which part of it. */
export function awayOn(items: readonly TimeOff[], day: string, zone: string): AwayOnDay[] {
  const start = clinicTime(day, "00:00", zone).getTime();
  const end = clinicTime(addDays(day, 1), "00:00", zone).getTime();
  return items
    .filter((item) => Date.parse(item.start) < end && start < Date.parse(item.end))
    .map((item) => {
      const from = Math.max(start, Date.parse(item.start));
      const to = Math.min(end, Date.parse(item.end));
      return {
        item,
        staffId: item.staff_id,
        allDay: from === start && to === end,
        from: formatTime(new Date(from), zone),
        to: to === end ? "midnight" : formatTime(new Date(to), zone),
      };
    });
}
