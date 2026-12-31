import { useCallback, useEffect, useRef, useState } from "react";

import { CallStory } from "../components/CallStory";
import { CardArt, WaveDots } from "../components/CardArt";
import { DashboardRise } from "../components/DashboardRise";
import { HearButton, SpokenLine } from "../components/HearIt";
import type { ArtKind } from "../components/CardArt";
import { CheckIcon } from "../components/icons";
import { Mark, SiteNav } from "../components/SiteNav";
import { Terrain } from "../components/Terrain";
import { TransitionLink } from "../components/TransitionLink";
import { useGuestVisit } from "../auth/useGuestVisit";
import { useGreeting } from "../lib/greeting";
import { motionAllowed } from "../lib/motion";

const SLIDES: {
  art: ArtKind;
  tag: string;
  title: string;
  text: string;
  summary: string;
}[] = [
  {
    art: "voice",
    tag: "Voice",
    title: "Answers in a second",
    text: "Greets every caller, knows returning patients by name and lists your services.",
    summary:
      "Every call is picked up, day or night, by a receptionist that never puts anyone on hold.",
  },
  {
    art: "chat",
    tag: "Booking",
    title: "Booked in one call",
    text: "Service, doctor, day, time and name, read back and confirmed before anything is saved.",
    summary:
      "It asks only what it needs, offers the free times and books once the caller says yes.",
  },
  {
    art: "calendar",
    tag: "Calendar",
    title: "No double bookings",
    text: "A time is held while the caller decides, so two people can never get the same slot.",
    summary:
      "Your doctors' real hours and time off decide what is offered. The AI cannot overrule them.",
  },
  {
    art: "handoff",
    tag: "Handoff",
    title: "Your staff, when it matters",
    text: "Medical questions, urgent calls and anyone who asks for a person go to your team.",
    summary:
      "Tricky calls are passed on with the reason, so your staff know what each caller needs.",
  },
];

const STACK = [
  {
    title: "Calls you can replay",
    text: "Read any call step by step: what the caller said, what the receptionist did and why.",
    where: "Calls",
  },
  {
    title: "Your week at a glance",
    text: "Day and week calendars for every doctor, each in a colour of their own.",
    where: "Bookings",
  },
  {
    title: "Handoffs in one inbox",
    text: "Calls passed to staff wait with their reason until someone takes them.",
    where: "Handoffs",
  },
  {
    title: "Requests from your doctors",
    text: "Doctors ask to move a booking; owners and managers approve it in one click.",
    where: "Requests",
  },
];

const STATS = [
  { value: "24/7", label: "Answering calls" },
  { value: "1 call", label: "To book a visit" },
  { value: "0", label: "Double bookings" },
];

const STEPS = [
  {
    title: "Sign up your clinic",
    text: "Your clinic gets its own private space and you become its owner.",
  },
  {
    title: "Add services, doctors and hours",
    text: "The receptionist only offers times your doctors really work.",
  },
  {
    title: "Try a call in your browser",
    text: "Talk to it like a patient and watch the booking appear.",
  },
];

const TRUST = [
  "Each clinic's data is locked to that clinic by the database itself.",
  "Passwords are stored scrambled with Argon2, never as text.",
  "Caller audio is never saved; only the written conversation is kept.",
  "The AI can only ask for bookings; your clinic's rules decide.",
];

const pad = (n: number) => String(n).padStart(2, "0");

/**
 * The page's motion: sections rise in as they scroll into view, the hero drifts away as the
 * page scrolls, cards tilt toward the pointer and the dashboard card in the middle of the
 * screen lights up. Nothing moves when the visitor has asked for less motion.
 */
