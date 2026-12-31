import { useEffect, useRef, useState } from "react";
import type { SubmitEvent } from "react";
import { Link } from "react-router";

import { useSignedIn } from "../auth/session";
import { Bubble, Note } from "../components/Conversation";
import { HeadsetIcon, MicIcon, PhoneIcon } from "../components/icons";
import { Button, Card, Field, PageHeader, TextInput } from "../components/ui";
import { formatMs } from "../lib/format";
import { motionAllowed } from "../lib/motion";
import { normalizePhone } from "../lib/phone";
import { useVoiceCall } from "../lib/voiceCall";
import type { Activity, CallPhase, TranscriptLine } from "../lib/voiceCall";

const MADE_UP_NUMBER = "+91 90000 00001";

const SAYING: Record<Activity, string> = {
  listening: "Listening. Go ahead and speak.",
  hearing: "Hearing you…",
  thinking: "Thinking…",
  speaking: "Speaking…",
};

function statusOf(phase: CallPhase, activity: Activity): string {
  switch (phase) {
    case "idle":
      return "Ready when you are.";
    case "starting":
      return "Starting the microphone…";
    case "loading":
      return "Connecting… The first call after a restart can take a minute.";
    case "live":
      return SAYING[activity];
    case "ended":
      return "Call ended.";
  }
}

const NOTE_TONES = { plain: "text-ink-2", warn: "text-warn", bad: "text-bad" } as const;

function Line({ line }: { line: TranscriptLine }) {
  if (line.kind === "note") return <Note tone={NOTE_TONES[line.tone]}>{line.text}</Note>;
  return (
    <Bubble who={line.kind === "agent" ? "Receptionist" : "You"} mine={line.kind === "agent"}>
      {line.text}
    </Bubble>
  );
}

/** Five bars that rise with your voice, so you can see the microphone hears you. */
function MicMeter({ read, on }: { read: () => number; on: boolean }) {
  const bars = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const box = bars.current;
    if (!box) return;
    const shape = [0.45, 0.75, 1, 0.75, 0.45];
    const show = (level: number) => {
      Array.from(box.children).forEach((bar, index) => {
        const height = 0.15 + 0.85 * level * (shape[index] ?? 1);
        (bar as HTMLElement).style.transform = `scaleY(${height.toFixed(3)})`;
      });
    };
    if (!on || !motionAllowed()) {
      show(0);
      return;
    }
    let frame = 0;
    let drawn = 0;
    let level = 0;
    const tick = (now: number) => {
      frame = requestAnimationFrame(tick);
      if (now - drawn < 1000 / 30) return;
      drawn = now;
      const heard = read();
      level += (heard - level) * (heard > level ? 0.6 : 0.25);
      show(level);
    };
    frame = requestAnimationFrame(tick);
    return () => {
      cancelAnimationFrame(frame);
    };
  }, [read, on]);

  return (
    <div aria-hidden="true" className={`mt-3 flex items-center gap-2 ${on ? "text-accent" : "text-muted"}`}>
      <MicIcon />
      <div ref={bars} className="flex h-6 items-end gap-1">
        {[0, 1, 2, 3, 4].map((bar) => (
          <span key={bar} className="mic-bar h-full w-1.5 rounded-full bg-current" />
        ))}
      </div>
    </div>
  );
}

