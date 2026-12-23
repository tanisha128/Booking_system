import type { Call } from "../api/types";

/** How long a finished call lasted. Null while it is still going. */
export function callSeconds(call: Call): number | null {
  if (call.ended_at === null) return null;
  return (Date.parse(call.ended_at) - Date.parse(call.started_at)) / 1000;
}
