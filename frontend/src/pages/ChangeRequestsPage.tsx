import { useState } from "react";

import { useChangeRequests, useDecideChangeRequest, useServices, useStaff } from "../api/queries";
import type { ChangeRequest, ChangeRequestStatus } from "../api/types";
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
  Segmented,
  TextInput,
} from "../components/ui";
import { formatDateTime } from "../lib/time";

type Filter = ChangeRequestStatus | "all";

const FILTERS: { value: Filter; label: string }[] = [
  { value: "pending", label: "Waiting" },
  { value: "approved", label: "Approved" },
  { value: "rejected", label: "Rejected" },
  { value: "all", label: "All" },
];

const STATUS_TONE = { pending: "warn", approved: "good", rejected: "bad" } as const;
const STATUS_LABEL = { pending: "Waiting", approved: "Approved", rejected: "Rejected" } as const;

function DecideDialog({
  request,
  approve,
  onClose,
}: {
  request: ChangeRequest;
  approve: boolean;
  onClose: () => void;
}) {
  const [note, setNote] = useState("");
  const decide = useDecideChangeRequest();
  const action = approve ? "Approve" : "Reject";
  return (
    <Dialog title={`${action} this request?`} onClose={onClose}>
      <p className="mb-4 text-sm text-ink-2">
        {approve
          ? request.kind === "cancel"
            ? "The booking will be cancelled."
            : "The booking will move to the requested time, if it is still free."
          : "The booking stays as it is."}
      </p>
      <Field label="Note for the staff member (optional)">
        {(id) => (
          <TextInput
            id={id}
            value={note}
            maxLength={1000}
            onChange={(event) => {
              setNote(event.target.value);
            }}
          />
        )}
      </Field>
      {decide.isError && (
        <div className="mt-3">
          <ErrorNotice error={decide.error} />
        </div>
      )}
      <div className="mt-4 flex justify-end gap-2">
        <Button onClick={onClose}>Close</Button>
        <Button
          variant={approve ? "primary" : "danger"}
          disabled={decide.isPending}
          onClick={() => {
            decide.mutate(
              { id: request.id, approve, note: note.trim() === "" ? null : note.trim() },
              { onSuccess: onClose },
            );
          }}
        >
          {action}
        </Button>
      </div>
    </Dialog>
  );
}

export function ChangeRequestsPage() {
  const me = useSignedIn();
  const zone = me.tenant.timezone;
  const manages = canManage(me.role);
  const [filter, setFilter] = useState<Filter>("pending");
  const [deciding, setDeciding] = useState<{ request: ChangeRequest; approve: boolean } | null>(
    null,
  );
  const requests = useChangeRequests(filter === "all" ? undefined : filter);
  const staff = useStaff();
  const services = useServices();
  const staffName = (id: string) =>
    staff.data?.find((member) => member.id === id)?.display_name ?? "";
  const serviceName = (id: string) =>
    services.data?.find((service) => service.id === id)?.name ?? "Service";

  return (
    <>
      <PageHeader
        title={manages ? "Change requests" : "My requests"}
        description={
          manages
            ? "Staff ask to move or cancel their bookings here. Nothing changes until you decide."
            : "Changes you asked for, and what was decided."
        }
        actions={<Segmented label="Show" options={FILTERS} value={filter} onChange={setFilter} />}
      />
      <Card>
        {requests.isError && (
          <ErrorNotice error={requests.error} retry={() => void requests.refetch()} />
        )}
        {requests.isPending && <Loading />}
        {requests.data?.length === 0 && <Empty>Nothing here.</Empty>}
        {requests.data !== undefined && requests.data.length > 0 && (
          <ul aria-label="Change requests" className="divide-y divide-line">
            {requests.data.map((request) => {
              const { booking } = request;
              return (
                <li key={request.id} className="flex flex-wrap items-start gap-x-4 gap-y-2 py-3">
                  <div className="min-w-0 flex-1 space-y-1 text-sm">
                    <p className="font-medium">
                      {request.kind === "cancel" ? "Cancel" : "Move"}{" "}
                      {booking.customer_name ?? booking.customer_phone}'s{" "}
                      {serviceName(booking.service_id)}
                      {manages && ` with ${staffName(booking.staff_id)}`}
                    </p>
                    <p className="text-ink-2">
                      Booked for {formatDateTime(booking.start, zone)}
                      {request.new_start !== null && (
                        <>
                          {" → "}
                          <span className="font-medium text-ink">
                            {formatDateTime(request.new_start, zone)}
                          </span>
                        </>
                      )}
                    </p>
                    {request.reason !== null && <p className="text-ink-2">“{request.reason}”</p>}
                    {request.decision_note !== null && (
                      <p className="text-ink-2">Decision note: {request.decision_note}</p>
                    )}
                    <p className="text-xs text-muted">
                      Asked {formatDateTime(request.created_at, zone)}
                    </p>
                  </div>
                  <Badge tone={STATUS_TONE[request.status]}>{STATUS_LABEL[request.status]}</Badge>
                  {manages && request.status === "pending" && (
                    <div className="flex gap-1">
                      <Button
                        variant="primary"
                        onClick={() => {
                          setDeciding({ request, approve: true });
                        }}
                      >
                        Approve
                      </Button>
                      <Button
                        variant="danger"
                        onClick={() => {
                          setDeciding({ request, approve: false });
                        }}
                      >
                        Reject
                      </Button>
                    </div>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </Card>
      {deciding !== null && (
        <DecideDialog
          {...deciding}
          onClose={() => {
            setDeciding(null);
          }}
        />
      )}
    </>
  );
}
