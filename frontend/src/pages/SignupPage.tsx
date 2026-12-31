import { useState } from "react";
import type { SubmitEvent } from "react";
import { Link, Navigate } from "react-router";

import { messageOf } from "../api/client";
import { useAuth } from "../auth/session";
import { AuthShell } from "../components/AuthShell";
import { GuestEntry } from "../components/GuestEntry";
import { Field, Select, TextInput } from "../components/ui";

/** The same minimum the server enforces, so the browser can say so before sending. */
const MIN_PASSWORD = 12;

function zones(): string[] {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    return [];
  }
}

const RENAMED: Record<string, string> = { "Asia/Calcutta": "Asia/Kolkata" };

function localZone(): string {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    return RENAMED[zone] ?? zone;
  } catch {
    return "Asia/Kolkata";
  }
}

export function SignupPage() {
  const { state, signUp } = useAuth();
  const [clinic, setClinic] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [zone, setZone] = useState(localZone);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [signedUp, setSignedUp] = useState(false);

  if (state.status === "signed-in") {
    // A new clinic starts empty: settings is where services, doctors and hours are added.
    return <Navigate to={signedUp ? "/settings" : "/"} replace />;
  }

  const options = zones();
  if (!options.includes(zone)) options.unshift(zone);

  async function submit(event: SubmitEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await signUp({
        clinic_name: clinic.trim(),
        email: email.trim(),
        password,
        timezone: zone,
      });
      setSignedUp(true);
    } catch (caught) {
      setError(messageOf(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthShell
      title="Sign up your clinic"
      lede="Your clinic gets its own private space, and you become its owner."
    >
      <form onSubmit={(event) => void submit(event)} className="space-y-4">
        <Field label="Clinic name">
          {(id) => (
            <TextInput
              id={id}
              required
              maxLength={200}
              autoComplete="organization"
              value={clinic}
              onChange={(event) => {
                setClinic(event.target.value);
              }}
            />
          )}
        </Field>
        <Field label="Email">
          {(id) => (
            <TextInput
              id={id}
              type="email"
              required
              autoComplete="username"
              value={email}
              onChange={(event) => {
                setEmail(event.target.value);
              }}
            />
          )}
        </Field>
        <Field label="Password" hint={`At least ${MIN_PASSWORD} characters.`}>
          {(id) => (
            <TextInput
              id={id}
              type="password"
              required
              minLength={MIN_PASSWORD}
              autoComplete="new-password"
              value={password}
              onChange={(event) => {
                setPassword(event.target.value);
              }}
            />
          )}
        </Field>
        <Field
          label="Time zone"
          hint="Appointments are booked in this time zone."
        >
          {(id) => (
            <Select
              id={id}
              value={zone}
              onChange={(event) => {
                setZone(event.target.value);
              }}
            >
              {options.map((name) => (
                <option key={name} value={name}>
                  {name.replaceAll("_", " ")}
                </option>
              ))}
            </Select>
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
          {busy ? "Creating your clinic…" : "Create my clinic"}
        </button>
      </form>
      <p className="mt-6 text-center text-sm text-ink-2">
        Already have an account?{" "}
        <Link
          to="/login"
          className="font-medium text-accent underline underline-offset-2"
        >
          Log in
        </Link>
      </p>
      <GuestEntry />
    </AuthShell>
  );
}
