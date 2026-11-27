import { useEffect, useState } from "react";
import { ErrorNote } from "./ui.jsx";

const TONES = ["friendlier", "warmer", "more formal", "more direct", "shorter", "more concise"];

const sourceLabel = (d) =>
  ({
    prompt: `Prompt: ${d.prompt_name}`,
    default_prompt: `Default prompt: ${d.prompt_name}`,
    style_profile: "Your learned writing style",
    default: "Professional default",
  })[d.guidance_source] ?? "";

/**
 * Generate, edit and (only on the user's explicit click) send a reply.
 * Generating never saves to Gmail and never sends. Sending needs two clicks (Send, then Send now).
 */
export default function ReplyEditor({ api, email, onSent, onClose }) {
  const id = email.message_id;
  const [prompts, setPrompts] = useState([]);
  const [promptId, setPromptId] = useState("");
  const [tone, setTone] = useState("");
  const [draft, setDraft] = useState(null);
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [ready, setReady] = useState(false);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const [reauth, setReauth] = useState(false);
  const [notice, setNotice] = useState(null);
  const [confirming, setConfirming] = useState(null); // "send" | "regenerate" | "discard"
  const [sent, setSent] = useState(false);

  const load = (d) => {
    setDraft(d);
    setSubject(d.subject);
    setBody(d.body);
  };

  useEffect(() => {
    let live = true;
    Promise.all([api.replyDrafts(id).catch(() => []), api.prompts().catch(() => [])]).then(([drafts, ps]) => {
      if (!live) return;
      setPrompts(ps.filter((p) => p.active));
      setReady(true);
      if (drafts[0]) load(drafts[0]);
      else generate(false); // no extra step: opening the editor writes the first suggestion
    });
    return () => {
      live = false;
    };
  }, [api, id]);

  const dirty = !!draft && (body !== draft.body || subject !== draft.subject);

  const run = async (name, fn) => {
    setBusy(name);
    setError(null);
    setReauth(false);
    setNotice(null);
    try {
      await fn();
    } catch (e) {
      setError(e.message);
      setReauth(e.status === 403);
      setConfirming(null);
    } finally {
      setBusy(null);
    }
  };

  // Persist what the user typed before saving or sending, so the server sends exactly what is on screen.
  const persist = async () => {
    if (!dirty) return draft;
    const d = await api.editReplyDraft(draft.id, { subject, body });
    load(d);
    return d;
  };

  const generate = (regenerate) =>
    run("generate", async () => {
      const d = await api.generateReply({
        message_id: id,
        prompt_id: promptId === "" ? null : Number(promptId),
        tone: tone || null,
        ...(regenerate && draft ? { draft_id: draft.id } : {}),
      });
      load(d);
      setConfirming(null);
    });

  const regenerate = () => {
    if (dirty && confirming !== "regenerate") return setConfirming("regenerate");
    return generate(true);
  };

  const save = () =>
    run("save", async () => {
      const d = await persist();
      load(await api.saveReplyToGmail(d.id));
      setNotice("Saved to your Gmail Drafts folder. Nothing was sent.");
    });

  const send = () =>
    run("send", async () => {
      const d = await persist();
      await api.sendReply(d.id, d.to_addr);
      setSent(true);
      setConfirming(null);
      setNotice("Reply sent.");
      onSent?.();
    });

  const discard = () =>
    run("discard", async () => {
      await api.discardReplyDraft(draft.id);
      onClose?.();
    });

  if (!ready) return <p className="muted pad">Loading…</p>;

  const picker = (
    <div className="reply-controls">
      <label>
        <span className="fine">Writing style</span>
        <select value={promptId} onChange={(e) => setPromptId(e.target.value)} disabled={!!busy || sent} aria-label="Writing style">
          <option value="">Automatic (default prompt, else my learned style)</option>
          {prompts.map((p) => (
            <option key={p.id} value={p.id}>
              {p.name}
              {p.is_default ? " (default)" : ""}
            </option>
          ))}
        </select>
      </label>
      <label>
        <span className="fine">Tone</span>
        <select value={tone} onChange={(e) => setTone(e.target.value)} disabled={!!busy || sent} aria-label="Tone">
          <option value="">Same tone</option>
          {TONES.map((t) => (
            <option key={t} value={t}>
              {t[0].toUpperCase() + t.slice(1)}
            </option>
          ))}
        </select>
      </label>
    </div>
  );

  if (!draft) {
    return (
      <div className="reply-editor" aria-label="Reply editor">
        {busy === "generate" ? (
          <p className="muted" role="status">
            Writing a reply…
          </p>
        ) : (
          <>
            <ErrorNote error={error} />
            <div className="actions">
              <button className="btn btn-primary" onClick={() => generate(false)}>
                Try again
              </button>
              <button className="btn btn-ghost" onClick={onClose}>
                Close
              </button>
            </div>
          </>
        )}
      </div>
    );
  }

  return (
    <div className="reply-editor" aria-label="Reply editor">
      {!sent && (
        <details className="reply-options">
          <summary>Style and tone</summary>
          {picker}
        </details>
      )}
      <p className="meta">
        To <strong data-testid="reply-to">{draft.to_addr}</strong>
        <span className="fine"> · {sourceLabel(draft)}{draft.tone ? ` · ${draft.tone}` : ""}</span>
      </p>
      <label className="sr-only" htmlFor={`reply-subject-${id}`}>
        Subject
      </label>
      <input id={`reply-subject-${id}`} className="reply-subject" value={subject} onChange={(e) => setSubject(e.target.value)} disabled={!!busy || sent} maxLength={400} />
      <label className="sr-only" htmlFor={`reply-body-${id}`}>
        Reply text
      </label>
      <textarea id={`reply-body-${id}`} value={body} onChange={(e) => setBody(e.target.value)} rows={9} disabled={!!busy || sent} />
      <ErrorNote error={error} />
      {reauth && (
        <p className="notice">
          Mailpilot needs permission to create drafts and send. <a href={api.loginUrl}>Sign in again to grant it</a>.
        </p>
      )}
      {notice && (
        <p role="status" className="ok-text">
          {notice}
        </p>
      )}
      {draft.last_error && !error && <p className="fine bad-text">{draft.last_error}</p>}

      {sent ? (
        <div className="actions">
          <button className="btn" onClick={onClose}>
            Close
          </button>
        </div>
      ) : confirming === "send" ? (
        <div className="confirm-bar" role="alertdialog" aria-label="Confirm send">
          <p>
            Send this reply to <strong>{draft.to_addr}</strong>? It will go out from your Gmail account right away.
          </p>
          <div className="actions">
            <button className="btn btn-primary" disabled={!!busy} onClick={send}>
              {busy === "send" ? "Sending…" : "Send now"}
            </button>
            <button className="btn btn-ghost" disabled={!!busy} onClick={() => setConfirming(null)}>
              Cancel
            </button>
          </div>
        </div>
      ) : confirming === "regenerate" ? (
        <div className="confirm-bar" role="alertdialog" aria-label="Confirm regenerate">
          <p>Regenerating replaces the changes you made to this reply.</p>
          <div className="actions">
            <button className="btn btn-primary" disabled={!!busy} onClick={() => generate(true)}>
              {busy === "generate" ? "Writing…" : "Replace my edits"}
            </button>
            <button className="btn btn-ghost" onClick={() => setConfirming(null)}>
              Keep my edits
            </button>
          </div>
        </div>
      ) : confirming === "discard" ? (
        <div className="confirm-bar" role="alertdialog" aria-label="Confirm discard">
          <p>Discard this reply? It will also be removed from your Gmail Drafts if you saved it there.</p>
          <div className="actions">
            <button className="btn btn-danger" disabled={!!busy} onClick={discard}>
              Discard
            </button>
            <button className="btn btn-ghost" onClick={() => setConfirming(null)}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <div className="actions">
          <button className="btn btn-primary" disabled={!!busy || !body.trim() || draft.status !== "draft"} onClick={() => setConfirming("send")}>
            Send
          </button>
          <button className="btn" disabled={!!busy || !body.trim()} onClick={save}>
            {busy === "save" ? "Saving…" : draft.saved_to_gmail && !dirty ? "Saved to Gmail ✓" : "Save draft"}
          </button>
          <button className="btn" disabled={!!busy} onClick={regenerate}>
            {busy === "generate" ? "Writing…" : tone ? `Regenerate (${tone})` : "Regenerate"}
          </button>
          <button className="btn btn-ghost" disabled={!!busy} onClick={() => setConfirming("discard")}>
            Discard
          </button>
          <button className="btn btn-ghost" disabled={!!busy} onClick={onClose}>
            Close
          </button>
        </div>
      )}
      <p className="fine">Nothing is sent until you press Send and confirm.</p>
    </div>
  );
}
