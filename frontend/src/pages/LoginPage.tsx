import { useState } from "react";
import type { SubmitEvent } from "react";
import { Navigate, useLocation } from "react-router";

import { messageOf } from "../api/client";
import { useAuth } from "../auth/session";
import { CalendarIcon, HeadsetIcon, PhoneIcon } from "../components/icons";
import { Button, Field, TextInput } from "../components/ui";

const POINTS = [
  { icon: PhoneIcon, text: "Answers every call, day and night" },
  { icon: CalendarIcon, text: "Books, moves and cancels appointments" },
  { icon: HeadsetIcon, text: "Passes callers to your staff when needed" },
];

export function LoginPage() {
  const { state, signIn } = useAuth();
  const location = useLocation();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (state.status === "signed-in") {
    const from = (location.state as { from?: string } | null)?.from ?? "/";
    return <Navigate to={from} replace />;
  }

  async function submit(event: SubmitEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await signIn(email, password);
    } catch (caught) {
      setError(messageOf(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="grid min-h-screen lg:grid-cols-[1fr_minmax(28rem,36rem)]">
      <section className="hidden flex-col justify-between bg-accent p-12 text-accent-ink lg:flex">
        <p className="flex items-center gap-3 text-lg font-semibold">
          <span className="grid size-10 place-items-center rounded-xl bg-white/15">
            <PhoneIcon width={22} height={22} />
          </span>
          AI Receptionist
        </p>
        <div>
          <p className="max-w-md text-3xl leading-tight font-semibold">
            Your clinic&apos;s front desk, always on the line.
          </p>
          <ul className="mt-8 space-y-4">
            {POINTS.map(({ icon: Icon, text }) => (
              <li key={text} className="flex items-center gap-3 text-base opacity-90">
                <span className="grid size-8 place-items-center rounded-lg bg-white/15">
                  <Icon />
                </span>
                {text}
              </li>
            ))}
          </ul>
        </div>
        <p className="text-sm opacity-70">Clinic dashboard</p>
      </section>
      <div className="flex items-center justify-center px-4 py-10">
      <form
        onSubmit={(event) => void submit(event)}
        className="shadow-card w-full max-w-sm space-y-4 rounded-2xl border border-line bg-surface p-7"
      >
        <div>
          <span className="mb-4 grid size-10 place-items-center rounded-xl bg-accent text-accent-ink lg:hidden">
            <PhoneIcon width={22} height={22} />
          </span>
          <h1 className="text-2xl font-semibold tracking-tight">Sign in</h1>
          <p className="mt-1 text-sm text-ink-2">The receptionist dashboard for your clinic.</p>
        </div>
        <Field label="Email">
          {(id) => (
            <TextInput
              id={id}
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(event) => {
                setEmail(event.target.value);
              }}
            />
          )}
        </Field>
        <Field label="Password">
          {(id) => (
            <TextInput
              id={id}
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => {
                setPassword(event.target.value);
              }}
            />
          )}
        </Field>
        {error !== null && (
          <p role="alert" className="text-sm text-bad">
            {error}
          </p>
        )}
        <Button type="submit" variant="primary" className="w-full py-2" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </Button>
        {state.status === "loading" && <p className="text-sm text-ink-2">Loading your clinic…</p>}
      </form>
      </div>
    </main>
  );
}
