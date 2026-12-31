import { useEffect, useState } from "react";
import type { SubmitEvent } from "react";
import { Link, NavLink, Navigate, Route, Routes } from "react-router";

import {
  useAddTimeOff,
  useBookings,
  useCreateService,
  useCreateStaff,
  useDeleteTimeOff,
  useHours,
  useServices,
  useSetHours,
  useSetStaffServices,
  useStaff,
  useTimeOff,
  useUpdateService,
  useUpdateStaff,
  useUpdateTenant,
} from "../api/queries";
import type { Me, Service, Shift, Staff, TimeOff } from "../api/types";
import { canManage, useSignedIn } from "../auth/session";
import {
  Badge,
  Button,
  Card,
  Dialog,
  Empty,
  ErrorNotice,
  Field,
  Loading,
  PageHeader,
  Select,
  TextInput,
} from "../components/ui";
import { nextShift, shiftProblems } from "../lib/hours";
import { leaveLabel } from "../lib/leave";
import { WEEKDAYS, addDays, clinicDay, clinicTime, formatDateTime, today } from "../lib/time";

// --- Clinic --------------------------------------------------------------------------

function timeZones(): string[] {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    return [];
  }
}

function ClinicSettings({ me }: { me: Me }) {
  const isOwner = me.role === "owner";
  const [name, setName] = useState(me.tenant.name);
  const [zone, setZone] = useState(me.tenant.timezone);
  const update = useUpdateTenant();
  const zones = timeZones();
  const changed = name.trim() !== me.tenant.name || zone !== me.tenant.timezone;

  function submit(event: SubmitEvent) {
    event.preventDefault();
    update.mutate({ name: name.trim(), timezone: zone });
  }

  return (
    <Card
      title="Clinic"
      description={isOwner ? undefined : "Only the owner can change these."}
    >
      <form onSubmit={submit} className="max-w-md space-y-4">
        <Field label="Name">
          {(id) => (
            <TextInput
              id={id}
              value={name}
              required
              maxLength={200}
              disabled={!isOwner}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          )}
        </Field>
        <Field
          label="Time zone"
          hint="Bookings, hours and reports all use this clock, wherever you are."
        >
          {(id) => (
            <Select
              id={id}
              value={zone}
              disabled={!isOwner}
              onChange={(event) => {
                setZone(event.target.value);
              }}
            >
              {!zones.includes(zone) && <option value={zone}>{zone}</option>}
              {zones.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </Select>
          )}
        </Field>
        {update.isError && <ErrorNotice error={update.error} />}
        {update.isSuccess && !changed && (
          <p role="status" className="text-sm text-good">
            Saved.
          </p>
        )}
        {isOwner && (
          <Button type="submit" variant="primary" disabled={!changed || update.isPending}>
            Save
          </Button>
        )}
      </form>
    </Card>
  );
}

// --- Services ------------------------------------------------------------------------

function ServiceDialog({ service, onClose }: { service: Service | null; onClose: () => void }) {
  const [name, setName] = useState(service?.name ?? "");
  const [minutes, setMinutes] = useState(String(service?.duration_minutes ?? 30));
  const create = useCreateService();
  const update = useUpdateService();
  const saving = create.isPending || update.isPending;
  const error = create.error ?? update.error;

  function submit(event: SubmitEvent) {
    event.preventDefault();
    const body = { name: name.trim(), duration_minutes: Number(minutes) };
    if (service === null) create.mutate(body, { onSuccess: onClose });
    else update.mutate({ id: service.id, changes: body }, { onSuccess: onClose });
  }

  return (
    <Dialog title={service === null ? "New service" : "Edit service"} onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        <Field label="Name">
          {(id) => (
            <TextInput
              id={id}
              value={name}
              required
              maxLength={200}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          )}
        </Field>
        <Field label="Length in minutes" hint="Bookings are made in 15-minute steps.">
          {(id) => (
            <TextInput
              id={id}
              type="number"
              min={1}
              max={720}
              required
              value={minutes}
              onChange={(event) => {
                setMinutes(event.target.value);
              }}
            />
          )}
        </Field>
        {error !== null && <ErrorNotice error={error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Close</Button>
          <Button type="submit" variant="primary" disabled={saving}>
            Save
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function ServicesSettings({ me }: { me: Me }) {
  const isOwner = me.role === "owner";
  const services = useServices();
  const update = useUpdateService();
  const [editing, setEditing] = useState<Service | "new" | null>(null);

  return (
    <Card
      title="Services"
      description="What callers can book, and how long each takes."
      actions={
        isOwner && (
          <Button
            variant="primary"
            onClick={() => {
              setEditing("new");
            }}
          >
            Add service
          </Button>
        )
      }
    >
      {services.isError && <ErrorNotice error={services.error} />}
      {services.isPending && <Loading />}
      {update.isError && <ErrorNotice error={update.error} />}
      {services.data?.length === 0 && <Empty>No services yet.</Empty>}
      <ul aria-label="Services" className="divide-y divide-line">
        {services.data?.map((service) => (
          <li key={service.id} className="flex flex-wrap items-center gap-3 py-2.5 text-sm">
            <span className="flex-1 font-medium">{service.name}</span>
            <span className="tabular text-ink-2">{service.duration_minutes} min</span>
            {!service.is_active && <Badge>Not offered</Badge>}
            {isOwner && (
              <div className="flex gap-1">
                <Button
                  variant="ghost"
                  onClick={() => {
                    setEditing(service);
                  }}
                >
                  Edit
                </Button>
                <Button
                  variant="ghost"
                  onClick={() => {
                    update.mutate({ id: service.id, changes: { is_active: !service.is_active } });
                  }}
                >
                  {service.is_active ? "Stop offering" : "Offer again"}
                </Button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {editing !== null && (
        <ServiceDialog
          service={editing === "new" ? null : editing}
          onClose={() => {
            setEditing(null);
          }}
        />
      )}
    </Card>
  );
}

// --- Staff ---------------------------------------------------------------------------

function StaffDialog({
  member,
  services,
  onClose,
}: {
  member: Staff | null;
  services: Service[];
  onClose: () => void;
}) {
  const [name, setName] = useState(member?.display_name ?? "");
  const [offered, setOffered] = useState<Set<string>>(new Set(member?.service_ids ?? []));
  const create = useCreateStaff();
  const update = useUpdateStaff();
  const assign = useSetStaffServices();
  const saving = create.isPending || update.isPending || assign.isPending;
  const error = create.error ?? update.error ?? assign.error;

  async function save(event: SubmitEvent) {
    event.preventDefault();
    const id =
      member === null
        ? (await create.mutateAsync(name.trim())).id
        : (await update.mutateAsync({ id: member.id, changes: { display_name: name.trim() } })).id;
    await assign.mutateAsync({ id, serviceIds: [...offered] });
    onClose();
  }

  return (
    <Dialog title={member === null ? "Add staff member" : "Edit staff member"} onClose={onClose}>
      <form
        onSubmit={(event) => {
          save(event).catch(() => undefined); // shown from the mutation's error
        }}
        className="space-y-4"
      >
        <Field label="Name callers hear" hint="For example: Dr. Rao">
          {(id) => (
            <TextInput
              id={id}
              value={name}
              required
              maxLength={200}
              onChange={(event) => {
                setName(event.target.value);
              }}
            />
          )}
        </Field>
        <fieldset>
          <legend className="mb-1 text-sm font-medium">Services they offer</legend>
          {services.map((service) => (
            <label key={service.id} className="flex items-center gap-2 py-0.5 text-sm">
              <input
                type="checkbox"
                checked={offered.has(service.id)}
                onChange={(event) => {
                  const next = new Set(offered);
                  if (event.target.checked) next.add(service.id);
                  else next.delete(service.id);
                  setOffered(next);
                }}
              />
              {service.name}
            </label>
          ))}
        </fieldset>
        {error !== null && <ErrorNotice error={error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Close</Button>
          <Button type="submit" variant="primary" disabled={saving}>
            Save
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function StaffSettings({ me }: { me: Me }) {
  const isOwner = me.role === "owner";
  const staff = useStaff();
  const services = useServices();
  const update = useUpdateStaff();
  const [editing, setEditing] = useState<Staff | "new" | null>(null);
  const serviceName = (id: string) => services.data?.find((service) => service.id === id)?.name;

  return (
    <Card
      title="Staff"
      description="Who callers can be booked with."
      actions={
        isOwner && (
          <Button
            variant="primary"
            onClick={() => {
              setEditing("new");
            }}
          >
            Add staff member
          </Button>
        )
      }
    >
      {staff.isError && <ErrorNotice error={staff.error} />}
      {staff.isPending && <Loading />}
      {update.isError && <ErrorNotice error={update.error} />}
      <ul aria-label="Staff" className="divide-y divide-line">
        {staff.data?.map((member) => (
          <li key={member.id} className="flex flex-wrap items-center gap-3 py-2.5 text-sm">
            <div className="min-w-0 flex-1">
              <p className="font-medium">{member.display_name}</p>
              <p className="truncate text-ink-2">
                {member.service_ids.map(serviceName).filter(Boolean).join(", ") ||
                  "No services yet"}
              </p>
            </div>
            {!member.is_active && <Badge>Inactive</Badge>}
            {isOwner && (
              <div className="flex gap-1">
                <Button
                  variant="ghost"
                  onClick={() => {
                    setEditing(member);
                  }}
                >
                  Edit
                </Button>
                <Button
                  variant="ghost"
                  onClick={() => {
                    update.mutate({ id: member.id, changes: { is_active: !member.is_active } });
                  }}
                >
                  {member.is_active ? "Deactivate" : "Reactivate"}
                </Button>
              </div>
            )}
          </li>
        ))}
      </ul>
      {editing !== null && (
        <StaffDialog
          member={editing === "new" ? null : editing}
          services={services.data ?? []}
          onClose={() => {
            setEditing(null);
          }}
        />
      )}
    </Card>
  );
}

// --- Hours ---------------------------------------------------------------------------

const short = (time: string) => time.slice(0, 5);

function WeeklyHoursEditor({
  staffId,
  editable,
  onUnsavedChange,
}: {
  staffId: string;
  editable: boolean;
  /** Told whenever there start or stop being changes that aren't saved yet. */
  onUnsavedChange?: (unsaved: boolean) => void;
}) {
  const hours = useHours(staffId);
  const save = useSetHours();
  const [draft, setDraft] = useState<Shift[] | null>(null);
  const [saved, setSaved] = useState(false);
  const shifts = draft ?? hours.data?.shifts ?? [];
  const problems = draft === null ? [] : shiftProblems(draft);

  if (hours.isPending) return <Loading />;
  if (hours.isError) return <ErrorNotice error={hours.error} retry={() => void hours.refetch()} />;

  function change(next: Shift[]) {
    setDraft(next);
    setSaved(false);
    save.reset();
    onUnsavedChange?.(true);
  }

  function discard() {
    setDraft(null);
    save.reset();
    onUnsavedChange?.(false);
  }

  return (
    <div className="space-y-3">
      <ul aria-label="Weekly hours" className="divide-y divide-line">
        {WEEKDAYS.map((weekdayName, index) => {
          const weekday = index + 1;
          const today_ = shifts
            .map((shift, position) => ({ shift, position }))
            .filter(({ shift }) => shift.weekday === weekday);
          return (
            <li key={weekday} className="flex flex-wrap items-center gap-3 py-2 text-sm">
              <span className="w-28 font-medium">{weekdayName}</span>
              <div className="flex flex-1 flex-wrap items-center gap-2">
                {today_.length === 0 && <span className="text-ink-2">Closed</span>}
                {today_.map(({ shift, position }) =>
                  editable ? (
                    <span key={position} className="flex items-center gap-1">
                      <input
                        type="time"
                        aria-label={`${weekdayName} start`}
                        value={short(shift.start_time)}
                        step={900}
                        className="rounded-md border border-line bg-surface px-1.5 py-1"
                        onChange={(event) => {
                          change(
                            shifts.map((item, i) =>
                              i === position ? { ...item, start_time: event.target.value } : item,
                            ),
                          );
                        }}
                      />
                      –
                      <input
                        type="time"
                        aria-label={`${weekdayName} end`}
                        value={short(shift.end_time)}
                        step={900}
                        className="rounded-md border border-line bg-surface px-1.5 py-1"
                        onChange={(event) => {
                          change(
                            shifts.map((item, i) =>
                              i === position ? { ...item, end_time: event.target.value } : item,
                            ),
                          );
                        }}
                      />
                      <Button
                        variant="ghost"
                        aria-label={`Remove ${weekdayName} shift`}
                        onClick={() => {
                          change(shifts.filter((_, i) => i !== position));
                        }}
                      >
                        ✕
                      </Button>
                    </span>
                  ) : (
                    <span key={position} className="tabular">
                      {short(shift.start_time)} – {short(shift.end_time)}
                    </span>
                  ),
                )}
              </div>
              {editable && (
                <Button
                  variant="ghost"
                  onClick={() => {
                    change([...shifts, nextShift(shifts, weekday)]);
                  }}
                >
                  Add shift
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      {problems.length > 0 && (
        <div role="alert" className="rounded-lg bg-bad-soft px-3 py-2 text-sm text-bad">
          <p className="font-medium">Fix these before saving:</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {problems.map((problem) => (
              <li key={problem}>{problem}</li>
            ))}
          </ul>
        </div>
      )}
      {save.isError && <ErrorNotice error={save.error} />}
      {editable && (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="primary"
            disabled={draft === null || problems.length > 0 || save.isPending}
            onClick={() => {
              save.mutate(
                { staffId, shifts },
                {
                  onSuccess: () => {
                    setDraft(null);
                    setSaved(true);
                    onUnsavedChange?.(false);
                  },
                },
              );
            }}
          >
            {save.isPending ? "Saving…" : "Save hours"}
          </Button>
          {draft !== null && <Button onClick={discard}>Undo changes</Button>}
          {draft !== null && problems.length === 0 && (
            <span className="text-sm text-ink-2">Unsaved changes</span>
          )}
          {saved && (
            <span role="status" className="text-sm text-good">
              Saved.
            </span>
          )}
        </div>
      )}
    </div>
  );
}

/** Appointments already booked inside a leave: someone has to move or cancel them. */
function BookedDuringLeave({ item, zone }: { item: TimeOff; zone: string }) {
  // When the page opened: what has already happened needs no moving.
  const [now] = useState(Date.now);
  const from = Math.max(now, Date.parse(item.start));
  // The bookings list takes at most 62 days at a time.
  const to = Math.min(Date.parse(item.end), from + 62 * 24 * 60 * 60 * 1000);
  const services = useServices();
  const bookings = useBookings({
    start: new Date(from).toISOString(),
    end: new Date(Math.max(to, from + 1)).toISOString(),
    staffId: item.staff_id,
    status: "confirmed",
  });
  const found = to > from ? (bookings.data ?? []) : [];
  if (found.length === 0) return null;
  const serviceName = (id: string) => services.data?.find((service) => service.id === id)?.name;
  return (
    <div role="alert" className="mt-2 rounded-lg bg-warn-soft px-3 py-2 text-sm text-warn">
      <p className="font-medium">
        {found.length === 1
          ? "1 appointment is booked during this leave. Move or cancel it:"
          : `${String(found.length)} appointments are booked during this leave. Move or cancel them:`}
      </p>
      <ul className="mt-1 space-y-0.5">
        {found.map((booking) => (
          <li key={booking.id}>
            <Link
              className="underline underline-offset-2 hover:no-underline"
              to={`/bookings?day=${clinicDay(booking.start, zone)}&staff=${booking.staff_id}`}
            >
              {formatDateTime(booking.start, zone)}
            </Link>
            {` · ${booking.customer_name ?? booking.customer_phone}`}
            {` · ${serviceName(booking.service_id) ?? "Appointment"}`}
          </li>
        ))}
      </ul>
    </div>
  );
}

function TimeOffEditor({ staffId, zone }: { staffId: string; zone: string }) {
  const timeOff = useTimeOff(staffId);
  const add = useAddTimeOff();
  const remove = useDeleteTimeOff();
  const [wholeDays, setWholeDays] = useState(true);
  const [startDay, setStartDay] = useState(today(zone));
  const [startTime, setStartTime] = useState("09:00");
  const [endDay, setEndDay] = useState(today(zone));
  const [endTime, setEndTime] = useState("17:00");
  const [reason, setReason] = useState("");
  const [problem, setProblem] = useState<string | null>(null);

  function submit(event: SubmitEvent) {
    event.preventDefault();
    // Whole days run from the first day's midnight to the midnight after the last day, so
    // no shift on those days, however late it ends, is left bookable.
    const start = clinicTime(startDay, wholeDays ? "00:00" : startTime, zone);
    const end = wholeDays
      ? clinicTime(addDays(endDay, 1), "00:00", zone)
      : clinicTime(endDay, endTime, zone);
    if (end <= start) {
      setProblem(
        wholeDays
          ? "The last day can't be before the first day."
          : "The end has to be after the start.",
      );
      return;
    }
    setProblem(null);
    add.mutate(
      {
        staffId,
        start: start.toISOString(),
        end: end.toISOString(),
        reason: reason.trim() === "" ? null : reason.trim(),
      },
      {
        onSuccess: () => {
          setReason("");
        },
      },
    );
  }

  return (
    <div className="space-y-4">
      {timeOff.isError && <ErrorNotice error={timeOff.error} />}
      {timeOff.data?.length === 0 && <p className="text-sm text-ink-2">No time off booked.</p>}
      <ul aria-label="Time off" className="divide-y divide-line">
        {timeOff.data?.map((item) => (
          <li key={item.id} className="py-2 text-sm">
            <div className="flex flex-wrap items-center gap-3">
              <span className="flex-1">
                {leaveLabel(item, zone)}
                {item.reason !== null && <span className="text-ink-2"> · {item.reason}</span>}
              </span>
              <Button
                variant="ghost"
                disabled={remove.isPending}
                onClick={() => {
                  remove.mutate({ staffId, timeOffId: item.id });
                }}
              >
                Remove
              </Button>
            </div>
            <BookedDuringLeave item={item} zone={zone} />
          </li>
        ))}
      </ul>
      <form onSubmit={submit} className="space-y-3">
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={wholeDays}
            className="size-4 accent-[var(--accent)]"
            onChange={(event) => {
              setWholeDays(event.target.checked);
              setProblem(null);
            }}
          />
          Whole days
        </label>
        <div className={`grid grid-cols-2 gap-3 ${wholeDays ? "sm:grid-cols-3" : "sm:grid-cols-4"}`}>
          <Field label={wholeDays ? "First day" : "From"}>
            {(id) => (
              <TextInput
                id={id}
                type="date"
                required
                value={startDay}
                onChange={(event) => {
                  setStartDay(event.target.value);
                  if (event.target.value > endDay) setEndDay(event.target.value);
                  setProblem(null);
                }}
              />
            )}
          </Field>
          {!wholeDays && (
            <Field label="at">
              {(id) => (
                <TextInput
                  id={id}
                  type="time"
                  required
                  value={startTime}
                  onChange={(event) => {
                    setStartTime(event.target.value);
                    setProblem(null);
                  }}
                />
              )}
            </Field>
          )}
          <Field label={wholeDays ? "Last day" : "Until"}>
            {(id) => (
              <TextInput
                id={id}
                type="date"
                required
                min={wholeDays ? startDay : undefined}
                value={endDay}
                onChange={(event) => {
                  setEndDay(event.target.value);
                  setProblem(null);
                }}
              />
            )}
          </Field>
          {!wholeDays && (
            <Field label="at">
              {(id) => (
                <TextInput
                  id={id}
                  type="time"
                  required
                  value={endTime}
                  onChange={(event) => {
                    setEndTime(event.target.value);
                    setProblem(null);
                  }}
                />
              )}
            </Field>
          )}
          <div className={`col-span-2 ${wholeDays ? "sm:col-span-1" : "sm:col-span-3"}`}>
            <Field label="Reason (optional)" hint="Only staff see this, never callers.">
              {(id) => (
                <TextInput
                  id={id}
                  value={reason}
                  maxLength={500}
                  onChange={(event) => {
                    setReason(event.target.value);
                  }}
                />
              )}
            </Field>
          </div>
          <div className={`col-span-2 flex items-end ${wholeDays ? "sm:col-span-3" : "sm:col-span-1"}`}>
            <Button type="submit" variant="primary" className="w-full sm:w-auto" disabled={add.isPending}>
              Add time off
            </Button>
          </div>
        </div>
      </form>
      {problem !== null && (
        <p role="alert" className="text-sm text-bad">
          {problem}
        </p>
      )}
      {add.isError && <ErrorNotice error={add.error} />}
      {remove.isError && <ErrorNotice error={remove.error} />}
    </div>
  );
}

function HoursSettings({ me }: { me: Me }) {
  const manages = canManage(me.role);
  const staff = useStaff();
  const [chosen, setChosen] = useState<string | null>(null);
  const [unsaved, setUnsaved] = useState(false);
  const staffId = manages ? (chosen ?? staff.data?.[0]?.id) : (me.staff_id ?? undefined);

  // Closing or reloading the tab with unsaved hours asks first.
  useEffect(() => {
    if (!unsaved) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
    };
    window.addEventListener("beforeunload", warn);
    return () => {
      window.removeEventListener("beforeunload", warn);
    };
  }, [unsaved]);

  if (staffId === undefined) {
    return staff.isPending ? <Loading /> : <Empty>Add a staff member first.</Empty>;
  }

  return (
    <div className="space-y-4">
      {manages && (
        <div className="w-60">
          <Select
            aria-label="Staff member"
            value={staffId}
            onChange={(event) => {
              const name = staff.data?.find((member) => member.id === staffId)?.display_name;
              if (
                unsaved &&
                !window.confirm(
                  `The hours for ${name ?? "this staff member"} aren't saved. Switch anyway and lose those changes?`,
                )
              ) {
                return;
              }
              setUnsaved(false);
              setChosen(event.target.value);
            }}
          >
            {staff.data?.map((member) => (
              <option key={member.id} value={member.id}>
                {member.display_name}
              </option>
            ))}
          </Select>
        </div>
      )}
      <Card
        title="Weekly hours"
        description={`In ${me.tenant.timezone} time. The receptionist only offers times inside these.`}
      >
        <WeeklyHoursEditor
          key={staffId}
          staffId={staffId}
          editable={manages}
          onUnsavedChange={setUnsaved}
        />
      </Card>
      {manages && (
        <Card title="Time off" description="Holidays and leave. No bookings are offered then.">
          <TimeOffEditor key={staffId} staffId={staffId} zone={me.tenant.timezone} />
        </Card>
      )}
    </div>
  );
}

// --- The page ------------------------------------------------------------------------

// Absolute: inside a splat route, a relative link is resolved against the whole URL.
const TABS = [
  { to: "/settings/clinic", label: "Clinic" },
  { to: "/settings/services", label: "Services" },
  { to: "/settings/staff", label: "Staff" },
  { to: "/settings/hours", label: "Hours" },
];

export function SettingsPage() {
  const me = useSignedIn();
  const manages = canManage(me.role);

  if (!manages) {
    return (
      <>
        <PageHeader title="My hours" description="Ask an owner or manager to change these." />
        <HoursSettings me={me} />
      </>
    );
  }

  return (
    <>
      <PageHeader title="Settings" />
      <nav aria-label="Settings" className="mb-4 flex flex-wrap gap-1 border-b border-line">
        {TABS.map((tab) => (
          <NavLink
            key={tab.to}
            to={tab.to}
            className={({ isActive }) =>
              `-mb-px border-b-2 px-3 py-2 text-sm ${
                isActive ? "border-accent font-medium text-ink" : "border-transparent text-ink-2 hover:text-ink"
              }`
            }
          >
            {tab.label}
          </NavLink>
        ))}
      </nav>
      <Routes>
        <Route index element={<Navigate to="/settings/clinic" replace />} />
        <Route path="clinic" element={<ClinicSettings me={me} />} />
        <Route path="services" element={<ServicesSettings me={me} />} />
        <Route path="staff" element={<StaffSettings me={me} />} />
        <Route path="hours" element={<HoursSettings me={me} />} />
        <Route path="*" element={<Navigate to="/settings/clinic" replace />} />
      </Routes>
    </>
  );
}
