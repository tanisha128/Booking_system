import { useCallback, useEffect, useRef, useState } from "react";

import { getToken } from "../auth/token";

/**
 * A test call to the clinic's own receptionist, from the dashboard: the computer's microphone
 * plays the caller. It talks to the same voice connection a phone call would use, so the call
 * is saved under Calls, and anything booked in it is a real booking.
 *
 * The connection carries mic audio as binary messages, 16 kHz 16-bit mono, and speech back as
 * binary messages at the rate the "ready" message gives. Everything else is JSON.
 */

const CAPTURE_RATE = 16_000;
const WORKLET_URL = "/voice/capture-worklet.js";
const CALL_PATH = "/api/v1/voice/calls";

export type CallPhase = "idle" | "starting" | "loading" | "live" | "ended";

/** Who has the floor while the call is live. */
export type Activity = "listening" | "hearing" | "thinking" | "speaking";

type LineContent =
  | { kind: "caller" | "agent"; text: string }
  | { kind: "note"; text: string; tone: "plain" | "warn" | "bad" };

export type TranscriptLine = LineContent & { id: number };

/** How long the last reply took, in milliseconds, from the caller going quiet. */
export interface TurnTiming {
  total: number;
  silence: number;
  stt: number;
  agent: number;
  firstAudio: number;
}

interface Live {
  socket: WebSocket | null;
  capture: AudioContext | null;
  playback: AudioContext | null;
  mic: MediaStream | null;
  analyser: AnalyserNode | null;
  samples: Uint8Array<ArrayBuffer>;
  rate: number;
  nextPlay: number;
  playing: Set<AudioBufferSourceNode>;
  over: boolean;
}

type ServerMessage = { type: string } & Record<string, unknown>;

const NO_MIC =
  "This browser can't use a microphone here. Open the dashboard at http://localhost:8080 in Chrome or Edge.";

const CLOSED: Record<number, string> = {
  4401: "Your sign-in has expired. Sign out, sign in again, then retry.",
  4403: "Only owners and managers can make test calls.",
  4429: "Too many calls are running right now. Try again in a minute.",
  4503: "Voice is switched off on the server.",
  1009: "The microphone sent too much audio at once. Try again.",
};

const ENDED: Record<string, string> = {
  caller_ended: "You ended the call.",
  handed_off: "The receptionist passed the call to staff, so it ended.",
  error: "Something went wrong, so the call ended.",
};

const ERRORS: Record<string, string> = {
  tts_failed: "The receptionist's voice couldn't say that reply.",
};

function audioContextClass(): typeof AudioContext | undefined {
  const scope = window as unknown as {
    AudioContext?: typeof AudioContext;
    webkitAudioContext?: typeof AudioContext;
  };
  return scope.AudioContext ?? scope.webkitAudioContext;
}

function microphones(): MediaDevices | undefined {
  return (navigator as unknown as { mediaDevices?: MediaDevices }).mediaDevices;
}

function micProblem(error: unknown): string {
  const name = error instanceof DOMException ? error.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") {
    return "The browser blocked the microphone. Allow it from the icon in the address bar, then try again.";
  }
  if (name === "NotFoundError") return "No microphone was found. Plug one in and try again.";
  if (name === "NotReadableError") {
    return "Another app is using the microphone. Close it and try again.";
  }
  return "The call couldn't start. Reload the page and try again.";
}

function closeProblem(event: CloseEvent): string | null {
  if (event.code === 1000 || event.code === 1005) return null;
  if (event.reason !== "") return event.reason;
  return CLOSED[event.code] ?? "The call dropped. Check that the app is running, then try again.";
}

function quietly(context: AudioContext | null) {
  if (context && context.state !== "closed") void context.close().catch(() => undefined);
}

function silence(live: Live) {
  for (const source of live.playing) {
    try {
      source.stop();
    } catch {
      // Already finished.
    }
  }
  live.playing.clear();
  live.nextPlay = 0;
}

