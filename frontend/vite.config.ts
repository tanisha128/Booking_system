import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// In development the API runs separately (docker compose, or uvicorn on :8000). Proxying it
// keeps the dashboard and API on one origin, so no CORS setup is needed, as in production.
const api = process.env.API_ORIGIN ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: api, ws: true },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    css: false,
    restoreMocks: true,
    // The first test in a file also loads the lazy pages and the chart library: slow on a busy machine.
    testTimeout: 15_000,
  },
});
