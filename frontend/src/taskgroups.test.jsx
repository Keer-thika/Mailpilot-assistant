import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import App from "./App.jsx";
import Deadlines, { groupTasks, reminderOf } from "./components/Deadlines.jsx";
import Reminders from "./components/Reminders.jsx";

const day = 86400000;
const iso = (offset) => new Date(Date.now() + offset * day).toISOString().slice(0, 10);

const T = (id, description, o = {}) => ({
  id, message_id: "m1", group_id: "tA", thread_id: "tA", kind: "action", description, due: null, priority: "medium", status: "open",
  subject: "Mail pilot meeting", sender: "Bob Smith <bob@x.com>", received_at: "2026-11-30T10:00:00Z", is_reply: false,
  alt_descriptions: [], reminder: null, reminder_severity: null, ...o,
});

const GROUP = [
  T(1, "Reply to confirm the meeting", { due: iso(-2), reminder: "overdue", reminder_severity: "high", is_reply: true, alt_descriptions: ["Confirm attendance by replying"] }),
  T(2, "Send the budget file", { due: iso(1), reminder: "due_soon", reminder_severity: "high" }),
  T(3, "Prepare the slides", { due: iso(30) }),
  T(4, "Book the room"),
];

describe("one parent card per email", () => {
  it("shows a parent card with a link to the email and each distinct action as its own subtask", () => {
    render(<Deadlines tasks={GROUP} onDone={vi.fn()} userEmail="me@example.com" />);
    const cards = document.querySelectorAll(".task-group");
    expect(cards).toHaveLength(1);
    const card = within(cards[0]);
    expect(card.getByText("Mail pilot meeting")).toBeInTheDocument();
    expect(card.getByText(/Bob Smith · 4 items/)).toBeInTheDocument();
    const link = card.getByRole("link", { name: /open in gmail: mail pilot meeting/i });
    expect(link).toHaveAttribute("href", "https://mail.google.com/mail/?authuser=me%40example.com#all/m1");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
    expect(card.getAllByRole("button", { name: /mark done/i })).toHaveLength(4);
    for (const text of ["Reply to confirm the meeting", "Send the budget file", "Prepare the slides", "Book the room"]) {
      expect(card.getByText(text)).toBeInTheDocument();
    }
    // only what needs attention is in front; the rest of the same email is folded under the card
    expect(card.getByText("2 more in this email")).toBeInTheDocument();
    const folded = document.querySelector(".more-in-card");
    expect(within(folded).getByText("Prepare the slides")).toBeInTheDocument();
    expect(within(folded).getByText("Book the room")).toBeInTheDocument();
    expect(within(document.querySelector(".subtasks")).queryByText("Book the room")).not.toBeInTheDocument();
  });

  it("shows the merged wording as history on the one task instead of a second task", () => {
    render(<Deadlines tasks={GROUP} onDone={vi.fn()} />);
    expect(screen.getAllByText(/Confirm attendance by replying/)).toHaveLength(1); // only as a note, never as its own row
    expect(screen.getByText(/Also: Confirm attendance by replying/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /mark done: confirm attendance/i })).not.toBeInTheDocument();
  });

  it("gives different emails their own cards, most urgent first, and tucks undated ones away", () => {
    const other = [T(10, "Pay the invoice", { message_id: "m9", group_id: "tZ", thread_id: "tZ", subject: "Invoice", due: iso(0), reminder: "due_soon" }),
                   T(11, "Read the newsletter", { message_id: "m8", group_id: "tY", thread_id: "tY", subject: "News" })];
    render(<Deadlines tasks={[...other, ...GROUP]} onDone={vi.fn()} />);
    const titles = [...document.querySelectorAll("#section-deadlines > ul.task-groups > .task-group .group-title")].map((n) => n.textContent);
    expect(titles).toEqual(["Mail pilot meeting", "Invoice"]); // overdue first, then due soon
    expect(screen.getByText("Later or no date (1)")).toBeInTheDocument();
    expect(within(document.querySelector(".later")).getByText("News")).toBeInTheDocument();
  });

  it("falls back to the email when the same task has no thread, and groups it by message", () => {
    const groups = groupTasks([{ id: 1, message_id: "mX", kind: "action", description: "Old", due: null, status: "open" },
                               { id: 2, message_id: "mX", kind: "action", description: "Older", due: null, status: "open" },
                               { id: 3, message_id: "mY", kind: "action", description: "Other", due: null, status: "open" }]);
    expect(groups.map((g) => g.subtasks.length).sort()).toEqual([1, 2]);
  });
});

