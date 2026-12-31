/**
 * The overview's charts. Specs follow the dataviz method: 2px lines, 8px dots with a 2px
 * surface ring, bars no thicker than 24px with a 4px rounded data end, no grid lines, one
 * axis, text in ink colours (never the series colour), a legend for 2+ series, and a table
 * view so no value depends on hovering or on telling colours apart.
 *
 * Colour follows what is counted, on every chart: calls are series 1, bookings series 2,
 * handoffs series 3.
 */
import { useState } from "react";
import type { ReactNode } from "react";
import {
  Bar,
  BarChart,
  LabelList,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { TooltipContentProps } from "recharts";

import type { Summary } from "../api/types";
import { formatCount, formatPercent, handoffReason } from "../lib/format";
import { formatDay } from "../lib/time";
import { Button, Card, Empty, Segmented } from "./ui";

const CALLS_COLOR = "var(--series-1)";
const BOOKED_COLOR = "var(--series-2)";
const HANDED_OFF_COLOR = "var(--series-3)";

const SERIES = [
  { key: "calls", label: "Calls", color: CALLS_COLOR },
  { key: "booked", label: "Booked by the agent", color: BOOKED_COLOR },
  { key: "handed_off", label: "Handed to staff", color: HANDED_OFF_COLOR },
] as const;

type SeriesKey = (typeof SERIES)[number]["key"];

const AXIS_TICK = { fill: "var(--muted)", fontSize: 12 };

const TOOLTIP_BOX =
  "rounded-md border border-line bg-surface px-3 py-2 text-sm whitespace-nowrap shadow-md";

/**
 * A card holding one chart, with "Show as table" in its corner. With `empty`, the card says
 * that instead and has nothing to switch.
 */
export function ChartCard({
  title,
  what,
  className,
  empty,
  children,
}: {
  title: string;
  /** Finishes the button's name for screen readers: "Show as table, calls per day". */
  what: string;
  className?: string;
  empty?: string;
  children: (asTable: boolean) => ReactNode;
}) {
  const [asTable, setAsTable] = useState(false);
  return (
    <Card
      title={title}
      className={className}
      actions={
        empty === undefined ? (
          <Button
            variant="ghost"
            className="-my-1.5 -mr-2"
            aria-label={`${asTable ? "Show chart" : "Show as table"}, ${what}`}
            onClick={() => {
              setAsTable(!asTable);
            }}
          >
            {asTable ? "Show chart" : "Show as table"}
          </Button>
        ) : undefined
      }
    >
      {empty === undefined ? children(asTable) : <Empty>{empty}</Empty>}
    </Card>
  );
}

function LineKey({ color }: { color: string }) {
  return (
    <span
      aria-hidden
      className="inline-block h-0.5 w-3 rounded"
      style={{ background: color }}
    />
  );
}

function Swatch({ color }: { color: string }) {
  return (
    <span
      aria-hidden
      className="inline-block size-2.5 shrink-0 rounded-full"
      style={{ background: color }}
    />
  );
}

// --- Calls per day -------------------------------------------------------------------

function DailyTooltip({ active, payload, label }: TooltipContentProps) {
  if (!active || payload.length === 0) return null;
  return (
    <div className={TOOLTIP_BOX}>
      <p className="mb-1 text-xs text-ink-2">{formatDay(String(label))}</p>
      {SERIES.map((series) => {
        const entry = payload.find((item) => item.dataKey === series.key);
        return (
          <p key={series.key} className="flex items-center gap-2">
            <LineKey color={series.color} />
            <span className="tabular font-semibold text-ink">
              {String(entry?.value ?? 0)}
            </span>
            <span className="text-ink-2">{series.label}</span>
          </p>
        );
      })}
    </div>
  );
}

/** Calls, bookings and handoffs per clinic day. */
export function DailyActivityChart({
  days,
  asTable,
}: {
  days: Summary["by_day"];
  asTable: boolean;
}) {
  if (asTable) return <DailyTable days={days} />;
  const showDots = days.length <= 14;
  return (
    <div>
      <ul
        aria-label="Legend"
        className="mb-3 flex flex-wrap gap-x-4 gap-y-1 text-sm text-ink-2"
      >
        {SERIES.map((series) => (
          <li key={series.key} className="flex items-center gap-1.5">
            <LineKey color={series.color} />
            {series.label}
          </li>
        ))}
      </ul>
      <div className="h-64" aria-hidden>
        <ResponsiveContainer
          width="100%"
          height="100%"
          initialDimension={{ width: 600, height: 256 }}
        >
          <LineChart
            data={days}
            margin={{ top: 8, right: 16, bottom: 0, left: -16 }}
          >
            <XAxis
              dataKey="day"
              tickFormatter={(day: string) =>
                formatDay(day, { weekday: undefined })
              }
              tick={AXIS_TICK}
              tickLine={false}
              axisLine={{ stroke: "var(--axis)" }}
              minTickGap={24}
            />
            <YAxis
              allowDecimals={false}
              tick={AXIS_TICK}
              tickLine={false}
              axisLine={false}
              width={48}
            />
            <Tooltip
              content={DailyTooltip}
              cursor={{ stroke: "var(--axis)", strokeWidth: 1 }}
              isAnimationActive={false}
            />
            {SERIES.map((series) => (
              <Line
                key={series.key}
                dataKey={series.key satisfies SeriesKey}
                name={series.label}
                type="linear"
                stroke={series.color}
                strokeWidth={2}
                strokeLinecap="round"
                strokeLinejoin="round"
                dot={
                  showDots
                    ? {
                        r: 4,
                        fill: series.color,
                        stroke: "var(--surface)",
                        strokeWidth: 2,
                      }
                    : false
                }
                activeDot={{
                  r: 5,
                  fill: series.color,
                  stroke: "var(--surface)",
                  strokeWidth: 2,
                }}
                isAnimationActive={false}
              />
            ))}
          </LineChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

function DailyTable({ days }: { days: Summary["by_day"] }) {
  return (
    <div className="max-h-72 overflow-y-auto">
      <table className="w-full text-sm">
        <caption className="sr-only">
          Calls, bookings and handoffs per day
        </caption>
        <thead className="sticky top-0 bg-surface text-left text-ink-2">
          <tr>
            <th className="py-1.5 font-medium">Day</th>
            {SERIES.map((series) => (
              <th key={series.key} className="py-1.5 text-right font-medium">
                {series.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="tabular">
          {days.map((day) => (
            <tr key={day.day} className="border-t border-line">
              <td className="py-1.5">{formatDay(day.day)}</td>
              <td className="py-1.5 text-right">{day.calls}</td>
              <td className="py-1.5 text-right">{day.booked}</td>
              <td className="py-1.5 text-right">{day.handed_off}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// --- Why calls went to staff ---------------------------------------------------------

/**
 * Why calls went to a person, as a pie (the clinic asked for one). The five reasons fold into
 * three groups: three slots are the most a pie keeps apart for every pair of neighbours,
 * whichever slices are empty. Each group keeps its colour whatever its rank. Slices are split
 * by a 2px surface gap; the legend gives each name with its count and share, so nothing rests
 * on colour, and the table lists the five reasons one by one.
 */
const REASON_GROUPS = [
  {
    key: "person",
    label: "Caller asked for a person",
    reasons: ["caller_request"],
    color: "var(--series-1)",
  },
  {
    key: "medical",
    label: "Medical or urgent",
    reasons: ["medical", "urgent"],
    color: "var(--series-2)",
  },
  {
    key: "unsure",
    label: "Agent unsure",
    reasons: ["low_confidence", "repeated_misunderstanding"],
    color: "var(--series-3)",
  },
] as const;

interface Slice {
  key: string;
  label: string;
  color: string;
  /** The slice colour, read by the chart from each data row. */
  fill: string;
  count: number;
  share: number;
}

function slicesOf(reasons: Record<string, number>): Slice[] {
  const known = new Set<string>(
    REASON_GROUPS.flatMap((group) => [...group.reasons]),
  );
  const groups = REASON_GROUPS.map((group) => ({
    key: group.key,
    label: group.label,
    color: group.color,
    count: group.reasons.reduce(
      (sum, reason) => sum + (reasons[reason] ?? 0),
      0,
    ),
  }));
  // A reason added later still counts, with the closest group rather than vanishing.
  const other = Object.entries(reasons).reduce(
    (sum, [reason, count]) => (known.has(reason) ? sum : sum + count),
    0,
  );
  const unsure = groups.find((group) => group.key === "unsure");
  if (unsure !== undefined) unsure.count += other;
  const total = groups.reduce((sum, group) => sum + group.count, 0);
  return groups
    .filter((group) => group.count > 0)
    .map((group) => ({
      ...group,
      fill: group.color,
      share: total === 0 ? 0 : group.count / total,
    }));
}

function SliceTooltip({ active, payload }: TooltipContentProps) {
  const slice = payload[0]?.payload as Slice | undefined;
  if (!active || slice === undefined) return null;
  return (
    <div className={TOOLTIP_BOX}>
      <p className="flex items-center gap-2">
        <Swatch color={slice.color} />
        <span className="text-ink-2">{slice.label}</span>
      </p>
      <p className="tabular mt-0.5 font-semibold text-ink">
        {formatCount(slice.count)} · {formatPercent(slice.share)}
      </p>
    </div>
  );
}

export function HandoffReasonsChart({
  reasons,
  asTable,
}: {
  reasons: Record<string, number>;
  asTable: boolean;
}) {
  if (asTable) return <ReasonsTable reasons={reasons} />;
  const slices = slicesOf(reasons);
  const total = slices.reduce((sum, slice) => sum + slice.count, 0);
  return (
    <div className="flex flex-col items-center gap-5">
      <div className="relative size-44" aria-hidden>
        <ResponsiveContainer
          width="100%"
          height="100%"
          initialDimension={{ width: 176, height: 176 }}
        >
          <PieChart>
            <Pie
              data={slices}
              dataKey="count"
              nameKey="label"
              innerRadius="62%"
              outerRadius="100%"
              startAngle={90}
              endAngle={-270}
              stroke="var(--surface)"
              strokeWidth={slices.length > 1 ? 2 : 0}
              isAnimationActive={false}
            />
            <Tooltip content={SliceTooltip} isAnimationActive={false} />
          </PieChart>
        </ResponsiveContainer>
        <div className="pointer-events-none absolute inset-0 grid place-items-center text-center">
          <div>
            <p className="tabular text-3xl font-semibold tracking-tight">
              {formatCount(total)}
            </p>
            <p className="text-xs text-muted">
              {total === 1 ? "handoff" : "handoffs"}
            </p>
          </div>
        </div>
      </div>
      <ul aria-label="Handoffs by reason" className="w-full space-y-1">
        {slices.map((slice) => (
          <li
            key={slice.key}
            className="flex items-center gap-2 rounded px-1 py-1.5 text-sm hover:bg-sunken"
          >
            <Swatch color={slice.color} />
            <span className="min-w-0 flex-1 truncate text-ink-2">
              {slice.label}
            </span>
            <span className="tabular font-semibold">
              {formatCount(slice.count)}
            </span>
            <span className="tabular w-12 text-right text-muted">
              {formatPercent(slice.share)}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function ReasonsTable({ reasons }: { reasons: Record<string, number> }) {
  const rows = Object.entries(reasons)
    .map(([reason, count]) => ({ reason, label: handoffReason(reason), count }))
    .sort((a, b) => b.count - a.count);
  return (
    <table className="w-full text-sm">
      <caption className="sr-only">Handoffs per reason</caption>
      <thead className="text-left text-ink-2">
        <tr>
          <th className="py-1.5 font-medium">Reason</th>
          <th className="py-1.5 text-right font-medium">Calls</th>
        </tr>
      </thead>
      <tbody className="tabular">
        {rows.map((row) => (
          <tr key={row.reason} className="border-t border-line">
            <td className="py-1.5">{row.label}</td>
            <td className="py-1.5 text-right">{formatCount(row.count)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// --- Busiest call times --------------------------------------------------------------

type Hour = Summary["by_hour"][number];

/** The hours shown unless calls came earlier or later: 8 AM until 8 PM. */
const FIRST_HOUR = 8;
const LAST_HOUR = 19;

/** 0 → "12 AM", 9 → "9 AM", 13 → "1 PM". */
function hourLabel(hour: number): string {
  const onTheClock = hour % 12 === 0 ? 12 : hour % 12;
  return `${String(onTheClock)} ${hour < 12 ? "AM" : "PM"}`;
}

/** 11 → "11 AM – 12 PM". */
function hourRange(hour: number): string {
  return `${hourLabel(hour)} – ${hourLabel((hour + 1) % 24)}`;
}

function shownHours(hours: Hour[]): Hour[] {
  const busy = hours.filter((hour) => hour.calls > 0).map((hour) => hour.hour);
  const first = Math.min(FIRST_HOUR, ...busy);
  const last = Math.max(LAST_HOUR, ...busy);
  return hours.filter((hour) => hour.hour >= first && hour.hour <= last);
}

function callsWord(count: number): string {
  return `${formatCount(count)} ${count === 1 ? "call" : "calls"}`;
}

/** The busiest hour in words, or the two busiest when they tie. */
function Busiest({ hours, peak }: { hours: Hour[]; peak: number }) {
  const top = hours.filter((hour) => hour.calls === peak);
  if (top.length > 2) {
    return (
      <p className="mb-3 text-sm text-ink-2">
        At most <span className="font-semibold text-ink">{callsWord(peak)}</span> in
        any one hour
      </p>
    );
  }
  return (
    <p className="mb-3 text-sm text-ink-2">
      Busiest{" "}
      <span className="font-semibold text-ink">
        {top.map((hour) => hourRange(hour.hour)).join(" and ")}
      </span>{" "}
      · {callsWord(peak)}
      {top.length > 1 ? " each" : ""}
    </p>
  );
}

function HourTooltip({ active, payload }: TooltipContentProps) {
  const hour = payload[0]?.payload as Hour | undefined;
  if (!active || hour === undefined) return null;
  return (
    <div className={TOOLTIP_BOX}>
      <p className="mb-0.5 text-xs text-ink-2">{hourRange(hour.hour)}</p>
      <p className="flex items-center gap-2">
        <Swatch color={CALLS_COLOR} />
        <span className="tabular font-semibold text-ink">
          {formatCount(hour.calls)}
        </span>
        <span className="text-ink-2">{hour.calls === 1 ? "call" : "calls"}</span>
      </p>
    </div>
  );
}

/** How many calls started in each hour of the clinic's day: when the phone is busiest. */
export function BusyHoursChart({
  hours,
  asTable,
}: {
  hours: Summary["by_hour"];
  asTable: boolean;
}) {
  const shown = shownHours(hours);
  const peak = Math.max(0, ...shown.map((hour) => hour.calls));
  if (asTable) return <HoursTable hours={shown} />;
  return (
    <div>
      <Busiest hours={shown} peak={peak} />
      <div className="h-56" aria-hidden>
        <ResponsiveContainer
          width="100%"
          height="100%"
          initialDimension={{ width: 600, height: 224 }}
        >
          <BarChart
            data={shown}
            margin={{ top: 20, right: 8, bottom: 0, left: -16 }}
          >
            <XAxis
              dataKey="hour"
              tickFormatter={hourLabel}
              tick={AXIS_TICK}
              tickLine={false}
              axisLine={{ stroke: "var(--axis)" }}
              interval="preserveStartEnd"
              minTickGap={10}
            />
            <YAxis
              allowDecimals={false}
              tick={AXIS_TICK}
              tickLine={false}
              axisLine={false}
              width={48}
            />
            <Tooltip
              content={HourTooltip}
              cursor={{ fill: "var(--sunken)" }}
              isAnimationActive={false}
            />
            <Bar
              dataKey="calls"
              fill={CALLS_COLOR}
              radius={[4, 4, 0, 0]}
              maxBarSize={24}
              isAnimationActive={false}
            >
              {/* Only the busiest hours carry their number; the axis reads the rest. */}
              <LabelList
                dataKey="calls"
                position="top"
                fill="var(--ink)"
                fontSize={12}
                fontWeight={600}
                formatter={(value) =>
                  value === peak && peak > 0 ? String(value) : ""
                }
              />
            </Bar>
          </BarChart>
        </ResponsiveContainer>
      </div>
    </div>
  );
}

function HoursTable({ hours }: { hours: Hour[] }) {
  return (
    <div className="max-h-72 overflow-y-auto">
      <table className="w-full text-sm">
        <caption className="sr-only">Calls by hour of the day</caption>
        <thead className="sticky top-0 bg-surface text-left text-ink-2">
          <tr>
            <th className="py-1.5 font-medium">Hour</th>
            <th className="py-1.5 text-right font-medium">Calls</th>
          </tr>
        </thead>
        <tbody className="tabular">
          {hours.map((hour) => (
            <tr key={hour.hour} className="border-t border-line">
              <td className="py-1.5">{hourRange(hour.hour)}</td>
              <td className="py-1.5 text-right">{formatCount(hour.calls)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// --- What callers booked -------------------------------------------------------------

type Count = Summary["booked_by_service"][number];
type BookedBy = "service" | "staff";

const BOOKED_BY: { value: BookedBy; label: string }[] = [
  { value: "service", label: "Service" },
  { value: "staff", label: "Doctor" },
];

/** Past this many rows, the smallest fold into one "others" row. */
const MOST_ROWS = 6;

interface Row {
  key: string;
  label: string;
  count: number;
}

function rowsOf(counts: Count[]): Row[] {
  const rows = counts.map((count, index) => ({
    key: count.name ?? `unnamed-${String(index)}`,
    label: count.name ?? "Name not recorded",
    count: count.count,
  }));
  if (rows.length <= MOST_ROWS) return rows;
  const tail = rows.slice(MOST_ROWS - 1);
  return [
    ...rows.slice(0, MOST_ROWS - 1),
    {
      key: "others",
      label: `${String(tail.length)} others`,
      count: tail.reduce((sum, row) => sum + row.count, 0),
    },
  ];
}

/**
 * The receptionist's new bookings, ranked: one hue, largest first, each bar from the same
 * edge with its count printed, so it reads like a list. The share shows on hover.
 */
export function BookedCard({
  byService,
  byStaff,
}: {
  byService: Summary["booked_by_service"];
  byStaff: Summary["booked_by_staff"];
}) {
  const [by, setBy] = useState<BookedBy>("service");
  const counts = by === "service" ? byService : byStaff;
  const rows = rowsOf(counts);
  const total = rows.reduce((sum, row) => sum + row.count, 0);
  const most = Math.max(1, ...rows.map((row) => row.count));

  return (
    <Card
      title="What callers booked"
      actions={
        total > 0 ? (
          <Segmented
            label="Show bookings by"
            options={BOOKED_BY}
            value={by}
            onChange={setBy}
          />
        ) : undefined
      }
    >
      {total === 0 ? (
        <Empty>The receptionist booked nothing in this period.</Empty>
      ) : (
        <ul
          aria-label={by === "service" ? "Bookings by service" : "Bookings by doctor"}
          className="space-y-3.5"
        >
          {rows.map((row) => (
            <li key={row.key} className="group">
              <div className="flex items-baseline justify-between gap-3 text-sm">
                <span className="min-w-0 truncate text-ink-2">{row.label}</span>
                <span className="tabular shrink-0">
                  {/* The share, only on hover: the count is the one number the bar carries. */}
                  <span className="hidden text-muted group-hover:inline">
                    {formatPercent(row.count / total)} ·{" "}
                  </span>
                  <span className="font-semibold text-ink">{formatCount(row.count)}</span>
                </span>
              </div>
              <div className="mt-1.5 h-2" aria-hidden>
                <div
                  className="h-full rounded-r transition-[filter] group-hover:brightness-110"
                  style={{
                    width: `${String(Math.max((row.count / most) * 100, 2))}%`,
                    background: BOOKED_COLOR,
                  }}
                />
              </div>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
