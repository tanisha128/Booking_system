import type { ReactNode } from "react";

import { SiteNav } from "./SiteNav";

/** The cream page around the log-in and sign-up forms, with the same top bar as the landing page. */
export function AuthShell({
  title,
  lede,
  children,
}: {
  title: string;
  lede: string;
  children: ReactNode;
}) {
  return (
    <div className="auth-shell">
      <SiteNav links={false} />
      <main className="flex flex-1 items-start justify-center px-4 pt-6 pb-16 sm:pt-12">
        <div className="auth-card w-full max-w-md">
          <h1>{title}</h1>
          <p className="mt-1.5 mb-6 text-[15px] text-ink-2">{lede}</p>
          {children}
        </div>
      </main>
    </div>
  );
}