describe("reminder status on the task", () => {
  it("marks Overdue and Due soon on the related task, once", () => {
    render(<Deadlines tasks={GROUP} onDone={vi.fn()} />);
    const row = (text) => screen.getByText(text).closest("li");
    expect(within(row("Reply to confirm the meeting")).getByText("Overdue")).toBeInTheDocument();
    expect(within(row("Send the budget file")).getByText("Due soon")).toBeInTheDocument();
    expect(within(row("Prepare the slides")).queryByText(/Overdue|Due soon/)).not.toBeInTheDocument();
    expect(within(row("Book the room")).queryByText(/Overdue|Due soon/)).not.toBeInTheDocument();
    expect(screen.getAllByText("Overdue")).toHaveLength(1);
  });

  it("uses the same rule locally when the server did not send a status", () => {
    expect(reminderOf({ due: iso(-1) })).toBe("overdue");
    expect(reminderOf({ due: iso(0) })).toBe("due_soon");
    expect(reminderOf({ due: iso(2) })).toBe("due_soon");
    expect(reminderOf({ due: iso(5) })).toBeNull();
    expect(reminderOf({ due: null })).toBeNull();
    expect(reminderOf({ due: iso(-1), reminder: null })).toBeNull(); // the server's answer wins
  });

  it("does not repeat task reminders in the Reminders card, and says where they went", async () => {
    const items = [
      { id: 1, kind: "task_overdue", severity: "high", text: "Overdue (2026-11-20): Reply to confirm the meeting", message_id: "m1" },
      { id: 2, kind: "task_due_soon", severity: "high", text: "Due 2026-12-01: Send the budget file", message_id: "m1" },
      { id: 3, kind: "reply_pending", severity: "medium", text: "Waiting for your answer to Bob: Mail pilot meeting", message_id: "m1" },
    ];
    render(<Reminders items={items} onDismiss={vi.fn()} onOpenEmail={vi.fn()} />);
    expect(screen.getByRole("heading", { name: "Reminders (1)" })).toBeInTheDocument();
    expect(screen.queryByText(/Reply to confirm the meeting/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Send the budget file/)).not.toBeInTheDocument();
    expect(screen.getByText(/Waiting for your answer to Bob/)).toBeInTheDocument();
    expect(screen.getByText(/2 overdue or due-soon tasks are marked on their task/)).toBeInTheDocument();
    document.body.insertAdjacentHTML("beforeend", '<div id="section-deadlines"></div>');
    const scroll = vi.fn();
    document.getElementById("section-deadlines").scrollIntoView = scroll;
    await userEvent.click(screen.getByRole("button", { name: "Show tasks" }));
    expect(scroll).toHaveBeenCalled();
  });

  it("keeps the other reminders, grouped per email, with their own Dismiss", async () => {
    const onDismiss = vi.fn().mockResolvedValue({});
    const items = [
      { id: 3, kind: "reply_pending", severity: "medium", text: "Waiting for your answer to Bob", message_id: "m1" },
      { id: 4, kind: "reply_pending", severity: "low", text: "Bob also asked about the budget", message_id: "m1" },
      { id: 5, kind: "reply_pending", severity: "medium", text: "Waiting for your answer to Carol", message_id: "m2" },
    ];
    render(<Reminders items={items} onDismiss={onDismiss} onOpenEmail={vi.fn()} />);
    expect(document.querySelectorAll(".rem-group")).toHaveLength(2); // one group per email
    expect(within(document.querySelectorAll(".rem-group")[0]).getAllByRole("button", { name: /dismiss reminder/i })).toHaveLength(2);
    await userEvent.click(screen.getByRole("button", { name: /dismiss reminder: waiting for your answer to carol/i }));
    expect(onDismiss).toHaveBeenCalledWith(5);
  });

  it("keeps the old empty message when nothing exists, and a softer one when only task reminders do", () => {
    const { rerender } = render(<Reminders items={[]} onDismiss={vi.fn()} onOpenEmail={vi.fn()} />);
    expect(screen.getByText("Nothing needs your attention right now.")).toBeInTheDocument();
    rerender(<Reminders items={[{ id: 1, kind: "task_overdue", severity: "high", text: "Overdue", message_id: "m1" }]} onDismiss={vi.fn()} onOpenEmail={vi.fn()} />);
    expect(screen.getByText("Nothing else needs your attention.")).toBeInTheDocument();
    expect(screen.getByText(/1 overdue or due-soon task is marked on its task/)).toBeInTheDocument();
  });
});

