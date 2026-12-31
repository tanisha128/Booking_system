import { useNavigate } from "react-router";

import { useAuth } from "../auth/session";

function whenItGoes(until: string, now = Date.now()): string {
  const hours = (Date.parse(until) - now) / 3_600_000;
  if (hours < 1) return "within the hour";
  const rounded = Math.round(hours);
  return `in about ${String(rounded)} ${rounded === 1 ? "hour" : "hours"}`;
}

/** On every page of a sample clinic: what it is, when it goes, and how to make a real one. */
export function GuestBanner({ until }: { until: string }) {
  const { signOut } = useAuth();
  const navigate = useNavigate();
  return (
    <div
      role="note"
      aria-label="Sample clinic"
      className="mb-6 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-accent/25 bg-accent-soft px-4 py-3 text-sm"
    >
      <p className="min-w-0 flex-1 basis-72">
        <span className="font-semibold text-ink">You&apos;re exploring a sample clinic.</span>{" "}
        <span className="text-ink-2">
          Every patient, call and booking here is made up, so try anything. It&apos;s deleted{" "}
          {whenItGoes(until)}.
        </span>
      </p>
      <button
        type="button"
        className="rounded-lg bg-accent px-3 py-1.5 text-sm font-medium text-accent-ink transition hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
        onClick={() => {
          signOut();
          void navigate("/signup");
        }}
      >
        Set up your own clinic
      </button>
    </div>
  );
}
