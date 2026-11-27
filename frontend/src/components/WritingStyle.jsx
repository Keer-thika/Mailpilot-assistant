import { useCallback, useEffect, useState } from "react";
import { Card, ErrorNote, ago } from "./ui.jsx";

const FORMALITY = ["casual", "neutral", "professional", "formal"];
const LENGTH = ["very short", "short", "medium", "long"];
const BULLETS = ["never", "sometimes", "often"];
const list = (s) => s.split(",").map((x) => x.trim()).filter(Boolean).slice(0, 4);

const FIELDS = [
  ["Formality", (p) => p.formality],
  ["Tone", (p) => p.tone],
  ["Response length", (p) => `${p.length}${p.avg_words ? ` (about ${p.avg_words} words)` : ""}`],
  ["Greeting", (p) => (p.greetings ?? []).join(" / ") || "None"],
  ["Closing", (p) => (p.closings ?? []).join(" / ") || "None"],
  ["Signature", (p) => p.signature || "None"],
  ["Directness", (p) => p.directness],
  ["Politeness", (p) => p.politeness],
  ["Vocabulary", (p) => p.vocabulary],
  ["Bullet points", (p) => p.bullets],
  ["Formatting", (p) => p.formatting],
];

function EditForm({ profile, busy, onSave, onCancel }) {
  const [v, setV] = useState({ ...profile, greetings: (profile.greetings ?? []).join(", "), closings: (profile.closings ?? []).join(", ") });
  const set = (k) => (e) => setV({ ...v, [k]: e.target.value });
  const text = (k, label) => (
    <label key={k}>
      <span className="fine">{label}</span>
      <input value={v[k] ?? ""} onChange={set(k)} disabled={busy} />
    </label>
  );
  const pick = (k, label, opts) => (
    <label key={k}>
      <span className="fine">{label}</span>
      <select value={v[k]} onChange={set(k)} disabled={busy} aria-label={label}>
        {opts.map((o) => (
          <option key={o}>{o}</option>
        ))}
      </select>
    </label>
  );
  return (
    <form
      className="prompt-form"
      onSubmit={(e) => {
        e.preventDefault();
        const { avg_words, ...rest } = v; // avg_words is measured, not edited
        onSave({ ...rest, greetings: list(v.greetings), closings: list(v.closings) });
      }}
    >
      {pick("formality", "Formality", FORMALITY)}
      {text("tone", "Tone")}
      {pick("length", "Response length", LENGTH)}
      {text("greetings", "Greetings (comma separated)")}
      {text("closings", "Closings (comma separated)")}
      {text("signature", "Signature")}
      {text("directness", "Directness")}
      {text("politeness", "Politeness")}
      {text("vocabulary", "Vocabulary")}
      {pick("bullets", "Bullet points", BULLETS)}
      {text("formatting", "Formatting")}
      <div className="actions">
        <button type="submit" className="btn btn-primary" disabled={busy}>
          {busy ? "Saving…" : "Save preferences"}
        </button>
        <button type="button" className="btn btn-ghost" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

export default function WritingStyle({ api, onUnauthorized }) {
  const [s, setS] = useState(null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(null);
  const [editing, setEditing] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);

  const fail = useCallback((e) => (e.status === 401 ? onUnauthorized?.() : setError(e.message)), [onUnauthorized]);
  useEffect(() => {
    api.style().then(setS).catch(fail);
  }, [api, fail]);

  const run = async (name, fn) => {
    setBusy(name);
    setError(null);
    try {
      setS(await fn());
      return true;
    } catch (e) {
      fail(e);
      return false;
    } finally {
      setBusy(null);
    }
  };

  if (s === null) {
    return (
      <Card title="Personal writing style">
        <ErrorNote error={error} />
        <p className="muted">Loading…</p>
      </Card>
    );
  }

  const learned = s.status === "ready" && s.profile;
  return (
    <Card title="Personal writing style">
      <p className="fine">
        Mailpilot can learn how you write from your own sent emails, then use that when you have no prompt selected. It reads only
        mail you sent, keeps just the style preferences below (never the emails), and never learns from people who write to you.
      </p>
      <ErrorNote error={error} />
      <label className="inline-check toggle">
        <input
          type="checkbox"
          checked={s.enabled}
          disabled={!!busy}
          onChange={(e) => run("toggle", () => api.updateStyle({ enabled: e.target.checked }))}
        />
        <span>Learn my writing style from my sent emails</span>
      </label>

      {s.enabled && (
        <div className="actions">
          <button className="btn btn-primary" disabled={!!busy} onClick={() => run("analyze", () => api.analyzeStyle())}>
            {busy === "analyze" ? "Analysing…" : learned ? "Refresh profile" : "Analyse sent emails"}
          </button>
          {learned && !confirmReset && (
            <button className="btn btn-ghost" disabled={!!busy} onClick={() => setConfirmReset(true)}>
              Reset profile
            </button>
          )}
        </div>
      )}
      {confirmReset && (
        <div className="confirm-bar" role="alertdialog" aria-label="Confirm reset">
          <p>Delete the learned profile? Replies will use your prompts or the professional default until you analyse again.</p>
          <div className="actions">
            <button
              className="btn btn-danger"
              disabled={!!busy}
              onClick={async () => {
                if (await run("reset", () => api.resetStyle())) {
                  setConfirmReset(false);
                  setEditing(false);
                }
              }}
            >
              Reset
            </button>
            <button className="btn btn-ghost" onClick={() => setConfirmReset(false)}>
              Keep
            </button>
          </div>
        </div>
      )}

      <p className="fine" role="status">
        {!s.enabled
          ? "Off. Nothing from your sent mail is read."
          : s.status === "ready"
            ? `Learned from ${s.sample_count} sent email${s.sample_count === 1 ? "" : "s"}, ${ago(s.analyzed_at)}.${s.user_edited ? " You edited these preferences; refreshing replaces your edits." : ""}`
            : s.status === "failed"
              ? `Could not learn yet: ${s.last_error ?? "unknown error"}`
              : "Not analysed yet."}
      </p>

      {learned && !editing && (
        <>
          <dl className="facts" aria-label="Learned preferences">
            {FIELDS.map(([label, get]) => (
              <div key={label} className="fact-row">
                <dt>{label}</dt>
                <dd>{get(s.profile)}</dd>
              </div>
            ))}
            {(s.profile.audience_notes ?? []).map((n) => (
              <div key={n.audience} className="fact-row">
                <dt>With a {n.audience}</dt>
                <dd>{n.note}</dd>
              </div>
            ))}
          </dl>
          <button className="btn" onClick={() => setEditing(true)}>
            Edit preferences
          </button>
        </>
      )}
      {learned && editing && (
        <EditForm
          profile={s.profile}
          busy={!!busy}
          onCancel={() => setEditing(false)}
          onSave={async (profile) => {
            if (await run("save", () => api.updateStyle({ profile: { ...profile, audience_notes: s.profile.audience_notes ?? [] } }))) {
              setEditing(false);
            }
          }}
        />
      )}
    </Card>
  );
}
