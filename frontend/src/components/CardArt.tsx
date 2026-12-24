import { useEffect, useId, useRef, useState } from "react";
import type { ReactNode } from "react";

import { motionAllowed } from "../lib/motion";

/**
 * Artwork for the landing page's feature cards, drawn in dots and gold light so the page
 * needs no photos or video files. The first two are little looping scenes: a caller on the
 * phone, and a booking made in a few messages. They play only while on screen, and show
 * their last frame when motion is turned down.
 */
export type ArtKind = "voice" | "chat" | "calendar" | "handoff";

const DOTS = {
  strokeDasharray: "0 9",
  strokeLinecap: "round" as const,
  fill: "none",
};
const STEP_MS = 1150;
const SCENE_STEPS: Record<ArtKind, number> = {
  voice: 10,
  chat: 10,
  calendar: 10,
  handoff: 10,
};

/** Counts through a scene's steps while it is on screen, then starts over. */
function useScene(count: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [step, setStep] = useState(count - 1);

  useEffect(() => {
    const element = ref.current;
    if (
      !element ||
      count <= 1 ||
      !motionAllowed() ||
      typeof IntersectionObserver !== "function"
    ) {
      return;
    }
    let timer = 0;
    const play = () => {
      if (timer) return;
      setStep(0);
      timer = window.setInterval(() => {
        setStep((current) => (current + 1) % count);
      }, STEP_MS);
    };
    const pause = () => {
      window.clearInterval(timer);
      timer = 0;
    };
    const watcher = new IntersectionObserver(
      ([entry]) => {
        if (entry?.isIntersecting) play();
        else pause();
      },
      { threshold: 0.35 },
    );
    watcher.observe(element);
    return () => {
      watcher.disconnect();
      pause();
    };
  }, [count]);

  return [ref, step] as const;
}

function Bubble({
  on,
  from,
  children,
}: {
  on: boolean;
  from: "caller" | "agent";
  children: ReactNode;
}) {
  return (
    <div className={`msg msg-${from}${on ? " is-on" : ""}`}>
      <div>
        <p>{children}</p>
      </div>
    </div>
  );
}

function Typing({ on }: { on: boolean }) {
  return (
    <div className={`msg msg-agent${on ? " is-on" : ""}`}>
      <div>
        <p className="typing">
          <i />
          <i />
          <i />
        </p>
      </div>
    </div>
  );
}

/** A caller with a phone to their ear: the phone rings, they talk, the receptionist answers. */
function Person({ step }: { step: number }) {
  const ringing = step === 0;
  const talking = step === 3 || step === 4;
  const answering = step === 2 || step === 6 || step === 7;
  const state = [
    ringing && "ringing",
    talking && "talking",
    answering && "answering",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <g className={`person ${state}`}>
      <defs>
        <linearGradient id="shirt" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#6f9c80" />
          <stop offset="1" stopColor="#2c5442" />
        </linearGradient>
      </defs>
      <path
        d="M14,340 C14,282 50,256 88,256 C126,256 162,282 162,340 Z"
        fill="url(#shirt)"
      />
      <rect x="76" y="224" width="24" height="38" rx="10" fill="#c3936e" />
      <circle cx="88" cy="198" r="34" fill="#e2b48e" />
      <path
        d="M53,204 C48,163 72,151 92,153 C117,155 127,170 123,190 C114,178 101,173 88,174 C73,175 61,184 57,208 Z"
        fill="#1f2d26"
      />
      <circle cx="73" cy="209" r="5" fill="#e98f7a" opacity="0.35" />
      <circle cx="105" cy="209" r="5" fill="#e98f7a" opacity="0.35" />
      <g className="eyes">
        <path d="M74,199 q4,-3.5 8,0" />
        <path d="M95,199 q4,-3.5 8,0" />
      </g>
      <ellipse
        className="mouth"
        cx="89"
        cy="215"
        rx="5.5"
        ry="2.2"
        fill="#8a3f30"
      />
      <path
        d="M150,340 C158,298 142,262 127,240"
        stroke="#4c7a60"
        strokeWidth="20"
        strokeLinecap="round"
        fill="none"
      />
      <ellipse cx="125" cy="226" rx="10" ry="12" fill="#e2b48e" />
      <g className="phone">
        <g transform="rotate(14 121 200)">
          <rect
            x="112"
            y="178"
            width="17"
            height="40"
            rx="5"
            fill="#0e1c15"
            stroke="#f6cd70"
            strokeWidth="1.5"
          />
          <rect
            className="phone-glow"
            x="115"
            y="183"
            width="11"
            height="26"
            rx="3"
            fill="#f6cd70"
          />
        </g>
      </g>
      <g
        className="sound"
        stroke="#f6cd70"
        strokeWidth="2.6"
        strokeLinecap="round"
        fill="none"
      >
        <path className="w1" d="M141,182 a10,10 0 0 1 0,18" />
        <path className="w2" d="M149,175 a18,18 0 0 1 0,32" />
        <path className="w3" d="M157,168 a26,26 0 0 1 0,46" />
      </g>
    </g>
  );
}

