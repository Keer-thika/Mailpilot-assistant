import { useCallback, useEffect, useState } from "react";
import { gmailUrl } from "../lib/gmail.js";
import { Card, ErrorNote, fmtDate, senderName } from "./ui.jsx";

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

// What the card says about the automatic follow-up (opt-in in Settings), or null when it is not involved.
function autoStatus(f) {
  const state = f.auto_state ?? "none";
  if (state === "sent") return { text: `Follow-up sent · waiting for reply${f.auto_sent_at ? ` (${fmtDate(f.auto_sent_at)})` : ""}`, kind: "sent" };
  if (state === "failed") return { text: `Automatic follow-up not sent. ${f.auto_note ?? ""}`.trim(), kind: "warn" };
  if (state === "cancelled") return { text: f.auto_note || "Automatic follow-up cancelled.", kind: "note" };
  if (f.auto_scheduled) return { text: f.due ? "Automatic follow-up: Mailpilot is sending it now." : "Automatic follow-up scheduled", kind: "scheduled" };
  if (f.auto_note) return { text: f.auto_note, kind: "note" };
  return null;
}

/** Sent emails still waiting for an answer. Mailpilot only reminds, unless the user turned on automatic follow-ups. */
export default function FollowUps({ api, onUnauthorized, userEmail }) {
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

  // Only the ones Mailpilot will NOT send itself still need the user to write the follow-up.
  const due = (items ?? []).filter((f) => f.due && (f.auto_state ?? "none") === "none" && !f.auto_scheduled).length;
  const automatic = (items ?? []).some((f) => f.auto_scheduled || f.auto_state === "sent");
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
          {automatic && (
            <p className="fine">
              Done or Dismiss cancels an automatic follow-up that has not been sent yet. Snooze moves its send time. Mailpilot never sends
              more than one per conversation. Once it is sent, Done or Dismiss only close the card.
            </p>
          )}
          <ul className="tasks followups">
            {items.map((f) => {
              const auto = autoStatus(f);
              const sent = f.auto_state === "sent";
              const d = sent ? { text: "", late: false } : dueLabel(f);
              const link = gmailUrl(f.message_id, userEmail);
              return (
                <li key={f.id} className={d.late ? "overdue" : ""}>
                  <div>
                    <span className="task-text">{f.subject}</span>
                    <span className="fine">
                      To {senderName(f.to_addr)} · sent {sentAgo(f.sent_at)}
                    </span>
                    {d.text && <span className="task-due">{d.text}</span>}
                    {auto && <span className={`auto-status auto-${auto.kind}`}>{auto.text}</span>}
                    {link && (
                      <a className="link fine" href={link} target="_blank" rel="noopener noreferrer" aria-label={`Open in Gmail: ${f.subject}`}>
                        Open in Gmail
                      </a>
                    )}
                  </div>
                  <div className="row-actions">
                    <button className="btn btn-small" disabled={busyId === f.id} onClick={() => act(f.id, () => api.followupDone(f.id))} title={f.auto_scheduled ? "Close it. The automatic follow-up will not be sent." : undefined} aria-label={`Mark follow-up done: ${f.subject}`}>
                      Done
                    </button>
                    <select
                      className="role-select"
                      aria-label={`Snooze follow-up: ${f.subject}`}
                      title={f.auto_scheduled ? "Move the automatic follow-up to a later time." : undefined}
                      value=""
                      disabled={busyId === f.id}
                      onChange={(e) => e.target.value && act(f.id, () => api.followupSnooze(f.id, Number(e.target.value)))}
                    >
                      <option value="">Snooze</option>
                      <option value="1">1 day</option>
                      <option value="3">3 days</option>
                      <option value="7">1 week</option>
                    </select>
                    <button className="btn btn-small btn-ghost" disabled={busyId === f.id} onClick={() => act(f.id, () => api.followupDismiss(f.id))} title={f.auto_scheduled ? "Hide it. The automatic follow-up will not be sent." : undefined} aria-label={`Dismiss follow-up: ${f.subject}`}>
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
