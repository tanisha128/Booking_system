import { useCallback, useState } from "react";

import { messageOf } from "../api/client";
import { useAuth } from "./session";

/** Starts a guest visit: a sample clinic of the visitor's own, with the wait and any refusal. */
export function useGuestVisit() {
  const { visitAsGuest } = useAuth();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const start = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      await visitAsGuest();
      return true;
    } catch (caught) {
      setError(messageOf(caught));
      return false;
    } finally {
      setBusy(false);
    }
  }, [visitAsGuest]);

  return { start, busy, error };
}
