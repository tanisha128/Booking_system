import type { ComponentType, SVGProps } from "react";
import { NavLink, Outlet } from "react-router";

import { useHandoffs } from "../api/queries";
import { canManage, useAuth, useSignedIn } from "../auth/session";
import {
  CalendarIcon,
  HeadsetIcon,
  InboxIcon,
  MicIcon,
  OverviewIcon,
  PhoneIcon,
  SettingsIcon,
  SignOutIcon,
} from "./icons";
import { GuestBanner } from "./GuestBanner";
import { Button } from "./ui";

interface NavItem {
  to: string;
  label: string;
  icon: ComponentType<SVGProps<SVGSVGElement>>;
  end?: boolean;
}

const MANAGER_NAV: NavItem[] = [
  { to: "/", label: "Overview", icon: OverviewIcon, end: true },
  { to: "/test-call", label: "Test call", icon: MicIcon },
  { to: "/bookings", label: "Bookings", icon: CalendarIcon },
  { to: "/calls", label: "Calls", icon: PhoneIcon },
  { to: "/handoffs", label: "Handoffs", icon: HeadsetIcon },
  { to: "/requests", label: "Change requests", icon: InboxIcon },
  { to: "/settings", label: "Settings", icon: SettingsIcon },
];

const STAFF_NAV: NavItem[] = [
  { to: "/bookings", label: "My schedule", icon: CalendarIcon },
  { to: "/requests", label: "My requests", icon: InboxIcon },
  { to: "/settings", label: "My hours", icon: SettingsIcon },
];

function OpenHandoffs() {
  const open = useHandoffs("open");
  const count = open.data?.length ?? 0;
  if (count === 0) return null;
  return (
    <span className="ml-auto rounded-full bg-warn px-1.5 text-xs leading-5 font-semibold text-white">
      <span className="sr-only">, </span>
      {count}
      <span className="sr-only"> waiting</span>
    </span>
  );
}

function ClinicMark({ name }: { name: string }) {
  return (
    <span
      aria-hidden="true"
      className="grid size-9 shrink-0 place-items-center rounded-lg bg-accent text-base font-semibold text-accent-ink"
    >
      {name.trim().charAt(0).toUpperCase() || "C"}
    </span>
  );
}

export function Layout() {
  const me = useSignedIn();
  const { signOut } = useAuth();
  const manages = canManage(me.role);
  const nav = manages ? MANAGER_NAV : STAFF_NAV;
  const guestUntil = me.tenant.guest_until;
  // A guest's login is made up too: there's no address worth showing.
  const who = guestUntil === null ? me.email : "Guest visitor";

  return (
    <div className="min-h-screen lg:grid lg:grid-cols-[15rem_1fr]">
      <aside className="sticky top-0 z-10 flex flex-wrap items-center border-b border-line bg-surface lg:h-screen lg:flex-col lg:flex-nowrap lg:items-stretch lg:border-r lg:border-b-0">
        <div className="order-1 flex min-w-0 flex-1 items-center gap-3 px-4 py-3 lg:flex-none lg:py-5">
          <ClinicMark name={me.tenant.name} />
          <div className="min-w-0 flex-1">
            <p className="truncate font-semibold">{me.tenant.name}</p>
            <p className="truncate text-xs text-muted">AI receptionist</p>
          </div>
        </div>
        <nav
          aria-label="Main"
          className="no-scrollbar order-3 flex w-full gap-1 overflow-x-auto px-3 pb-2 lg:order-2 lg:flex-1 lg:flex-col lg:overflow-visible lg:pb-3"
        >
          {nav.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end ?? false}
              className={({ isActive }) =>
                `flex shrink-0 items-center gap-2.5 rounded-lg px-3 py-2 text-sm whitespace-nowrap transition ${
                  isActive
                    ? "bg-accent-soft font-medium text-accent"
                    : "text-ink-2 hover:bg-sunken hover:text-ink"
                }`
              }
            >
              <item.icon />
              {item.label}
              {item.to === "/handoffs" && <OpenHandoffs />}
            </NavLink>
          ))}
        </nav>
        <div className="order-2 px-3 lg:order-3 lg:border-t lg:border-line lg:p-3">
          <div className="hidden items-center gap-2.5 px-1 lg:flex">
            <span
              aria-hidden="true"
              className="grid size-8 shrink-0 place-items-center rounded-full bg-sunken text-xs font-semibold text-ink-2"
            >
              {who.charAt(0).toUpperCase()}
            </span>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm">{who}</p>
              <p className="text-xs text-muted capitalize">{me.role}</p>
            </div>
          </div>
          <Button
            variant="ghost"
            onClick={signOut}
            className="lg:mt-2 lg:w-full lg:justify-start"
          >
            <SignOutIcon />
            Sign out
          </Button>
        </div>
      </aside>
      <main className="mx-auto w-full max-w-6xl min-w-0 px-4 py-6 sm:px-8 lg:py-8">
        {guestUntil !== null && <GuestBanner until={guestUntil} />}
        <Outlet />
      </main>
    </div>
  );
}
