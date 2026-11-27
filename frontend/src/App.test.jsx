import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi, beforeEach } from "vitest";
import App from "./App.jsx";
import { ApiError, api as realApi } from "./api/client.js";

const email = (o = {}) => ({
  message_id: "m1", thread_id: "t1", sender: "Bob Smith <bob@x.com>", subject: "Q3 report",
  received_at: "2026-11-20T10:00:00Z", category: "urgent", intent: "request", confidence: 0.9,
  summary: "Bob wants the Q3 numbers by Friday.", key_points: ["Due Friday"], needs_reply: true,
  reply_reason: "asks for numbers", reply_by: "2026-11-27", reply_handled: false, ...o,
});

function makeApi(over = {}) {
  return {
    loginUrl: "http://api/auth/login",
    status: vi.fn().mockResolvedValue({ authenticated: true, email: "me@example.com" }),
    logout: vi.fn().mockResolvedValue({ ok: true }),
    stats: vi.fn().mockResolvedValue({
      total_analyzed: 12, important: 3, urgent: 2, pending_replies: 4, upcoming_deadlines: 5, overdue: 1, by_category: {},
    }),
    emails: vi.fn().mockResolvedValue([
      email(),
      email({ message_id: "m2", subject: "Newsletter", category: "promotional", summary: null, key_points: [], needs_reply: false }),
    ]),
    tasks: vi.fn().mockResolvedValue([
      { id: 1, message_id: "m1", kind: "deadline", description: "Send Q3 numbers", due: "2026-11-27", priority: "high", status: "open" },
      { id: 2, message_id: "m1", kind: "action", description: "Undated thing", due: null, priority: "low", status: "open" },
    ]),
    drafts: vi.fn().mockResolvedValue([]),
    followups: vi.fn().mockResolvedValue([]),
    notificationPrefs: vi.fn().mockResolvedValue({ critical_enabled: true, reminders_enabled: true, summary_enabled: false, followups_enabled: true, summary_time: "08:00", meeting_lead_minutes: [15], quiet_enabled: false, quiet_start: "22:00", quiet_end: "07:00", critical_breaks_quiet: false, followup_days: 3, show_details: false, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }),
    updateNotificationPrefs: vi.fn().mockImplementation(async (p) => p),
    pushConfig: vi.fn().mockResolvedValue({ enabled: false, public_key: null }),
    pushDevices: vi.fn().mockResolvedValue([]),
    notificationEvents: vi.fn().mockResolvedValue([]),
    setTaskStatus: vi.fn().mockResolvedValue({}),
    markReplied: vi.fn().mockResolvedValue({ ok: true }),
    sync: vi.fn().mockResolvedValue({ analyzed: 2, already_analyzed: 1, failed: 0, errors: [] }),
    suggestReply: vi.fn().mockResolvedValue({ status: "awaiting_approval" }),
    replyDrafts: vi.fn().mockResolvedValue([]),
    prompts: vi.fn().mockResolvedValue([]),
    decideDraft: vi.fn().mockResolvedValue({}),
    chat: vi.fn().mockResolvedValue({ answer: "Bob needs the Q3 report.", message_ids: ["m1"] }),
    monitorStatus: vi.fn().mockResolvedValue({
      enabled: true, mode: "polling", poll_minutes: 5, last_run_at: new Date(Date.now() - 3 * 60000).toISOString(),
      last_ok_at: null, last_error: null, last_counts: {}, watch_expires_at: null,
    }),
    runMonitor: vi.fn().mockResolvedValue({ analyzed: 2, replies_resolved: 1, deferred: 0, errors: [] }),
    notifications: vi.fn().mockResolvedValue([
      { id: 11, kind: "task_overdue", severity: "high", text: "Overdue (2026-11-20): File taxes", message_id: "m1", due: "2026-11-20", read: false },
    ]),
    dismissNotification: vi.fn().mockResolvedValue({ ok: true }),
    ...over,
  };
}

