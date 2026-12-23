import type { Call } from "../api/types";
import { Badge } from "./ui";

export function CallStatusBadge({ status }: { status: Call["status"] }) {
  if (status === "in_progress") return <Badge tone="accent">On the line</Badge>;
  if (status === "failed") return <Badge tone="bad">Failed</Badge>;
  return <Badge>Ended</Badge>;
}
