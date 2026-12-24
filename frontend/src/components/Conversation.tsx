import type { ReactNode } from "react";

/** One thing said on a call. The receptionist's lines sit on the right, in the accent colour. */
export function Bubble({
  who,
  children,
  mine,
  faded = false,
}: {
  who: string;
  children: string;
  mine: boolean;
  /** Still being heard: the words may change. */
  faded?: boolean;
}) {
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <div
        className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${
          mine ? "bg-accent text-accent-ink" : "bg-sunken text-ink"
        } ${faded ? "italic opacity-60" : ""}`}
      >
        <p className="mb-0.5 text-xs opacity-80">{who}</p>
        <p className="whitespace-pre-wrap">{children}</p>
      </div>
    </div>
  );
}

/** Something that happened on the call, between the lines. */
export function Note({ children, tone = "text-ink-2" }: { children: ReactNode; tone?: string }) {
  return <div className={`text-center text-xs ${tone}`}>{children}</div>;
}