const draft = { id: 7, message_id: "m1", thread_id: "t1", to_addr: "Bob Smith <bob@x.com>", subject: "Re: Q3 report", body: "Hi Bob, will do.", status: "pending_approval" };

describe("auth gate", () => {
  it("shows login with a Connect Gmail link when signed out", async () => {
    render(<App api={makeApi({ status: vi.fn().mockResolvedValue({ authenticated: false, email: null }) })} />);
    const link = await screen.findByRole("link", { name: /connect gmail/i });
    expect(link).toHaveAttribute("href", "http://api/auth/login");
  });

  it("shows an error on login screen when the backend is unreachable", async () => {
    render(<App api={makeApi({ status: vi.fn().mockRejectedValue(new ApiError(0, "Cannot reach the server.")) })} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot reach the server");
  });

  it("returns to login when the API reports 401", async () => {
    const api = makeApi({ stats: vi.fn().mockRejectedValue(new ApiError(401, "Not authenticated")) });
    render(<App api={api} />);
    expect(await screen.findByRole("link", { name: /connect gmail/i })).toBeInTheDocument();
  });

  it("sign out calls the API and shows login", async () => {
    const api = makeApi();
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /sign out/i }));
    expect(api.logout).toHaveBeenCalled();
    expect(await screen.findByRole("link", { name: /connect gmail/i })).toBeInTheDocument();
  });
});

describe("dashboard", () => {
  beforeEach(() => vi.clearAllMocks());

  it("renders stat cards with backend numbers", async () => {
    render(<App api={makeApi()} />);
    await screen.findByText("Q3 report");
    const stat = (label) => screen.getByText(label, { selector: ".stat-label" }).closest(".stat");
    expect(within(stat("Emails analyzed")).getByText("12")).toBeInTheDocument();
    expect(within(stat("Important")).getByText("3")).toBeInTheDocument();
    expect(within(stat("Urgent")).getByText("2")).toBeInTheDocument();
    expect(within(stat("Pending replies")).getByText("4")).toBeInTheDocument();
    expect(within(stat("Upcoming deadlines")).getByText("5")).toBeInTheDocument();
    expect(screen.getByText("1 overdue")).toBeInTheDocument();
  });

  it("shows AI summaries, with a note for mail that was not summarised", async () => {
    render(<App api={makeApi()} />);
    expect(await screen.findByText("Bob wants the Q3 numbers by Friday.")).toBeInTheDocument();
    expect(screen.getByText(/skipped for promotional/i)).toBeInTheDocument();
    expect(screen.getByText(/reply needed/i).closest("p")).toHaveTextContent("by 2026-11-27");
  });

  it("filter chips narrow the feed to a category", async () => {
    render(<App api={makeApi()} />);
    await screen.findByText("Newsletter");
    const chips = within(screen.getByRole("group", { name: /filter emails/i }));
    await userEvent.click(chips.getByRole("button", { name: "Promo" }));
    expect(screen.queryByText("Q3 report")).not.toBeInTheDocument();
    expect(screen.getByText("Newsletter")).toBeInTheDocument();
    await userEvent.click(chips.getByRole("button", { name: "Needs reply" }));
    expect(screen.queryByText("Newsletter")).not.toBeInTheDocument();
    expect(screen.getByText("Q3 report")).toBeInTheDocument();
  });

  it("clicking the Urgent stat card filters the feed", async () => {
    render(<App api={makeApi()} />);
    await screen.findByText("Newsletter");
    await userEvent.click(screen.getByText("Urgent", { selector: ".stat-label" }).closest("button"));
    expect(screen.queryByText("Newsletter")).not.toBeInTheDocument();
    expect(screen.getByText("Q3 report")).toBeInTheDocument();
  });

  it("renders email text as text, never as HTML", async () => {
    const evil = email({ subject: "<img src=x onerror=alert(1)>", summary: "<b>bold</b>" });
    render(<App api={makeApi({ emails: vi.fn().mockResolvedValue([evil]) })} />);
    expect(await screen.findByText("<img src=x onerror=alert(1)>")).toBeInTheDocument();
    expect(document.querySelector("img")).toBeNull();
    expect(document.querySelector(".summary b")).toBeNull();
  });

  it("lists deadlines and marks one done", async () => {
    const api = makeApi();
    render(<App api={api} />);
    await screen.findByText("Send Q3 numbers");
    expect(screen.getByText(/1 without a date/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /mark done: send q3 numbers/i }));
    expect(api.setTaskStatus).toHaveBeenCalledWith(1, "done");
    await waitFor(() => expect(api.tasks).toHaveBeenCalledTimes(2)); // refreshed
  });

  it("Analyze new emails syncs and reports the result", async () => {
    const api = makeApi();
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /analyze new emails/i }));
    expect(api.sync).toHaveBeenCalledWith(5);
    expect(await screen.findByRole("status")).toHaveTextContent("Analyzed 2 new emails, 1 already analyzed.");
  });

  it("shows sync errors", async () => {
    const api = makeApi({ sync: vi.fn().mockRejectedValue(new ApiError(502, "Gmail error (500)")) });
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /analyze new emails/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Gmail error (500)");
  });

  it("Mark as replied calls the API", async () => {
    const api = makeApi();
    render(<App api={api} />);
    await screen.findByText("Q3 report");
    await userEvent.click(screen.getByRole("button", { name: /mark as replied/i }));
    expect(api.markReplied).toHaveBeenCalledWith("m1");
  });
});

