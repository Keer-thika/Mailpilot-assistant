import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App.jsx";

// A tiny stand-in for the server: tasks and reminders live in `server`, and each way of replying changes them the way the
// real backend does (a reply task is completed, its reminder resolves, unrelated tasks stay). No Gmail, no email is sent.
const SRC = { group_id: "t1", thread_id: "t1", subject: "Q3 report", sender: "Bob Smith <bob@x.com>", received_at: "2026-11-20T10:00:00Z", alt_descriptions: [] };
const REPLY_TASK = { id: 1, message_id: "m1", kind: "action", description: "Respond to the meeting request", due: "2026-11-20", priority: "high", status: "open", reminder: "overdue", reminder_severity: "high", ...SRC };
const OTHER_TASK = { id: 2, message_id: "m1", kind: "action", description: "Pay the invoice", due: "2026-11-21", priority: "medium", status: "open", reminder: "overdue", reminder_severity: "high", ...SRC };
// Reminders about TASKS now show on the task itself; the Reminders card keeps the ones about the email (reply needed, drafts).
const REPLY_REMINDER = { id: 11, kind: "reply_pending", severity: "high", text: "Reply needed to Bob: Q3 report", message_id: "m1", due: null, read: false };
const OTHER_REMINDER = { id: 12, kind: "reply_pending", severity: "medium", text: "Waiting for your answer to Carol: Budget", message_id: "m2", due: null, read: false };

const email = {
  message_id: "m1", thread_id: "t1", sender: "Bob Smith <bob@x.com>", subject: "Q3 report", received_at: "2026-11-20T10:00:00Z",
  category: "urgent", intent: "request", confidence: 0.9, summary: "Bob wants a reply.", key_points: [], needs_reply: true,
  reply_reason: "asks", reply_by: null, reply_handled: false,
};
const replyDraft = { id: 5, message_id: "m1", thread_id: "t1", to_addr: "Bob Smith <bob@x.com>", subject: "Re: Q3 report", body: "Hi Bob, will do.", guidance_source: "default", prompt_id: null, prompt_name: null, tone: null, generation_count: 1, saved_to_gmail: false, status: "draft", last_error: null };

function makeServer() {
  const server = {
    tasks: [{ ...REPLY_TASK }, { ...OTHER_TASK }],
    reminders: [{ ...REPLY_REMINDER }, { ...OTHER_REMINDER }],
    // what the backend does when the user replies (from Mailpilot or Gmail, or marks it by hand)
    replyHappened() {
      server.tasks = server.tasks.filter((t) => t.id !== REPLY_TASK.id);
      server.reminders = server.reminders.filter((r) => r.id !== REPLY_REMINDER.id);
    },
  };
  const api = {
    loginUrl: "http://api/auth/login",
    status: vi.fn().mockResolvedValue({ authenticated: true, email: "me@example.com" }),
    logout: vi.fn().mockResolvedValue({ ok: true }),
    stats: vi.fn().mockResolvedValue({ total_analyzed: 1, important: 0, urgent: 1, pending_replies: 1, upcoming_deadlines: 2, overdue: 2, by_category: {} }),
    emails: vi.fn(async () => [email]),
    tasks: vi.fn(async () => server.tasks.map((t) => ({ ...t }))),
    notifications: vi.fn(async () => server.reminders.map((r) => ({ ...r }))),
    followups: vi.fn().mockResolvedValue([]),
    replyDrafts: vi.fn().mockResolvedValue([]),
    prompts: vi.fn().mockResolvedValue([]),
    chat: vi.fn(),
    monitorStatus: vi.fn().mockResolvedValue({ enabled: true, mode: "polling", poll_minutes: 5, last_run_at: new Date().toISOString(), last_ok_at: null, last_error: null, last_counts: {}, watch_expires_at: null }),
    dismissNotification: vi.fn().mockResolvedValue({ ok: true }),
    setTaskStatus: vi.fn().mockResolvedValue({}),
    generateReply: vi.fn().mockResolvedValue(replyDraft),
    sendReply: vi.fn(async () => {
      server.replyHappened();
      return { ...replyDraft, status: "sent" };
    }),
    markReplied: vi.fn(async () => {
      server.replyHappened();
      return { ok: true, tasks_completed: 1 };
    }),
    runMonitor: vi.fn(async () => {
      server.replyHappened(); // the monitor found your reply in Gmail
      return { analyzed: 0, replies_resolved: 1, reply_tasks_completed: 1, deferred: 0, errors: [] };
    }),
  };
  return { server, api };
}

const tasksCard = () => within(document.getElementById("section-deadlines"));
const remindersCard = () => within(document.getElementById("section-reminders"));

