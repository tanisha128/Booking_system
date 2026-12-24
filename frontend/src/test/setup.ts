import "@testing-library/jest-dom/vitest";
import { cleanup, configure } from "@testing-library/react";
import { afterEach, vi } from "vitest";

import { setToken } from "../auth/token";

// The overview loads its charts lazily; the first load in a busy test run can pass 1s.
configure({ asyncUtilTimeout: 5000 });

// jsdom has no layout, so charts measure nothing; this keeps ResponsiveContainer quiet.
class NoResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}
globalThis.ResizeObserver = NoResizeObserver;

afterEach(() => {
  cleanup();
  setToken(null);
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

// jsdom draws nothing; the landing page's animated canvas simply stays blank.
Object.defineProperty(HTMLCanvasElement.prototype, "getContext", {
  value: () => null,
});
