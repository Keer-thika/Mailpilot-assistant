import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Every backend route. In "phone" mode (npm run dev:phone) the browser talks to ONE address and this server forwards
// these paths to the backend, so a single public HTTPS tunnel to port 5173 serves the whole app (login cookie included).
const BACKEND = "http://localhost:8000";
const BACKEND_PATHS = [
  "/auth", "/emails", "/dashboard", "/tasks", "/replies", "/drafts", "/monitor", "/notifications", "/settings", "/admin",
  "/chat", "/reply-drafts", "/prompts", "/style", "/notification-prefs", "/notification-events", "/push", "/followups",
  "/health", "/gmail",
];

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    strictPort: true,
    allowedHosts: true, // a tunnel arrives with its own host name (development server only)
    proxy: Object.fromEntries(BACKEND_PATHS.map((p) => [p, { target: BACKEND, changeOrigin: false }])),
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: "./src/test-setup.js",
    css: false,
    // Default pools crash on Node 26 ("reading config" of undefined); VM pools work.
    pool: "vmForks",
  },
});
