import { TransitionLink } from "./TransitionLink";

/** The product mark: a voice ring of dots, drawn here so the page needs no image files. */
export function Mark({ size = 28 }: { size?: number }) {
  const dots = Array.from({ length: 12 }, (_, i) => {
    const angle = (i / 12) * Math.PI * 2;
    return {
      x: 16 + Math.cos(angle) * 11,
      y: 16 + Math.sin(angle) * 11,
      r: i % 3 === 0 ? 2.4 : 1.6,
    };
  });
  return (
    <svg
      viewBox="0 0 32 32"
      width={size}
      height={size}
      aria-hidden="true"
      focusable="false"
    >
      {dots.map((dot, i) => (
        <circle key={i} cx={dot.x} cy={dot.y} r={dot.r} fill="currentColor" />
      ))}
      <circle cx="16" cy="16" r="4.5" fill="currentColor" />
    </svg>
  );
}

const SECTIONS = [
  { href: "#features", label: "Features" },
  { href: "#how", label: "How it works" },
  { href: "#dashboard", label: "Dashboard" },
  { href: "#trust", label: "Safety" },
];

/** The top bar of the public pages: the product on the left, log in and sign up on the right. */
export function SiteNav({
  links = true,
  tone = "light",
}: {
  links?: boolean;
  tone?: "light" | "dark";
}) {
  return (
    <header className={tone === "dark" ? "site-nav site-nav-dark" : "site-nav"}>
      <TransitionLink to="/" className="site-brand">
        <Mark />
        AI Receptionist
      </TransitionLink>
      {links && (
        <nav aria-label="Sections" className="site-links">
          {SECTIONS.map((section) => (
            <a key={section.href} href={section.href}>
              {section.label}
            </a>
          ))}
        </nav>
      )}
      <div className="flex items-center gap-2">
        <TransitionLink to="/login" className="pill pill-ghost">
          Log in
        </TransitionLink>
        <TransitionLink to="/signup" className="pill pill-solid magnetic">
          Sign up
        </TransitionLink>
      </div>
    </header>
  );
}
