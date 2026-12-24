import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";

import { motionAllowed } from "../lib/motion";

/**
 * "The life of a call": the section stays on screen while the visitor scrolls, and the
 * scrolling plays one call from the first ring to the booking landing in the week calendar.
 * Scrolling back rewinds it. With motion turned down it is simply shown finished.
 */

const STEPS = [
  {
    title: "The phone rings",
    text: "A patient calls at 9 PM. The receptionist answers on the first ring.",
  },
  {
    title: "A warm hello",
    text: "It greets the caller and says what the clinic offers.",
  },
  { title: "The right service", text: "The caller wants a check-up." },
  {
    title: "The right doctor",
    text: "Two doctors do check-ups, so it asks which one.",
  },
  {
    title: "A time that's free",
    text: "It offers only times the doctor really has free.",
  },
  {
    title: "Booked",
    text: "The caller says yes, and the booking is confirmed.",
  },
  {
    title: "On your calendar",
    text: "It lands in the clinic's week view straight away.",
  },
];
const LAST = STEPS.length - 1;

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"];
/** Bookings already in the week: day, first row and length in half-hour rows, doctor. */
const EXISTING: [number, number, number, "mehta" | "rao"][] = [
  [0, 1, 2, "rao"],
  [0, 6, 1, "mehta"],
  [1, 3, 2, "mehta"],
  [2, 0, 1, "rao"],
  [2, 3, 1, "mehta"],
  [3, 2, 1, "rao"],
  [3, 5, 2, "mehta"],
  [4, 1, 1, "mehta"],
  [4, 4, 2, "rao"],
];
const HOURS = ["2 PM", "3 PM", "4 PM", "5 PM"];
/** Where the new booking lands: Wednesday, 4:30 PM. */
const TARGET = { day: 2, row: 5 };

function Bubble({
  on,
  from,
  delay,
  children,
}: {
  on: boolean;
  from: "caller" | "agent";
  delay?: boolean;
  children: ReactNode;
}) {
  return (
    <div
      className={`msg msg-${from}${on ? " is-on" : ""}${delay ? " is-late" : ""}`}
    >
      <div>
        <p>{children}</p>
      </div>
    </div>
  );
}

function Ticket() {
  return (
    <div className="ticket">
      <svg viewBox="0 0 36 36" aria-hidden="true" focusable="false">
        <circle className="tick-ring" cx="18" cy="18" r="15" pathLength="100" />
        <path className="tick" d="M11,18.5 l5,5 l9,-10" pathLength="100" />
      </svg>
      <span>
        <b>Booked</b>
        <small>Check-up · Wed 4:30 PM</small>
        <small>Dr. Mehta</small>
      </span>
    </div>
  );
}

