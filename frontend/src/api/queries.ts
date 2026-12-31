/**
 * Every API call the dashboard makes, as TanStack Query hooks.
 *
 * Keys start with the resource name, so a change can refresh everything that shows it.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { api, unwrap } from "./client";
import type {
  BookingCreate,
  BookingStatus,
  ChangeRequestCreate,
  ChangeRequestStatus,
  HandoffStatus,
  MessageStatus,
  ServiceUpdate,
  Shift,
  StaffUpdate,
  TenantUpdate,
} from "./types";

// --- Who is logged in ---------------------------------------------------------------

export function useMe(enabled: boolean) {
  return useQuery({
    queryKey: ["me"],
    queryFn: () => unwrap(api.GET("/api/v1/auth/me")),
    enabled,
    staleTime: 5 * 60_000,
    retry: false,
  });
}

export function login(email: string, password: string) {
  return unwrap(api.POST("/api/v1/auth/login", { body: { email, password } }));
}

export interface Signup {
  clinic_name: string;
  email: string;
  password: string;
  timezone: string;
}

/** Makes a new clinic with its owner, and signs that owner in. */
export function signup(body: Signup) {
  return unwrap(api.POST("/api/v1/auth/signup", { body }));
}

/** A sample clinic of the visitor's own, full of made-up data, and signs them in to it. */
export function startGuestVisit() {
  return unwrap(api.POST("/api/v1/auth/guest"));
}

// --- The clinic -----------------------------------------------------------------------

export function useStaff() {
  return useQuery({
    queryKey: ["staff"],
    queryFn: () => unwrap(api.GET("/api/v1/staff")),
    staleTime: 60_000,
  });
}

export function useServices() {
  return useQuery({
    queryKey: ["services"],
    queryFn: () => unwrap(api.GET("/api/v1/services")),
    staleTime: 60_000,
  });
}

export function useUpdateTenant() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: TenantUpdate) =>
      unwrap(api.PATCH("/api/v1/tenant", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["me"] }),
  });
}

export function useCreateStaff() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (displayName: string) =>
      unwrap(
        api.POST("/api/v1/staff", { body: { display_name: displayName } }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["staff"] }),
  });
}

export function useUpdateStaff() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, changes }: { id: string; changes: StaffUpdate }) =>
      unwrap(
        api.PATCH("/api/v1/staff/{staff_id}", {
          params: { path: { staff_id: id } },
          body: changes,
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["staff"] }),
  });
}

export function useSetStaffServices() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, serviceIds }: { id: string; serviceIds: string[] }) =>
      unwrap(
        api.PUT("/api/v1/staff/{staff_id}/services", {
          params: { path: { staff_id: id } },
          body: { service_ids: serviceIds },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["staff"] }),
  });
}

export function useCreateService() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (body: { name: string; duration_minutes: number }) =>
      unwrap(api.POST("/api/v1/services", { body })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["services"] }),
  });
}

export function useUpdateService() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, changes }: { id: string; changes: ServiceUpdate }) =>
      unwrap(
        api.PATCH("/api/v1/services/{service_id}", {
          params: { path: { service_id: id } },
          body: changes,
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["services"] }),
  });
}

// --- Working hours --------------------------------------------------------------------

export function useHours(staffId: string | undefined) {
  return useQuery({
    queryKey: ["hours", staffId],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/hours/{staff_id}", {
          params: { path: { staff_id: staffId ?? "" } },
        }),
      ),
    enabled: staffId !== undefined,
  });
}

export function useSetHours() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ staffId, shifts }: { staffId: string; shifts: Shift[] }) =>
      unwrap(
        api.PUT("/api/v1/hours/{staff_id}", {
          params: { path: { staff_id: staffId } },
          body: { shifts },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["hours"] }),
  });
}

export function useTimeOff(staffId: string | undefined) {
  return useQuery({
    queryKey: ["time-off", staffId],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/hours/{staff_id}/time-off", {
          params: { path: { staff_id: staffId ?? "" } },
        }),
      ),
    enabled: staffId !== undefined,
  });
}

