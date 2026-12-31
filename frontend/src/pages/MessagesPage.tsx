import { useState } from "react";

import {
  useMessages,
  useRetryMessage,
  useSendTestMessage,
  useSender,
} from "../api/queries";
import type { Message, MessageKind, MessageStatus, Sender } from "../api/types";
import { useSignedIn } from "../auth/session";
import {
  Badge,
  Button,
  Card,
  Empty,
  ErrorNotice,
  Field,
  Loading,
  PageHeader,
  Select,
  TextInput,
} from "../components/ui";
import { normalizePhone } from "../lib/phone";
import { formatDateTime } from "../lib/time";

type Tone = "neutral" | "good" | "warn" | "bad" | "accent";

const KINDS: Record<MessageKind, string> = {
  booking_confirmed: "Booking confirmed",
  booking_moved: "Booking moved",
  booking_cancelled: "Booking cancelled",
  reminder: "Reminder",
  test: "Test",
};

const STATUSES: Record<MessageStatus, { label: string; tone: Tone }> = {
  queued: { label: "Waiting", tone: "warn" },
  sending: { label: "Sending", tone: "accent" },
  sent: { label: "Sent", tone: "good" },
  delivered: { label: "Delivered", tone: "good" },
  failed: { label: "Failed", tone: "bad" },
  not_sent: { label: "Not sent", tone: "neutral" },
};

const FILTERS: { value: MessageStatus | "all"; label: string }[] = [
  { value: "all", label: "All messages" },
  { value: "queued", label: "Waiting" },
  { value: "sending", label: "Sending" },
  { value: "sent", label: "Sent" },
  { value: "delivered", label: "Delivered" },
  { value: "failed", label: "Failed" },
  { value: "not_sent", label: "Not sent" },
];

function isFilter(value: string): value is MessageStatus | "all" {
  return FILTERS.some((filter) => filter.value === value);
}

/** How to turn sending on: shown only while messages stay in the outbox. */
function PhoneSetup() {
  return (
    <div className="mt-4 rounded-lg bg-sunken p-4 text-sm">
      <p className="font-medium">Send real texts from an Android phone (free)</p>
      <ol className="mt-2 list-decimal space-y-1.5 pl-5 text-ink-2">
        <li>
          On an Android phone with a SIM card, install the free app{" "}
          <a
            className="text-accent underline-offset-2 hover:underline"
            href="https://github.com/capcom6/android-sms-gateway"
            target="_blank"
            rel="noreferrer"
          >
            SMS Gateway for Android
          </a>
          .
        </li>
        <li>
          Open it, switch on <strong>Local server</strong> and press <strong>Start</strong>. It
          shows an address such as <code>http://192.168.1.20:8080</code>, a username and a
          password.
        </li>
        <li>
          In the project&rsquo;s <code>.env</code> file, set <code>SMS_PROVIDER=android</code>{" "}
          and put the address, username and password in <code>ANDROID_SMS_URL</code>,{" "}
          <code>ANDROID_SMS_USERNAME</code> and <code>ANDROID_SMS_PASSWORD</code>.
        </li>
        <li>
          Restart the app with <code>docker compose up -d</code>. Keep the phone on the same
          Wi-Fi, plugged in, and with battery saving off for the app.
        </li>
      </ol>
      <p className="mt-2 text-xs text-muted">
        Texts go out from the phone&rsquo;s own SIM, so its normal SMS charges apply.
      </p>
    </div>
  );
}

function senderBadge(sender: Sender): { label: string; tone: Tone } {
  if (!sender.sends) return { label: "Outbox only", tone: "neutral" };
  if (sender.reachable === true) return { label: "Connected", tone: "good" };
  if (sender.reachable === false) return { label: "Can't reach the phone", tone: "bad" };
  return { label: "Not checked", tone: "neutral" };
}

function SenderCard({ sender }: { sender: Sender }) {
  const badge = senderBadge(sender);
  return (
    <Card
      title={sender.sends ? "Android phone" : "Sending is off"}
      actions={<Badge tone={badge.tone}>{badge.label}</Badge>}
    >
      <p className="text-sm text-ink-2">{sender.detail}</p>
      {sender.battery_percent !== null && (
        <p className="mt-1 text-sm text-ink-2">
          Battery {sender.battery_percent}%
          {sender.battery_percent < 20 && " — plug the phone in"}
        </p>
      )}
      {!sender.sends && <PhoneSetup />}
    </Card>
  );
}

