import { useState } from "react";
import type { SubmitEvent } from "react";
import { NavLink, Navigate, Route, Routes } from "react-router";

import {
  useAddTimeOff,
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
import type { Me, Service, Shift, Staff } from "../api/types";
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
import { WEEKDAYS, clinicTime, formatDateTime, today } from "../lib/time";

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
}: {
  staffId: string;
  editable: boolean;
}) {
  const hours = useHours(staffId);
  const save = useSetHours();
  const [draft, setDraft] = useState<Shift[] | null>(null);
  const shifts = draft ?? hours.data?.shifts ?? [];

  if (hours.isPending) return <Loading />;
  if (hours.isError) return <ErrorNotice error={hours.error} retry={() => void hours.refetch()} />;

  function change(next: Shift[]) {
    setDraft(next);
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
                    change([...shifts, { weekday, start_time: "09:00", end_time: "17:00" }]);
                  }}
                >
                  Add shift
                </Button>
              )}
            </li>
          );
        })}
      </ul>
      {save.isError && <ErrorNotice error={save.error} />}
      {editable && (
        <div className="flex gap-2">
          <Button
            variant="primary"
            disabled={draft === null || save.isPending}
            onClick={() => {
              save.mutate(
                { staffId, shifts },
                {
                  onSuccess: () => {
                    setDraft(null);
                  },
                },
              );
            }}
          >
            Save hours
          </Button>
          {draft !== null && (
            <Button
              onClick={() => {
                setDraft(null);
              }}
            >
              Undo changes
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

function TimeOffEditor({ staffId, zone }: { staffId: string; zone: string }) {
  const timeOff = useTimeOff(staffId);
  const add = useAddTimeOff();
  const remove = useDeleteTimeOff();
  const [startDay, setStartDay] = useState(today(zone));
  const [startTime, setStartTime] = useState("09:00");
  const [endDay, setEndDay] = useState(today(zone));
  const [endTime, setEndTime] = useState("17:00");
  const [reason, setReason] = useState("");

  function submit(event: SubmitEvent) {
    event.preventDefault();
    add.mutate(
      {
        staffId,
        start: clinicTime(startDay, startTime, zone).toISOString(),
        end: clinicTime(endDay, endTime, zone).toISOString(),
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
          <li key={item.id} className="flex flex-wrap items-center gap-3 py-2 text-sm">
            <span className="flex-1">
              {formatDateTime(item.start, zone)} – {formatDateTime(item.end, zone)}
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
          </li>
        ))}
      </ul>
      <form onSubmit={submit} className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Field label="From">
          {(id) => (
            <TextInput
              id={id}
              type="date"
              required
              value={startDay}
              onChange={(event) => {
                setStartDay(event.target.value);
              }}
            />
          )}
        </Field>
        <Field label="at">
          {(id) => (
            <TextInput
              id={id}
              type="time"
              required
              value={startTime}
              onChange={(event) => {
                setStartTime(event.target.value);
              }}
            />
          )}
        </Field>
        <Field label="Until">
          {(id) => (
            <TextInput
              id={id}
              type="date"
              required
              value={endDay}
              onChange={(event) => {
                setEndDay(event.target.value);
              }}
            />
          )}
        </Field>
        <Field label="at">
          {(id) => (
            <TextInput
              id={id}
              type="time"
              required
              value={endTime}
              onChange={(event) => {
                setEndTime(event.target.value);
              }}
            />
          )}
        </Field>
        <div className="col-span-2 sm:col-span-3">
          <Field label="Reason (optional)">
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
        <div className="col-span-2 flex items-end sm:col-span-1">
          <Button type="submit" variant="primary" className="w-full" disabled={add.isPending}>
            Add time off
          </Button>
        </div>
      </form>
      {add.isError && <ErrorNotice error={add.error} />}
      {remove.isError && <ErrorNotice error={remove.error} />}
    </div>
  );
}

function HoursSettings({ me }: { me: Me }) {
  const manages = canManage(me.role);
  const staff = useStaff();
  const [chosen, setChosen] = useState<string | null>(null);
  const staffId = manages ? (chosen ?? staff.data?.[0]?.id) : (me.staff_id ?? undefined);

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
        <WeeklyHoursEditor key={staffId} staffId={staffId} editable={manages} />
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
