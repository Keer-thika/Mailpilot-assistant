import { useState } from "react";
import { Card, ErrorNote } from "./ui.jsx";

const KIND = { action: "Task", deadline: "Deadline", meeting: "Meeting" };
const today = () => new Date().toISOString().slice(0, 10);

const day = (d) => (d ? d.slice(0, 10) : null);

function timeOf(due) {
  const m = /T(\d{2}):(\d{2})/.exec(due ?? "");
  if (!m) return "";
  const h = Number(m[1]);
  return `${h % 12 || 12}:${m[2]} ${h < 12 ? "AM" : "PM"}`;
}

// A meeting from the same email and on the same date as a task/deadline is shown as a note on that task.
function mergeMeetings(tasks) {
  const merged = new Map();
  const hidden = new Set();
  for (const m of tasks) {
    if (m.kind !== "meeting" || !m.due) continue;
    const host = tasks.find(
      (t) => t.kind !== "meeting" && t.message_id === m.message_id && day(t.due) === day(m.due),
    );
    if (!host) continue;
    merged.set(host.id, [...(merged.get(host.id) ?? []), m]);
    hidden.add(m.id);
  }
  return { list: tasks.filter((t) => !hidden.has(t.id)), merged };
}

export default function Deadlines({ tasks, onDone }) {
  const [error, setError] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const { list, merged } = mergeMeetings(tasks);
  const dated = list.filter((t) => t.due);
  const undated = list.filter((t) => !t.due);

  const done = async (id) => {
    setBusyId(id);
    setError(null);
    try {
      await onDone(id);
      for (const m of merged.get(id) ?? []) await onDone(m.id);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusyId(null);
    }
  };

  const row = (t) => {
    const overdue = t.due && t.due.slice(0, 10) < today();
    return (
      <li key={t.id} className={overdue ? "overdue" : ""}>
        <div>
          <span className="task-kind">{KIND[t.kind] ?? t.kind}</span>
          <span className="task-text">{t.description}</span>
          <span className="task-due">{t.due ? (overdue ? `Overdue · ${t.due.slice(0, 10)}` : t.due.slice(0, 10)) : "No date"}</span>
          {(merged.get(t.id) ?? []).map((m) => (
            <span key={m.id} className="task-note">
              {m.description}
              {timeOf(m.due) ? ` ${timeOf(m.due)}` : ""}
            </span>
          ))}
        </div>
        <button className="btn btn-small" disabled={busyId === t.id} onClick={() => done(t.id)} aria-label={`Mark done: ${t.description}`}>
          Done
        </button>
      </li>
    );
  };

  return (
    <Card title="Deadlines & tasks" id="section-deadlines">
      <ErrorNote error={error} />
      {tasks.length === 0 ? (
        <p className="empty">No open tasks or deadlines.</p>
      ) : (
        <>
          <ul className="tasks">{dated.map(row)}</ul>
          {undated.length > 0 && (
            <details>
              <summary>{undated.length} without a date</summary>
              <ul className="tasks">{undated.map(row)}</ul>
            </details>
          )}
        </>
      )}
    </Card>
  );
}
