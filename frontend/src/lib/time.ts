/**
 * Dates and times on the clinic's own clock.
 *
 * The browser may be in another time zone than the clinic, so nothing here uses the
 * browser's local time. A "day" is a plain `YYYY-MM-DD` string on the clinic's calendar.
 */

const DAY_MS = 24 * 60 * 60 * 1000;
const partsFormatters = new Map<string, Intl.DateTimeFormat>();

function partsFormatter(timeZone: string): Intl.DateTimeFormat {
  let formatter = partsFormatters.get(timeZone);
  if (formatter === undefined) {
    formatter = new Intl.DateTimeFormat("en-US", {
      timeZone,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
    partsFormatters.set(timeZone, formatter);
  }
  return formatter;
}

interface Wall {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  second: number;
}

function wallClock(instant: Date, timeZone: string): Wall {
  const parts: Record<string, number> = {};
  for (const part of partsFormatter(timeZone).formatToParts(instant)) {
    if (part.type !== "literal") parts[part.type] = Number(part.value);
  }
  return {
    year: parts.year ?? 0,
    month: parts.month ?? 1,
    day: parts.day ?? 1,
    hour: parts.hour ?? 0,
    minute: parts.minute ?? 0,
    second: parts.second ?? 0,
  };
}

/** How far the zone's clock is ahead of UTC at this instant, in milliseconds. */
function offsetMs(instant: Date, timeZone: string): number {
  const wall = wallClock(instant, timeZone);
  const asUtc = Date.UTC(wall.year, wall.month - 1, wall.day, wall.hour, wall.minute, wall.second);
  return asUtc - Math.floor(instant.getTime() / 1000) * 1000;
}

function parseDay(day: string): [number, number, number] {
  const [year, month, date] = day.split("-").map(Number);
  return [year ?? 1970, month ?? 1, date ?? 1];
}

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

/**
 * The instant the clinic's clock shows `time` on `day`.
 *
 * In a spring-forward gap, the time that doesn't exist is read as the clock after the jump.
 * In a fall-back overlap, the earlier of the two instants is used.
 */
export function clinicTime(day: string, time: string, timeZone: string): Date {
  const [year, month, date] = parseDay(day);
  const [hour, minute] = time.split(":").map(Number);
  // The wall time read as if it were UTC, then corrected by the zone's offset before and
  // after any clock change that day. Clocks never change twice within two days.
  const wall = Date.UTC(year, month - 1, date, hour ?? 0, minute ?? 0);
  const before = wall - offsetMs(new Date(wall - DAY_MS), timeZone);
  const after = wall - offsetMs(new Date(wall + DAY_MS), timeZone);
  const shows = (instant: number) => instant + offsetMs(new Date(instant), timeZone) === wall;
  const real = [before, after].filter(shows);
  return new Date(real.length > 0 ? Math.min(...real) : before);
}

/** The clinic's calendar day at this instant. */
export function clinicDay(instant: Date | string, timeZone: string): string {
  const wall = wallClock(new Date(instant), timeZone);
  return `${wall.year}-${pad(wall.month)}-${pad(wall.day)}`;
}

/** The time of day on the clinic's clock, `HH:MM`. */
export function clinicClock(instant: Date | string, timeZone: string): string {
  const wall = wallClock(new Date(instant), timeZone);
  return `${pad(wall.hour)}:${pad(wall.minute)}`;
}

export function today(timeZone: string, now: Date = new Date()): string {
  return clinicDay(now, timeZone);
}

export function addDays(day: string, count: number): string {
  const [year, month, date] = parseDay(day);
  const moved = new Date(Date.UTC(year, month - 1, date + count));
  return `${moved.getUTCFullYear()}-${pad(moved.getUTCMonth() + 1)}-${pad(moved.getUTCDate())}`;
}

/** ISO weekday: 1 is Monday, 7 is Sunday. */
export function isoWeekday(day: string): number {
  const [year, month, date] = parseDay(day);
  const weekday = new Date(Date.UTC(year, month - 1, date)).getUTCDay();
  return weekday === 0 ? 7 : weekday;
}

/** [start, end) of `days` whole clinic days from `first`, as instants for the API. */
export function dayWindow(
  first: string,
  timeZone: string,
  days = 1,
): { start: string; end: string } {
  return {
    start: clinicTime(first, "00:00", timeZone).toISOString(),
    end: clinicTime(addDays(first, days), "00:00", timeZone).toISOString(),
  };
}

export function formatTime(instant: Date | string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-US", { timeZone, hour: "numeric", minute: "2-digit" }).format(
    new Date(instant),
  );
}

export function formatDateTime(instant: Date | string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-US", {
    timeZone,
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date(instant));
}

/** A calendar day, written out: "Mon, Nov 9". */
export function formatDay(day: string, options: Intl.DateTimeFormatOptions = {}): string {
  const [year, month, date] = parseDay(day);
  return new Intl.DateTimeFormat("en-US", {
    timeZone: "UTC",
    weekday: "short",
    month: "short",
    day: "numeric",
    ...options,
  }).format(new Date(Date.UTC(year, month - 1, date, 12)));
}

export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