describe("suggested replies", () => {
  const replyDraft = { id: 5, message_id: "m1", thread_id: "t1", to_addr: "Bob Smith <bob@x.com>", subject: "Re: Q3 report", body: "Hi Bob, will do.", guidance_source: "default", prompt_id: null, prompt_name: null, tone: null, generation_count: 1, saved_to_gmail: false, status: "draft", last_error: null };

  it("Generate reply writes a suggestion straight away and sends nothing", async () => {
    const api = makeApi({ generateReply: vi.fn().mockResolvedValue(replyDraft), sendReply: vi.fn() });
    render(<App api={api} />);
    const card = within(await screen.findByTestId("email-m1"));
    await userEvent.click(card.getByRole("button", { name: /generate reply/i }));
    expect(await card.findByDisplayValue("Hi Bob, will do.")).toBeInTheDocument();
    expect(api.sendReply).not.toHaveBeenCalled();
  });

  it("only mail that needs a reply gets the Generate reply button", async () => {
    render(<App api={makeApi({ emails: vi.fn().mockResolvedValue([email(), email({ message_id: "m3", subject: "FYI", needs_reply: false })]) })} />);
    expect(within(await screen.findByTestId("email-m1")).getByRole("button", { name: /generate reply/i })).toBeInTheDocument();
    expect(within(screen.getByTestId("email-m3")).queryByRole("button", { name: /generate reply/i })).not.toBeInTheDocument();
  });

  it("after sending, the card shows Reply sent instead of the reply tools", async () => {
    const api = makeApi({ generateReply: vi.fn().mockResolvedValue(replyDraft), sendReply: vi.fn().mockResolvedValue({ ...replyDraft, status: "sent" }) });
    render(<App api={api} />);
    const card = within(await screen.findByTestId("email-m1"));
    await userEvent.click(card.getByRole("button", { name: /generate reply/i }));
    await card.findByDisplayValue("Hi Bob, will do.");
    await userEvent.click(card.getByRole("button", { name: "Send" }));
    await userEvent.click(card.getByRole("button", { name: "Send now" }));
    expect(await card.findByText(/reply sent/i)).toBeInTheDocument();
    expect(card.queryByRole("button", { name: /generate reply/i })).not.toBeInTheDocument();
    expect(card.queryByLabelText("Reply editor")).not.toBeInTheDocument();
    expect(card.queryByRole("button", { name: /mark as replied/i })).not.toBeInTheDocument();
  });

  it("an email whose reply was already sent shows Reply sent", async () => {
    render(<App api={makeApi({ emails: vi.fn().mockResolvedValue([email({ reply_sent: true, reply_handled: true })]) })} />);
    const card = within(await screen.findByTestId("email-m1"));
    expect(await card.findByText(/reply sent/i)).toBeInTheDocument();
    expect(card.queryByRole("button", { name: /generate reply/i })).not.toBeInTheDocument();
  });

  const withDraft = () => {
    const api = makeApi({ drafts: vi.fn().mockResolvedValue([draft]) });
    return api;
  };
  const openDrafts = async () => userEvent.click(await screen.findByRole("tab", { name: /suggested replies \(1\)/i }));

  it("approves an unmodified draft", async () => {
    const api = withDraft();
    render(<App api={api} />);
    await openDrafts();
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(api.decideDraft).toHaveBeenCalledWith(7, "approve", undefined);
    expect(await screen.findByRole("status")).toHaveTextContent(/NOT been sent/);
  });

  it("sends an edit decision with the new text when the draft was changed", async () => {
    const api = withDraft();
    render(<App api={api} />);
    await openDrafts();
    const box = screen.getByLabelText("Reply text");
    await userEvent.clear(box);
    await userEvent.type(box, "Different reply");
    await userEvent.click(screen.getByRole("button", { name: /approve edited version/i }));
    expect(api.decideDraft).toHaveBeenCalledWith(7, "edit", "Different reply");
  });

  it("rejects a draft", async () => {
    const api = withDraft();
    render(<App api={api} />);
    await openDrafts();
    await userEvent.click(screen.getByRole("button", { name: "Reject" }));
    expect(api.decideDraft).toHaveBeenCalledWith(7, "reject", undefined);
  });

  it("shows decision errors inline and keeps the draft", async () => {
    const api = makeApi({
      drafts: vi.fn().mockResolvedValue([draft]),
      decideDraft: vi.fn().mockRejectedValue(new ApiError(409, "Draft already approved")),
    });
    render(<App api={api} />);
    await openDrafts();
    await userEvent.click(screen.getByRole("button", { name: "Approve" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Draft already approved");
    expect(screen.getByLabelText("Reply text")).toBeInTheDocument();
  });
});

describe("chat", () => {
  it("sends a question and shows the answer with source links", async () => {
    const api = makeApi();
    render(<App api={api} />);
    await screen.findByText("Q3 report");
    await userEvent.type(screen.getByLabelText("Ask your inbox"), "what is urgent?");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(api.chat).toHaveBeenCalledWith("what is urgent?");
    expect(await screen.findByText("Bob needs the Q3 report.")).toBeInTheDocument();
    const source = screen.getByRole("button", { name: "Q3 report", description: "" });
    expect(source).toHaveClass("source");
  });

  it("suggestion chips ask the question directly", async () => {
    const api = makeApi();
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /which emails need a reply/i }));
    expect(api.chat).toHaveBeenCalledWith("Which emails need a reply?");
  });

  it("shows chat errors in the conversation", async () => {
    const api = makeApi({ chat: vi.fn().mockRejectedValue(new ApiError(502, "Chat failed: quota")) });
    render(<App api={api} />);
    await userEvent.type(await screen.findByLabelText("Ask your inbox"), "hi");
    await userEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Chat failed: quota")).toBeInTheDocument();
  });

  it("does not send empty questions", async () => {
    const api = makeApi();
    render(<App api={api} />);
    await screen.findByText("Q3 report");
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  });
});