describe("completing subtasks one by one", () => {
  const makeServer = () => {
    const server = { tasks: GROUP.map((t) => ({ ...t })) };
    const api = {
      loginUrl: "http://api/auth/login",
      status: vi.fn().mockResolvedValue({ authenticated: true, email: "me@example.com" }),
      logout: vi.fn(),
      stats: vi.fn().mockResolvedValue({ total_analyzed: 1, important: 0, urgent: 0, pending_replies: 0, upcoming_deadlines: 3, overdue: 1, by_category: {} }),
      emails: vi.fn().mockResolvedValue([]),
      tasks: vi.fn(async () => server.tasks.map((t) => ({ ...t }))),
      notifications: vi.fn().mockResolvedValue([]),
      followups: vi.fn().mockResolvedValue([]),
      monitorStatus: vi.fn().mockResolvedValue(null),
      setTaskStatus: vi.fn(async (id) => {
        server.tasks = server.tasks.filter((t) => t.id !== id); // only that one: the server never touches its siblings
        return {};
      }),
    };
    return { server, api };
  };

  it("completing one action leaves the other actions of the same email open, with their own status", async () => {
    const { api } = makeServer();
    render(<App api={api} />);
    await screen.findByText("Reply to confirm the meeting");
    await userEvent.click(screen.getByRole("button", { name: "Mark done: Reply to confirm the meeting" }));
    expect(api.setTaskStatus).toHaveBeenCalledTimes(1);
    expect(api.setTaskStatus).toHaveBeenCalledWith(1, "done");
    await vi.waitFor(() => expect(screen.queryByText("Reply to confirm the meeting")).not.toBeInTheDocument());
    expect(screen.queryByText("Overdue")).not.toBeInTheDocument(); // its status left with it, immediately
    const budget = screen.getByText("Send the budget file").closest("li");
    expect(within(budget).getByText("Due soon")).toBeInTheDocument(); // the sibling keeps its own
    expect(screen.getByText("Prepare the slides")).toBeInTheDocument();
    expect(screen.getByText("Book the room")).toBeInTheDocument();
    expect(document.querySelectorAll(".task-group")).toHaveLength(1);
  });

  it("the card goes away once its last subtask is done", async () => {
    const { api, server } = makeServer();
    server.tasks = [GROUP[3]];
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: "Mark done: Book the room" }));
    await vi.waitFor(() => expect(screen.getByText("No open tasks or deadlines.")).toBeInTheDocument());
  });

  it("shows the server's reason when a subtask cannot be completed, and keeps it", async () => {
    const onDone = vi.fn().mockRejectedValue(new Error("Task not found"));
    render(<Deadlines tasks={GROUP} onDone={onDone} />);
    await userEvent.click(screen.getByRole("button", { name: "Mark done: Book the room" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Task not found");
    expect(screen.getByText("Book the room")).toBeInTheDocument();
  });
});


describe("only what needs attention is in front", () => {
  const many = (n) => Array.from({ length: n }, (_, i) =>
    T(100 + i, `Overdue thing ${i}`, { message_id: `x${i}`, group_id: `g${i}`, thread_id: `g${i}`, subject: `Email ${i}`, due: iso(-1 - i), reminder: "overdue", reminder_severity: "high" }));

  it("shows overdue, due-soon and reply tasks first and keeps later or undated ones out of the way", () => {
    const tasks = [...GROUP, T(50, "Read the newsletter", { message_id: "m8", group_id: "tY", thread_id: "tY", subject: "News" }),
                   T(51, "Plan the year", { message_id: "m7", group_id: "tX", thread_id: "tX", subject: "Planning", due: iso(40) })];
    render(<Deadlines tasks={tasks} onDone={vi.fn()} />);
    expect(screen.getByText("2 need attention")).toBeInTheDocument();
    const front = [...document.querySelectorAll("#section-deadlines > ul.task-groups .group-title")].map((n) => n.textContent);
    expect(front).toEqual(["Mail pilot meeting"]); // the only email with something that needs attention
    expect(screen.getByText("Later or no date (2)")).toBeInTheDocument();
    expect(document.querySelector(".later")).not.toHaveAttribute("open"); // collapsed by default
  });

  it("a reply you owe needs attention even without a date, and is marked Reply", () => {
    render(<Deadlines tasks={[T(1, "Reply to Ann", { is_reply: true })]} onDone={vi.fn()} />);
    const row = screen.getByText("Reply to Ann").closest("li");
    expect(within(row).getByText("Reply")).toBeInTheDocument();
    expect(screen.queryByText(/Later or no date/)).not.toBeInTheDocument();
  });

  it("says so when nothing needs attention, and keeps the rest one click away", () => {
    render(<Deadlines tasks={[T(1, "Plan the year", { due: iso(40) }), T(2, "Read the newsletter", { message_id: "m8", group_id: "tY", subject: "News" })]} onDone={vi.fn()} />);
    expect(screen.getByText("Nothing needs your attention right now.")).toBeInTheDocument();
    expect(screen.getByText("Later or no date (2)")).toBeInTheDocument();
    expect(screen.queryByText(/need attention$/)).not.toBeInTheDocument();
  });

  it("shows the first five cards and the rest on request", async () => {
    render(<Deadlines tasks={many(8)} onDone={vi.fn()} />);
    expect(document.querySelectorAll("#section-deadlines > ul.task-groups > .task-group")).toHaveLength(5);
    await userEvent.click(screen.getByRole("button", { name: "Show 3 more" }));
    expect(document.querySelectorAll("#section-deadlines > ul.task-groups > .task-group")).toHaveLength(8);
    await userEvent.click(screen.getByRole("button", { name: "Show fewer" }));
    expect(document.querySelectorAll("#section-deadlines > ul.task-groups > .task-group")).toHaveLength(5);
  });

  it("a meeting that already happened is not overdue and does not ask for attention", () => {
    expect(reminderOf({ kind: "meeting", due: iso(-3) })).toBeNull();
    expect(reminderOf({ kind: "meeting", due: iso(0) })).toBe("due_soon");
    expect(reminderOf({ kind: "action", due: iso(-3) })).toBe("overdue");
  });
});

describe("the Reminders card stays short", () => {
  const replies = (n) => Array.from({ length: n }, (_, i) => ({ id: i + 1, kind: "reply_pending", severity: "medium", text: `Waiting for your answer ${i}`, message_id: `m${i}` }));

  it("never lists drafts that can no longer be approved here", () => {
    render(<Reminders items={[{ id: 1, kind: "draft_awaiting_approval", severity: "low", text: "Draft reply awaits your approval", message_id: "m1" }]} onDismiss={vi.fn()} onOpenEmail={vi.fn()} />);
    expect(screen.queryByText(/awaits your approval/)).not.toBeInTheDocument();
    expect(screen.getByText("Nothing needs your attention right now.")).toBeInTheDocument();
  });

  it("shows the first five and the rest on request", async () => {
    render(<Reminders items={replies(8)} onDismiss={vi.fn()} onOpenEmail={vi.fn()} />);
    expect(screen.getByRole("heading", { name: "Reminders (8)" })).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /dismiss reminder/i })).toHaveLength(5);
    await userEvent.click(screen.getByRole("button", { name: "Show 3 more" }));
    expect(screen.getAllByRole("button", { name: /dismiss reminder/i })).toHaveLength(8);
  });
});
