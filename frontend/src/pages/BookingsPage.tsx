import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router";

import {
  useBookings,
  useChangeRequests,
  useServices,
  useStaff,
  useTimeOffBetween,
} from "../api/queries";
import type { Booking, BookingStatus, TimeOff } from "../api/types";
import { canManage, useSignedIn } from "../auth/session";
import {
  CancelDialog,
  MoveDialog,
  NewBookingDialog,
  RequestChangeDialog,
} from "../components/BookingDialogs";
import { ChevronLeftIcon, ChevronRightIcon, PlusIcon } from "../components/icons";
import {
  Avatar,
  Badge,
  Button,
  Card,
  Empty,
  ErrorNotice,
  Loading,
  PageHeader,
  Segmented,
  Select,
  TextInput,
} from "../components/ui";
import { awayOn } from "../lib/leave";
import type { AwayOnDay } from "../lib/leave";
import { addDays, clinicDay, dayWindow, formatDay, formatTime, isoWeekday, today } from "../lib/time";

type StatusFilter = "confirmed" | "cancelled" | "all";

const STATUS_OPTIONS: { value: StatusFilter; label: string }[] = [
  { value: "confirmed", label: "Booked" },
  { value: "cancelled", label: "Cancelled" },
  { value: "all", label: "All" },
];

type View = "day" | "week";

const VIEW_OPTIONS: { value: View; label: string }[] = [
  { value: "day", label: "Day" },
  { value: "week", label: "Week" },
];

type Open =
  | { kind: "new" }
  | { kind: "move" | "cancel" | "ask"; booking: Booking }
  | null;

const DAY = /^\d{4}-\d{2}-\d{2}$/;