describe("api client", () => {
  beforeEach(() => vi.restoreAllMocks());

  it("sends cookies and JSON, and maps error bodies", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "Draft already approved" }), { status: 409 })
    );
    await expect(realApi.decideDraft(3, "edit", "text")).rejects.toMatchObject({ status: 409, message: "Draft already approved" });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toMatch(/\/drafts\/3\/decision$/);
    expect(init).toMatchObject({ method: "POST", credentials: "include" });
    expect(JSON.parse(init.body)).toEqual({ decision: "edit", body: "text" });
  });

  it("reports a network failure clearly", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValue(new TypeError("fail"));
    await expect(realApi.stats()).rejects.toMatchObject({ status: 0, message: expect.stringMatching(/backend/i) });
  });

  it("encodes ids and query parameters", async () => {
    const f = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}"));
    await realApi.suggestReply("a/b c", "be brief & kind");
    expect(f.mock.calls[0][0]).toContain("/emails/a%2Fb%20c/draft?instructions=be+brief+%26+kind");
  });
});


describe("background monitoring", () => {
  it("shows monitor status with mode, interval and last check", async () => {
    render(<App api={makeApi()} />);
    const bar = await screen.findByTestId("monitor-bar");
    expect(bar).toHaveTextContent("polling, every 5 min");
    expect(bar).toHaveTextContent("3 min ago");
  });

  it("surfaces a monitor error such as expired Gmail authorization", async () => {
    const api = makeApi({
      monitorStatus: vi.fn().mockResolvedValue({ enabled: true, mode: "polling", poll_minutes: 5, last_run_at: null, last_error: "Gmail is not connected or authorization expired; sign in again." }),
    });
    render(<App api={api} />);
    expect(await screen.findByTestId("monitor-bar")).toHaveTextContent(/authorization expired/);
  });

  it("says so when background monitoring is disabled", async () => {
    render(<App api={makeApi({ monitorStatus: vi.fn().mockResolvedValue({ enabled: false, mode: "polling", poll_minutes: 5 }) })} />);
    expect(await screen.findByText(/background monitoring is off/i)).toBeInTheDocument();
  });

  it("Check now runs the monitor, reports the outcome and refreshes", async () => {
    const api = makeApi();
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /check now/i }));
    expect(api.runMonitor).toHaveBeenCalled();
    expect(await screen.findByRole("status")).toHaveTextContent("Checked: 2 new emails analyzed, 1 reply flag cleared.");
    await waitFor(() => expect(api.stats).toHaveBeenCalledTimes(2));
  });

  it("Check now reports a run that is already in progress", async () => {
    const api = makeApi({ runMonitor: vi.fn().mockRejectedValue(new ApiError(409, "A monitoring run is already in progress")) });
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /check now/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already in progress");
  });

  it("lists reminders and dismisses one", async () => {
    const api = makeApi();
    render(<App api={api} />);
    expect(await screen.findByText("Overdue (2026-11-20): File taxes")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Reminders (1)" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /dismiss reminder: overdue/i }));
    expect(api.dismissNotification).toHaveBeenCalledWith(11);
    await waitFor(() => expect(api.notifications).toHaveBeenCalledTimes(2));
  });

  it("shows an empty state when there are no reminders", async () => {
    render(<App api={makeApi({ notifications: vi.fn().mockResolvedValue([]) })} />);
    expect(await screen.findByText(/nothing needs your attention/i)).toBeInTheDocument();
  });

  it("the dashboard still loads if monitoring endpoints fail", async () => {
    const api = makeApi({
      monitorStatus: vi.fn().mockRejectedValue(new ApiError(500, "boom")),
      notifications: vi.fn().mockRejectedValue(new ApiError(500, "boom")),
    });
    render(<App api={api} />);
    expect(await screen.findByText("Q3 report")).toBeInTheDocument();
    expect(screen.queryByTestId("monitor-bar")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("auto-refreshes every minute to pick up background changes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const api = makeApi();
      render(<App api={api} />);
      await screen.findByText("Q3 report");
      expect(api.stats).toHaveBeenCalledTimes(1);
      await vi.advanceTimersByTimeAsync(60_000);
      await waitFor(() => expect(api.stats).toHaveBeenCalledTimes(2));
    } finally {
      vi.useRealTimers();
    }
  });

  it("a reminder links to its email", async () => {
    render(<App api={makeApi()} />);
    await userEvent.click(await screen.findByRole("button", { name: "Overdue (2026-11-20): File taxes" }));
    await waitFor(() => expect(screen.getByTestId("email-m1")).toHaveClass("focused"));
  });
});
