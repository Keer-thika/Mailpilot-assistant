import { useEffect, useState } from "react";
import AdminMembers from "../components/AdminMembers.jsx";
import NotificationSettings from "../components/NotificationSettings.jsx";
import PromptManager from "../components/PromptManager.jsx";
import WritingStyle from "../components/WritingStyle.jsx";
import { Card, ErrorNote } from "../components/ui.jsx";
import { THEMES } from "../lib/theme.js";

export default function Settings({ api, user, role, theme, onThemeChange, onLogout, onUnauthorized }) {
  const [info, setInfo] = useState(null);
  const [error, setError] = useState(null);
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    api
      .settings()
      .then(setInfo)
      .catch((e) => (e.status === 401 ? onUnauthorized() : setError(e.message)));
  }, [api, onUnauthorized]);

  const choose = async (next) => {
    if (next === theme || saving) return;
    const previous = theme;
    onThemeChange(next); // apply at once; roll back if the server refuses
    setSaving(true);
    setSaved(false);
    setError(null);
    try {
      await api.updateSettings(next);
      setSaved(true);
    } catch (e) {
      onThemeChange(previous);
      if (e.status === 401) onUnauthorized();
      else setError(`Could not save your theme: ${e.message}`);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="settings">
      <ErrorNote error={error} />

      <Card title="Appearance">
        <fieldset className="themes" disabled={saving}>
          <legend className="sr-only">Theme</legend>
          {THEMES.map((t) => (
            <label key={t.value} className={`theme-opt ${theme === t.value ? "on" : ""}`}>
              <input type="radio" name="theme" value={t.value} checked={theme === t.value} onChange={() => choose(t.value)} />
              <span className="theme-name">{t.label}</span>
              <span className="fine">{t.hint}</span>
            </label>
          ))}
        </fieldset>
        <p className="fine" role="status">
          {saving ? "Saving…" : saved ? "Saved. This theme follows you to your other devices." : "Saved to your account, so it is the same on every device."}
        </p>
      </Card>

      <NotificationSettings api={api} onUnauthorized={onUnauthorized} />
      <PromptManager api={api} onUnauthorized={onUnauthorized} />
      <WritingStyle api={api} onUnauthorized={onUnauthorized} />

      <Card title="Account">
        <dl className="facts">
          <dt>Signed in as</dt>
          <dd>{user}</dd>
          <dt>Role</dt>
          <dd>{role === "admin" ? "Admin" : "Member"}</dd>
          <dt>Gmail</dt>
          <dd>
            {info === null ? (
              "Checking…"
            ) : info.gmail_connected && info.can_send ? (
              <span className="ok-text">● Connected. Mailpilot reads your mail and can save drafts or send, only when you click Send.</span>
            ) : info.gmail_connected ? (
              <span className="ok-text">
                ● Connected (read-only). To save drafts or send replies, <a href={api.loginUrl}>sign in again</a> and accept the new permission.
              </span>
            ) : (
              <span className="bad-text">Not connected. Sign out and sign in again.</span>
            )}
          </dd>
        </dl>
        <button className="btn" onClick={onLogout}>
          Sign out
        </button>
      </Card>

      {role === "admin" && <AdminMembers api={api} onUnauthorized={onUnauthorized} />}
    </div>
  );
}
