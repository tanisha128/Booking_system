import { useState } from "react";
import type { SubmitEvent } from "react";

import {
  useCancelBooking,
  useCreateBooking,
  useRequestChange,
  useRescheduleBooking,
} from "../api/queries";
import type { Booking, Service, Slot, Staff } from "../api/types";
import { normalizePhone } from "../lib/phone";
import { formatDateTime, formatDay } from "../lib/time";
import { SlotPicker } from "./SlotPicker";
import { Button, Dialog, ErrorNotice, Field, Select, TextInput } from "./ui";

function nameOf(staff: Staff[], id: string): string {
  return (
    staff.find((member) => member.id === id)?.display_name ?? "Unknown staff"
  );
}

function DayInput({
  day,
  onChange,
}: {
  day: string;
  onChange: (day: string) => void;
}) {
  return (
    <Field label="Day">
      {(id) => (
        <TextInput
          id={id}
          type="date"
          value={day}
          required
          onChange={(event) => {
            if (event.target.value !== "") onChange(event.target.value);
          }}
        />
      )}
    </Field>
  );
}

function StaffChoice({
  staff,
  value,
  onChange,
  label = "Staff member",
}: {
  staff: Staff[];
  value: string;
  onChange: (value: string) => void;
  label?: string;
}) {
  return (
    <Field label={label}>
      {(id) => (
        <Select
          id={id}
          value={value}
          onChange={(event) => {
            onChange(event.target.value);
          }}
        >
          <option value="">Anyone free</option>
          {staff.map((member) => (
            <option key={member.id} value={member.id}>
              {member.display_name}
            </option>
          ))}
        </Select>
      )}
    </Field>
  );
}

