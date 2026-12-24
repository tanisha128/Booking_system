import { useEffect, useRef, useState } from "react";
import type { CSSProperties } from "react";

import { motionAllowed } from "../lib/motion";
import { Mark } from "./SiteNav";

/**
 * A picture of the clinic dashboard that lies tilted back in 3D and rises flat as the visitor
 * scrolls to it. Once up, its rows fill in and a new booking arrives. It shows an example
 * clinic, and says so: the numbers are illustration, not anyone's real figures.
 */

const NAV = ["Overview", "Bookings", "Calls", "Handoffs", "Settings"];
const TILES = [
  { label: "Calls today", value: "18" },
  { label: "Booked by the receptionist", value: "11" },
  { label: "Passed to staff", value: "2" },
  { label: "Typical reply", value: "1.6 s" },
];
const CALLS = [
  { name: "Ravi", what: "Booked", tone: "good" },
  { name: "Ananya", what: "Moved", tone: "info" },
  { name: "Kabir", what: "Passed to staff", tone: "warn" },
  { name: "Sara", what: "Booked", tone: "good" },
];
/** Day, first row, rows long, doctor. */
const BLOCKS: [number, number, number, "mehta" | "rao"][] = [
  [0, 0, 2, "rao"],
  [0, 4, 1, "mehta"],
  [1, 1, 1, "mehta"],
  [1, 3, 2, "rao"],
  [2, 0, 1, "mehta"],
  [3, 2, 2, "mehta"],
  [3, 5, 1, "rao"],
  [4, 1, 2, "rao"],
];
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri"];

export function DashboardRise() {
  const box = useRef<HTMLDivElement>(null);
  const [moving] = useState(motionAllowed);
  const [live, setLive] = useState(!moving);

  useEffect(() => {
    const element = box.current;
    if (!moving || !element) return;
    let queued = 0;
    const update = () => {
      queued = 0;
      const top = element.getBoundingClientRect().top;
      const height = window.innerHeight;
      const rise = Math.min(
        1,
        Math.max(0, 1 - (top - height * 0.12) / (height * 0.8)),
      );
      element.style.setProperty("--rise", rise.toFixed(3));
      // Fill in once it is up; start over once it has gone well out of view, so it plays again.
      if (rise > 0.92) setLive(true);
      else if (rise < 0.35) setLive(false);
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

  return (
    <div className="dash-stage">
      <div
        ref={box}
        className={live ? "dash is-live" : "dash"}
        aria-hidden="true"
      >
        <div className="dash-bar">
          <i />
          <i />
          <i />
          <span>Example clinic</span>
        </div>
        <div className="dash-body">
          <aside className="dash-nav">
            <span className="dash-brand">
              <Mark size={16} /> Green Leaf
            </span>
            {NAV.map((item, i) => (
              <span key={item} className={i === 0 ? "is-current" : undefined}>
                {item}
              </span>
            ))}
          </aside>
          <div className="dash-main">
            <div className="dash-title">
              <b>Overview</b>
              <span>Today</span>
            </div>
            <div className="dash-tiles">
              {TILES.map((tile, i) => (
                <div
                  key={tile.label}
                  className="dash-tile"
                  style={{ "--i": i } as CSSProperties}
                >
                  <span>{tile.label}</span>
                  <b>{tile.value}</b>
                </div>
              ))}
            </div>
            <div className="dash-panels">
              <div className="dash-panel">
                <span className="dash-panel-title">This week</span>
                <div className="dash-week">
                  {DAYS.map((day, d) => (
                    <div key={day} className="dash-day">
                      <span>{day}</span>
                      <div className="dash-col">
                        {BLOCKS.filter(([at]) => at === d).map(
                          ([, row, length, doctor], i) => (
                            <i
                              key={row}
                              className={`is-${doctor}`}
                              style={
                                {
                                  "--row": row,
                                  "--len": length,
                                  "--i": d + i,
                                } as CSSProperties
                              }
                            />
                          ),
                        )}
                        {d === 2 && (
                          <i
                            className="is-new"
                            style={{ "--row": 3, "--len": 1 } as CSSProperties}
                          />
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
              <div className="dash-panel">
                <span className="dash-panel-title">Latest calls</span>
                <ul className="dash-calls">
                  <li className="is-new">
                    <span>Meera</span>
                    <em className="is-good">Booked</em>
                  </li>
                  {CALLS.map((call, i) => (
                    <li key={call.name} style={{ "--i": i } as CSSProperties}>
                      <span>{call.name}</span>
                      <em className={`is-${call.tone}`}>{call.what}</em>
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
