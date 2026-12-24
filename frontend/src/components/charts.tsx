/**
 * The overview's charts. Specs follow the dataviz method: 2px lines, 8px dots with a 2px
 * surface ring, bars no thicker than 24px with a 4px rounded data end, no grid lines, one
 * axis, text in ink colours (never the series colour), a legend for 2+ series, and a table
 * view so no value depends on hovering or on telling colours apart.
 */
import { useState } from "react";
import {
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
import { Button } from "./ui";

const SERIES = [
  { key: "calls", label: "Calls", color: "var(--series-1)" },
  { key: "booked", label: "Booked by the agent", color: "var(--series-2)" },
  { key: "handed_off", label: "Handed to staff", color: "var(--series-3)" },
] as const;

type SeriesKey = (typeof SERIES)[number]["key"];

const AXIS_TICK = { fill: "var(--muted)", fontSize: 12 };

function LineKey({ color }: { color: string }) {
  return (
    <span
      aria-hidden
      className="inline-block h-0.5 w-3 rounded"
      style={{ background: color }}
    />
  );
}

function DailyTooltip({ active, payload, label }: TooltipContentProps) {
  if (!active || payload.length === 0) return null;
  return (
    <div className="rounded-md border border-line bg-surface px-3 py-2 text-sm shadow-md">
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
export function DailyActivityChart({ days }: { days: Summary["by_day"] }) {
  const [asTable, setAsTable] = useState(false);
  const showDots = days.length <= 14;

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <ul
          aria-label="Legend"
          className="flex flex-wrap gap-x-4 gap-y-1 text-sm text-ink-2"
        >
          {SERIES.map((series) => (
            <li key={series.key} className="flex items-center gap-1.5">
              <LineKey color={series.color} />
              {series.label}
            </li>
          ))}
        </ul>
        <Button
          variant="ghost"
          aria-label={`${asTable ? "Show chart" : "Show as table"}, calls per day`}
          onClick={() => {
            setAsTable(!asTable);
          }}
        >
          {asTable ? "Show chart" : "Show as table"}
        </Button>
      </div>
      {asTable ? (
        <DailyTable days={days} />
      ) : (
        <div className="h-72" aria-hidden>
          <ResponsiveContainer
            width="100%"
            height="100%"
            initialDimension={{ width: 600, height: 288 }}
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
      )}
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

function Swatch({ color }: { color: string }) {
  return (
    <span
      aria-hidden
      className="inline-block size-2.5 shrink-0 rounded-full"
      style={{ background: color }}
    />
  );
}

function SliceTooltip({ active, payload }: TooltipContentProps) {
  const slice = payload[0]?.payload as Slice | undefined;
  if (!active || slice === undefined) return null;
  return (
    <div className="rounded-md border border-line bg-surface px-3 py-2 text-sm whitespace-nowrap shadow-md">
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
}: {
  reasons: Record<string, number>;
}) {
  const [asTable, setAsTable] = useState(false);
  const slices = slicesOf(reasons);
  const total = slices.reduce((sum, slice) => sum + slice.count, 0);

  return (
    <div>
      <div className="mb-2 flex justify-end">
        <Button
          variant="ghost"
          aria-label={`${asTable ? "Show chart" : "Show as table"}, handoff reasons`}
          onClick={() => {
            setAsTable(!asTable);
          }}
        >
          {asTable ? "Show chart" : "Show as table"}
        </Button>
      </div>
      {asTable ? (
        <ReasonsTable reasons={reasons} />
      ) : (
        <div className="flex flex-col items-center gap-5">
          <div className="relative size-48" aria-hidden>
            <ResponsiveContainer
              width="100%"
              height="100%"
              initialDimension={{ width: 192, height: 192 }}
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
      )}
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
