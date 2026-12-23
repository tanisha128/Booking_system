/** Numbers as people read them. */

export function formatCount(value: number): string {
  return new Intl.NumberFormat("en-US", { notation: value >= 10_000 ? "compact" : "standard" }).format(
    value,
  );
}

export function formatPercent(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  return new Intl.NumberFormat("en-US", { style: "percent", maximumFractionDigits: 0 }).format(value);
}

/** 850 ms, or 2.3 s once it passes a second. */
export function formatMs(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  if (value < 1000) return `${Math.round(value)} ms`;
  return `${(value / 1000).toFixed(1)} s`;
}

export function formatSeconds(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  const minutes = Math.floor(value / 60);
  const seconds = Math.round(value % 60);
  return minutes > 0 ? `${minutes}m ${String(seconds).padStart(2, "0")}s` : `${seconds}s`;
}

/** "caller_request" → "Caller request". */
export function humanize(value: string): string {
  const words = value.replaceAll("_", " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const HANDOFF_REASONS: Record<string, string> = {
  low_confidence: "Agent unsure",
  repeated_misunderstanding: "Kept misunderstanding",
  urgent: "Urgent",
  medical: "Medical question",
  caller_request: "Caller asked for a person",
};

export function handoffReason(reason: string): string {
  return HANDOFF_REASONS[reason] ?? humanize(reason);
}