export function NewBookingDialog({
  zone,
  initialDay,
  services,
  staff,
  onClose,
}: {
  zone: string;
  initialDay: string;
  services: Service[];
  staff: Staff[];
  onClose: () => void;
}) {
  const active = services.filter((service) => service.is_active);
  const [serviceId, setServiceId] = useState(active[0]?.id ?? "");
  const [staffId, setStaffId] = useState("");
  const [day, setDay] = useState(initialDay);
  const [slot, setSlot] = useState<Slot | null>(null);
  const [phone, setPhone] = useState("");
  const [name, setName] = useState("");
  const [notes, setNotes] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  // One key per dialog: a double click or a retry after a timeout books only once.
  const [idempotencyKey] = useState(() => crypto.randomUUID());
  const create = useCreateBooking();

  const offered = staff.filter(
    (member) => member.is_active && member.service_ids.includes(serviceId),
  );

  function submit(event: SubmitEvent) {
    event.preventDefault();
    const normalized = normalizePhone(phone);
    if (slot === null) {
      setProblem("Choose a time.");
      return;
    }
    if (normalized === null) {
      setProblem(
        "Enter the phone number with its country code, for example +91 98765 43210.",
      );
      return;
    }
    setProblem(null);
    create.mutate(
      {
        idempotencyKey,
        body: {
          service_id: serviceId,
          staff_id: slot.staff_id,
          start: slot.start,
          customer: {
            phone: normalized,
            name: name.trim() === "" ? null : name.trim(),
          },
          notes: notes.trim() === "" ? null : notes.trim(),
        },
      },
      { onSuccess: onClose },
    );
  }

  return (
    <Dialog title="New booking" onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Service">
            {(id) => (
              <Select
                id={id}
                value={serviceId}
                onChange={(event) => {
                  setServiceId(event.target.value);
                  setSlot(null);
                }}
              >
                {active.map((service) => (
                  <option key={service.id} value={service.id}>
                    {service.name} ({service.duration_minutes} min)
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <StaffChoice
            staff={offered}
            value={staffId}
            onChange={(value) => {
              setStaffId(value);
              setSlot(null);
            }}
          />
        </div>
        <DayInput
          day={day}
          onChange={(value) => {
            setDay(value);
            setSlot(null);
          }}
        />
        <div>
          <p className="mb-2 text-sm font-medium">Time ({zone})</p>
          <SlotPicker
            serviceId={serviceId === "" ? undefined : serviceId}
            staffId={staffId === "" ? undefined : staffId}
            day={day}
            zone={zone}
            staff={staff}
            selected={slot}
            onSelect={setSlot}
          />
        </div>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Phone" hint="With country code, e.g. +91 98765 43210">
            {(id) => (
              <TextInput
                id={id}
                type="tel"
                required
                value={phone}
                onChange={(event) => {
                  setPhone(event.target.value);
                }}
              />
            )}
          </Field>
          <Field label="Name (optional)">
            {(id) => (
              <TextInput
                id={id}
                value={name}
                maxLength={200}
                onChange={(event) => {
                  setName(event.target.value);
                }}
              />
            )}
          </Field>
        </div>
        <Field label="Notes (optional)">
          {(id) => (
            <TextInput
              id={id}
              value={notes}
              maxLength={2000}
              onChange={(event) => {
                setNotes(event.target.value);
              }}
            />
          )}
        </Field>
        {problem !== null && (
          <p role="alert" className="text-sm text-bad">
            {problem}
          </p>
        )}
        {create.isError && <ErrorNotice error={create.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Close</Button>
          <Button type="submit" variant="primary" disabled={create.isPending}>
            {create.isPending ? "Booking…" : "Book"}
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function BookingSummary({ booking, zone, services, staff }: BookingContext) {
  const service =
    services.find((item) => item.id === booking.service_id)?.name ?? "Service";
  return (
    <p className="mb-4 rounded-md bg-sunken px-3 py-2 text-sm">
      <span className="font-medium">
        {booking.customer_name ?? booking.customer_phone}
      </span>
      {" · "}
      {service} with {nameOf(staff, booking.staff_id)}
      <br />
      <span className="text-ink-2">{formatDateTime(booking.start, zone)}</span>
    </p>
  );
}

interface BookingContext {
  booking: Booking;
  zone: string;
  services: Service[];
  staff: Staff[];
}

export function MoveDialog({
  onClose,
  initialDay,
  ...context
}: BookingContext & { initialDay: string; onClose: () => void }) {
  const { booking, zone, staff } = context;
  const [day, setDay] = useState(initialDay);
  const [staffId, setStaffId] = useState(booking.staff_id);
  const [slot, setSlot] = useState<Slot | null>(null);
  const move = useRescheduleBooking();
  const offered = staff.filter(
    (member) =>
      member.is_active && member.service_ids.includes(booking.service_id),
  );

  return (
    <Dialog title="Move booking" onClose={onClose}>
      <BookingSummary {...context} />
      <div className="space-y-4">
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <DayInput
            day={day}
            onChange={(value) => {
              setDay(value);
              setSlot(null);
            }}
          />
          <StaffChoice
            staff={offered}
            value={staffId}
            onChange={(value) => {
              setStaffId(value);
              setSlot(null);
            }}
          />
        </div>
        <SlotPicker
          serviceId={booking.service_id}
          staffId={staffId === "" ? undefined : staffId}
          day={day}
          zone={zone}
          staff={staff}
          selected={slot}
          onSelect={setSlot}
        />
        {move.isError && <ErrorNotice error={move.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Close</Button>
          <Button
            variant="primary"
            disabled={slot === null || move.isPending}
            onClick={() => {
              if (slot === null) return;
              move.mutate(
                { id: booking.id, start: slot.start, staffId: slot.staff_id },
                { onSuccess: onClose },
              );
            }}
          >
            {slot === null
              ? "Choose a time"
              : `Move to ${formatDateTime(slot.start, zone)}`}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}

export function CancelDialog({
  onClose,
  ...context
}: BookingContext & { onClose: () => void }) {
  const cancel = useCancelBooking();
  return (
    <Dialog title="Cancel booking?" onClose={onClose}>
      <BookingSummary {...context} />
      <p className="mb-4 text-sm text-ink-2">
        The time becomes free for other callers. No message is sent to the
        customer, so let them know.
      </p>
      {cancel.isError && <ErrorNotice error={cancel.error} />}
      <div className="flex justify-end gap-2">
        <Button onClick={onClose}>Keep booking</Button>
        <Button
          variant="danger"
          disabled={cancel.isPending}
          onClick={() => {
            cancel.mutate(context.booking.id, { onSuccess: onClose });
          }}
        >
          {cancel.isPending ? "Cancelling…" : "Cancel booking"}
        </Button>
      </div>
    </Dialog>
  );
}

/** Staff can't change bookings themselves: they ask, and an owner or manager decides. */
export function RequestChangeDialog({
  onClose,
  initialDay,
  ...context
}: BookingContext & { initialDay: string; onClose: () => void }) {
  const { booking, zone, staff } = context;
  const [kind, setKind] = useState<"reschedule" | "cancel">("reschedule");
  const [day, setDay] = useState(initialDay);
  const [slot, setSlot] = useState<Slot | null>(null);
  const [reason, setReason] = useState("");
  const ask = useRequestChange();
  const ready = kind === "cancel" || slot !== null;

  return (
    <Dialog title="Ask for a change" onClose={onClose}>
      <BookingSummary {...context} />
      <div className="space-y-4">
        <Field label="What should happen?">
          {(id) => (
            <Select
              id={id}
              value={kind}
              onChange={(event) => {
                setKind(event.target.value as "reschedule" | "cancel");
              }}
            >
              <option value="reschedule">Move it to another time</option>
              <option value="cancel">Cancel it</option>
            </Select>
          )}
        </Field>
        {kind === "reschedule" && (
          <>
            <DayInput
              day={day}
              onChange={(value) => {
                setDay(value);
                setSlot(null);
              }}
            />
            <SlotPicker
              serviceId={booking.service_id}
              staffId={booking.staff_id}
              day={day}
              zone={zone}
              staff={staff}
              selected={slot}
              onSelect={setSlot}
            />
          </>
        )}
        <Field label="Reason (optional)">
          {(id) => (
            <TextInput
              id={id}
              value={reason}
              maxLength={1000}
              onChange={(event) => {
                setReason(event.target.value);
              }}
            />
          )}
        </Field>
        {ask.isError && <ErrorNotice error={ask.error} />}
        <div className="flex justify-end gap-2">
          <Button onClick={onClose}>Close</Button>
          <Button
            variant="primary"
            disabled={!ready || ask.isPending}
            onClick={() => {
              ask.mutate(
                {
                  bookingId: booking.id,
                  body: {
                    kind,
                    start: kind === "reschedule" ? (slot?.start ?? null) : null,
                    reason: reason.trim() === "" ? null : reason.trim(),
                  },
                },
                { onSuccess: onClose },
              );
            }}
          >
            {kind === "cancel"
              ? "Ask to cancel"
              : slot === null
                ? "Choose a time"
                : "Ask to move"}
          </Button>
        </div>
        <p className="text-xs text-muted">
          {kind === "reschedule" && slot !== null
            ? `Asking to move it to ${formatDateTime(slot.start, zone)}. `
            : ""}
          Nothing changes until an owner or manager approves. Viewing{" "}
          {formatDay(day)}.
        </p>
      </div>
    </Dialog>
  );
}
