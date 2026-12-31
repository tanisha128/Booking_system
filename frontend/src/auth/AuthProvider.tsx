import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useSyncExternalStore } from "react";
import type { ReactNode } from "react";

import { login, signup, startGuestVisit, useMe } from "../api/queries";
import type { Signup } from "../api/queries";
import { AuthContext } from "./session";
import type { AuthState } from "./session";
import { getToken, onTokenChange, setToken } from "./token";

export function AuthProvider({ children }: { children: ReactNode }) {
  const client = useQueryClient();
  const token = useSyncExternalStore(onTokenChange, getToken);
  const me = useMe(token !== null);

  // Whoever logs in next must not see what was cached for the last person.
  useEffect(() => {
    if (token === null) client.removeQueries();
  }, [token, client]);

  const signIn = useCallback(async (email: string, password: string) => {
    const issued = await login(email, password);
    setToken(issued.access_token);
  }, []);

  const signUp = useCallback(async (details: Signup) => {
    const issued = await signup(details);
    setToken(issued.access_token);
  }, []);

  const visitAsGuest = useCallback(async () => {
    const issued = await startGuestVisit();
    setToken(issued.access_token);
  }, []);

  const signOut = useCallback(() => {
    setToken(null);
  }, []);

  const { data, isError, refetch } = me;
  const state = useMemo((): AuthState => {
    if (token === null) return { status: "signed-out" };
    if (data !== undefined) return { status: "signed-in", me: data };
    if (isError) return { status: "unreachable", retry: () => void refetch() };
    return { status: "loading" };
  }, [token, data, isError, refetch]);

  const value = useMemo(
    () => ({ state, signIn, signUp, visitAsGuest, signOut }),
    [state, signIn, signUp, visitAsGuest, signOut],
  );
  return <AuthContext value={value}>{children}</AuthContext>;
}
