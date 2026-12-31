import { useState } from "react";
import type { SubmitEvent } from "react";
import { Link, Navigate, useLocation } from "react-router";

import { messageOf } from "../api/client";
import { useAuth } from "../auth/session";
import { AuthShell } from "../components/AuthShell";
import { GuestEntry } from "../components/GuestEntry";
import { Field, TextInput } from "../components/ui";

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
    <AuthShell
      title="Welcome back"
      lede="Log in to your clinic's receptionist dashboard."
    >
      <form onSubmit={(event) => void submit(event)} className="space-y-4">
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
        <button
          type="submit"
          className="pill pill-solid w-full justify-center"
          disabled={busy}
        >
          {busy ? "Logging in…" : "Log in"}
        </button>
        {state.status === "loading" && (
          <p className="text-sm text-ink-2">Loading your clinic…</p>
        )}
      </form>
      <p className="mt-6 text-center text-sm text-ink-2">
        New clinic?{" "}
        <Link
          to="/signup"
          className="font-medium text-accent underline underline-offset-2"
        >
          Sign up
        </Link>
      </p>
      <GuestEntry />
    </AuthShell>
  );
}
