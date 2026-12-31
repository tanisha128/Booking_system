/**
 * How an overview number compares with the same number of days just before, in words a
 * clinic reads at a glance: "5 more than the 7 days before", "Down from 18%".
 */
import { formatCount, formatMs, formatPercent } from "./format";

/** Whether a change is good news, bad news, or neither (more calls is just more calls). */
export type Tone = "good" | "bad" | "neutral";

export interface Change {
  /** Which way it went; null when it stayed the same or there's nothing to compare with. */
  direction: "up" | "down" | null;
  /** The part read first: "5 more", "Down from 18%", "0.3 s faster", "Same". */
  headline: string;
  /** The rest of the sentence: "than the 7 days before". */
  rest: string;
  tone: Tone;
}

function opposite(tone: Tone): Tone {
  if (tone === "good") return "bad";
  if (tone === "bad") return "good";
  return "neutral";
}

function same(period: string): Change {
  return { direction: null, headline: "Same", rest: `as ${period}`, tone: "neutral" };
}

/** A count, such as calls or bookings. `whenUp` says whether going up is good news. */
export function countChange(
  now: number,
  before: number,
  period: string,
  whenUp: Tone,
): Change {
  const difference = now - before;
  if (difference === 0) return same(period);
  const up = difference > 0;
  return {
    direction: up ? "up" : "down",
    headline: `${formatCount(Math.abs(difference))} ${up ? "more" : "fewer"}`,
    rest: `than ${period}`,
    tone: up ? whenUp : opposite(whenUp),
  };
}

/** A share, such as the handoff rate. Null when there is no share this time either. */
export function shareChange(
  now: number | null,
  before: number | null,
  period: string,
  whenUp: Tone,
): Change | null {
  if (now === null) return null;
  if (before === null) {
    return { direction: null, headline: "No calls", rest: `in ${period}`, tone: "neutral" };
  }
  // Compare what is shown, so "13%" never reads as "Down from 13%".
  if (formatPercent(now) === formatPercent(before)) return same(period);
  const up = now > before;
  return {
    direction: up ? "up" : "down",
    headline: `${up ? "Up" : "Down"} from ${formatPercent(before)}`,
    rest: `in ${period}`,
    tone: up ? whenUp : opposite(whenUp),
  };
}

/** A typical wait in milliseconds, where shorter is better. */
export function waitChange(
  nowMs: number | null,
  beforeMs: number | null,
  period: string,
): Change | null {
  if (nowMs === null) return null;
  if (beforeMs === null) {
    return { direction: null, headline: "No spoken calls", rest: `in ${period}`, tone: "neutral" };
  }
  if (formatMs(nowMs) === formatMs(beforeMs)) return same(period);
  const slower = nowMs > beforeMs;
  return {
    direction: slower ? "up" : "down",
    headline: `${formatMs(Math.abs(nowMs - beforeMs))} ${slower ? "slower" : "faster"}`,
    rest: `than ${period}`,
    tone: slower ? "bad" : "good",
  };
}