function useLandingMotion(
  root: React.RefObject<HTMLDivElement | null>,
  onStack: (i: number) => void,
) {
  useEffect(() => {
    const page = root.current;
    if (!page || typeof IntersectionObserver !== "function") return;
    const moving = motionAllowed();
    const cleanups: (() => void)[] = [];

    if (moving) {
      // Data attributes, not classes: React rewrites a class list whenever it redraws an element
      // (the feature cards redraw as they slide), which wiped the marks and hid the cards again.
      page.setAttribute("data-motion", "");
      const reveal = new IntersectionObserver(
        (entries) => {
          for (const entry of entries) {
            if (entry.isIntersecting) {
              entry.target.setAttribute("data-shown", "");
              reveal.unobserve(entry.target);
            }
          }
        },
        { rootMargin: "0px 0px -10% 0px" },
      );
      page.querySelectorAll("[data-reveal]").forEach((el) => {
        reveal.observe(el);
      });
      cleanups.push(() => {
        reveal.disconnect();
      });

      let queued = 0;
      const onScroll = () => {
        if (queued) return;
        queued = requestAnimationFrame(() => {
          queued = 0;
          const progress = Math.min(
            1,
            window.scrollY / Math.max(1, window.innerHeight),
          );
          page.style.setProperty("--hero-p", progress.toFixed(3));
        });
      };
      window.addEventListener("scroll", onScroll, { passive: true });
      cleanups.push(() => {
        window.removeEventListener("scroll", onScroll);
        cancelAnimationFrame(queued);
      });

      const finePointer = window.matchMedia("(pointer: fine)").matches;
      if (finePointer) {
        const onMove = (event: PointerEvent) => {
          const card = (event.target as Element | null)?.closest<HTMLElement>(
            ".tilt",
          );
          if (!card) return;
          const box = card.getBoundingClientRect();
          const x = (event.clientX - box.left) / box.width - 0.5;
          const y = (event.clientY - box.top) / box.height - 0.5;
          card.style.setProperty("--ry", `${(x * 9).toFixed(2)}deg`);
          card.style.setProperty("--rx", `${(-y * 9).toFixed(2)}deg`);
          card.style.setProperty("--mx", `${((x + 0.5) * 100).toFixed(1)}%`);
          card.style.setProperty("--my", `${((y + 0.5) * 100).toFixed(1)}%`);
        };
        const onOut = (event: PointerEvent) => {
          const card = (event.target as Element | null)?.closest<HTMLElement>(
            ".tilt",
          );
          const into = event.relatedTarget as Node | null;
          if (!card || (into && card.contains(into))) return;
          card.style.setProperty("--ry", "0deg");
          card.style.setProperty("--rx", "0deg");
        };
        page.addEventListener("pointermove", onMove);
        page.addEventListener("pointerout", onOut);
        cleanups.push(() => {
          page.removeEventListener("pointermove", onMove);
          page.removeEventListener("pointerout", onOut);
        });

        const magnets = [...page.querySelectorAll<HTMLElement>(".magnetic")];
        let pointer: PointerEvent | null = null;
        let pulling = 0;
        const attract = () => {
          pulling = 0;
          if (!pointer) return;
          for (const magnet of magnets) {
            const box = magnet.getBoundingClientRect();
            const dx = pointer.clientX - (box.left + box.width / 2);
            const dy = pointer.clientY - (box.top + box.height / 2);
            const reach = Math.max(box.width, box.height) / 2 + 60;
            if (Math.hypot(dx, dy) < reach) {
              magnet.setAttribute("data-pull", "");
              // Capped, so it never leans over the button beside it.
              const tx = Math.max(-12, Math.min(12, dx * 0.3));
              const ty = Math.max(-8, Math.min(8, dy * 0.4));
              magnet.style.setProperty("--tx", `${tx.toFixed(1)}px`);
              magnet.style.setProperty("--ty", `${ty.toFixed(1)}px`);
            } else if (magnet.hasAttribute("data-pull")) {
              magnet.removeAttribute("data-pull");
              magnet.style.setProperty("--tx", "0px");
              magnet.style.setProperty("--ty", "0px");
            }
          }
        };
        const onPointer = (event: PointerEvent) => {
          pointer = event;
          if (!pulling) pulling = requestAnimationFrame(attract);
        };
        window.addEventListener("pointermove", onPointer, { passive: true });
        cleanups.push(() => {
          window.removeEventListener("pointermove", onPointer);
          cancelAnimationFrame(pulling);
        });
      }
    }

    const stack = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting)
            onStack(Number((entry.target as HTMLElement).dataset.index));
        }
      },
      { rootMargin: "-45% 0px -45% 0px" },
    );
    page.querySelectorAll("[data-index]").forEach((el) => {
      stack.observe(el);
    });
    cleanups.push(() => {
      stack.disconnect();
    });

    return () => {
      for (const cleanup of cleanups) cleanup();
      page.removeAttribute("data-motion");
    };
  }, [root, onStack]);
}

