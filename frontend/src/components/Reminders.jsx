import { useState } from "react";
import { Card, ErrorNote } from "./ui.jsx";

const KIND = {
  reply_pending: "Reply",
};

// Reminders about a TASK (overdue / due soon) are shown on that task in "Deadlines & tasks", not repeated here.
const ON_THE_TASK = new Set(["task_overdue", "task_due_soon"]);
// Drafts awaiting approval can no longer be approved from the dashboard, so they are not shown as something to do.
const HIDDEN = new Set(["draft_awaiting_approval"]);
const SHOWN_AT_FIRST = 5;

export default function Reminders({ items, onDismiss, onOpenEmail }) {
  const [error, setError] = useState(null);
  const [busyId, setBusyId] = useState(null);
  const [showAll, setShowAll] = useState(false);

  const shown = items.filter((n) => !ON_THE_TASK.has(n.kind) && !HIDDEN.has(n.kind));
  const onTasks = items.filter((n) => ON_THE_TASK.has(n.kind)).length;
  // One group per email: its entries sit together. Only the first few are shown, the rest one click away.
  const visible = showAll ? shown : shown.slice(0, SHOWN_AT_FIRST);
  const groups = [];
  const byEmail = new Map();
  for (const n of visible) {
    const key = n.message_id ?? `n${n.id}`;
    if (!byEmail.has(key)) {
      byEmail.set(key, []);
      groups.push([key, byEmail.get(key)]);
    }
    byEmail.get(key).push(n);
  }

  const dismiss = async (id) => {
    setBusyId(id);
    setError(null);
    try {
      await onDismiss(id);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusyId(null);
    }
  };

  const toTasks = () => document.getElementById("section-deadlines")?.scrollIntoView?.({ behavior: "smooth", block: "start" });

  return (
    <Card title={`Reminders${shown.length ? ` (${shown.length})` : ""}`} id="section-reminders">
      <ErrorNote error={error} />
      {shown.length === 0 ? (
        <p className="empty">{onTasks ? "Nothing else needs your attention." : "Nothing needs your attention right now."}</p>
      ) : (
        <ul className="reminders">
          {groups.map(([key, entries]) => (
            <li key={key} className="rem-group">
              <ul className="rem-entries">
                {entries.map((n) => (
                  <li key={n.id} className={`rem rem-${n.severity}`}>
                    <div>
                      <span className="task-kind">{KIND[n.kind] ?? n.kind}</span>
                      {n.message_id ? (
                        <button className="link" onClick={() => onOpenEmail(n.message_id)}>
                          {n.text}
                        </button>
                      ) : (
                        <span className="task-text">{n.text}</span>
                      )}
                    </div>
                    <button className="btn btn-small" disabled={busyId === n.id} onClick={() => dismiss(n.id)} aria-label={`Dismiss reminder: ${n.text}`}>
                      Dismiss
                    </button>
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
      )}
      {shown.length > SHOWN_AT_FIRST && (
        <button className="link show-more" onClick={() => setShowAll(!showAll)}>
          {showAll ? "Show fewer" : `Show ${shown.length - SHOWN_AT_FIRST} more`}
        </button>
      )}
      {onTasks > 0 && (
        <p className="fine rem-on-tasks">
          {onTasks} overdue or due-soon task{onTasks === 1 ? " is" : "s are"} marked on {onTasks === 1 ? "its" : "their"} task.{" "}
          <button className="link" onClick={toTasks}>
            Show tasks
          </button>
        </p>
      )}
    </Card>
  );
}
