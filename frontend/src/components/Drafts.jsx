import { useState } from "react";
import { ErrorNote, senderName } from "./ui.jsx";

function DraftCard({ draft, onDecide }) {
  const [body, setBody] = useState(draft.body);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const edited = body.trim() !== draft.body.trim();

  const decide = async (decision) => {
    setBusy(true);
    setError(null);
    try {
      await onDecide(draft.id, decision, decision === "edit" ? body : undefined);
    } catch (e) {
      setError(e.message);
      setBusy(false);
    }
  };

  return (
    <article className="draft" data-testid={`draft-${draft.id}`}>
      <p className="meta">
        To <strong>{senderName(draft.to_addr)}</strong>
      </p>
      <p className="draft-subject">{draft.subject}</p>
      <label className="sr-only" htmlFor={`draft-body-${draft.id}`}>
        Reply text
      </label>
      <textarea
        id={`draft-body-${draft.id}`}
        value={body}
        onChange={(e) => setBody(e.target.value)}
        rows={7}
        disabled={busy}
      />
      <ErrorNote error={error} />
      <div className="actions">
        <button className="btn btn-primary" disabled={busy || !body.trim()} onClick={() => decide(edited ? "edit" : "approve")}>
          {edited ? "Approve edited version" : "Approve"}
        </button>
        <button className="btn btn-ghost" disabled={busy} onClick={() => decide("reject")}>
          Reject
        </button>
      </div>
    </article>
  );
}

export default function Drafts({ drafts, onDecide }) {
  return (
    <div>
      <p className="notice">
        AI-written drafts. Nothing is sent: approving only marks a reply as ready, because this app has read-only Gmail access.
      </p>
      {drafts.length === 0 ? (
        <p className="empty">
          No suggested replies yet. Use <strong>Suggest reply</strong> on an email that needs a response.
        </p>
      ) : (
        drafts.map((d) => <DraftCard key={d.id} draft={d} onDecide={onDecide} />)
      )}
    </div>
  );
}