function VoiceOverlay({ step }: { step: number }) {
  const seconds = String(Math.max(0, step - 1) * 2 + 1).padStart(2, "0");
  return (
    <>
      <span className={step === 0 ? "call-pill is-ringing" : "call-pill"}>
        <i />
        {step === 0 ? "Incoming call" : `On call 00:${seconds}`}
      </span>
      <div className="chat">
        <Typing on={step === 1} />
        <Bubble on={step >= 2} from="agent">
          Hello! How can I help?
        </Bubble>
        <Bubble on={step >= 4} from="caller">
          I&apos;d like to see a doctor.
        </Bubble>
        <Typing on={step === 5} />
        <Bubble on={step >= 6} from="agent">
          Sure. Which day suits you?
        </Bubble>
      </div>
    </>
  );
}

function ChatOverlay({ step }: { step: number }) {
  return (
    <div className="chat chat-tall">
      <Bubble on from="caller">
        A consultation on Thursday?
      </Bubble>
      <Typing on={step === 1} />
      <Bubble on={step >= 2} from="agent">
        Dr. Rao is free at 11 AM. Shall I book it?
      </Bubble>
      <Bubble on={step >= 3} from="caller">
        Yes, for Meera.
      </Bubble>
      <Typing on={step === 4} />
      <div className={`msg msg-ticket${step >= 5 ? " is-on" : ""}`}>
        <div>
          <div className="ticket">
            <svg viewBox="0 0 36 36" aria-hidden="true" focusable="false">
              <circle
                className="tick-ring"
                cx="18"
                cy="18"
                r="15"
                pathLength="100"
              />
              <path
                className="tick"
                d="M11,18.5 l5,5 l9,-10"
                pathLength="100"
              />
            </svg>
            <span>
              <b>Booked</b>
              <small>Thu 24 · 11:00 AM</small>
              <small>Meera · Dr. Rao</small>
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}

function ridgePath(row: number): string {
  const base = 210 + row * 14;
  const lift = 1 - row / 16;
  const points: string[] = [];
  for (let x = -10; x <= 310; x += 8) {
    const peak =
      80 * Math.exp(-(((x - 168) / 62) ** 2)) +
      40 * Math.exp(-(((x - 60) / 50) ** 2));
    const y = base - peak * lift + 5 * Math.sin(x / 23 + row);
    points.push(`${x},${y.toFixed(1)}`);
  }
  return `M${points.join(" L")}`;
}

function Ridges() {
  return (
    <g opacity="0.55">
      {Array.from({ length: 11 }, (_, row) => (
        <path
          key={row}
          d={ridgePath(row)}
          stroke="#dfe8d6"
          strokeOpacity={0.2 + row * 0.04}
          strokeWidth="2.4"
          {...DOTS}
        />
      ))}
    </g>
  );
}

const TICK = (
  <svg
    className="mini-tick"
    viewBox="0 0 16 16"
    aria-hidden="true"
    focusable="false"
  >
    <path d="M3.5,8.5 l3,3 l6,-7" />
  </svg>
);

type Slot = "free" | "held" | "clash" | "booked";

function SlotRow({
  time,
  state,
  who,
}: {
  time: string;
  state: Slot;
  who: string;
}) {
  const label = {
    free: "Free",
    held: `Held for ${who}`,
    clash: `Held for ${who}`,
    booked: `Booked · ${who}`,
  }[state];
  return (
    <li className={`slot is-${state}`}>
      <span>{time}</span>
      <em>
        {state === "booked" && TICK}
        {label}
      </em>
    </li>
  );
}

const SLOT_EVENTS = [
  "Two callers ring at the same moment.",
  "Meera asks for 11:00. It is held for her.",
  "Arjun asks for 11:00 too. It is taken.",
  "Arjun is offered 11:30 instead.",
  "Meera says yes. Booked.",
  "Arjun says yes. Booked.",
  "Two callers, no double booking.",
];

/** Two callers want the same time: one gets it, the other is offered the next one. */
function SlotsOverlay({ step }: { step: number }) {
  const eleven: Slot =
    step >= 4 ? "booked" : step === 2 ? "clash" : step >= 1 ? "held" : "free";
  const half: Slot = step >= 5 ? "booked" : step >= 3 ? "held" : "free";
  const event = SLOT_EVENTS[Math.min(step, SLOT_EVENTS.length - 1)] ?? "";
  return (
    <div className="slots">
      <p className="slots-day">Thursday 24 · Dr. Rao</p>
      <ul>
        <li className="slot is-taken">
          <span>10:30</span>
          <em>Booked</em>
        </li>
        <SlotRow time="11:00" state={eleven} who="Meera" />
        <SlotRow time="11:30" state={half} who={step >= 3 ? "Arjun" : ""} />
      </ul>
      <p key={event} className="slot-event">
        {event}
      </p>
    </div>
  );
}

/** A medical question goes to the staff inbox, and someone takes it. */
function HandoffOverlay({ step }: { step: number }) {
  const taken = step >= 5;
  return (
    <div className="chat chat-tall">
      <Bubble on from="caller">
        Should I stop my blood pressure tablets?
      </Bubble>
      <Typing on={step === 1} />
      <Bubble on={step >= 2} from="agent">
        That needs our staff. Connecting you now.
      </Bubble>
      <div className={`msg msg-ticket${step >= 3 ? " is-on" : ""}`}>
        <div>
          <div className={taken ? "inbox is-taken" : "inbox"}>
            <span className="inbox-head">Staff inbox</span>
            <b>Medical question</b>
            <small>Kavya · just now</small>
            <span className="inbox-state">
              {taken ? TICK : <i />}
              {taken ? "Taken by Nurse Asha" : "Waiting for staff"}
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}

/** Faint dotted arcs behind the handoff scene. */
function Arcs() {
  return (
    <g opacity="0.35">
      {[0, 1, 2, 3].map((i) => (
        <path
          key={i}
          d={`M${40 - i * 20},${330 + i * 6} C${110 - i * 10},${190 - i * 30} ${190 + i * 10},${190 - i * 30} ${260 + i * 20},${330 + i * 6}`}
          stroke={i === 1 ? "#f6cd70" : "#dfe8d6"}
          strokeWidth="2.4"
          {...DOTS}
        />
      ))}
    </g>
  );
}

export function CardArt({
  kind,
  children,
}: {
  kind: ArtKind;
  children: ReactNode;
}) {
  const id = useId().replaceAll(":", "");
  const [ref, step] = useScene(SCENE_STEPS[kind]);
  return (
    <div ref={ref} className="card-art">
      <svg
        aria-hidden="true"
        viewBox="0 0 300 400"
        preserveAspectRatio="xMidYMid slice"
        focusable="false"
      >
        <defs>
          <linearGradient id={`${id}-bg`} x1="0" y1="0" x2="0.3" y2="1">
            <stop offset="0" stopColor="#24493a" />
            <stop offset="1" stopColor="#0a1710" />
          </linearGradient>
          <radialGradient id={`${id}-glow`} cx="0.55" cy="0.35" r="0.6">
            <stop offset="0" stopColor="#f3c969" stopOpacity="0.38" />
            <stop offset="1" stopColor="#f3c969" stopOpacity="0" />
          </radialGradient>
          <linearGradient id={`${id}-shade`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0.5" stopColor="#06110b" stopOpacity="0" />
            <stop offset="1" stopColor="#06110b" stopOpacity="0.95" />
          </linearGradient>
        </defs>
        <rect width="300" height="400" fill={`url(#${id}-bg)`} />
        <rect width="300" height="400" fill={`url(#${id}-glow)`} />
        {kind === "voice" && <Person step={step} />}
        {kind === "chat" && <Ridges />}
        {kind === "calendar" && <Ridges />}
        {kind === "handoff" && <Arcs />}
        <rect width="300" height="400" fill={`url(#${id}-shade)`} />
      </svg>
      <div className="scene" aria-hidden="true">
        {kind === "voice" && <VoiceOverlay step={step} />}
        {kind === "chat" && <ChatOverlay step={step} />}
        {kind === "calendar" && <SlotsOverlay step={step} />}
        {kind === "handoff" && <HandoffOverlay step={step} />}
      </div>
      {children}
    </div>
  );
}

/** Dotted waves drifting behind a light section, like wind over a field. */
export function WaveDots() {
  const lines = Array.from({ length: 16 }, (_, i) => {
    const points: string[] = [];
    for (let x = -40; x <= 1480; x += 24) {
      const y =
        120 +
        i * 26 +
        38 * Math.sin(x / 210 + i * 0.35) +
        22 * Math.sin(x / 97 - i * 0.6) * (i / 16);
      points.push(`${x},${y.toFixed(1)}`);
    }
    return `M${points.join(" L")}`;
  });
  return (
    <svg
      className="wave-dots"
      viewBox="0 0 1440 640"
      preserveAspectRatio="xMidYMid slice"
      aria-hidden="true"
      focusable="false"
    >
      {lines.map((d, i) => (
        <path
          key={i}
          className="wave-line"
          style={{ animationDuration: `${14 + (i % 5) * 3}s` }}
          d={d}
          stroke="#1f4d3a"
          strokeOpacity={0.07 + (i % 4) * 0.025}
          strokeWidth="2.4"
          {...DOTS}
          strokeDasharray="0 10"
        />
      ))}
    </svg>
  );
}
