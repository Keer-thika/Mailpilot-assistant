import { useCallback, useEffect, useState } from "react";
import { Card, ErrorNote } from "./ui.jsx";

// Only used to pre-fill the form. Nothing is saved until the user presses Save, and the user can change all of it.
const EXAMPLES = [
  ["Professional Corporate Tone", "Generate clear, professional, polite, and concise email replies."],
  ["Friendly Team Communication", "Generate friendly and natural responses suitable for communication with colleagues."],
  ["Client Communication", "Generate respectful, professional, and customer-friendly responses."],
  ["Short and Direct", "Generate brief responses that communicate the main message without unnecessary explanations."],
  ["Custom Personal Style", "Follow my preferred writing style and communication preferences."],
];

function PromptForm({ initial, busy, onSave, onCancel }) {
  const [name, setName] = useState(initial?.name ?? "");
  const [instructions, setInstructions] = useState(initial?.instructions ?? "");
  const valid = name.trim() && instructions.trim();
  return (
    <form
      className="prompt-form"
      onSubmit={(e) => {
        e.preventDefault();
        if (valid) onSave({ name: name.trim(), instructions: instructions.trim() });
      }}
    >
      {!initial && (
        <div className="chips" role="group" aria-label="Start from an example">
          <span className="fine">Start from an example:</span>
          {EXAMPLES.map(([n, t]) => (
            <button type="button" key={n} className="chip" onClick={() => (setName(n), setInstructions(t))}>
              {n}
            </button>
          ))}
        </div>
      )}
      <label>
        <span className="fine">Prompt name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} maxLength={80} disabled={busy} />
      </label>
      <label>
        <span className="fine">Instructions for the AI</span>
        <textarea value={instructions} onChange={(e) => setInstructions(e.target.value)} rows={4} maxLength={2000} disabled={busy} />
      </label>
      <p className="fine">These guide tone and wording only. They never override accuracy, privacy or safety rules.</p>
      <div className="actions">
        <button type="submit" className="btn btn-primary" disabled={busy || !valid}>
          {busy ? "Saving…" : "Save prompt"}
        </button>
        <button type="button" className="btn btn-ghost" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

export default function PromptManager({ api, onUnauthorized }) {
  const [prompts, setPrompts] = useState(null);
  const [error, setError] = useState(null);
  const [form, setForm] = useState(null); // null | "new" | prompt being edited
  const [busy, setBusy] = useState(false);
  const [deleting, setDeleting] = useState(null);

  const fail = useCallback((e) => (e.status === 401 ? onUnauthorized?.() : setError(e.message)), [onUnauthorized]);
  const refresh = useCallback(() => api.prompts().then(setPrompts).catch(fail), [api, fail]);
  useEffect(() => {
    refresh();
  }, [refresh]);

  const act = async (fn) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      await refresh();
      return true;
    } catch (e) {
      fail(e);
      return false;
    } finally {
      setBusy(false);
    }
  };

  const save = async (values) => {
    const ok = await act(() => (form === "new" ? api.createPrompt(values) : api.updatePrompt(form.id, values)));
    if (ok) setForm(null);
  };

  return (
    <Card
      title="Reply prompts"
      right={
        !form && (
          <button className="btn btn-small" onClick={() => setForm("new")}>
            Add prompt
          </button>
        )
      }
    >
      <p className="fine">
        Choose how the AI writes your replies. Pick a prompt while writing a reply, or set a default. With no prompt, Mailpilot
        uses your learned writing style, then a professional default.
      </p>
      <ErrorNote error={error} />
      {form && <PromptForm initial={form === "new" ? null : form} busy={busy} onSave={save} onCancel={() => setForm(null)} />}
      {prompts === null ? (
        <p className="muted">Loading…</p>
      ) : prompts.length === 0 && !form ? (
        <p className="empty">No prompts yet. Use Add prompt to create one.</p>
      ) : (
        <ul className="prompt-list">
          {prompts.map((p) => (
            <li key={p.id} className={p.active ? "" : "off"}>
              <div className="prompt-main">
                <strong>{p.name}</strong>
                {p.is_default && <span className="badge badge-important">Default</span>}
                {!p.active && <span className="badge badge-normal">Off</span>}
                <p className="fine">{p.instructions}</p>
              </div>
              {deleting === p.id ? (
                <div className="actions" role="group" aria-label={`Confirm delete ${p.name}`}>
                  <span className="fine">Delete this prompt?</span>
                  <button className="btn btn-small btn-danger" disabled={busy} onClick={() => act(() => api.deletePrompt(p.id)).then(() => setDeleting(null))}>
                    Yes, delete
                  </button>
                  <button className="btn btn-small btn-ghost" onClick={() => setDeleting(null)}>
                    Keep
                  </button>
                </div>
              ) : (
                <div className="actions">
                  {!p.is_default && p.active && (
                    <button className="btn btn-small" disabled={busy} onClick={() => act(() => api.updatePrompt(p.id, { is_default: true }))}>
                      Make default
                    </button>
                  )}
                  {p.is_default && (
                    <button className="btn btn-small btn-ghost" disabled={busy} onClick={() => act(() => api.updatePrompt(p.id, { is_default: false }))}>
                      Remove default
                    </button>
                  )}
                  <label className="inline-check">
                    <input
                      type="checkbox"
                      checked={p.active}
                      disabled={busy}
                      onChange={(e) => act(() => api.updatePrompt(p.id, { active: e.target.checked }))}
                      aria-label={`Active: ${p.name}`}
                    />
                    <span className="fine">Active</span>
                  </label>
                  <button className="btn btn-small btn-ghost" disabled={busy} onClick={() => setForm(p)} aria-label={`Edit ${p.name}`}>
                    Edit
                  </button>
                  <button className="btn btn-small btn-ghost" disabled={busy} onClick={() => setDeleting(p.id)} aria-label={`Delete ${p.name}`}>
                    Delete
                  </button>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
