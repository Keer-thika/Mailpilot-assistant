import { useEffect, useState } from "react";
import AdminMembers from "../components/AdminMembers.jsx";
import NotificationSettings from "../components/NotificationSettings.jsx";
import PromptManager from "../components/PromptManager.jsx";
import WritingStyle from "../components/WritingStyle.jsx";
import { Card, ErrorNote } from "../components/ui.jsx";
import { THEMES } from "../lib/theme.js";

export default function Settings({ api, user, role, theme, onThemeChange, onLogout, onUnauthorized }) {
  const [info, setInfo] = useState(null);
  const [error, setError] = useState(null); // theme-save errors
  const [loadError, setLoadError] = useState(null); // the page could not load at all
  const [attempt, setAttempt] = useState(0); // bumping it reloads the page data and remounts the cards
  const [saved, setSaved] = useState(false);
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let live = true;
    api
      .settings()
      .then((s) => {
        if (!live) return;
        setInfo(s);
        setLoadError(null);
      })
      .catch((e) => {
        if (!live) return;
        if (e.status === 401) onUnauthorized();
        else setLoadError(e.message);
      });
    return () => {
      live = false;
    };
  }, [api, onUnauthorized, attempt]);

  const retry = () => {
    setLoadError(null);
    setInfo(null);
    setAttempt((n) => n + 1);
  };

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
      {loadError && (
        <div role="alert" className="error-note retry-note">
          <span>{loadError}</span>
          <button className="btn btn-small" onClick={retry}>
            Retry
          </button>
        </div>
      )}
      <ErrorNote error={error} />

      <section className="card account-head" aria-label="Account">
        <span className="avatar avatar-lg" aria-hidden="true">
          {(user || "?").charAt(0).toUpperCase()}
        </span>
        <div className="account-main">
          <dl className="account-id">
            <dt className="sr-only">Signed in as</dt>
            <dd>{user}</dd>
          </dl>
          <div className="account-chips">
            <span className={`tag ${role === "admin" ? "tag-admin" : ""}`}>{role === "admin" ? "Admin" : "Member"}</span>
            {info === null ? (
              <span className="tag">{loadError ? "Gmail status unavailable" : "Checking Gmail…"}</span>
            ) : info.gmail_connected ? (
              <span className="tag tag-status-active">● Gmail: Connected{info.can_send ? "" : " (read-only)"}</span>
            ) : (
              <span className="tag tag-status-deactivated">Gmail not connected</span>
            )}
          </div>
          {info !== null && (
            <p className="fine account-hint">
              {info.gmail_connected && info.can_send ? (
                "Mailpilot reads your mail and can save drafts or send, only when you click Send."
              ) : info.gmail_connected ? (
                <>
                  To save drafts or send replies, <a href={api.loginUrl}>sign in again</a> and accept the new permission.
                </>
              ) : (
                "Sign out and sign in again to connect Gmail."
              )}
            </p>
          )}
        </div>
        <button className="btn" onClick={onLogout}>
          Sign out
        </button>
      </section>

      <div className="settings-grid">
        <div className="settings-col">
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

          {!loadError && <NotificationSettings key={attempt} api={api} onUnauthorized={onUnauthorized} />}
        </div>

        {!loadError && (
          <div className="settings-col">
            <PromptManager key={attempt} api={api} onUnauthorized={onUnauthorized} />
            <WritingStyle key={attempt} api={api} onUnauthorized={onUnauthorized} />
            {role === "admin" && <AdminMembers key={attempt} api={api} onUnauthorized={onUnauthorized} />}
          </div>
        )}
      </div>
    </div>
  );
}
