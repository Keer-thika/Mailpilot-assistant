import { useState } from "react";
import { gmailUrl } from "../lib/gmail.js";
import { Card, ErrorNote, senderName } from "./ui.jsx";

const KIND = { action: "Task", deadline: "Deadline", meeting: "Meeting" };
const REMINDER = { overdue: "Overdue", due_soon: "Due soon" };
const RANK = { overdue: 0, due_soon: 1 };
const DAY = 86400000;
const SHOWN_AT_FIRST = 5; // parent cards shown before "Show more"

const day = (d) => (d ? d.slice(0, 10) : null);
const iso = (ms) => new Date(ms).toISOString().slice(0, 10);

function timeOf(due) {
  const m = /T(\d{2}):(\d{2})/.exec(due ?? "");
  if (!m) return "";
  const h = Number(m[1]);
  return `${h % 12 || 12}:${m[2]} ${h < 12 ? "AM" : "PM"}`;
}

// The reminder status of one task. The server decides it (so the card and the Reminders rule always agree); an older
// response without the field falls back to the same rule: past due = overdue (a meeting that already happened is not),
// within 2 days = due soon.
export function reminderOf(t) {
  if (t.reminder !== undefined) return t.reminder;
  const d = day(t.due);
  if (!d) return null;
  if (d < iso(Date.now())) return t.kind === "meeting" ? null : "overdue";
  return d <= iso(Date.now() + 2 * DAY) ? "due_soon" : null;
}

// What needs attention now: overdue, due soon, or a reply you owe. Everything else (later, undated, already past
// meetings) is kept, but out of the way.
export const needsAttention = (t) => reminderOf(t) !== null || t.is_reply === true;

const urgency = (t) => RANK[reminderOf(t)] ?? (t.is_reply ? 2 : 3);

/** One parent per source email or conversation, with that email's different actions as its subtasks. */
export function groupTasks(tasks) {
  const byId = new Map();
  for (const t of tasks) {
    const id = t.group_id || t.thread_id || t.message_id;
    if (!byId.has(id)) byId.set(id, []);
    byId.get(id).push(t);
  }
  const groups = [...byId].map(([id, items]) => {
    const subtasks = [...items].sort(
      (a, b) => urgency(a) - urgency(b) || (day(a.due) ?? "9999").localeCompare(day(b.due) ?? "9999") || a.id - b.id,
    );
    const newest = [...items].sort((a, b) => (b.received_at ?? "").localeCompare(a.received_at ?? ""))[0];
    return {
      id,
      subtasks,
      attention: subtasks.filter(needsAttention),
      rest: subtasks.filter((t) => !needsAttention(t)),
      newest,
      title: newest.subject || "Email",
      rank: Math.min(...items.map(urgency)),
      first: subtasks.map((t) => day(t.due)).find(Boolean) ?? "9999",
    };
  });
  return groups.sort((a, b) => a.rank - b.rank || a.first.localeCompare(b.first) || a.title.localeCompare(b.title));
}

export default function Deadlines({ tasks, onDone, userEmail }) {
  const [error, setError] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [showAll, setShowAll] = useState(false);
  const groups = groupTasks(tasks);
  const now = groups.filter((g) => g.attention.length);
  const later = groups.filter((g) => !g.attention.length);
  const laterCount = later.reduce((n, g) => n + g.subtasks.length, 0);
  const attentionCount = now.reduce((n, g) => n + g.attention.length, 0);
  const visible = showAll ? now : now.slice(0, SHOWN_AT_FIRST);

  const done = async (id) => {
    setBusyId(id);
    setError(null);
    try {
      await onDone(id); // only this subtask: the others of the same email stay open
    } catch (e) {
      setError(e.message);
    } finally {
      setBusyId(null);
    }
  };

  const row = (t) => {
    const rem = reminderOf(t);
    const alts = t.alt_descriptions ?? [];
    const time = t.kind === "meeting" ? timeOf(t.due) : "";
    return (
      <li key={t.id} className={rem === "overdue" ? "overdue" : ""}>
        <div>
          <span className="task-kind">{KIND[t.kind] ?? t.kind}</span>
          <span className="task-text">{t.description}</span>
          {alts.length > 0 && <span className="task-note">Also: {alts.join("; ")}</span>}
          <span className="task-due">{t.due ? `${t.due.slice(0, 10)}${time ? ` · ${time}` : ""}` : "No date"}</span>
        </div>
        <div className="subtask-side">
          {rem && <span className={`rem-chip rem-chip-${rem}`}>{REMINDER[rem]}</span>}
          {!rem && t.is_reply && <span className="rem-chip rem-chip-reply">Reply</span>}
          <button className="btn btn-small" disabled={busyId === t.id} onClick={() => done(t.id)} aria-label={`Mark done: ${t.description}`}>
            Done
          </button>
        </div>
      </li>
    );
  };

  // `everything`: the "later" section lists all of an email's items; the main list lists only what needs attention and
  // folds the rest of that email under "N more in this email".
  const group = (g, everything = false) => {
    const link = gmailUrl(g.newest.message_id, userEmail);
    const shown = everything ? g.subtasks : g.attention;
    const folded = everything ? [] : g.rest;
    return (
      <li key={g.id} className={`task-group ${g.rank === 0 ? "group-overdue" : g.rank === 1 ? "group-soon" : ""}`}>
        <div className="group-head">
          <span className="group-title">{g.title}</span>
          <span className="fine">
            {g.newest.sender ? `${senderName(g.newest.sender)} · ` : ""}
            {g.subtasks.length} {g.subtasks.length === 1 ? "item" : "items"}
            {link && (
              <>
                {" · "}
                <a className="link" href={link} target="_blank" rel="noopener noreferrer" aria-label={`Open in Gmail: ${g.title}`}>
                  Open in Gmail
                </a>
              </>
            )}
          </span>
        </div>
        <ul className="tasks subtasks">{shown.map(row)}</ul>
        {folded.length > 0 && (
          <details className="more-in-card">
            <summary>{folded.length} more in this email</summary>
            <ul className="tasks subtasks">{folded.map(row)}</ul>
          </details>
        )}
      </li>
    );
  };

  return (
    <Card
      title="Deadlines & tasks"
      id="section-deadlines"
      right={attentionCount > 0 ? <span className="fine">{attentionCount} need{attentionCount === 1 ? "s" : ""} attention</span> : null}
    >
      <ErrorNote error={error} />
      {tasks.length === 0 ? (
        <p className="empty">No open tasks or deadlines.</p>
      ) : (
        <>
          {now.length === 0 ? (
            <p className="empty">Nothing needs your attention right now.</p>
          ) : (
            <ul className="task-groups">{visible.map((g) => group(g))}</ul>
          )}
          {now.length > SHOWN_AT_FIRST && (
            <button className="link show-more" onClick={() => setShowAll(!showAll)}>
              {showAll ? "Show fewer" : `Show ${now.length - SHOWN_AT_FIRST} more`}
            </button>
          )}
          {later.length > 0 && (
            <details className="later">
              <summary>Later or no date ({laterCount})</summary>
              <ul className="task-groups">{later.map((g) => group(g, true))}</ul>
            </details>
          )}
        </>
      )}
    </Card>
  );
}
