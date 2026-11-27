import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import App from "./App.jsx";
import { ApiError } from "./api/client.js";
import EmailFeed from "./components/EmailFeed.jsx";
import { shortReason, stageList } from "./lib/reason.js";

const email = (o = {}) => ({
  message_id: "1a2118b0d7888194", thread_id: "t1", sender: "Platform <p@x.com>", subject: "Project shut down",
  received_at: "2026-11-25T10:00:00Z", category: "important", intent: "notification", confidence: 0.95,
  summary: null, key_points: [], needs_reply: false, reply_reason: "none", reply_by: null, reply_handled: false,
  errors: {}, missing: [], ...o,
});

const feed = (emails, onComplete = vi.fn()) =>
  render(
    <EmailFeed emails={emails} userEmail="me@gmail.com" filter="all" onFilter={() => {}} focusId={null}
      onSuggest={vi.fn()} onReplied={vi.fn()} onComplete={onComplete} loading={false} />
  );

describe("shortReason", () => {
  it.each([
    ["Gemini API error 429: You exceeded your current quota ... limit: 20", /quota exceeded/i],
    ["Gemini API error 503: This model is currently experiencing high demand", /overloaded/i],
    ["Gemini request failed (ReadTimeout): timed out", /timed out/i],
    ["Gemini API error 404: This model models/x is no longer available to new users", /model is not available/i],
    ["Gemini API error 403: API key not valid", /rejected the api key/i],
  ])("explains %s", (raw, expected) => {
    expect(shortReason(raw)).toMatch(expected);
  });

  it("truncates long unknown messages and tolerates empty input", () => {
    expect(shortReason("x".repeat(300)).length).toBeLessThanOrEqual(118);
    expect(shortReason(undefined)).toBe("");
    expect(stageList(["summary", "reply"])).toBe("summary, reply check");
  });
});

describe("email card when the analysis is incomplete", () => {
  it("says the summary is unavailable and why, instead of claiming it was skipped", () => {
    feed([email({ missing: ["summary"], errors: { summary: "Gemini API error 429: quota exceeded" } })]);
    expect(screen.getByText(/summary unavailable/i)).toHaveTextContent(/quota exceeded/i);
    expect(screen.queryByText(/skipped/i)).not.toBeInTheDocument();
  });

  it("handles an old analysis that has no recorded reason", () => {
    feed([email({ missing: ["summary"], errors: {} })]);
    expect(screen.getByText(/summary unavailable/i)).toHaveTextContent(/did not finish/i);
  });

  it("still says 'skipped' for spam and promotional mail, which never get a summary", () => {
    feed([email({ category: "promotional", missing: [] }), email({ message_id: "b2", category: "spam", missing: [] })]);
    expect(screen.getAllByText(/skipped for/i)).toHaveLength(2);
    expect(screen.queryByRole("button", { name: /retry/i })).not.toBeInTheDocument();
  });

  it("shows no retry button and no warning when everything succeeded", () => {
    feed([email({ summary: "All good.", missing: [] })]);
    expect(screen.getByText("All good.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /retry/i })).not.toBeInTheDocument();
    expect(screen.queryByText(/incomplete analysis/i)).not.toBeInTheDocument();
  });

  it("flags tasks / reply check that did not finish even when a summary exists", () => {
    feed([email({ summary: "Has summary.", missing: ["tasks", "reply"], errors: { tasks: "Gemini API error 503: high demand" } })]);
    expect(screen.getByText(/incomplete analysis/i)).toHaveTextContent("task extraction, reply check did not finish");
    expect(screen.getByRole("button", { name: /retry task extraction, reply check/i })).toBeInTheDocument();
  });

  it("the retry button names what it will retry and calls the handler with the message id", async () => {
    const onComplete = vi.fn().mockResolvedValue();
    feed([email({ missing: ["summary"] })], onComplete);
    await userEvent.click(screen.getByRole("button", { name: "Retry summary" }));
    expect(onComplete).toHaveBeenCalledWith("1a2118b0d7888194");
  });

  it("shows the failure inline when the retry fails again", async () => {
    feed([email({ missing: ["summary"] })], vi.fn().mockRejectedValue(new Error("Still failing: Gemini quota exceeded.")));
    await userEvent.click(screen.getByRole("button", { name: "Retry summary" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Still failing: Gemini quota exceeded.");
    expect(screen.getByRole("button", { name: "Retry summary" })).toBeEnabled(); // can try again
  });

  it("works next to the other card actions", () => {
    feed([email({ missing: ["summary"], needs_reply: true })]);
    const card = within(screen.getByTestId("email-1a2118b0d7888194"));
    expect(card.getByRole("button", { name: /retry summary/i })).toBeInTheDocument();
    expect(card.getByRole("button", { name: /generate reply/i })).toBeInTheDocument();
    expect(card.getByRole("link", { name: /open in gmail/i })).toBeInTheDocument();
  });
});

describe("dashboard retry flow", () => {
  const base = (over = {}) => ({
    loginUrl: "x", status: vi.fn().mockResolvedValue({ authenticated: true, email: "me@gmail.com" }),
    logout: vi.fn(), stats: vi.fn().mockResolvedValue({ total_analyzed: 1, important: 1, urgent: 0, pending_replies: 0, upcoming_deadlines: 0, overdue: 0 }),
    emails: vi.fn().mockResolvedValue([email({ missing: ["summary"], errors: { summary: "Gemini API error 429: quota" } })]),
    tasks: vi.fn().mockResolvedValue([]), drafts: vi.fn().mockResolvedValue([]), followups: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue([]), monitorStatus: vi.fn().mockResolvedValue(null),
    completeAnalysis: vi.fn().mockResolvedValue({ completed: ["summary"], still_missing: [], errors: {} }),
    ...over,
  });

  it("retries, refreshes the list and confirms", async () => {
    const api = base();
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Retry summary" }));
    expect(api.completeAnalysis).toHaveBeenCalledWith("1a2118b0d7888194");
    expect(await screen.findByRole("status")).toHaveTextContent("Analysis completed.");
    await waitFor(() => expect(api.emails).toHaveBeenCalledTimes(2)); // list reloaded
  });

  it("explains the reason when it still fails, and refreshes anyway", async () => {
    const api = base({
      completeAnalysis: vi.fn().mockResolvedValue({ completed: [], still_missing: ["summary"], errors: { summary: "Gemini API error 429: quota exceeded" } }),
    });
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Retry summary" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/still failing: gemini quota exceeded/i);
    expect(api.emails).toHaveBeenCalledTimes(2);
  });

  it("a server error on retry is shown on the card", async () => {
    const api = base({ completeAnalysis: vi.fn().mockRejectedValue(new ApiError(502, "Gmail error")) });
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Retry summary" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Gmail error");
  });

  it("an expired session during retry sends you back to sign-in", async () => {
    const api = base({ completeAnalysis: vi.fn().mockRejectedValue(new ApiError(401, "Not authenticated")) });
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Retry summary" }));
    expect(await screen.findByRole("link", { name: /connect gmail/i })).toBeInTheDocument();
  });
});