function Showcase() {
  const track = useRef<HTMLUListElement>(null);
  const [active, setActive] = useState(0);
  const slide = SLIDES[active] ?? { title: "", summary: "" };

  function step(): number {
    const list = track.current;
    const first = list?.firstElementChild as HTMLElement | null;
    if (!list || !first) return 1;
    return (
      first.offsetWidth + parseFloat(getComputedStyle(list).columnGap || "0")
    );
  }

  function show(index: number) {
    const next = Math.max(0, Math.min(SLIDES.length - 1, index));
    setActive(next);
    const list = track.current;
    if (list && "scrollTo" in list) {
      list.scrollTo({
        left: next * step(),
        behavior: motionAllowed() ? "smooth" : "auto",
      });
    }
  }

  function onScroll() {
    const list = track.current;
    if (!list) return;
    const index = Math.round(list.scrollLeft / step());
    setActive(Math.max(0, Math.min(SLIDES.length - 1, index)));
  }

  return (
    <section id="features" className="showcase">
      <WaveDots />
      <div className="inner showcase-grid">
        <div className="showcase-side">
          <h2 data-reveal>
            One call, <em>fully</em> handled
          </h2>
          <p className="counter" aria-hidden="true">
            <span key={active} className="counter-now">
              {pad(active + 1)}
            </span>
            /{pad(SLIDES.length)}
          </p>
          <p key={slide.title} className="showcase-text" aria-live="polite">
            {slide.summary}
          </p>
          <div className="arrows">
            <button
              type="button"
              aria-label="Previous feature"
              disabled={active === 0}
              onClick={() => {
                show(active - 1);
              }}
            >
              <span aria-hidden="true">←</span>
            </button>
            <button
              type="button"
              aria-label="Next feature"
              disabled={active === SLIDES.length - 1}
              onClick={() => {
                show(active + 1);
              }}
            >
              <span aria-hidden="true">→</span>
            </button>
          </div>
        </div>
        <ul
          ref={track}
          className="showcase-track no-scrollbar"
          onScroll={onScroll}
          aria-label="Features"
        >
          {SLIDES.map((item, i) => (
            <li
              key={item.title}
              className={
                i === active ? "art-card tilt is-active" : "art-card tilt"
              }
              data-reveal
              style={{ "--d": `${i * 0.12}s` } as React.CSSProperties}
            >
              <CardArt kind={item.art}>
                <div className="art-copy">
                  <h3>{item.title}</h3>
                  <p>{item.text}</p>
                </div>
              </CardArt>
              <span className="art-chip">{item.tag}</span>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}

/** For a recruiter or a curious clinic: straight into a sample clinic, no account. */
function GuestLink() {
  const { start, busy, error } = useGuestVisit();
  return (
    <p className="hero-guest">
      <button type="button" disabled={busy} onClick={() => void start()}>
        {busy
          ? "Setting up your sample clinic…"
          : "Just looking? Explore a sample clinic, no sign-up"}
      </button>
      {error !== null && <span role="alert">{error}</span>}
    </p>
  );
}

export function LandingPage() {
  const root = useRef<HTMLDivElement>(null);
  const voice = useRef(0);
  const [stackActive, setStackActive] = useState(0);
  useLandingMotion(root, setStackActive);

  // The greeting's loudness moves the hills and her lips (both read it from this ref).
  const onLevel = useCallback((level: number) => {
    voice.current = level;
  }, []);
  const greeting = useGreeting(onLevel);

  return (
    <div className="landing" ref={root}>
      <section className="hero">
        <Terrain className="hero-canvas" voice={voice} />
        <div className="hero-beams" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <SiteNav tone="dark" />
        <div className="hero-stage">
          {/* Clicking her plays the greeting too; the button below is the way for keyboards. */}
          <div
            className={
              greeting.state === "playing"
                ? "hero-speaker is-speaking"
                : "hero-speaker"
            }
            onClick={greeting.toggle}
          >
            <div className="portrait">
              {/* Photo by Lil K on Pexels (free licence), mirrored and shaded into the page. */}
              <img
                className="portrait-photo"
                src="/hero/receptionist.webp"
                alt=""
                width={1000}
                height={1200}
                fetchPriority="high"
                decoding="async"
                draggable={false}
              />
              <span className="portrait-rings" aria-hidden="true">
                <i />
                <i />
                <i />
              </span>
              <span className="portrait-badge" aria-hidden="true">
                <span className="portrait-dot" />
                {greeting.state === "playing"
                  ? "Speaking…"
                  : "AI receptionist · online"}
              </span>
            </div>
          </div>
          <div className="hero-copy">
            <h1 className="eyebrow">The AI receptionist for clinics</h1>
            <SpokenLine progress={greeting.progress} />
            <p className="hero-lede">
              Patients call. Your receptionist finds the right doctor and a free
              slot, and the appointment is booked before they hang up.
            </p>
            <div className="hero-actions">
              <TransitionLink to="/signup" className="pill-cta magnetic">
                Get started
                <span className="pill-cta-arrow" aria-hidden="true">
                  →
                </span>
              </TransitionLink>
              <HearButton state={greeting.state} onToggle={greeting.toggle} />
            </div>
            <GuestLink />
          </div>
        </div>
        <a
          href="#features"
          className="scroll-cue"
          aria-label="Scroll to features"
        >
          <span />
        </a>
      </section>

      <Showcase />

      <CallStory />

      <section id="dashboard" className="dark-band">
        <div className="inner dash-intro">
          <h2 data-reveal>
            Everything lands in <em>one</em> dashboard
          </h2>
          <p
            className="lede"
            data-reveal
            style={{ "--d": "0.1s" } as React.CSSProperties}
          >
            Bookings, calls and handoffs appear the moment they happen, for
            owners, managers and doctors.
          </p>
        </div>
        <DashboardRise />
        <div className="inner stack-grid">
          <div className="stack-side">
            <h2 data-reveal>
              Built for <em>busy</em> front desks
            </h2>
            <p
              className="lede"
              data-reveal
              style={{ "--d": "0.1s" } as React.CSSProperties}
            >
              Everything the receptionist does lands in one dashboard for
              owners, managers and doctors.
            </p>
            <dl className="stats">
              {STATS.map((stat, i) => (
                <div
                  key={stat.label}
                  data-reveal
                  style={{ "--d": `${0.15 + i * 0.1}s` } as React.CSSProperties}
                >
                  <dt>{stat.label}</dt>
                  <dd>{stat.value}</dd>
                </div>
              ))}
            </dl>
          </div>
          <ol className="stack">
            {STACK.map((card, i) => (
              <li
                key={card.title}
                data-index={i}
                className={
                  i === stackActive ? "stack-card is-active" : "stack-card"
                }
              >
                <h3>{card.title}</h3>
                <p>{card.text}</p>
                <span className="stack-where">{card.where}</span>
              </li>
            ))}
          </ol>
        </div>
      </section>

      <section id="start" className="band band-sage">
        <div className="inner">
          <h2 data-reveal>
            Up and running in <em>three</em> steps
          </h2>
          <ol className="steps">
            {STEPS.map((step, i) => (
              <li
                key={step.title}
                className="tilt"
                data-reveal
                style={{ "--d": `${i * 0.12}s` } as React.CSSProperties}
              >
                <span className="step-n" aria-hidden="true">
                  {i + 1}
                </span>
                <h3>{step.title}</h3>
                <p>{step.text}</p>
              </li>
            ))}
          </ol>
        </div>
      </section>

      <section id="trust" className="band">
        <div className="inner trust">
          <div data-reveal>
            <h2>
              Careful with your <em>patients</em>
            </h2>
            <p className="lede">
              Built for clinics, where a wrong booking or a leaked number
              matters.
            </p>
          </div>
          <ul>
            {TRUST.map((line, i) => (
              <li
                key={line}
                data-reveal
                style={{ "--d": `${i * 0.08}s` } as React.CSSProperties}
              >
                <CheckIcon width={18} height={18} />
                {line}
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section className="cta-band">
        <div className="cta-rings" aria-hidden="true">
          <span />
          <span />
          <span />
        </div>
        <div className="inner cta" data-reveal>
          <h2>
            Give your front desk <em>a hand</em>
          </h2>
          <TransitionLink to="/signup" className="pill-cta magnetic">
            Sign up your clinic
            <span className="pill-cta-arrow" aria-hidden="true">
              →
            </span>
          </TransitionLink>
        </div>
      </section>

      <footer className="site-foot">
        <span className="flex items-center gap-2">
          <Mark size={18} /> AI Receptionist
        </span>
        <span>
          <TransitionLink to="/login">Log in</TransitionLink> ·{" "}
          <TransitionLink to="/signup">Sign up</TransitionLink>
        </span>
        <span>
          Receptionist photo:{" "}
          <a
            href="https://www.pexels.com/photo/portrait-of-a-businesswoman-18165008/"
            target="_blank"
            rel="noreferrer"
          >
            Lil K on Pexels
          </a>
        </span>
      </footer>
    </div>
  );
}
