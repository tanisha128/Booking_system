/** Made-up records for tests. Times are in Kolkata, the test clinic's zone (UTC+05:30). */
import type {
  Booking,
  CallEvent,
  ChangeRequest,
  Handoff,
  Service,
  Staff,
  Summary,
} from "../api/types";

export const DR_RAO: Staff = {
  id: "s-rao",
  display_name: "Dr. Rao",
  is_active: true,
  service_ids: ["svc-clean"],
};
export const DR_IYER: Staff = {
  id: "s-iyer",
  display_name: "Dr. Iyer",
  is_active: true,
  service_ids: ["svc-clean"],
};
export const CLEANING: Service = {
  id: "svc-clean",
  name: "Cleaning",
  duration_minutes: 30,
  is_active: true,
};

export function booking(overrides: Partial<Booking> = {}): Booking {
  return {
    id: "b-1",
    staff_id: DR_RAO.id,
    service_id: CLEANING.id,
    customer_id: "c-1",
    call_id: null,
    start: "2026-11-10T04:30:00Z", // Tue 10 Nov, 10:00 in Kolkata
    end: "2026-11-10T05:00:00Z",
    status: "confirmed",
    source: "dashboard",
    notes: null,
    cancelled_at: null,
    created_at: "2026-11-01T04:30:00Z",
    updated_at: "2026-11-01T04:30:00Z",
    customer_name: "Asha Verma",
    customer_phone: "+919876543210",
    previous_visits: 0,
    ...overrides,
  };
}

export function summary(overrides: Partial<Summary> = {}): Summary {
  return {
    start: "2026-11-02T18:30:00Z",
    end: "2026-11-09T18:30:00Z",
    timezone: "Asia/Kolkata",
    calls: 12,
    completed_calls: 11,
    average_call_seconds: 95,
    handed_off_calls: 3,
    handoff_rate: 0.25,
    handoffs_by_reason: { caller_request: 2, medical: 1 },
    booked_by_agent: 7,
    moved_by_agent: 2,
    cancelled_by_agent: 1,
    interruptions: 4,
    voice_latency: {
      total: { count: 40, median_ms: 2300, p95_ms: 3200 },
      speech_to_text_median_ms: 350,
      agent_median_ms: 1200,
      first_audio_median_ms: 150,
    },
    tool_latency: { count: 30, median_ms: 45, p95_ms: 120 },
    by_day: [
      { day: "2026-11-03", calls: 2, handed_off: 1, booked: 1 },
      { day: "2026-11-04", calls: 0, handed_off: 0, booked: 0 },
      { day: "2026-11-05", calls: 4, handed_off: 0, booked: 3 },
      { day: "2026-11-06", calls: 1, handed_off: 1, booked: 0 },
      { day: "2026-11-07", calls: 3, handed_off: 1, booked: 2 },
      { day: "2026-11-08", calls: 0, handed_off: 0, booked: 0 },
      { day: "2026-11-09", calls: 2, handed_off: 0, booked: 1 },
    ],
    by_hour: Array.from({ length: 24 }, (_, hour) => ({
      hour,
      calls: ({ 9: 2, 10: 3, 11: 4, 14: 1, 16: 2 } as Record<number, number>)[hour] ?? 0,
    })),
    booked_by_service: [
      { name: "Consultation", count: 4 },
      { name: "Checkup", count: 2 },
      { name: null, count: 1 },
    ],
    booked_by_staff: [
      { name: "Dr. Rao", count: 5 },
      { name: "Dr. Mehta", count: 2 },
    ],
    ...overrides,
  };
}

export function event(
  seq: number,
  type: CallEvent["type"],
  payload: Record<string, unknown>,
  latency_ms: number | null = null,
): CallEvent {
  return {
    seq,
    type,
    payload,
    latency_ms,
    occurred_at: `2026-11-09T04:30:${String(seq).padStart(2, "0")}Z`,
  };
}

export function handoff(overrides: Partial<Handoff> = {}): Handoff {
  return {
    id: "h-1",
    call_id: "call-1",
    reason: "medical",
    status: "open",
    assigned_user_id: null,
    notes: "Asked about a toothache with swelling",
    resolved_at: null,
    created_at: "2026-11-09T04:31:00Z",
    updated_at: "2026-11-09T04:31:00Z",
    ...overrides,
  };
}

export function changeRequest(
  overrides: Partial<ChangeRequest> = {},
): ChangeRequest {
  return {
    id: "cr-1",
    booking_id: "b-1",
    kind: "reschedule",
    status: "pending",
    new_start: "2026-11-10T06:30:00Z",
    reason: "Clinic training",
    requested_by: "u-staff",
    decided_by: null,
    decided_at: null,
    decision_note: null,
    created_at: "2026-11-08T04:30:00Z",
    booking: booking(),
    ...overrides,
  };
}
