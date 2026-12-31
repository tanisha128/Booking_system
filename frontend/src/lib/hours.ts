/** Checks for a staff member's weekly hours, so a save never fails without saying why. */
import type { Shift } from "../api/types";
import { WEEKDAYS } from "./time";

const DAY = 24 * 60;

/** "09:30" or "09:30:00" → 570. Null for an empty or half-typed box. */
export function toMinutes(time: string): number | null {
  const match = /^(\d{2}):(\d{2})/.exec(time);
  if (match === null) return null;
  const minutes = Number(match[1]) * 60 + Number(match[2]);
  return minutes < DAY ? minutes : null;
}

function toTime(minutes: number): string {
  const hours = Math.floor(minutes / 60);
  return `${String(hours).padStart(2, "0")}:${String(minutes % 60).padStart(2, "0")}`;
}

/** "13:00" → "1:00 PM": how people read it, and how AM/PM slips become obvious. */
export function clock12(time: string): string {
  const minutes = toMinutes(time);
  if (minutes === null) return time;
  const hours = Math.floor(minutes / 60);
  const suffix = hours < 12 ? "AM" : "PM";
  return `${String(hours % 12 === 0 ? 12 : hours % 12)}:${String(minutes % 60).padStart(2, "0")} ${suffix}`;
}

const span = (shift: Shift) => `${clock12(shift.start_time)} – ${clock12(shift.end_time)}`;

/** Everything the server would refuse, in words, one line per problem. Empty means it can be saved. */
export function shiftProblems(shifts: Shift[]): string[] {
  const problems: string[] = [];
  WEEKDAYS.forEach((day, index) => {
    const usable: { shift: Shift; start: number; end: number }[] = [];
    for (const shift of shifts.filter((item) => item.weekday === index + 1)) {
      const start = toMinutes(shift.start_time);
      const end = toMinutes(shift.end_time);
      if (start === null || end === null) {
        problems.push(`${day}: fill in both the start and the end time.`);
      } else if (end <= start) {
        problems.push(`${day}: ${span(shift)} ends before it starts. Check AM/PM on the end time.`);
      } else {
        usable.push({ shift, start, end });
      }
    }
    usable.sort((a, b) => a.start - b.start);
    for (let i = 1; i < usable.length; i++) {
      const earlier = usable[i - 1];
      const later = usable[i];
      if (earlier !== undefined && later !== undefined && later.start < earlier.end) {
        problems.push(
          `${day}: ${span(earlier.shift)} and ${span(later.shift)} overlap. Change or remove one.`,
        );
      }
    }
  });
  return problems;
}

/**
 * The shift "Add shift" puts on a day: 9 to 5 on a closed day, otherwise a break of an hour
 * after the day's last shift, so pressing it twice never makes two shifts that overlap.
 */
export function nextShift(shifts: Shift[], weekday: number): Shift {
  const ends = shifts
    .filter((shift) => shift.weekday === weekday)
    .map((shift) => toMinutes(shift.end_time))
    .filter((end): end is number => end !== null);
  if (ends.length === 0) return { weekday, start_time: "09:00", end_time: "17:00" };
  const start = Math.min(Math.max(...ends) + 60, DAY - 60);
  return { weekday, start_time: toTime(start), end_time: toTime(Math.min(start + 4 * 60, DAY - 15)) };
}
