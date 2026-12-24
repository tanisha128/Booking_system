import { useAvailability } from "../api/queries";
import type { Slot, Staff } from "../api/types";
import { formatDay, formatTime } from "../lib/time";
import { Empty, ErrorNotice, Loading } from "./ui";

/**
 * Free times for a service on one clinic day, as buttons. Times are on the clinic's clock.
 * With no staff member chosen, each time shows who is free then.
 */
export function SlotPicker({
  serviceId,
  staffId,
  day,
  zone,
  staff,
  selected,
  onSelect,
}: {
  serviceId: string | undefined;
  staffId: string | undefined;
  day: string;
  zone: string;
  staff: Staff[];
  selected: Slot | null;
  onSelect: (slot: Slot) => void;
}) {
  const availability = useAvailability({ serviceId, day, staffId });
  if (serviceId === undefined)
    return <p className="text-sm text-ink-2">Choose a service first.</p>;
  if (availability.isPending) return <Loading label="Finding free times…" />;
  if (availability.isError) {
    return (
      <ErrorNotice
        error={availability.error}
        retry={() => void availability.refetch()}
      />
    );
  }
  const slots = availability.data.slots;
  if (slots.length === 0)
    return <Empty>No free times on {formatDay(day)}.</Empty>;

  const nameOf = (id: string) =>
    staff.find((member) => member.id === id)?.display_name ?? "Staff";
  const showWho =
    staffId === undefined &&
    new Set(slots.map((slot) => slot.staff_id)).size > 1;

  return (
    <div
      role="group"
      aria-label={`Free times on ${formatDay(day)}`}
      className="flex max-h-56 flex-wrap gap-2 overflow-y-auto"
    >
      {slots.map((slot) => {
        const isSelected =
          selected?.start === slot.start && selected.staff_id === slot.staff_id;
        const time = formatTime(slot.start, zone);
        return (
          <button
            key={`${slot.staff_id}-${slot.start}`}
            type="button"
            aria-pressed={isSelected}
            aria-label={
              showWho ? `${time} with ${nameOf(slot.staff_id)}` : time
            }
            onClick={() => {
              onSelect(slot);
            }}
            className={`rounded-md border px-2.5 py-1 text-sm ${
              isSelected
                ? "border-accent bg-accent text-accent-ink"
                : "border-line bg-surface hover:bg-sunken"
            }`}
          >
            {time}
            {showWho && (
              <span className="opacity-80"> · {nameOf(slot.staff_id)}</span>
            )}
          </button>
        );
      })}
    </div>
  );
}