/** Everyone's leave touching a window of days (staff get only their own). */
export function useTimeOffBetween(window: { start: string; end: string }, staffId?: string) {
  return useQuery({
    queryKey: ["time-off", "between", window, staffId],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/time-off", {
          params: { query: { start: window.start, end: window.end, staff_id: staffId ?? null } },
        }),
      ),
    placeholderData: (previous) => previous,
  });
}

export function useAddTimeOff() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      staffId,
      start,
      end,
      reason,
    }: {
      staffId: string;
      start: string;
      end: string;
      reason: string | null;
    }) =>
      unwrap(
        api.POST("/api/v1/hours/{staff_id}/time-off", {
          params: { path: { staff_id: staffId } },
          body: { start, end, reason },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["time-off"] }),
  });
}

export function useDeleteTimeOff() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({
      staffId,
      timeOffId,
    }: {
      staffId: string;
      timeOffId: string;
    }) =>
      unwrap(
        api.DELETE("/api/v1/hours/{staff_id}/time-off/{time_off_id}", {
          params: { path: { staff_id: staffId, time_off_id: timeOffId } },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["time-off"] }),
  });
}

// --- Bookings -------------------------------------------------------------------------

export interface BookingFilter {
  start: string;
  end: string;
  staffId?: string | undefined;
  status?: BookingStatus | undefined;
}

export function useBookings(filter: BookingFilter) {
  return useQuery({
    queryKey: ["bookings", filter],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/bookings", {
          params: {
            query: {
              start: filter.start,
              end: filter.end,
              staff_id: filter.staffId ?? null,
              status: filter.status ?? null,
              limit: 500,
            },
          },
        }),
      ),
    placeholderData: (previous) => previous,
  });
}

export function useAvailability(query: {
  serviceId: string | undefined;
  day: string;
  days?: number;
  staffId?: string | undefined;
}) {
  const { serviceId, day, days = 1, staffId } = query;
  return useQuery({
    queryKey: ["availability", serviceId, day, days, staffId],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/availability", {
          params: {
            query: {
              service_id: serviceId ?? "",
              day,
              days,
              staff_id: staffId ?? null,
            },
          },
        }),
      ),
    enabled: serviceId !== undefined,
  });
}

/** After a booking changes, every list and free slot that might show it is stale. */
function useRefreshBookings() {
  const client = useQueryClient();
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: ["bookings"] }),
      client.invalidateQueries({ queryKey: ["availability"] }),
      client.invalidateQueries({ queryKey: ["change-requests"] }),
    ]);
}

export function useCreateBooking() {
  const refresh = useRefreshBookings();
  return useMutation({
    mutationFn: ({
      body,
      idempotencyKey,
    }: {
      body: BookingCreate;
      idempotencyKey: string;
    }) =>
      unwrap(
        api.POST("/api/v1/bookings", {
          params: { header: { "Idempotency-Key": idempotencyKey } },
          body,
        }),
      ),
    onSuccess: refresh,
  });
}

export function useRescheduleBooking() {
  const refresh = useRefreshBookings();
  return useMutation({
    mutationFn: ({
      id,
      start,
      staffId,
    }: {
      id: string;
      start: string;
      staffId?: string;
    }) =>
      unwrap(
        api.POST("/api/v1/bookings/{booking_id}/reschedule", {
          params: { path: { booking_id: id } },
          body: { start, staff_id: staffId ?? null },
        }),
      ),
    onSuccess: refresh,
  });
}

export function useCancelBooking() {
  const refresh = useRefreshBookings();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(
        api.POST("/api/v1/bookings/{booking_id}/cancel", {
          params: { path: { booking_id: id } },
        }),
      ),
    onSuccess: refresh,
  });
}

// --- Change requests: staff ask, an owner or manager decides -------------------------

export function useChangeRequests(status?: ChangeRequestStatus) {
  return useQuery({
    queryKey: ["change-requests", status],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/booking-change-requests", {
          params: { query: { status: status ?? null, limit: 200 } },
        }),
      ),
  });
}