export function BookingsPage() {
  const me = useSignedIn();
  const zone = me.tenant.timezone;
  const manages = canManage(me.role);
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState<Open>(null);
  // When the page opened: bookings that have started by then can no longer be changed.
  const [now] = useState(Date.now);

  const requestedDay = params.get("day") ?? "";
  const day = DAY.test(requestedDay) ? requestedDay : today(zone);
  const staffFilter = manages ? (params.get("staff") ?? "") : (me.staff_id ?? "");
  const view: View = params.get("view") === "week" ? "week" : "day";
  const weekStart = addDays(day, 1 - isoWeekday(day));
  const step = view === "week" ? 7 : 1;
  const statusParam = params.get("status");
  const status: StatusFilter =
    statusParam === "cancelled" || statusParam === "all" ? statusParam : "confirmed";

  function update(changes: Record<string, string | null>) {
    const next = new URLSearchParams(params);
    for (const [key, value] of Object.entries(changes)) {
      if (value === null || value === "") next.delete(key);
      else next.set(key, value);
    }
    setParams(next, { replace: true });
  }

  const window_ = useMemo(
    () => (view === "week" ? dayWindow(weekStart, zone, 7) : dayWindow(day, zone)),
    [view, weekStart, day, zone],
  );
  const bookings = useBookings({
    ...window_,
    staffId: staffFilter === "" ? undefined : staffFilter,
    status: status === "all" ? undefined : (status satisfies BookingStatus),
  });
  const leave = useTimeOffBetween(window_, staffFilter === "" ? undefined : staffFilter);
  const staff = useStaff();
  const services = useServices();
  const pending = useChangeRequests("pending");
  const asked = new Set((pending.data ?? []).map((request) => request.booking_id));

  const staffList = staff.data ?? [];
  const serviceList = services.data ?? [];
  const serviceName = (id: string) => serviceList.find((service) => service.id === id)?.name ?? "";
  const staffName = (id: string) =>
    staffList.find((member) => member.id === id)?.display_name ?? "";
  const isToday = view === "week" ? weekStart === addDays(today(zone), 1 - isoWeekday(today(zone))) : day === today(zone);
  const staffIndex = (id: string) => staffList.findIndex((member) => member.id === id);
  const count = bookings.data?.length ?? 0;

  const context = (booking: Booking) => ({
    booking,
    zone,
    services: serviceList,
    staff: staffList,
    initialDay: clinicDay(booking.start, zone),
    onClose: () => {
      setOpen(null);
    },
  });

  return (
    <>
      <PageHeader
        title={manages ? "Bookings" : "My schedule"}
        description={`Times are ${zone} time.`}
        actions={
          manages && (
            <Button
              variant="primary"
              onClick={() => {
                setOpen({ kind: "new" });
              }}
              disabled={serviceList.length === 0}
            >
              <PlusIcon width={16} height={16} />
              New booking
            </Button>
          )
        }
      />

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <div className="flex items-center gap-1">
          <Button
            variant="ghost"
            aria-label={view === "week" ? "Previous week" : "Previous day"}
            onClick={() => {
              update({ day: addDays(day, -step) });
            }}
          >
            <ChevronLeftIcon />
          </Button>
          <TextInput
            type="date"
            aria-label="Day"
            value={day}
            onChange={(event) => {
              if (event.target.value !== "") update({ day: event.target.value });
            }}
          />
          <Button
            variant="ghost"
            aria-label={view === "week" ? "Next week" : "Next day"}
            onClick={() => {
              update({ day: addDays(day, step) });
            }}
          >
            <ChevronRightIcon />
          </Button>
          {!isToday && (
            <Button
              variant="ghost"
              onClick={() => {
                update({ day: null });
              }}
            >
              Today
            </Button>
          )}
        </div>
        {manages && (
          <div className="w-48">
            <Select
              aria-label="Staff member"
              value={staffFilter}
              onChange={(event) => {
                update({ staff: event.target.value });
              }}
            >
              <option value="">All staff</option>
              {staffList.map((member) => (
                <option key={member.id} value={member.id}>
                  {member.display_name}
                </option>
              ))}
            </Select>
          </div>
        )}
        <Segmented
          label="View"
          options={VIEW_OPTIONS}
          value={view}
          onChange={(value) => {
            update({ view: value === "day" ? null : value });
          }}
        />
        <Segmented
          label="Status"
          options={STATUS_OPTIONS}
          value={status}
          onChange={(value) => {
            update({ status: value === "confirmed" ? null : value });
          }}
        />
      </div>

      {view === "week" && (
        <WeekView
          first={weekStart}
          zone={zone}
          bookings={bookings.data}
          leave={leave.data ?? []}
          loading={bookings.isPending}
          stale={bookings.isPlaceholderData}
          error={bookings.isError ? bookings.error : null}
          retry={() => void bookings.refetch()}
          serviceName={serviceName}
          staffName={manages ? staffName : null}
          staffIndex={staffIndex}
          onOpenDay={(chosen) => {
            update({ day: chosen, view: null });
          }}
        />
      )}
      {view === "day" && (
      <Card
        title={formatDay(day, { weekday: "long", month: "long", year: "numeric" })}
        actions={
          bookings.data !== undefined && (
            <Badge tone={count > 0 ? "accent" : "neutral"}>
              {count === 1 ? "1 booking" : `${String(count)} bookings`}
            </Badge>
          )
        }
      >
        {bookings.isError && (
          <ErrorNotice error={bookings.error} retry={() => void bookings.refetch()} />
        )}
        <AwayList
          away={awayOn(leave.data ?? [], day, zone)}
          staffName={manages ? staffName : null}
          staffIndex={staffIndex}
        />
        {bookings.isPending && <Loading />}
        {bookings.data?.length === 0 && <Empty>No bookings on this day.</Empty>}
        {bookings.data !== undefined && bookings.data.length > 0 && (
          <ul
            aria-label="Bookings"
            className={`divide-y divide-line ${bookings.isPlaceholderData ? "opacity-60" : ""}`}
          >
            {bookings.data.map((booking) => {
              const upcoming = booking.status === "confirmed" && Date.parse(booking.start) > now;
              return (
                <li key={booking.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 py-3">
                  <div
                    className="tabular w-36 shrink-0 border-l-[3px] pl-3 text-sm font-medium max-sm:w-full"
                    style={{ borderColor: staffColour(staffIndex(booking.staff_id)) }}
                  >
                    {formatTime(booking.start, zone)} – {formatTime(booking.end, zone)}
                  </div>
                  <Avatar name={booking.customer_name} />
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium">
                      {booking.customer_name ?? "No name given"}
                      <span className="ml-2 font-normal text-ink-2">{booking.customer_phone}</span>
                    </p>
                    <p className="truncate text-sm text-ink-2">
                      {serviceName(booking.service_id)}
                      {manages && ` · ${staffName(booking.staff_id)}`}
                      {booking.notes !== null && ` · ${booking.notes}`}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 max-sm:w-full">
                    <VisitsBadge visits={booking.previous_visits} />
                    {booking.status === "cancelled" && <Badge tone="bad">Cancelled</Badge>}
                    {booking.source === "agent" && <Badge tone="accent">By phone agent</Badge>}
                    {asked.has(booking.id) && (
                      <Link to="/requests">
                        <Badge tone="warn">Change requested</Badge>
                      </Link>
                    )}
                  </div>
                  {upcoming && manages && (
                    <div className="flex gap-1">
                      <Button
                        onClick={() => {
                          setOpen({ kind: "move", booking });
                        }}
                      >
                        Move
                      </Button>
                      <Button
                        variant="danger"
                        onClick={() => {
                          setOpen({ kind: "cancel", booking });
                        }}
                      >
                        Cancel
                      </Button>
                    </div>
                  )}
                  {upcoming && !manages && !asked.has(booking.id) && (
                    <Button
                      onClick={() => {
                        setOpen({ kind: "ask", booking });
                      }}
                    >
                      Ask for a change
                    </Button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Card>
      )}

      {open?.kind === "new" && (
        <NewBookingDialog
          zone={zone}
          initialDay={day}
          services={serviceList}
          staff={staffList}
          onClose={() => {
            setOpen(null);
          }}
        />
      )}
      {open?.kind === "move" && <MoveDialog {...context(open.booking)} />}
      {open?.kind === "cancel" && <CancelDialog {...context(open.booking)} />}
      {open?.kind === "ask" && <RequestChangeDialog {...context(open.booking)} />}
    </>
  );
}

/** "Dr. Rao is on leave all day": `staffName` is null on a staff member's own schedule. */
function awayText(entry: AwayOnDay, staffName: ((id: string) => string) | null): string {
  const who = staffName === null ? "You're" : `${staffName(entry.staffId)} is`;
  return entry.allDay ? `${who} on leave all day` : `${who} on leave ${entry.from} – ${entry.to}`;
}

function AwayList({
  away,
  staffName,
  staffIndex,
}: {
  away: AwayOnDay[];
  staffName: ((id: string) => string) | null;
  staffIndex: (id: string) => number;
}) {
  if (away.length === 0) return null;
  return (
    <ul aria-label="On leave" className="mb-3 space-y-1.5">
      {away.map((entry) => (
        <li
          key={entry.item.id}
          className="rounded-lg border-l-[3px] bg-warn-soft px-3 py-1.5 text-sm text-warn"
          style={{ borderColor: staffColour(staffIndex(entry.staffId)) }}
        >
          {awayText(entry, staffName)}
        </li>
      ))}
    </ul>
  );
}

/** Whether the patient had been in before this appointment, told apart by phone number. */
function VisitsBadge({ visits }: { visits: number }) {
  if (visits === 0) return <Badge>New patient</Badge>;
  return <Badge tone="good">{`Returning · ${String(visits)} ${visits === 1 ? "visit" : "visits"}`}</Badge>;
}

/** Each staff member keeps one colour across the day and week views. */
function staffColour(index: number): string {
  return index < 0 ? "var(--line)" : `var(--series-${String((index % 3) + 1)})`;
}

function WeekView({
  first,
  zone,
  bookings,
  leave,
  loading,
  stale,
  error,
  retry,
  serviceName,
  staffName,
  staffIndex,
  onOpenDay,
}: {
  first: string;
  zone: string;
  bookings: Booking[] | undefined;
  leave: TimeOff[];
  loading: boolean;
  stale: boolean;
  error: unknown;
  retry: () => void;
  serviceName: (id: string) => string;
  staffName: ((id: string) => string) | null;
  staffIndex: (id: string) => number;
  onOpenDay: (day: string) => void;
}) {
  const days = Array.from({ length: 7 }, (_, offset) => addDays(first, offset));
  const now = today(zone);
  const byDay = new Map<string, Booking[]>();
  for (const booking of bookings ?? []) {
    const key = clinicDay(booking.start, zone);
    byDay.set(key, [...(byDay.get(key) ?? []), booking]);
  }
  const last = days[6] ?? first;

  return (
    <Card
      title={`${formatDay(first, { weekday: undefined })} – ${formatDay(last, { weekday: undefined, year: "numeric" })}`}
      actions={
        bookings !== undefined && (
          <Badge tone={bookings.length > 0 ? "accent" : "neutral"}>
            {bookings.length === 1 ? "1 booking" : `${String(bookings.length)} bookings`}
          </Badge>
        )
      }
    >
      {error !== null && <ErrorNotice error={error} retry={retry} />}
      {loading && <Loading />}
      {bookings !== undefined && (
        <ol
          aria-label="Week"
          className={`grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-7 ${stale ? "opacity-60" : ""}`}
        >
          {days.map((day) => {
            const list = byDay.get(day) ?? [];
            const isNow = day === now;
            return (
              <li
                key={day}
                aria-label={formatDay(day, { weekday: "long", month: "long" })}
                className={`flex min-h-40 flex-col rounded-lg border p-2 ${
                  isNow ? "border-accent bg-accent-soft/40" : "border-line bg-page"
                }`}
              >
                <button
                  type="button"
                  onClick={() => {
                    onOpenDay(day);
                  }}
                  className="mb-2 flex items-baseline justify-between rounded-md px-1 text-left hover:text-accent"
                >
                  <span>
                    <span className="block text-xs font-medium tracking-wide text-muted uppercase">
                      {formatDay(day, { weekday: "short", month: undefined, day: undefined })}
                    </span>
                    <span className={`text-lg font-semibold ${isNow ? "text-accent" : ""}`}>
                      {formatDay(day, { weekday: undefined, month: undefined })}
                    </span>
                  </span>
                  {list.length > 0 && <span className="text-xs text-muted">{list.length}</span>}
                </button>
                {awayOn(leave, day, zone).map((entry) => (
                  <p
                    key={entry.item.id}
                    className="mb-1.5 rounded-md border-l-[3px] bg-warn-soft px-2 py-1 text-xs text-warn"
                    style={{ borderColor: staffColour(staffIndex(entry.staffId)) }}
                  >
                    {staffName === null ? "You" : staffName(entry.staffId)}
                    {entry.allDay ? " · on leave" : ` · on leave ${entry.from} – ${entry.to}`}
                  </p>
                ))}
                <ul className="flex flex-col gap-1.5">
                  {list.map((booking) => (
                    <li
                      key={booking.id}
                      className={`rounded-md border-l-[3px] bg-surface px-2 py-1.5 text-xs shadow-card ${
                        booking.status === "cancelled" ? "line-through opacity-60" : ""
                      }`}
                      style={{ borderColor: staffColour(staffIndex(booking.staff_id)) }}
                    >
                      <span className="tabular block font-semibold">
                        {formatTime(booking.start, zone)}
                      </span>
                      <span className="block truncate">{booking.customer_name ?? "No name given"}</span>
                      <span className="block truncate text-muted">
                        {serviceName(booking.service_id)}
                        {staffName !== null && ` · ${staffName(booking.staff_id)}`}
                      </span>
                    </li>
                  ))}
                </ul>
                {list.length === 0 && <p className="mt-auto px-1 text-xs text-muted">Free</p>}
              </li>
            );
          })}
        </ol>
      )}
    </Card>
  );
}
