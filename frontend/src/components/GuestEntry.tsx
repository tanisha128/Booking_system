import { useGuestVisit } from "../auth/useGuestVisit";

/** "Just looking?" under the log-in and sign-up forms: a sample clinic, no account needed. */
export function GuestEntry() {
  const { start, busy, error } = useGuestVisit();
  return (
    <section
      aria-label="Try it as a guest"
      className="mt-6 border-t border-line pt-5 text-center"
    >
      <p className="text-sm font-medium text-ink">Just looking?</p>
      <button
        type="button"
        className="pill pill-ghost mt-3 w-full justify-center"
        disabled={busy}
        onClick={() => void start()}
      >
        {busy ? "Setting up your sample clinic…" : "Explore a sample clinic"}
      </button>
      <p className="mt-2 text-xs text-muted">
        No sign-up. Everything in it is made up, and it&apos;s deleted after 24 hours.
      </p>
      {error !== null && (
        <p role="alert" className="mt-2 text-sm text-bad">
          {error}
        </p>
      )}
    </section>
  );
}
