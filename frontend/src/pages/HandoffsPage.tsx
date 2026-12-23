import { useState } from "react";
import { Link } from "react-router";

import { useCall, useClaimHandoff, useHandoffs, useResolveHandoff } from "../api/queries";
import type { Handoff, HandoffStatus } from "../api/types";
import { useSignedIn } from "../auth/session";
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
import { handoffReason } from "../lib/format";
import { formatDateTime } from "../lib/time";

const FILTERS: { value: HandoffStatus; label: string }[] = [
  { value: "open", label: "Waiting" },
  { value: "claimed", label: "Being handled" },
  { value: "resolved", label: "Done" },
];

const URGENT = new Set(["urgent", "medical"]);

function Caller({ callId }: { callId: string }) {
  const call = useCall(callId);
  return <>{call.data?.caller_phone ?? "Unknown number"}</>;
}

function ResolveDialog({ handoff, onClose }: { handoff: Handoff; onClose: () => void }) {
  const [notes, setNotes] = useState("");
  const resolve = useResolveHandoff();
  return (
    <Dialog title="Mark as done" onClose={onClose}>
      <Field label="What happened? (optional)">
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
      {resolve.isError && (
        <div className="mt-3">
          <ErrorNotice error={resolve.error} />
        </div>
      )}
      <div className="mt-4 flex justify-end gap-2">
        <Button onClick={onClose}>Close</Button>
        <Button
          variant="primary"
          disabled={resolve.isPending}
          onClick={() => {
            resolve.mutate(
              { id: handoff.id, notes: notes.trim() === "" ? null : notes.trim() },
              { onSuccess: onClose },
            );
          }}
        >
          Done
        </Button>
      </div>
    </Dialog>
  );
}

export function HandoffsPage() {
  const me = useSignedIn();
  const zone = me.tenant.timezone;
  const [status, setStatus] = useState<HandoffStatus>("open");
  const [resolving, setResolving] = useState<Handoff | null>(null);
  const handoffs = useHandoffs(status);
  const claim = useClaimHandoff();

  return (
    <>
      <PageHeader
        title="Handoffs"
        description="Calls the receptionist passed to a person. Claim one so colleagues know you have it."
        actions={<Segmented label="Show" options={FILTERS} value={status} onChange={setStatus} />}
      />
      {claim.isError && (
        <div className="mb-3">
          <ErrorNotice error={claim.error} />
        </div>
      )}
      <Card>
        {handoffs.isError && (
          <ErrorNotice error={handoffs.error} retry={() => void handoffs.refetch()} />
        )}
        {handoffs.isPending && <Loading />}
        {handoffs.data?.length === 0 && (
          <Empty>{status === "open" ? "Nobody is waiting." : "Nothing here."}</Empty>
        )}
        {handoffs.data !== undefined && handoffs.data.length > 0 && (
          <ul aria-label="Handoffs" className="divide-y divide-line">
            {handoffs.data.map((handoff) => (
              <li key={handoff.id} className="flex flex-wrap items-start gap-x-4 gap-y-2 py-3">
                <div className="min-w-0 flex-1 space-y-1 text-sm">
                  <p className="font-medium">
                    <Caller callId={handoff.call_id} />
                    <span className="ml-2">
                      <Badge tone={URGENT.has(handoff.reason) ? "bad" : "neutral"}>
                        {handoffReason(handoff.reason)}
                      </Badge>
                    </span>
                  </p>
                  {handoff.notes !== null && <p className="text-ink-2">{handoff.notes}</p>}
                  <p className="text-xs text-muted">
                    {formatDateTime(handoff.created_at, zone)}
                    {handoff.status === "claimed" &&
                      ` · ${handoff.assigned_user_id === me.user_id ? "You have it" : "A colleague has it"}`}
                    {handoff.resolved_at !== null && ` · done ${formatDateTime(handoff.resolved_at, zone)}`}
                  </p>
                </div>
                <div className="flex gap-1">
                  <Link
                    to={`/calls/${handoff.call_id}`}
                    className="inline-flex items-center rounded-md px-3 py-1.5 text-sm text-accent hover:bg-sunken"
                  >
                    Read the call
                  </Link>
                  {handoff.status === "open" && (
                    <Button
                      variant="primary"
                      disabled={claim.isPending}
                      onClick={() => {
                        claim.mutate(handoff.id);
                      }}
                    >
                      Claim
                    </Button>
                  )}
                  {handoff.status !== "resolved" && (
                    <Button
                      onClick={() => {
                        setResolving(handoff);
                      }}
                    >
                      Mark as done
                    </Button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
      {resolving !== null && (
        <ResolveDialog
          handoff={resolving}
          onClose={() => {
            setResolving(null);
          }}
        />
      )}
    </>
  );
}