function play(live: Live, data: ArrayBuffer) {
  const context = live.playback;
  const samples = new Int16Array(data);
  if (!context || live.rate === 0 || samples.length === 0) return;
  const buffer = context.createBuffer(1, samples.length, live.rate);
  buffer.getChannelData(0).set(Float32Array.from(samples, (sample) => sample / 32768));
  const source = context.createBufferSource();
  source.buffer = buffer;
  source.connect(context.destination);
  live.nextPlay = Math.max(live.nextPlay, context.currentTime + 0.03);
  source.start(live.nextPlay);
  live.nextPlay += buffer.duration;
  live.playing.add(source);
  source.onended = () => {
    live.playing.delete(source);
  };
}

function textOf(value: unknown): string {
  return typeof value === "string" ? value : "";
}

/** Set by another task while this one waits, so type narrowing can't see it change. */
function isOver(live: Live): boolean {
  return live.over;
}

function numberOf(value: unknown): number {
  return typeof value === "number" ? value : 0;
}

export function useVoiceCall() {
  const [phase, setPhase] = useState<CallPhase>("idle");
  const [activity, setActivity] = useState<Activity>("listening");
  const [lines, setLines] = useState<TranscriptLine[]>([]);
  const [partial, setPartial] = useState("");
  const [timing, setTiming] = useState<TurnTiming | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [callId, setCallId] = useState<string | null>(null);
  const current = useRef<Live | null>(null);
  const nextLine = useRef(0);

  function add(line: LineContent) {
    nextLine.current += 1;
    const id = nextLine.current;
    setLines((before) => [...before, { ...line, id }]);
  }

  function finish(live: Live, why: string | null) {
    if (live.over) return;
    live.over = true;
    silence(live);
    live.mic?.getTracks().forEach((track) => {
      track.stop();
    });
    quietly(live.capture);
    quietly(live.playback);
    const socket = live.socket;
    if (socket) {
      socket.onclose = null;
      socket.onmessage = null;
      if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) {
        socket.close();
      }
    }
    if (current.current === live) {
      current.current = null;
      setPartial("");
      setPhase("ended");
      if (why !== null) setProblem(why);
    }
  }

  function onMessage(live: Live, message: ServerMessage) {
    switch (message.type) {
      case "loading":
        setPhase("loading");
        break;
      case "ready":
        live.rate = numberOf(message.sample_rate);
        setCallId(typeof message.call_id === "string" ? message.call_id : null);
        setPhase("live");
        setActivity("listening");
        break;
      case "speech_started":
        setActivity("hearing");
        break;
      case "partial":
        setPartial(textOf(message.text));
        break;
      case "speech_ended":
        setActivity("thinking");
        break;
      case "ignored":
        setPartial("");
        setActivity("listening");
        break;
      case "transcript":
        setPartial("");
        add({ kind: "caller", text: textOf(message.text) });
        break;
      case "reply":
        add({ kind: "agent", text: textOf(message.text) });
        if (message.handed_off === true) {
          add({ kind: "note", text: "Passed to a member of staff.", tone: "warn" });
        }
        setActivity("speaking");
        break;
      case "filler":
        add({ kind: "agent", text: textOf(message.text) });
        setActivity("speaking");
        break;
      case "stop_audio":
        silence(live);
        add({ kind: "note", text: "You talked over the receptionist, so it stopped to listen.", tone: "plain" });
        break;
      case "speech_done":
        setActivity("listening");
        break;
      case "metrics":
        if (typeof message.total_ms === "number") {
          setTiming({
            total: message.total_ms,
            silence: numberOf(message.end_silence_ms),
            stt: numberOf(message.stt_ms),
            agent: numberOf(message.agent_ms),
            firstAudio: numberOf(message.tts_first_audio_ms),
          });
        }
        break;
      case "error": {
        const code = textOf(message.code);
        add({ kind: "note", text: ERRORS[code] ?? `Problem: ${code}`, tone: "bad" });
        break;
      }
      case "call_ended": {
        const reason = textOf(message.reason);
        add({ kind: "note", text: ENDED[reason] ?? "The call ended.", tone: "plain" });
        break;
      }
    }
  }

  async function start(phone: string) {
    if (current.current) return;
    const token = getToken();
    const Context = audioContextClass();
    const devices = microphones();
    setLines([]);
    setPartial("");
    setTiming(null);
    setCallId(null);
    setActivity("listening");
    if (token === null) {
      setProblem("You're signed out. Sign in again to make a test call.");
      return;
    }
    if (!Context || !devices) {
      setProblem(NO_MIC);
      return;
    }
    setProblem(null);
    setPhase("starting");
    const live: Live = {
      socket: null,
      capture: null,
      // Made during the click, so the browser lets it play sound.
      playback: new Context(),
      mic: null,
      analyser: null,
      samples: new Uint8Array(256),
      rate: 0,
      nextPlay: 0,
      playing: new Set(),
      over: false,
    };
    current.current = live;
    try {
      void live.playback?.resume();
      // No automatic gain: it makes people talking in the background as loud as the caller.
      live.mic = await devices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: false,
        },
      });
      if (isOver(live)) {
        live.mic.getTracks().forEach((track) => {
          track.stop();
        });
        return;
      }
      const capture = new Context({ sampleRate: CAPTURE_RATE });
      live.capture = capture;
      await capture.audioWorklet.addModule(WORKLET_URL);
      if (isOver(live)) return;
      const node = new AudioWorkletNode(capture, "capture");
      const source = capture.createMediaStreamSource(live.mic);
      source.connect(node);
      const analyser = capture.createAnalyser();
      analyser.fftSize = live.samples.length;
      source.connect(analyser);
      live.analyser = analyser;

      const scheme = window.location.protocol === "https:" ? "wss" : "ws";
      const socket = new WebSocket(`${scheme}://${window.location.host}${CALL_PATH}`);
      socket.binaryType = "arraybuffer";
      live.socket = socket;
      node.port.onmessage = ({ data }: MessageEvent<ArrayBuffer>) => {
        if (socket.readyState === WebSocket.OPEN) socket.send(data);
      };
      // The token goes in the first message, not the address, so it never ends up in a log.
      socket.onopen = () => {
        socket.send(JSON.stringify({ type: "start", token, caller_phone: phone }));
      };
      socket.onmessage = ({ data }: MessageEvent<string | ArrayBuffer>) => {
        if (typeof data === "string") onMessage(live, JSON.parse(data) as ServerMessage);
        else play(live, data);
      };
      socket.onclose = (event) => {
        finish(live, closeProblem(event));
      };
    } catch (error) {
      finish(live, micProblem(error));
    }
  }

  function end() {
    const live = current.current;
    if (!live) return;
    if (live.socket?.readyState === WebSocket.OPEN) {
      live.socket.send(JSON.stringify({ type: "end" }));
    }
    finish(live, null);
    add({ kind: "note", text: ENDED.caller_ended ?? "", tone: "plain" });
  }

  /** How loud the microphone is right now, 0 to 1. Only reads a ref, so it never changes. */
  const micLevel = useCallback((): number => {
    const live = current.current;
    if (!live?.analyser) return 0;
    live.analyser.getByteTimeDomainData(live.samples);
    let power = 0;
    for (const sample of live.samples) {
      const centred = (sample - 128) / 128;
      power += centred * centred;
    }
    return Math.min(1, Math.sqrt(power / live.samples.length) * 5);
  }, []);

  // Leaving the page hangs up, so the call doesn't keep a time slot held.
  useEffect(
    () => () => {
      const live = current.current;
      if (!live) return;
      current.current = null;
      if (live.socket?.readyState === WebSocket.OPEN) {
        live.socket.send(JSON.stringify({ type: "end" }));
      }
      live.over = true;
      silence(live);
      live.mic?.getTracks().forEach((track) => {
        track.stop();
      });
      quietly(live.capture);
      quietly(live.playback);
      live.socket?.close();
    },
    [],
  );

  return { phase, activity, lines, partial, timing, problem, callId, start, end, micLevel };
}