export function useRequestChange() {
  const refresh = useRefreshBookings();
  return useMutation({
    mutationFn: ({
      bookingId,
      body,
    }: {
      bookingId: string;
      body: ChangeRequestCreate;
    }) =>
      unwrap(
        api.POST("/api/v1/bookings/{booking_id}/change-requests", {
          params: { path: { booking_id: bookingId } },
          body,
        }),
      ),
    onSuccess: refresh,
  });
}

export function useDecideChangeRequest() {
  const refresh = useRefreshBookings();
  return useMutation({
    mutationFn: ({
      id,
      approve,
      note,
    }: {
      id: string;
      approve: boolean;
      note: string | null;
    }) =>
      unwrap(
        approve
          ? api.POST("/api/v1/booking-change-requests/{request_id}/approve", {
              params: { path: { request_id: id } },
              body: { note },
            })
          : api.POST("/api/v1/booking-change-requests/{request_id}/reject", {
              params: { path: { request_id: id } },
              body: { note },
            }),
      ),
    onSuccess: refresh,
  });
}

// --- Calls and handoffs ---------------------------------------------------------------

export function useCalls(window: { start: string; end: string }) {
  return useQuery({
    queryKey: ["calls", window],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/calls", {
          params: {
            query: { start: window.start, end: window.end, limit: 500 },
          },
        }),
      ),
    placeholderData: (previous) => previous,
  });
}

export function useCall(id: string) {
  return useQuery({
    queryKey: ["calls", "one", id],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/calls/{call_id}", {
          params: { path: { call_id: id } },
        }),
      ),
  });
}

export function useCallEvents(id: string) {
  return useQuery({
    queryKey: ["calls", "events", id],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/calls/{call_id}/events", {
          params: { path: { call_id: id } },
        }),
      ),
  });
}

export function useHandoffs(status?: HandoffStatus) {
  return useQuery({
    queryKey: ["handoffs", status],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/handoffs", {
          params: { query: { status: status ?? null, limit: 200 } },
        }),
      ),
    // People waiting on the phone: keep the queue fresh without a reload.
    refetchInterval: 15_000,
  });
}

export function useClaimHandoff() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(
        api.POST("/api/v1/handoffs/{handoff_id}/claim", {
          params: { path: { handoff_id: id } },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["handoffs"] }),
  });
}

export function useResolveHandoff() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, notes }: { id: string; notes: string | null }) =>
      unwrap(
        api.POST("/api/v1/handoffs/{handoff_id}/resolve", {
          params: { path: { handoff_id: id } },
          body: { notes },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["handoffs"] }),
  });
}

// --- The overview ---------------------------------------------------------------------

export function useSummary(window: { start: string; end: string }) {
  return useQuery({
    queryKey: ["summary", window],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/analytics/summary", { params: { query: window } }),
      ),
    placeholderData: (previous) => previous,
  });
}

// --- Texts to patients ----------------------------------------------------------------

export function useMessages(status?: MessageStatus) {
  return useQuery({
    queryKey: ["messages", status],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/messages", {
          params: { query: { status: status ?? null, limit: 200 } },
        }),
      ),
    // The worker sends every few seconds: show it happening without a reload.
    refetchInterval: 5_000,
  });
}

export function useSender() {
  return useQuery({
    queryKey: ["messages", "sender"],
    queryFn: () => unwrap(api.GET("/api/v1/messages/sender")),
    refetchInterval: 30_000,
  });
}

export function useSendTestMessage() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (phone: string) =>
      unwrap(api.POST("/api/v1/messages/test", { body: { phone } })),
    onSuccess: () => client.invalidateQueries({ queryKey: ["messages"] }),
  });
}

export function useRetryMessage() {
  const client = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      unwrap(
        api.POST("/api/v1/messages/{message_id}/retry", {
          params: { path: { message_id: id } },
        }),
      ),
    onSuccess: () => client.invalidateQueries({ queryKey: ["messages"] }),
  });
}