export function TestCallPage() {
  const me = useSignedIn();
  const call = useVoiceCall();
  const [phone, setPhone] = useState(MADE_UP_NUMBER);
  const [phoneProblem, setPhoneProblem] = useState<string | null>(null);
  const log = useRef<HTMLDivElement>(null);
  const busy = call.phase === "starting" || call.phase === "loading" || call.phase === "live";
  const lineCount = call.lines.length;

  // Keep the newest words in view.
  useEffect(() => {
    const box = log.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [lineCount, call.partial]);

  function startCall(event: SubmitEvent) {
    event.preventDefault();
    const number = normalizePhone(phone);
    if (number === null) {
      setPhoneProblem("Enter the number with its country code, for example +91 98765 43210.");
      return;
    }
    setPhoneProblem(null);
    void call.start(number);
  }

  const empty = lineCount === 0 && call.partial === "";

  return (
    <>
      <PageHeader
        title="Test call"
        description={
          me.tenant.guest_until === null
            ? `Call ${me.tenant.name}'s receptionist from this computer, the way a patient would on the phone.`
            : `Call ${me.tenant.name}'s receptionist from this computer, the way a patient would on the phone. Guests share a few test calls a day, so keep it short.`
        }
      />
      <div className="grid gap-6 lg:grid-cols-[minmax(0,21rem)_minmax(0,1fr)] lg:items-start">
        <Card>
          <div className="flex flex-col items-center pt-2 text-center">
            <div
              className="call-orb grid size-28 place-items-center rounded-full bg-accent-soft text-accent"
              data-activity={call.phase === "live" ? call.activity : "idle"}
            >
              <HeadsetIcon width={46} height={46} strokeWidth={1.5} />
            </div>
            <p className="mt-4 font-semibold">AI receptionist</p>
            <p role="status" className="mt-1 min-h-10 max-w-64 text-sm text-ink-2">
              {statusOf(call.phase, call.activity)}
            </p>
            <MicMeter read={call.micLevel} on={call.phase === "live"} />
          </div>

          <form onSubmit={startCall} className="mt-5 space-y-3" noValidate>
            <Field
              label="Caller's phone number"
              hint="With the country code. Use a made-up number: bookings are saved under it."
            >
              {(id) => (
                <TextInput
                  id={id}
                  type="tel"
                  inputMode="tel"
                  autoComplete="off"
                  value={phone}
                  disabled={busy}
                  aria-invalid={phoneProblem !== null}
                  onChange={(event) => {
                    setPhone(event.target.value);
                  }}
                />
              )}
            </Field>
            {phoneProblem !== null && (
              <p role="alert" className="text-sm text-bad">
                {phoneProblem}
              </p>
            )}
            {/* Separate keys: reusing one button would turn the End click into a Start. */}
            {busy ? (
              <Button key="end" variant="danger" className="w-full py-2.5" onClick={call.end}>
                <PhoneIcon className="rotate-[135deg]" />
                End call
              </Button>
            ) : (
              <Button key="start" type="submit" variant="primary" className="w-full py-2.5">
                <PhoneIcon />
                {call.phase === "ended" ? "Call again" : "Start call"}
              </Button>
            )}
          </form>

          {call.problem !== null && (
            <div
              role="alert"
              className="mt-4 rounded-lg border border-line bg-bad-soft px-3 py-2 text-sm text-bad"
            >
              {call.problem}
            </div>
          )}

          <ul className="mt-5 list-disc space-y-1.5 border-t border-line pt-4 pl-4 text-xs text-ink-2">
            <li>Use Chrome or Edge. Headphones stop the receptionist from hearing itself.</li>
            <li>Bookings made here are real: they appear under Bookings like any other.</li>
          </ul>
        </Card>

        <Card
          title="Conversation"
          description="What you say and what the receptionist answers, as it happens."
        >
          <div
            ref={log}
            role="log"
            aria-label="Conversation"
            className="max-h-[60vh] min-h-72 space-y-3 overflow-y-auto pr-1"
          >
            {empty && (
              <p className="grid min-h-64 place-items-center text-center text-sm text-ink-2">
                {busy
                  ? "Connecting… the receptionist will greet you first."
                  : "Press Start call. The receptionist answers and greets you first."}
              </p>
            )}
            {call.lines.map((line) => (
              <Line key={line.id} line={line} />
            ))}
            {call.partial !== "" && (
              <Bubble who="You" mine={false} faded>
                {`${call.partial}…`}
              </Bubble>
            )}
          </div>
          {call.timing !== null && (
            <p className="tabular mt-4 border-t border-line pt-3 text-xs text-muted">
              Last reply started {formatMs(call.timing.total)} after you stopped talking: waiting for
              silence {formatMs(call.timing.silence)} · speech to text {formatMs(call.timing.stt)} ·
              thinking {formatMs(call.timing.agent)} · voice {formatMs(call.timing.firstAudio)}
            </p>
          )}
          {call.phase === "ended" && call.callId !== null && (
            <p className="mt-3 text-sm">
              <Link to={`/calls/${call.callId}`} className="font-medium text-accent hover:underline">
                Open this call in Calls →
              </Link>
            </p>
          )}
        </Card>
      </div>
    </>
  );
}
