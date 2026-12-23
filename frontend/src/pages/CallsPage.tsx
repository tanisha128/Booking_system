import { useMemo, useState } from "react";
import { Link } from "react-router";

import { useCalls } from "../api/queries";
import type { CallListItem } from "../api/types";
import { useSignedIn } from "../auth/session";
import { CallStatusBadge } from "../components/CallStatusBadge";
import { ClockIcon, SearchIcon } from "../components/icons";
import {
  Avatar,
  Badge,
  Card,
  Empty,
  ErrorNotice,
  Loading,
  PageHeader,
  Segmented,
} from "../components/ui";
import { callSeconds } from "../lib/calls";
import { formatSeconds } from "../lib/format";
import { addDays, dayWindow, formatDateTime, today } from "../lib/time";

type Range = "1" | "7" | "30";

const RANGES: { value: Range; label: string }[] = [
  { value: "1", label: "Today" },
  { value: "7", label: "Last 7 days" },
  { value: "30", label: "Last 30 days" },
];

/** What came of a call, in a few words: what staff want to know before opening it. */
export function CallOutcome({ call }: { call: CallListItem }) {
  const badges = [];
  if (call.booked > 0) {
    badges.push(
      <Badge key="booked" tone="good">
        {call.booked === 1 ? "Booked" : `Booked ${String(call.booked)}`}
      </Badge>,
    );
  }
  if (call.moved > 0) badges.push(<Badge key="moved" tone="accent">Moved</Badge>);
  if (call.cancelled > 0) badges.push(<Badge key="cancelled">Cancelled</Badge>);
  if (call.handed_off) badges.push(<Badge key="handoff" tone="warn">Handed to staff</Badge>);
  if (badges.length === 0 && call.status !== "in_progress") {
    badges.push(<Badge key="none">No booking</Badge>);
  }
  return <>{badges}</>;
}

function matches(call: CallListItem, search: string): boolean {
  const wanted = search.trim().toLowerCase();
  if (wanted === "") return true;
  const digits = wanted.replace(/\D/g, "");
  return (
    (call.caller_name ?? "").toLowerCase().includes(wanted) ||
    (digits !== "" && (call.caller_phone ?? "").includes(digits))
  );
}

export function CallsPage() {
  const me = useSignedIn();
  const zone = me.tenant.timezone;
  const [range, setRange] = useState<Range>("7");
  const [search, setSearch] = useState("");
  const period = useMemo(() => {
    const days = Number(range);
    return dayWindow(addDays(today(zone), 1 - days), zone, days);
  }, [range, zone]);
  const calls = useCalls(period);
  const newestFirst = useMemo(
    () => [...(calls.data ?? [])].sort((a, b) => b.started_at.localeCompare(a.started_at)),
    [calls.data],
  );
  const shown = newestFirst.filter((call) => matches(call, search));

  return (
    <>
      <PageHeader
        title="Calls"
        description="Every call the receptionist took. Open one to replay it."
        actions={<Segmented label="Time range" options={RANGES} value={range} onChange={setRange} />}
      />
      <Card>
        <div className="relative mb-3 max-w-sm">
          <SearchIcon className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-muted" />
          <input
            type="search"
            aria-label="Search calls"
            placeholder="Search by name or phone"
            value={search}
            onChange={(event) => {
              setSearch(event.target.value);
            }}
            className="shadow-card w-full rounded-lg border border-line bg-surface py-2 pr-3 pl-9 text-sm placeholder:text-muted focus:border-accent focus:ring-2 focus:ring-accent/20 focus:outline-none"
          />
        </div>
        {calls.isError && <ErrorNotice error={calls.error} retry={() => void calls.refetch()} />}
        {calls.isPending && <Loading />}
        {calls.data?.length === 0 && <Empty>No calls in this period.</Empty>}
        {newestFirst.length > 0 && shown.length === 0 && (
          <Empty>No calls match “{search.trim()}”.</Empty>
        )}
        {shown.length > 0 && (
          <ul
            aria-label="Calls"
            className={`divide-y divide-line ${calls.isPlaceholderData ? "opacity-60" : ""}`}
          >
            {shown.map((call) => (
              <li key={call.id}>
                <Link
                  to={`/calls/${call.id}`}
                  className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg px-2 py-3 transition hover:bg-sunken"
                >
                  <Avatar name={call.caller_name} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">
                      {call.caller_name ?? "Unknown caller"}
                    </span>
                    <span className="tabular block truncate text-sm text-ink-2">
                      {call.caller_phone ?? "No number"}
                      {call.summary !== null && ` · ${call.summary}`}
                    </span>
                  </span>
                  <span className="flex flex-wrap items-center gap-1.5">
                    <CallOutcome call={call} />
                    {call.status !== "completed" && <CallStatusBadge status={call.status} />}
                  </span>
                  <span className="w-44 shrink-0 text-right text-sm text-ink-2 max-sm:w-full max-sm:text-left">
                    <span className="tabular block">{formatDateTime(call.started_at, zone)}</span>
                    <span className="tabular inline-flex items-center gap-1 text-xs text-muted">
                      <ClockIcon width={13} height={13} />
                      {formatSeconds(callSeconds(call))}
                    </span>
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </>
  );
}