function Phone({ step }: { step: number }) {
  return (
    <div className="phone-frame">
      <div className="phone-notch" />
      <div className="phone-status">
        <span>{step === 0 ? "Incoming call" : "On call"}</span>
        <span>9:02 PM</span>
      </div>
      <div className={step === 0 ? "phone-ring is-on" : "phone-ring"}>
        <span className="ring-dot" />
        <b>Patient calling…</b>
        <small>Answered on the first ring</small>
      </div>
      <div className="phone-chat">
        <Bubble on={step >= 1} from="agent">
          Hello! We offer check-ups, consultations and physiotherapy. How can I
          help?
        </Bubble>
        <Bubble on={step >= 2} from="caller">
          I&apos;d like a check-up.
        </Bubble>
        <Bubble on={step >= 3} from="agent">
          Dr. Mehta or Dr. Rao?
        </Bubble>
        <Bubble on={step >= 3} from="caller" delay>
          Dr. Mehta, please.
        </Bubble>
        <Bubble on={step >= 4} from="agent">
          Wednesday is free at 9:30, 2:30 or 4:30.
        </Bubble>
        <Bubble on={step >= 4} from="caller" delay>
          4:30 works.
        </Bubble>
        <div className={`msg msg-ticket${step >= 5 ? " is-on" : ""}`}>
          <div>
            <div className="ticket-slot" data-ticket-source>
              <Ticket />
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function Week({ step }: { step: number }) {
  return (
    <div className={step >= LAST ? "week is-live" : "week"}>
      <div className="week-head">
        <b>This week</b>
        <span>
          <i className="dot-mehta" /> Dr. Mehta <i className="dot-rao" /> Dr.
          Rao
        </span>
      </div>
      <div className="week-grid">
        <span />
        {DAYS.map((day) => (
          <span key={day} className="week-day">
            {day}
          </span>
        ))}
        <div className="week-hours">
          {HOURS.map((hour) => (
            <span key={hour}>{hour}</span>
          ))}
        </div>
        {DAYS.map((day, d) => (
          <div key={day} className="week-col">
            {EXISTING.filter(([at]) => at === d).map(
              ([, row, length, doctor]) => (
                <span
                  key={row}
                  className={`week-block is-${doctor}`}
                  style={{ "--row": row, "--len": length } as CSSProperties}
                />
              ),
            )}
            {d === TARGET.day && (
              <span
                className="week-block is-new"
                data-ticket-target
                style={{ "--row": TARGET.row, "--len": 1 } as CSSProperties}
              >
                Check-up
              </span>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}

export function CallStory() {
  const section = useRef<HTMLElement>(null);
  const stage = useRef<HTMLDivElement>(null);
  const [moving] = useState(motionAllowed);
  const [step, setStep] = useState(moving ? 0 : LAST);
  const flyer = useRef<HTMLDivElement>(null);
  const [flown, setFlown] = useState(false);
  if (step >= LAST && !flown) setFlown(true);

  // Scrolling through the section picks the step.
  useEffect(() => {
    const element = section.current;
    if (!moving || !element) return;
    let queued = 0;
    const update = () => {
      queued = 0;
      const box = element.getBoundingClientRect();
      const travel = Math.max(1, box.height - window.innerHeight);
      const progress = Math.min(1, Math.max(0, -box.top / travel));
      element.style.setProperty("--story", progress.toFixed(3));
      setStep(Math.min(LAST, Math.floor(progress * STEPS.length * 0.999)));
    };
    const onScroll = () => {
      if (!queued) queued = requestAnimationFrame(update);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    window.addEventListener("resize", onScroll);
    return () => {
      window.removeEventListener("scroll", onScroll);
      window.removeEventListener("resize", onScroll);
      cancelAnimationFrame(queued);
    };
  }, [moving]);

  // The flying ticket starts on the phone's ticket and ends on the calendar slot.
  useLayoutEffect(() => {
    const box = stage.current;
    const ticket = flyer.current;
    if (!moving || !box || !ticket) return;
    const measure = () => {
      const from = box
        .querySelector("[data-ticket-source]")
        ?.getBoundingClientRect();
      const to = box
        .querySelector("[data-ticket-target]")
        ?.getBoundingClientRect();
      const origin = box.getBoundingClientRect();
      if (!from || !to || from.width === 0) return;
      ticket.style.left = `${(from.left - origin.left).toFixed(1)}px`;
      ticket.style.top = `${(from.top - origin.top).toFixed(1)}px`;
      ticket.style.width = `${from.width.toFixed(1)}px`;
      ticket.style.setProperty(
        "--fly-x",
        `${(to.left - from.left).toFixed(1)}px`,
      );
      ticket.style.setProperty(
        "--fly-y",
        `${(to.top - from.top).toFixed(1)}px`,
      );
      ticket.style.setProperty("--fly-sx", (to.width / from.width).toFixed(3));
      ticket.style.setProperty(
        "--fly-sy",
        (to.height / from.height).toFixed(3),
      );
    };
    measure();
    window.addEventListener("resize", measure);
    return () => {
      window.removeEventListener("resize", measure);
    };
  }, [moving, step]);

  const current = STEPS[step] ?? STEPS[LAST];
  return (
    <section
      id="how"
      ref={section}
      className={moving ? "story is-pinned" : "story"}
      aria-labelledby="story-title"
    >
      <div className="story-sticky">
        <div className="inner story-grid">
          <div className="story-side">
            <p className="story-eyebrow">How it works</p>
            <h2 id="story-title">
              The life of <em>a call</em>
            </h2>
            <ol className="story-steps">
              {STEPS.map((item, i) => (
                <li
                  key={item.title}
                  className={i <= step ? "is-done" : undefined}
                  aria-current={i === step ? "step" : undefined}
                >
                  <b>{item.title}</b>
                  <span>{item.text}</span>
                </li>
              ))}
            </ol>
            {current && (
              <p key={current.title} className="story-now" aria-hidden="true">
                <b>{current.title}</b> {current.text}
              </p>
            )}
            <div className="story-bar" aria-hidden="true">
              <span />
            </div>
          </div>
          <div
            ref={stage}
            className={`story-stage is-step-${String(step)}`}
            aria-hidden="true"
          >
            <Phone step={step} />
            <Week step={step} />
            {moving && (
              <div
                ref={flyer}
                className={
                  step >= LAST
                    ? "ticket-flyer is-flown"
                    : flown
                      ? "ticket-flyer is-back"
                      : "ticket-flyer"
                }
              >
                <Ticket />
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