function TestMessageForm({ sends }: { sends: boolean }) {
  const [phone, setPhone] = useState("");
  const [problem, setProblem] = useState<string | null>(null);
  const send = useSendTestMessage();

  return (
    <Card
      title="Send a test text"
      description={
        sends
          ? "Check the phone works: a short text goes to this number."
          : "With sending off, it only appears in the list below."
      }
    >
      <form
        className="flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          const number = normalizePhone(phone);
          if (number === null) {
            setProblem("Enter the number with its country code, like +91 98765 43210.");
            return;
          }
          setProblem(null);
          send.mutate(number, {
            onSuccess: () => {
              setPhone("");
            },
          });
        }}
      >
        <div className="min-w-56 flex-1">
          <Field label="Phone number" hint="Include the country code.">
            {(id) => (
              <TextInput
                id={id}
                type="tel"
                inputMode="tel"
                autoComplete="off"
                placeholder="+91 98765 43210"
                value={phone}
                onChange={(event) => {
                  setPhone(event.target.value);
                  setProblem(null);
                  send.reset();
                }}
              />
            )}
          </Field>
        </div>
        <Button type="submit" variant="primary" disabled={send.isPending} className="mb-5">
          {send.isPending ? "Sending…" : "Send test"}
        </Button>
      </form>
      {problem !== null && (
        <p role="alert" className="mt-1 text-sm text-bad">
          {problem}
        </p>
      )}
      {send.isError && (
        <div className="mt-2">
          <ErrorNotice error={send.error} />
        </div>
      )}
      {send.isSuccess && (
        <p role="status" className="mt-1 text-sm text-good">
          Added to the list below.
        </p>
      )}
    </Card>
  );
}

function MessageItem({
  message,
  zone,
  canRetry,
  retrying,
  onRetry,
}: {
  message: Message;
  zone: string;
  canRetry: boolean;
  retrying: boolean;
  onRetry: () => void;
}) {
  const status = STATUSES[message.status];
  const retryable = message.status === "failed" || message.status === "not_sent";
  const facts = [`Created ${formatDateTime(message.created_at, zone)}`];
  if (message.sent_at !== null) facts.push(`sent ${formatDateTime(message.sent_at, zone)}`);
  if (message.appointment_at !== null) {
    facts.push(`appointment ${formatDateTime(message.appointment_at, zone)}`);
  }
  if (message.attempts > 1) facts.push(`${String(message.attempts)} tries`);

  return (
    <li className="flex flex-wrap items-start gap-x-4 gap-y-2 py-3">
      <div className="min-w-0 flex-1 space-y-1.5 text-sm">
        <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="font-medium">{message.recipient_name ?? message.to_phone}</span>
          {message.recipient_name !== null && (
            <span className="text-ink-2">{message.to_phone}</span>
          )}
          <Badge>{KINDS[message.kind]}</Badge>
          <Badge tone={status.tone}>{status.label}</Badge>
        </p>
        <p className="rounded-lg bg-sunken px-3 py-2 text-ink">{message.body}</p>
        {message.error !== null && (
          <p className={message.status === "failed" ? "text-bad" : "text-ink-2"}>{message.error}</p>
        )}
        <p className="text-xs text-muted">{facts.join(" · ")}</p>
      </div>
      {retryable && canRetry && (
        <Button disabled={retrying} onClick={onRetry}>
          Send again
        </Button>
      )}
    </li>
  );
}

export function MessagesPage() {
  const me = useSignedIn();
  const zone = me.tenant.timezone;
  const [filter, setFilter] = useState<MessageStatus | "all">("all");
  const sender = useSender();
  const messages = useMessages(filter === "all" ? undefined : filter);
  const retry = useRetryMessage();
  const sends = sender.data?.sends ?? false;

  return (
    <>
      <PageHeader
        title="Messages"
        description="Texts to patients: booking confirmations, changes and a reminder the day before."
      />
      <div className="mb-4 grid items-start gap-4 lg:grid-cols-2">
        {sender.isError && (
          <ErrorNotice error={sender.error} retry={() => void sender.refetch()} />
        )}
        {sender.isPending && <Loading />}
        {sender.data !== undefined && <SenderCard sender={sender.data} />}
        <TestMessageForm sends={sends} />
      </div>
      {retry.isError && (
        <div className="mb-3">
          <ErrorNotice error={retry.error} />
        </div>
      )}
      <Card
        title="Outbox"
        actions={
          <div className="w-44">
            <Select
              aria-label="Show"
              value={filter}
              onChange={(event) => {
                if (isFilter(event.target.value)) setFilter(event.target.value);
              }}
            >
              {FILTERS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </Select>
          </div>
        }
      >
        {messages.isError && (
          <ErrorNotice error={messages.error} retry={() => void messages.refetch()} />
        )}
        {messages.isPending && <Loading />}
        {messages.data?.length === 0 && (
          <Empty>
            {filter === "all"
              ? "No texts yet. One is written each time a booking is made, moved or cancelled."
              : "Nothing here."}
          </Empty>
        )}
        {messages.data !== undefined && messages.data.length > 0 && (
          <ul aria-label="Messages" className="divide-y divide-line">
            {messages.data.map((message) => (
              <MessageItem
                key={message.id}
                message={message}
                zone={zone}
                canRetry={sends}
                retrying={retry.isPending}
                onRetry={() => {
                  retry.mutate(message.id);
                }}
              />
            ))}
          </ul>
        )}
      </Card>
    </>
  );
}
