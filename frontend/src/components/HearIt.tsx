import { Fragment, type CSSProperties } from "react";

import { GREETING_WORDS, type GreetingState } from "../lib/greeting";

/** The receptionist's greeting on the front page: her words, and the button that plays them. */

const LABELS: Record<GreetingState, string> = {
  idle: "Hear her speak",
  loading: "Loading…",
  playing: "Playing · tap to stop",
  failed: "Sound could not play",
};

export function HearButton({
  state,
  onToggle,
}: {
  state: GreetingState;
  onToggle: () => void;
}) {
  const playing = state === "playing";
  return (
    <button
      type="button"
      className={playing ? "hear-btn is-playing" : "hear-btn"}
      aria-pressed={playing}
      disabled={state === "loading"}
      onClick={onToggle}
    >
      <span className="hear-icon" aria-hidden="true">
        {playing ? (
          <>
            <i />
            <i />
            <i />
            <i />
          </>
        ) : (
          "▶"
        )}
      </span>
      {LABELS[state]}
    </button>
  );
}

/**
 * What she says, as the hero's headline. Quiet, it shows her last line, "How can I help you
 * today?"; while she speaks, it shows the sentence she is on and lights each word as she says it.
 */
export function SpokenLine({ progress }: { progress: number }) {
  const quiet = progress < 0;
  const sentence = quiet
    ? GREETING_WORDS.length - 1
    : Math.floor(progress / 100);
  const said = quiet ? Infinity : progress % 100;
  const words = GREETING_WORDS[sentence] ?? [];
  return (
    <p
      className={quiet ? "hero-speech is-quiet" : "hero-speech"}
      aria-live="polite"
    >
      <span className="speech-text" key={sentence}>
        {words.map((word, i) => (
          <Fragment key={i}>
            {i > 0 && " "}
            <span
              className={i < said ? "speech-word is-said" : "speech-word"}
              style={{ "--i": i } as CSSProperties}
            >
              {/* The quote marks ride on the first and last words, so they never wrap alone. */}
              {i === 0 && <span className="speech-quote">“</span>}
              {word.em ? <em>{word.text}</em> : word.text}
              {i === words.length - 1 && (
                <span className="speech-quote">”</span>
              )}
            </span>
          </Fragment>
        ))}
      </span>
    </p>
  );
}
