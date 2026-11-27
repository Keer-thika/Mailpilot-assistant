import { useEffect, useRef, useState } from "react";
import { gmailUrl } from "../lib/gmail.js";
import { shortReason, stageList } from "../lib/reason.js";
import ReplyEditor from "./ReplyEditor.jsx";
import { Badge, Card, ErrorNote, fmtDate, senderName } from "./ui.jsx";

const FILTERS = [
  ["all", "All"],
  ["urgent", "Urgent"],
  ["important", "Important"],
  ["needs_reply", "Needs reply"],
  ["normal", "Normal"],
  ["promotional", "Promo"],
  ["spam", "Spam"],
];

// Mail in these categories intentionally gets no summary, tasks or reply check (saves AI quota).
const SKIPPED = ["spam", "promotional"];

function EmailItem({ email, userEmail, focused, api, onReplySent, onReplied, onComplete }) {
  const ref = useRef(null);
  const [replying, setReplying] = useState(false);
  const [sentNow, setSentNow] = useState(false);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (focused) ref.current?.scrollIntoView?.({ behavior: "smooth", block: "center" });
  }, [focused]);

  const run = async (name, fn) => {
    setBusy(name);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(null);
    }
  };

  const pending = email.needs_reply && !email.reply_handled;
  const gmailLink = gmailUrl(email.message_id, userEmail);
  const missing = email.missing ?? [];
  const otherMissing = missing.filter((s) => s !== "summary");
  const reason = shortReason(Object.values(email.errors ?? {})[0]);
  const replied = email.reply_sent || sentNow;
  // Only mail that actually needs an answer gets the reply tools; once answered it shows "Reply sent" instead.
  const canReply = pending && !replied && !SKIPPED.includes(email.category);
  return (
    <article ref={ref} className={`email ${focused ? "focused" : ""}`} data-testid={`email-${email.message_id}`}>
      <div className="email-top">
        <Badge category={email.category} />
        <h3>{email.subject || "(no subject)"}</h3>
      </div>
      <p className="meta">
        {senderName(email.sender)} · {fmtDate(email.received_at)}
      </p>
      {email.summary ? (
        <p className="summary">{email.summary}</p>
      ) : SKIPPED.includes(email.category) ? (
        <p className="summary muted">No summary (skipped for {email.category} mail).</p>
      ) : (
        <p className="summary muted">
          Summary unavailable — {reason || "the AI request did not finish"}.
        </p>
      )}
      {otherMissing.length > 0 && (
        <p className="incomplete">
          Incomplete analysis: {stageList(otherMissing)} did not finish{reason ? ` (${reason})` : ""}.
        </p>
      )}
      {email.key_points?.length > 0 && (
        <ul className="points">
          {email.key_points.map((p, i) => (
            <li key={i}>{p}</li>
          ))}
        </ul>
      )}
      {replied && (
        <p className="ok-text" role="status">
          ✓ Reply sent
        </p>
      )}
      {pending && !replied && (
        <p className="reply-flag">
          <strong>Reply needed</strong>
          {email.reply_by ? ` by ${email.reply_by}` : ""}
          {email.reply_reason ? ` — ${email.reply_reason}` : ""}
        </p>
      )}
      <ErrorNote error={error} />
      {(canReply || gmailLink || missing.length > 0 || (pending && !replied)) && (
        <div className="actions">
          {missing.length > 0 && (
            <button className="btn" disabled={!!busy} onClick={() => run("complete", () => onComplete(email.message_id))}>
              {busy === "complete" ? "Retrying…" : `Retry ${stageList(missing)}`}
            </button>
          )}
          {canReply && (
            <button className="btn" aria-expanded={replying} disabled={!!busy} onClick={() => setReplying((v) => !v)}>
              Generate reply
            </button>
          )}
          {pending && !replied && (
            <button
              className="btn btn-ghost"
              disabled={!!busy}
              onClick={() => run("replied", () => onReplied(email.message_id))}
            >
              Mark as replied
            </button>
          )}
          {gmailLink && (
            <a className="btn btn-ghost" href={gmailLink} target="_blank" rel="noopener noreferrer">
              Open in Gmail<span className="sr-only"> (opens in a new tab)</span>
            </a>
          )}
        </div>
      )}
      {replying && (
        <ReplyEditor
          api={api}
          email={email}
          onSent={() => {
            setSentNow(true);
            setReplying(false);
            onReplySent?.();
          }}
          onClose={() => setReplying(false)}
        />
      )}
    </article>
  );
}

export default function EmailFeed({ emails, userEmail, filter, onFilter, focusId, api, onReplySent, onReplied, onComplete, loading }) {
  const shown = emails; // already filtered by the page
  return (
    <Card title="AI summaries" className="feed" id="section-summaries">
      <div className="chips" role="group" aria-label="Filter emails">
        {FILTERS.map(([k, label]) => (
          <button key={k} className={`chip ${filter === k ? "active" : ""}`} onClick={() => onFilter(k)}>
            {label}
          </button>
        ))}
      </div>
      {loading && emails.length === 0 ? (
        <p className="muted pad">Loading…</p>
      ) : shown.length === 0 ? (
        <p className="empty">
          Nothing here yet. Use <strong>Analyze new emails</strong> to summarise your latest inbox messages.
        </p>
      ) : (
        <div className="email-list">
          {shown.map((e) => (
            <EmailItem
              key={e.message_id}
              email={e}
              userEmail={userEmail}
              focused={focusId === e.message_id}
              api={api}
              onReplySent={onReplySent}
              onReplied={onReplied}
              onComplete={onComplete}
            />
          ))}
        </div>
      )}
    </Card>
  );
}
