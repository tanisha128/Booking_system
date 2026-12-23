import { useMemo, useState } from "react";

import { useSummary } from "../api/queries";
import { useSignedIn } from "../auth/session";
import { DailyActivityChart, HandoffReasonsChart } from "../components/charts";
import { CalendarIcon, ClockIcon, HeadsetIcon, PhoneIcon } from "../components/icons";
import {
  Card,
  Empty,
  ErrorNotice,
  Loading,
  PageHeader,
  Segmented,
  StatTile,
} from "../components/ui";
import { formatCount, formatMs, formatPercent, formatSeconds } from "../lib/format";
import { addDays, dayWindow, today } from "../lib/time";

type Range = "7" | "30" | "90";

const RANGES: { value: Range; label: string }[] = [
  { value: "7", label: "Last 7 days" },
  { value: "30", label: "Last 30 days" },
  { value: "90", label: "Last 90 days" },
];

export function OverviewPage() {
  const me = useSignedIn();
  const zone = me.tenant.timezone;
  const [range, setRange] = useState<Range>("7");
  const period = useMemo(() => {
    const days = Number(range);
    return dayWindow(addDays(today(zone), 1 - days), zone, days);
  }, [range, zone]);
  const summary = useSummary(period);
  const data = summary.data;

  return (
    <>
      <PageHeader
        title="Overview"
        description={`How the receptionist handled calls. Days are ${zone} days.`}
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
              detail={`${data.completed_calls} finished · ${formatSeconds(data.average_call_seconds)} on average`}
            />
            <StatTile
              label="Booked by the agent"
              icon={<CalendarIcon />}
              value={formatCount(data.booked_by_agent)}
              detail={`${data.moved_by_agent} moved · ${data.cancelled_by_agent} cancelled`}
            />
            <StatTile
              label="Handed to staff"
              icon={<HeadsetIcon />}
              value={formatPercent(data.handoff_rate)}
              detail={`${data.handed_off_calls} of ${data.calls} calls`}
            />
            <StatTile
              label="Typical reply time"
              icon={<ClockIcon />}
              value={formatMs(data.voice_latency.total.median_ms)}
              detail={
                data.voice_latency.total.count > 0
                  ? `95% within ${formatMs(data.voice_latency.total.p95_ms)} · ${data.voice_latency.total.count} spoken replies`
                  : "No spoken calls yet"
              }
            />
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
            <Card
              title="Calls per day"
              description="Bookings and handoffs on the same days, for comparison."
              className="lg:col-span-2"
            >
              {data.calls === 0 ? (
                <Empty>No calls in this period.</Empty>
              ) : (
                <DailyActivityChart days={data.by_day} />
              )}
            </Card>
            <Card title="Why calls went to staff" description="Share of the calls handed to a person.">
              {Object.keys(data.handoffs_by_reason).length === 0 ? (
                <Empty>No calls were handed to staff.</Empty>
              ) : (
                <HandoffReasonsChart reasons={data.handoffs_by_reason} />
              )}
            </Card>
          </div>
        </div>
      )}
    </>
  );
}
