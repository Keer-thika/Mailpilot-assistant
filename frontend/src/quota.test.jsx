import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import App from "./App.jsx";
import MonitorBar from "./components/MonitorBar.jsx";
import { shortReason } from "./lib/reason.js";

const status = (o = {}) => ({
  enabled: true, mode: "polling", poll_minutes: 5, last_run_at: new Date().toISOString(),
  last_error: null, ai_paused_until: null, ...o,
});
const hours = (h) => new Date(Date.now() + h * 3600_000).toISOString();

describe("monitor bar and the Gemini daily quota", () => {
  it("says AI analysis is paused, until when, and why", () => {
    render(<MonitorBar status={status({ ai_paused_until: hours(5) })} onCheck={() => {}} />);
    const bar = screen.getByTestId("monitor-bar");
    expect(bar).toHaveTextContent(/AI analysis paused until/i);
    expect(bar).toHaveTextContent(/daily quota used up/i);
    expect(bar).toHaveClass("monitor-warn");
  });

  it("shows no pause once the time has passed", () => {
    render(<MonitorBar status={status({ ai_paused_until: hours(-1) })} onCheck={() => {}} />);
    expect(screen.getByTestId("monitor-bar")).not.toHaveTextContent(/paused/i);
    expect(screen.getByTestId("monitor-bar")).not.toHaveClass("monitor-warn");
  });

  it("shows no pause when the backend reports none", () => {
    render(<MonitorBar status={status()} onCheck={() => {}} />);
    expect(screen.getByTestId("monitor-bar")).not.toHaveTextContent(/paused/i);
  });

  it("does not repeat the raw error while paused, but explains other errors in plain words", () => {
    const raw = "a1b2: classification: Gemini daily quota exceeded (resets in about 22h 37m) [retry_after=81430s]";
    const { rerender } = render(<MonitorBar status={status({ last_error: raw, ai_paused_until: hours(5) })} onCheck={() => {}} />);
    expect(screen.getByTestId("monitor-bar")).not.toHaveTextContent(/retry_after/);
    rerender(<MonitorBar status={status({ last_error: raw })} onCheck={() => {}} />);
    expect(screen.getByTestId("monitor-bar")).toHaveTextContent(/quota exceeded \(free-tier limit\)/i);
    expect(screen.getByTestId("monitor-bar")).not.toHaveTextContent(/retry_after/);
  });

  it("keeps showing ordinary errors unchanged", () => {
    render(<MonitorBar status={status({ last_error: "Gmail is not connected or authorization expired; sign in again." })} onCheck={() => {}} />);
    expect(screen.getByTestId("monitor-bar")).toHaveTextContent("authorization expired; sign in again.");
  });
});

describe("quota wording", () => {
  it("recognises the marker the backend puts in daily-quota errors", () => {
    expect(shortReason("Gemini daily quota exceeded (resets in about 22h 37m) [retry_after=81430s]")).toMatch(/quota exceeded/i);
  });
});

describe("notices after sync / check now", () => {
  const base = (over = {}) => ({
    loginUrl: "x", status: vi.fn().mockResolvedValue({ authenticated: true, email: "me@gmail.com" }), logout: vi.fn(),
    stats: vi.fn().mockResolvedValue({ total_analyzed: 0, important: 0, urgent: 0, pending_replies: 0, upcoming_deadlines: 0, overdue: 0 }),
    emails: vi.fn().mockResolvedValue([]), tasks: vi.fn().mockResolvedValue([]), drafts: vi.fn().mockResolvedValue([]), followups: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue([]), monitorStatus: vi.fn().mockResolvedValue(status()), ...over,
  });

  it("sync failure from a daily quota reads as a sentence, not a raw API dump", async () => {
    const api = base({
      sync: vi.fn().mockResolvedValue({
        analyzed: 0, already_analyzed: 0, failed: 1,
        errors: ["1a2118b0d7888194: classification: Gemini daily quota exceeded (resets in about 22h 37m) [retry_after=81430s]"],
      }),
    });
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /analyze new emails/i }));
    const note = await screen.findByRole("status");
    expect(note).toHaveTextContent(/1 failed \(Gemini quota exceeded \(free-tier limit\), try again later\)/);
    expect(note).not.toHaveTextContent(/retry_after|1a2118b0/);
  });

  it("check now reports a quota problem in plain words", async () => {
    const api = base({
      runMonitor: vi.fn().mockResolvedValue({
        analyzed: 0, replies_resolved: 0, deferred: 3,
        errors: ["x: classification: Gemini daily quota exceeded [retry_after=3600s]"],
      }),
    });
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /check now/i }));
    expect(await screen.findByRole("status")).toHaveTextContent(/Problem: Gemini quota exceeded/);
  });
});
