import { useMemo, useState } from "react";

import { useSummary } from "../api/queries";
import { useSignedIn } from "../auth/session";
import {
  BookedCard,
  BusyHoursChart,
  ChartCard,
  DailyActivityChart,
  HandoffReasonsChart,
} from "../components/charts";
import {
  CalendarIcon,
  ClockIcon,
  HeadsetIcon,
  PhoneIcon,
  TrendDownIcon,
  TrendUpIcon,
} from "../components/icons";
import {
  ErrorNotice,
  Loading,
  PageHeader,
  Segmented,
  StatTile,
} from "../components/ui";
import type { Change } from "../lib/compare";
import { countChange, shareChange, waitChange } from "../lib/compare";
import { formatCount, formatMs, formatPercent, formatSeconds } from "../lib/format";
import { addDays, dayWindow, today } from "../lib/time";

type Range = "7" | "30" | "90";

const RANGES: { value: Range; label: string }[] = [
  { value: "7", label: "Last 7 days" },
  { value: "30", label: "Last 30 days" },
  { value: "90", label: "Last 90 days" },
];

const TONE_COLOR = {
  good: "text-good",
  bad: "text-bad",
  neutral: "text-ink-2",
} as const;

/** "↑ 3 more than the 7 days before": the arrow and the words carry it, colour only adds. */
function ChangeLine({ change }: { change: Change | null }) {
  if (change === null) return null;
  const arrow = { width: 14, height: 14, strokeWidth: 2.2 };
  return (
    <p className="flex flex-wrap items-center gap-x-1 text-xs">
      <span
        className={`inline-flex items-center gap-0.5 font-semibold ${TONE_COLOR[change.tone]}`}
      >
        {change.direction === "up" && <TrendUpIcon {...arrow} />}
        {change.direction === "down" && <TrendDownIcon {...arrow} />}
        {change.headline}
      </span>{" "}
      <span className="text-muted">{change.rest}</span>
    </p>
  );
}

export function OverviewPage() {
  const me = useSignedIn();
  const zone = me.tenant.timezone;
  const [range, setRange] = useState<Range>("7");
  const days = Number(range);
  const { period, before } = useMemo(() => {
    const first = addDays(today(zone), 1 - days);
    return {
      period: dayWindow(first, zone, days),
      before: dayWindow(addDays(first, -days), zone, days),
    };
  }, [days, zone]);
  const summary = useSummary(period);
  const earlier = useSummary(before);
  const data = summary.data;
  // While the range changes, the old comparison would be wrong, so it waits.
  const previous = earlier.isPlaceholderData ? undefined : earlier.data;
  const since = `the ${String(days)} days before`;

  return (
    <>
      <PageHeader
        title="Overview"
        description={`How the receptionist handled calls. Days and hours are ${zone} time.`}
        actions={<Segmented label="Time range" options={RANGES} value={range} onChange={setRange} />}
      />
      {summary.isError && <ErrorNotice error={summary.error} retry={() => void summary.refetch()} />}
      {summary.isPending && <Loading />}
      {data !== undefined && (
        <div className={`space-y-4 transition-opacity ${summary.isPlaceholderData ? "opacity-60" : ""}`}>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <StatTile
              label="Calls"
              icon={<PhoneIcon />}
              value={formatCount(data.calls)}
              change={
                previous === undefined ? null : (
                  <ChangeLine change={countChange(data.calls, previous.calls, since, "neutral")} />
                )
              }
              detail={`${String(data.completed_calls)} finished · ${formatSeconds(data.average_call_seconds)} on average`}
            />
            <StatTile
              label="Booked by the agent"
              icon={<CalendarIcon />}
              value={formatCount(data.booked_by_agent)}
              change={
                previous === undefined ? null : (
                  <ChangeLine
                    change={countChange(data.booked_by_agent, previous.booked_by_agent, since, "good")}
                  />
                )
              }
              detail={`${String(data.moved_by_agent)} moved · ${String(data.cancelled_by_agent)} cancelled`}
            />
            <StatTile
              label="Handed to staff"
              icon={<HeadsetIcon />}
              value={formatPercent(data.handoff_rate)}
              change={
                previous === undefined ? null : (
                  <ChangeLine
                    change={shareChange(data.handoff_rate, previous.handoff_rate, since, "bad")}
                  />
                )
              }
              detail={`${String(data.handed_off_calls)} of ${String(data.calls)} calls`}
            />
            <StatTile
              label="Typical reply time"
              icon={<ClockIcon />}
              value={formatMs(data.voice_latency.total.median_ms)}
              change={
                previous === undefined ? null : (
                  <ChangeLine
                    change={waitChange(
                      data.voice_latency.total.median_ms,
                      previous.voice_latency.total.median_ms,
                      since,
                    )}
                  />
                )
              }
              detail={
                data.voice_latency.total.count > 0
                  ? `95% within ${formatMs(data.voice_latency.total.p95_ms)} · ${String(data.voice_latency.total.count)} spoken replies`
                  : "No spoken calls yet"
              }
            />
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <ChartCard
              title="Calls per day"
              what="calls per day"
              className="lg:col-span-2"
              empty={data.calls === 0 ? "No calls in this period." : undefined}
            >
              {(asTable) => <DailyActivityChart days={data.by_day} asTable={asTable} />}
            </ChartCard>
            <ChartCard
              title="Why calls went to staff"
              what="handoff reasons"
              empty={
                Object.keys(data.handoffs_by_reason).length === 0
                  ? "No calls were handed to staff."
                  : undefined
              }
            >
              {(asTable) => (
                <HandoffReasonsChart reasons={data.handoffs_by_reason} asTable={asTable} />
              )}
            </ChartCard>
            <ChartCard
              title="Busiest call times"
              what="calls by hour"
              className="lg:col-span-2"
              empty={data.calls === 0 ? "Busy times show up once calls come in." : undefined}
            >
              {(asTable) => <BusyHoursChart hours={data.by_hour} asTable={asTable} />}
            </ChartCard>
            <BookedCard byService={data.booked_by_service} byStaff={data.booked_by_staff} />
          </div>
        </div>
      )}
    </>
  );
}
