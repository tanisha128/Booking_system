import { createContext, use } from "react";

import type { Signup } from "../api/queries";
import type { Me, Role } from "../api/types";

export type AuthState =
  | { status: "signed-out" }
  | { status: "loading" }
  | { status: "unreachable"; retry: () => void }
  | { status: "signed-in"; me: Me };

export interface AuthContextValue {
  state: AuthState;
  signIn: (email: string, password: string) => Promise<void>;
  signUp: (details: Signup) => Promise<void>;
  /** Signs in to a new sample clinic: no account, deleted after a day. */
  visitAsGuest: () => Promise<void>;
  signOut: () => void;
}

export const AuthContext = createContext<AuthContextValue | null>(null);

export function useAuth(): AuthContextValue {
  const value = use(AuthContext);
  if (value === null)
    throw new Error("useAuth must be used inside AuthProvider");
  return value;
}

/** The logged-in user. Only for pages behind the login, which guarantees there is one. */
export function useSignedIn(): Me {
  const { state } = useAuth();
  if (state.status !== "signed-in") throw new Error("Not signed in");
  return state.me;
}

/** Owners and managers run the clinic; staff see their own schedule. */
export function canManage(role: Role): boolean {
  return role === "owner" || role === "manager";
}
