import { useEffect, useRef, useState } from "react";

/**
 * The receptionist's greeting on the front page: spoken by the app's own Piper voice (made once
 * and shipped as a small MP3), with the words shown as she says them. The sound is fetched only
 * when the visitor asks for it; browsers do not let a page start sound on its own.
 */

const GREETING_URL = "/voice/greeting.mp3";

interface Cue {
  start: number;
  end: number;
  /** The sentence; words between asterisks are emphasised. */
  text: string;
}

/** When each sentence starts and ends, in seconds; measured when the audio was made. */
export const GREETING_CUES: Cue[] = [
  { start: 0, end: 2.24, text: "Hello, and thanks for calling the *clinic!*" },
  { start: 2.59, end: 4.2, text: "I'm the *AI receptionist.*" },
  {
    start: 4.55,
    end: 8.62,
    text: "I can book, move or cancel your appointment, *day or night.*",
  },
  { start: 8.97, end: 10.22, text: "How can I help you *today?*" },
];

export interface Word {
  text: string;
  em: boolean;
  /** Roughly when it is said, in seconds: spread through the sentence by its length. */
  at: number;
}

function wordsOf(cue: Cue): Word[] {
  const parts = cue.text.split(" ");
  const total = cue.text.replaceAll("*", "").length;
  let before = 0;
  let inside = false;
  return parts.map((part) => {
    if (part.startsWith("*")) inside = true;
    const text = part.replaceAll("*", "");
    const word = {
      text,
      em: inside,
      at: cue.start + (before / total) * (cue.end - cue.start),
    };
    if (part.endsWith("*")) inside = false;
    before += text.length + 1;
    return word;
  });
}

export const GREETING_WORDS: Word[][] = GREETING_CUES.map(wordsOf);

export type GreetingState = "idle" | "loading" | "playing" | "failed";

interface Playback {
  context: AudioContext;
  source: AudioBufferSourceNode | null;
  frame: number;
}

function audioContextClass(): typeof AudioContext | undefined {
  const scope = window as unknown as {
    AudioContext?: typeof AudioContext;
    webkitAudioContext?: typeof AudioContext;
  };
  return scope.AudioContext ?? scope.webkitAudioContext;
}

/**
 * Plays and stops the greeting. `progress` says what is being said: -1 when quiet, otherwise
 * the sentence's number × 100 plus how many of its words have been said. `onLevel` hears how
 * loud the voice is, 0 to 1, on every frame while it plays.
 */
export function useGreeting(onLevel: (level: number) => void) {
  const [state, setState] = useState<GreetingState>("idle");
  const [progress, setProgress] = useState(-1);
  const playback = useRef<Playback | null>(null);
  const buffer = useRef<AudioBuffer | null>(null);

  function stop() {
    const current = playback.current;
    if (current) {
      cancelAnimationFrame(current.frame);
      if (current.source) {
        current.source.onended = null;
        current.source.stop();
      }
      current.source = null;
    }
    onLevel(0);
    setProgress(-1);
    setState("idle");
  }

  // Stop the sound if the visitor leaves the page while it plays.
  useEffect(
    () => () => {
      const current = playback.current;
      if (current) {
        cancelAnimationFrame(current.frame);
        current.source?.stop();
        void current.context.close();
      }
      onLevel(0);
    },
    [onLevel],
  );

  async function play() {
    const Context = audioContextClass();
    if (!Context) {
      setState("failed");
      return;
    }
    setState("loading");
    try {
      playback.current ??= { context: new Context(), source: null, frame: 0 };
      const current = playback.current;
      const { context } = current;
      await context.resume();
      if (!buffer.current) {
        const response = await fetch(GREETING_URL);
        if (!response.ok)
          throw new Error(
            `The greeting did not load (${String(response.status)})`,
          );
        buffer.current = await context.decodeAudioData(
          await response.arrayBuffer(),
        );
      }

      const source = context.createBufferSource();
      source.buffer = buffer.current;
      const analyser = context.createAnalyser();
      analyser.fftSize = 512;
      source.connect(analyser);
      analyser.connect(context.destination);
      const samples = new Uint8Array(analyser.fftSize);
      const startedAt = context.currentTime;
      let shown = -1;

      source.onended = () => {
        stop();
      };
      source.start();
      current.source = source;
      setState("playing");

      const listen = () => {
        analyser.getByteTimeDomainData(samples);
        let power = 0;
        for (const sample of samples) {
          const centred = (sample - 128) / 128;
          power += centred * centred;
        }
        onLevel(Math.min(1, Math.sqrt(power / samples.length) * 4.5));

        const now = context.currentTime - startedAt;
        let sentence = -1;
        GREETING_CUES.forEach((cue, index) => {
          if (now >= cue.start) sentence = index;
        });
        const said = (GREETING_WORDS[sentence] ?? []).filter(
          (word) => word.at <= now,
        ).length;
        const next = sentence < 0 ? -1 : sentence * 100 + said;
        if (next !== shown) {
          shown = next;
          setProgress(next);
        }
        current.frame = requestAnimationFrame(listen);
      };
      listen();
    } catch {
      onLevel(0);
      setState("failed");
    }
  }

  function toggle() {
    if (state === "playing") stop();
    else if (state !== "loading") void play();
  }

  return { state, progress, toggle };
}
