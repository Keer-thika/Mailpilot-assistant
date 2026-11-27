import { useState } from "react";
import { Card, ErrorNote } from "./ui.jsx";

const KIND = {
  task_overdue: "Overdue",
  task_due_soon: "Due soon",
  reply_pending: "Reply",
  draft_awaiting_approval: "Approval",
};

export default function Reminders({ items, onDismiss, onOpenEmail }) {
  const [error, setError] = useState(null);
  const [busyId, setBusyId] = useState(null);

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

  return (
    <Card title={`Reminders${items.length ? ` (${items.length})` : ""}`} id="section-reminders">
      <ErrorNote error={error} />
      {items.length === 0 ? (
        <p className="empty">Nothing needs your attention right now.</p>
      ) : (
        <ul className="reminders">
          {items.map((n) => (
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
      )}
    </Card>
  );
}