async function open(api) {
  render(<App api={api} />);
  await screen.findByTestId("email-m1"); // the dashboard has loaded
  await tasksCard().findByText("Respond to the meeting request");
}

function expectReplyTaskGone() {
  expect(tasksCard().queryByText("Respond to the meeting request")).not.toBeInTheDocument();
  expect(remindersCard().queryByText(/Reply needed to Bob/)).not.toBeInTheDocument();
  // unrelated work is untouched, in both cards (the other task keeps its Overdue status on the task itself)
  const other = tasksCard().getByText("Pay the invoice").closest("li");
  expect(within(other).getByText("Overdue")).toBeInTheDocument();
  expect(remindersCard().getByText(/answer to Carol/)).toBeInTheDocument();
}

afterEach(() => vi.useRealTimers());

describe("reply tasks complete themselves when you reply", () => {
  it("starts with the reply task and its reminder showing, next to an unrelated task", async () => {
    const { api } = makeServer();
    await open(api);
    expect(remindersCard().getByText(/Reply needed to Bob/)).toBeInTheDocument();
    const reply = tasksCard().getByText("Respond to the meeting request").closest("li");
    expect(within(reply).getByText("Overdue")).toBeInTheDocument(); // the status sits on the task, not in a second list
    expect(remindersCard().queryByText(/Overdue/)).not.toBeInTheDocument();
    expect(tasksCard().getByText("Pay the invoice")).toBeInTheDocument();
  });

  it("a reply sent from Mailpilot removes the task and its reminder straight away, and keeps the unrelated task", async () => {
    const { api } = makeServer();
    await open(api);
    const card = within(await screen.findByTestId("email-m1"));
    await userEvent.click(card.getByRole("button", { name: /generate reply/i }));
    await card.findByDisplayValue("Hi Bob, will do.");
    await userEvent.click(card.getByRole("button", { name: "Send" }));
    await userEvent.click(card.getByRole("button", { name: "Send now" }));
    expect(api.sendReply).toHaveBeenCalledTimes(1);
    await card.findByText(/reply sent/i);
    await vi.waitFor(() => expect(tasksCard().queryByText("Respond to the meeting request")).not.toBeInTheDocument());
    expectReplyTaskGone();
  });

  it("a reply the monitor finds in Gmail removes them as soon as you check, and says how many tasks it completed", async () => {
    const { api } = makeServer();
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: /check now/i }));
    expect(await screen.findByText(/1 reply task completed/)).toBeInTheDocument();
    expectReplyTaskGone();
  });

  it("a reply the monitor found in the background shows up on the next automatic refresh, with no click", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { api, server } = makeServer();
    await open(api);
    server.replyHappened(); // the scheduled monitor cycle ran on the server
    await act(async () => {
      await vi.advanceTimersByTimeAsync(60_000);
    });
    await vi.waitFor(() => expect(tasksCard().queryByText("Respond to the meeting request")).not.toBeInTheDocument());
    expectReplyTaskGone();
  });

  it("marking the email as replied removes the reply task and its reminder too", async () => {
    const { api } = makeServer();
    await open(api);
    await userEvent.click(within(await screen.findByTestId("email-m1")).getByRole("button", { name: /mark as replied/i }));
    expect(api.markReplied).toHaveBeenCalledWith("m1");
    await vi.waitFor(() => expect(tasksCard().queryByText("Respond to the meeting request")).not.toBeInTheDocument());
    expectReplyTaskGone();
  });

  it("repeated checks after the task is gone change nothing and do not show a second completion", async () => {
    const { api, server } = makeServer();
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: /check now/i }));
    expect(await screen.findByText(/1 reply task completed/)).toBeInTheDocument();
    api.runMonitor.mockImplementation(async () => ({ analyzed: 0, replies_resolved: 0, reply_tasks_completed: 0, deferred: 0, errors: [] }));
    await userEvent.click(screen.getByRole("button", { name: /check now/i }));
    await screen.findByText(/Checked: 0 new emails analyzed\./);
    expect(screen.queryByText(/reply task/)).not.toBeInTheDocument();
    expect(server.tasks.map((t) => t.description)).toEqual(["Pay the invoice"]);
    expectReplyTaskGone();
  });

  it("a task that is not a reply task is left alone when you reply, and stays until you finish it", async () => {
    const { api, server } = makeServer();
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: /check now/i }));
    await screen.findByText(/1 reply task completed/);
    await userEvent.click(within(tasksCard().getByText("Pay the invoice").closest("li")).getByRole("button", { name: /mark done/i }));
    expect(api.setTaskStatus).toHaveBeenCalledWith(2, "done");
    expect(server.tasks.map((t) => t.id)).toContain(2); // only the user's own click completes it (the fake server ignores it here)
  });
});
