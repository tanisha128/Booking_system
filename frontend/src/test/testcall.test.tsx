import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { fakeApi, meAs, renderApp } from "./fakeApi";

/** Stands in for the voice connection: the test plays the server. */
class FakeSocket {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  static last: FakeSocket | null = null;

  readyState = FakeSocket.CONNECTING;
  binaryType = "blob";
  sent: unknown[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code: number; reason: string }) => void) | null = null;

  constructor(readonly url: string) {
    FakeSocket.last = this;
  }

  send(data: unknown) {
    this.sent.push(typeof data === "string" ? JSON.parse(data) : data);
  }

  close() {
    this.readyState = FakeSocket.CLOSED;
  }

  open() {
    this.readyState = FakeSocket.OPEN;
    this.onopen?.();
  }

  say(message: object) {
    this.onmessage?.({ data: JSON.stringify(message) });
  }

  speak(samples: number[]) {
    this.onmessage?.({ data: new Int16Array(samples).buffer });
  }

  drop(code: number, reason = "") {
    this.readyState = FakeSocket.CLOSED;
    this.onclose?.({ code, reason });
  }
}

/** Enough of the browser's audio to run a call without sound. */
class FakeAudioContext {
  state = "running";
  currentTime = 0;
  destination = {};
  audioWorklet = { addModule: () => Promise.resolve() };
  resume() {
    return Promise.resolve();
  }
  close() {
    this.state = "closed";
    return Promise.resolve();
  }
  createMediaStreamSource() {
    return { connect: () => undefined };
  }
  createAnalyser() {
    return { fftSize: 0, connect: () => undefined, getByteTimeDomainData: () => undefined };
  }
  createBuffer(_channels: number, length: number, rate: number) {
    const data = new Float32Array(length);
    return { duration: length / rate, getChannelData: () => data };
  }
  createBufferSource() {
    return { buffer: null, onended: null, connect: () => undefined, start: vi.fn(), stop: vi.fn() };
  }
}

class FakeWorkletNode {
  port = { onmessage: null };
}

const stopMic = vi.fn();

function withMicrophone() {
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal("AudioContext", FakeAudioContext);
  vi.stubGlobal("AudioWorkletNode", FakeWorkletNode);
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: {
      getUserMedia: () => Promise.resolve({ getTracks: () => [{ stop: stopMic }] }),
    },
  });
}

afterEach(() => {
  delete (navigator as { mediaDevices?: unknown }).mediaDevices;
  FakeSocket.last = null;
});

function managerApi() {
  return fakeApi({
    "GET /api/v1/auth/me": meAs("manager"),
    "GET /api/v1/handoffs": [],
  });
}

async function startCall(): Promise<FakeSocket> {
  await userEvent.click(await screen.findByRole("button", { name: "Start call" }));
  await vi.waitFor(() => {
    expect(FakeSocket.last).not.toBeNull();
  });
  const socket = FakeSocket.last as FakeSocket;
  act(() => {
    socket.open();
  });
  return socket;
}

describe("the test call page", () => {
  it("is in the sidebar for managers, and not for staff", async () => {
    managerApi();
    renderApp("/test-call");

    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "Test call" })).toHaveAttribute(
      "href",
      "/test-call",
    );
    expect(screen.getByRole("heading", { name: "Test call" })).toBeInTheDocument();
  });

  it("sends staff back to their schedule", async () => {
    fakeApi({
      "GET /api/v1/auth/me": meAs("staff", "s-1"),
      "GET /api/v1/bookings": [],
      "GET /api/v1/staff": [],
      "GET /api/v1/services": [],
    });
    renderApp("/test-call");

    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).queryByRole("link", { name: "Test call" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Test call" })).toBeNull();
  });

  it("asks for the country code before calling", async () => {
    managerApi();
    withMicrophone();
    renderApp("/test-call");

    const number = await screen.findByLabelText("Caller's phone number");
    await userEvent.clear(number);
    await userEvent.type(number, "98765 43210");
    await userEvent.click(screen.getByRole("button", { name: "Start call" }));

    expect(screen.getByRole("alert")).toHaveTextContent(/with its country code/);
    expect(FakeSocket.last).toBeNull();
  });

  it("says so when the browser has no microphone", async () => {
    managerApi();
    renderApp("/test-call");

    await userEvent.click(await screen.findByRole("button", { name: "Start call" }));

    expect(screen.getByRole("alert")).toHaveTextContent(/can't use a microphone/);
  });

  it("shows the conversation as it happens and links to the saved call", async () => {
    managerApi();
    withMicrophone();
    renderApp("/test-call");

    const socket = await startCall();
    expect(socket.url).toMatch(/\/api\/v1\/voice\/calls$/);
    expect(socket.url).not.toContain("a-token");
    expect(socket.sent[0]).toEqual({
      type: "start",
      token: "a-token",
      caller_phone: "+919000000001",
    });

    act(() => {
      socket.say({ type: "loading" });
    });
    expect(screen.getByRole("status")).toHaveTextContent(/Connecting/);

    act(() => {
      socket.say({ type: "ready", call_id: "call-9", sample_rate: 22050 });
      socket.say({ type: "reply", text: "Hello, welcome to Sunrise Dental!", handed_off: false });
      socket.speak([0, 1200, -1200, 0]);
    });
    const log = screen.getByRole("log", { name: "Conversation" });
    expect(within(log).getByText("Hello, welcome to Sunrise Dental!")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Speaking…");

    act(() => {
      socket.say({ type: "speech_done" });
      socket.say({ type: "speech_started" });
      socket.say({ type: "partial", text: "I want to" });
    });
    expect(within(log).getByText("I want to…")).toBeInTheDocument();

    act(() => {
      socket.say({ type: "transcript", text: "I want to book a check-up" });
      socket.say({
        type: "metrics",
        total_ms: 1614,
        end_silence_ms: 600,
        stt_ms: 468,
        agent_ms: 487,
        tts_first_audio_ms: 59,
      });
    });
    expect(within(log).queryByText("I want to…")).toBeNull();
    expect(within(log).getByText("I want to book a check-up")).toBeInTheDocument();
    expect(screen.getByText(/Last reply started 1.6 s after you stopped talking/)).toBeInTheDocument();

    act(() => {
      socket.say({ type: "call_ended", reason: "handed_off" });
      socket.drop(1000);
    });
    expect(within(log).getByText(/passed the call to staff/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open this call in Calls →" })).toHaveAttribute(
      "href",
      "/calls/call-9",
    );
    expect(screen.getByRole("button", { name: "Call again" })).toBeInTheDocument();
    expect(stopMic).toHaveBeenCalled();
  });

  it("hangs up when asked", async () => {
    managerApi();
    withMicrophone();
    renderApp("/test-call");

    const socket = await startCall();
    act(() => {
      socket.say({ type: "ready", call_id: "call-9", sample_rate: 22050 });
    });
    await userEvent.click(screen.getByRole("button", { name: "End call" }));

    expect(socket.sent).toContainEqual({ type: "end" });
    expect(screen.getByText("You ended the call.")).toBeInTheDocument();
    // The same click must not also press the Start button that takes its place.
    expect(FakeSocket.last).toBe(socket);
    expect(screen.getByRole("button", { name: "Call again" })).toBeInTheDocument();
  });

  it("explains why the server turned the call down", async () => {
    managerApi();
    withMicrophone();
    renderApp("/test-call");

    const socket = await startCall();
    act(() => {
      socket.drop(4503, "Voice is switched off. Set VOICE_ENABLED=true.");
    });

    expect(screen.getByRole("alert")).toHaveTextContent("Voice is switched off");
  });
});
