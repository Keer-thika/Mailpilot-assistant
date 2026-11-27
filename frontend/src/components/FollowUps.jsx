import { useCallback, useEffect, useState } from "react";
import { Card, ErrorNote, senderName } from "./ui.jsx";

const DAY = 86400000;

function dueLabel(f, now = Date.now()) {
  const diff = new Date(f.due_at).getTime() - now;
  if (diff <= 0) return { text: "Follow up now", late: true };
  const days = Math.ceil(diff / DAY);
  return { text: days <= 1 ? "Due tomorrow" : `Due in ${days} days`, late: false };
}

const sentAgo = (iso, now = Date.now()) => {
  const d = Math.max(0, Math.floor((now - new Date(iso).getTime()) / DAY));
  return d === 0 ? "today" : d === 1 ? "yesterday" : `${d} days ago`;
};

/** Sent emails still waiting for an answer. Mailpilot only reminds: it never sends a follow-up itself. */
export default function FollowUps({ api, onUnauthorized }) {
  const [items, setItems] = useState(null);
  const [error, setError] = useState(null);
  const [busyId, setBusyId] = useState(null);

  const load = useCallback(async () => {
    try {
      setItems(await api.followups());
    } catch (e) {
      if (e.status === 401) onUnauthorized?.();
      else setError(e.message);
    }
  }, [api, onUnauthorized]);

  useEffect(() => {
    load();
    const t = setInterval(load, 60_000);
    return () => clearInterval(t);
  }, [load]);

  const act = async (id, fn) => {
    setBusyId(id);
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      if (e.status === 401) onUnauthorized?.();
      else setError(e.message);
    } finally {
      setBusyId(null);
    }
  };

  const due = (items ?? []).filter((f) => f.due).length;
  return (
    <Card title={`Follow-ups${items?.length ? ` (${items.length})` : ""}`} id="section-followups">
      <ErrorNote error={error} />
      {items === null ? (
        <p className="muted">Loading…</p>
      ) : items.length === 0 ? (
        <p className="empty">No sent emails are waiting for an answer.</p>
      ) : (
        <>
          {due > 0 && <p className="fine">{due} ready to follow up. Write the follow-up yourself in Gmail.</p>}
          <ul className="tasks followups">
            {items.map((f) => {
              const d = dueLabel(f);
              return (
                <li key={f.id} className={d.late ? "overdue" : ""}>
                  <div>
                    <span className="task-text">{f.subject}</span>
                    <span className="fine">
                      To {senderName(f.to_addr)} · sent {sentAgo(f.sent_at)}
                    </span>
                    <span className="task-due">{d.text}</span>
                  </div>
                  <div className="row-actions">
                    <button className="btn btn-small" disabled={busyId === f.id} onClick={() => act(f.id, () => api.followupDone(f.id))} aria-label={`Mark follow-up done: ${f.subject}`}>
                      Done
                    </button>
                    <select
                      className="role-select"
                      aria-label={`Snooze follow-up: ${f.subject}`}
                      value=""
                      disabled={busyId === f.id}
                      onChange={(e) => e.target.value && act(f.id, () => api.followupSnooze(f.id, Number(e.target.value)))}
                    >
                      <option value="">Snooze</option>
                      <option value="1">1 day</option>
                      <option value="3">3 days</option>
                      <option value="7">1 week</option>
                    </select>
                    <button className="btn btn-small btn-ghost" disabled={busyId === f.id} onClick={() => act(f.id, () => api.followupDismiss(f.id))} aria-label={`Dismiss follow-up: ${f.subject}`}>
                      Dismiss
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </Card>
  );
}
