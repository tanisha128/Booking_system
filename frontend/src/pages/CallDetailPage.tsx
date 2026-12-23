import { useState } from "react";
import { Link, useParams } from "react-router";

import { useCall, useCallEvents } from "../api/queries";
import type { CallEvent } from "../api/types";
import { useSignedIn } from "../auth/session";
import { CallStatusBadge } from "../components/CallStatusBadge";
import { Badge, Button, Card, ErrorNotice, Loading, PageHeader } from "../components/ui";
import { callSeconds } from "../lib/calls";
import { formatMs, formatSeconds, handoffReason, humanize } from "../lib/format";
import { formatDateTime, formatTime } from "../lib/time";

/** Events about the conversation itself; the rest is how the system got there. */
const CONVERSATION = new Set(["call_started", "caller_turn", "agent_turn", "handoff", "barge_in", "call_ended"]);

type Payload = Record<string, unknown>;

function text(value: unknown): string {
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

function Details({ data }: { data: unknown }) {
  return (
    <details className="mt-1">
      <summary className="cursor-pointer text-xs text-muted">Details</summary>
      <pre className="mt-1 overflow-x-auto rounded bg-sunken p-2 text-xs">
        {JSON.stringify(data, null, 2)}
      </pre>
    </details>
  );
}

function Bubble({ who, children, mine }: { who: string; children: string; mine: boolean }) {
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <div
        className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${
          mine ? "bg-accent text-accent-ink" : "bg-sunken text-ink"
        }`}
      >
        <p className="mb-0.5 text-xs opacity-80">{who}</p>
        <p className="whitespace-pre-wrap">{children}</p>
      </div>
    </div>
  );
}

function Note({ children, tone = "text-ink-2" }: { children: React.ReactNode; tone?: string }) {
  return <div className={`text-center text-xs ${tone}`}>{children}</div>;
}

/** One line of the replay. Payloads are shown as text, never as markup. */
export function EventLine({ event }: { event: CallEvent }) {
  const payload = event.payload;
  switch (event.type) {
    case "call_started":
      return <Note>Call started</Note>;
    case "caller_turn":
      return <Bubble who="Caller" mine={false}>{text(payload.text)}</Bubble>;
    case "agent_turn":
      return <Bubble who="Receptionist" mine>{text(payload.text)}</Bubble>;
    case "handoff":
      return (
        <Note tone="text-warn">
          Handed to staff: {handoffReason(text(payload.reason))}
        </Note>
      );
    case "barge_in":
      return (
        <Note>
          The caller talked over the receptionist
          {typeof payload.heard === "string" && payload.heard !== "" && ` after hearing “${payload.heard}”`}
        </Note>
      );
    case "call_ended":
      return <Note>Call ended</Note>;
    case "tool_call":
      return (
        <div className="rounded-md border border-line px-3 py-2 text-xs">
          <span className="font-medium">Asked the calendar: {humanize(text(payload.tool))}</span>
          {event.latency_ms !== null && <span className="text-muted"> · model took {formatMs(event.latency_ms)}</span>}
          <Details data={payload.args} />
        </div>
      );
    case "tool_result": {
      const result = (payload.result ?? {}) as Payload;
      const ok = result.ok === true;
      const error = (result.error ?? {}) as Payload;
      return (
        <div className="rounded-md border border-line px-3 py-2 text-xs">
          <span className="font-medium">
            {humanize(text(payload.tool))}: {ok ? "done" : `refused (${text(error.code ?? "error")})`}
          </span>
          {event.latency_ms !== null && <span className="text-muted"> · {formatMs(event.latency_ms)}</span>}
          {!ok && typeof error.message === "string" && <p className="mt-1 text-ink-2">{error.message}</p>}
          <Details data={result} />
        </div>
      );
    }
    case "voice_turn":
      return (
        <Note tone="text-muted">
          {event.latency_ms === null
            ? "The caller didn't hear this reply"
            : `Reply started ${formatMs(event.latency_ms)} after the caller stopped`}{" "}
          (speech{" "}
          {formatMs(payload.stt_ms as number | null)}, thinking {formatMs(payload.agent_ms as number | null)}, voice{" "}
          {formatMs(payload.tts_first_audio_ms as number | null)})
        </Note>
      );
    case "error":
      return (
        <div className="rounded-md border border-line px-3 py-2 text-xs text-bad">
          {humanize(text(payload.kind ?? "error"))}
          {payload.detail !== undefined && <p className="mt-1 text-ink-2">{text(payload.detail)}</p>}
        </div>
      );
  }
}

export function CallDetailPage() {
  const me = useSignedIn();
  const zone = me.tenant.timezone;
  const { callId = "" } = useParams();
  const call = useCall(callId);
  const events = useCallEvents(callId);
  const [everything, setEverything] = useState(false);

  const shown = (events.data ?? []).filter((event) => everything || CONVERSATION.has(event.type));

  return (
    <>
      <p className="mb-2 text-sm">
        <Link to="/calls" className="text-accent hover:underline">
          ← All calls
        </Link>
      </p>
      {call.isError && <ErrorNotice error={call.error} retry={() => void call.refetch()} />}
      {call.data !== undefined && (
        <PageHeader
          title={call.data.caller_phone ?? "Unknown number"}
          description={`${formatDateTime(call.data.started_at, zone)} · ${formatSeconds(callSeconds(call.data))} · ${call.data.channel === "pstn" ? "Phone" : "Browser"}`}
          actions={<CallStatusBadge status={call.data.status} />}
        />
      )}
      <Card
        title="Replay"
        description="What was said, in order. Everything the receptionist did is kept."
        actions={
          <Button
            variant="ghost"
            aria-pressed={everything}
            onClick={() => {
              setEverything(!everything);
            }}
          >
            {everything ? "Hide technical detail" : "Show technical detail"}
          </Button>
        }
      >
        {events.isError && <ErrorNotice error={events.error} retry={() => void events.refetch()} />}
        {events.isPending && <Loading />}
        {events.data !== undefined && (
          <ol aria-label="Call events" className="space-y-3">
            {shown.map((event) => (
              <li key={event.seq} className="flex gap-3">
                <span className="tabular w-16 shrink-0 pt-1 text-xs text-muted">
                  {formatTime(event.occurred_at, zone)}
                </span>
                <div className="min-w-0 flex-1">
                  <EventLine event={event} />
                </div>
              </li>
            ))}
          </ol>
        )}
        {events.data !== undefined && call.data?.status === "in_progress" && (
          <p className="mt-4 text-sm text-ink-2">
            <Badge tone="accent">Live</Badge> This call is still going.{" "}
            <Button variant="ghost" onClick={() => void events.refetch()}>
              Refresh
            </Button>
          </p>
        )}
      </Card>
    </>
  );
}
