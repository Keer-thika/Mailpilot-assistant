import { useCallback, useEffect, useState } from "react";
import { currentSubscription, disablePush, enablePush, isIOS, isStandalone, pushSupported } from "../lib/push.js";
import { Card, ErrorNote, ago } from "./ui.jsx";

const LEADS = [
  [5, "5 min"],
  [15, "15 min"],
  [30, "30 min"],
  [60, "1 hour"],
  [120, "2 hours"],
  [1440, "1 day"],
];

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const STATUS_LABEL = {
  queued_email: "Sending",
  sent: "Sent",
  pending: "Waiting",
  no_device: "In app only",
  suppressed: "Skipped",
  expired: "Expired",
  failed: "Failed",
};

function Toggle({ label, hint, checked, onChange, disabled }) {
  return (
    <label className="toggle-row">
      <input type="checkbox" checked={checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span>
        <strong>{label}</strong>
        {hint && <span className="fine block">{hint}</span>}
      </span>
    </label>
  );
}

const PLACEHOLDERS = ["{name}", "{subject}", "{days}", "{date}"];

/** Opt-in automatic follow-ups: ONE email per conversation, sent from the user's Gmail without asking each time. */
function AutoFollowUp({ prefs, save, loginUrl }) {
  const [confirming, setConfirming] = useState(false);
  const [text, setText] = useState(prefs.auto_followup_template ?? "");
  const [saving, setSaving] = useState(false);
  useEffect(() => setText(prefs.auto_followup_template ?? ""), [prefs.auto_followup_template]);

  const on = !!prefs.auto_followup_enabled;
  const changed = text.trim() !== (prefs.auto_followup_template ?? "").trim();
  const saveText = async (value) => {
    setSaving(true);
    await save({ auto_followup_template: value });
    setSaving(false);
  };

  return (
    <div className="auto-followup">
      <Toggle
        label="Send follow-ups automatically"
        hint="Off by default. When on, Mailpilot sends ONE follow-up email from your Gmail, by itself and without asking you, if nobody has replied after the waiting time above. Never more than one per conversation, and only to the person you wrote to."
        checked={on}
        disabled={!on && !prefs.can_send}
        onChange={(v) => (v ? setConfirming(true) : save({ auto_followup_enabled: false }))}
      />
      {!on && !prefs.can_send && (
        <p className="fine">
          Mailpilot needs Gmail's send permission first. <a href={loginUrl}>Reconnect Gmail</a> and accept the send permission.
        </p>
      )}
      {confirming && (
        <div className="confirm-bar" role="alertdialog" aria-label="Confirm automatic follow-ups">
          <p>
            <strong>Mailpilot will send emails from your Gmail by itself.</strong> Only conversations that start waiting <em>after</em> you
            turn this on are included. A reply, or Done or Dismiss on its card, cancels the follow-up before it is sent. You can switch
            this off at any time.
          </p>
          <div className="actions">
            <button
              className="btn btn-primary"
              onClick={() => {
                setConfirming(false);
                save({ auto_followup_enabled: true });
              }}
            >
              Yes, send automatically
            </button>
            <button className="btn btn-ghost" onClick={() => setConfirming(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}
      {on && (
        <div className="notif-sub">
          <label className="field">
            <span>Follow-up message. Mailpilot sends exactly this text.</span>
            <textarea rows={6} value={text} maxLength={2000} onChange={(e) => setText(e.target.value)} aria-label="Follow-up message" />
          </label>
          <p className="fine">
            Filled in for each email: {PLACEHOLDERS.join(", ")} (the person's first name, the subject, days since you wrote, and the
            date you wrote).
          </p>
          <div className="actions">
            <button className="btn btn-primary" disabled={!changed || saving} onClick={() => saveText(text)}>
              {saving ? "Saving…" : "Save message"}
            </button>
            <button className="btn btn-ghost" disabled={saving} onClick={() => saveText("")}>
              Reset to default
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

export default function NotificationSettings({ api, onUnauthorized }) {
  const [prefs, setPrefs] = useState(null);
  const [cfg, setCfg] = useState(null);
  const [devices, setDevices] = useState([]);
  const [thisDevice, setThisDevice] = useState(false);
  const [events, setEvents] = useState([]);
  const [error, setError] = useState(null);
  const [note, setNote] = useState(null);
  const [busy, setBusy] = useState(null);
  const [preview, setPreview] = useState(null);

  const fail = useCallback((e) => (e.status === 401 ? onUnauthorized?.() : setError(e.message)), [onUnauthorized]);
  const supported = pushSupported();
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;

  const refreshDevices = useCallback(async () => {
    try {
      setDevices(await api.pushDevices());
      setThisDevice(!!(await currentSubscription().catch(() => null)));
    } catch (e) {
      fail(e);
    }
  }, [api, fail]);

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const p = await api.notificationPrefs();
        if (!live) return;
        setPrefs(p);
        // Quiet hours and the summary time are evaluated in the user's own time zone, so keep it up to date.
        if (tz && tz !== p.timezone) setPrefs(await api.updateNotificationPrefs({ timezone: tz }));
        setCfg(await api.pushConfig().catch(() => ({ enabled: false })));
        setEvents(await api.notificationEvents().catch(() => []));
        await refreshDevices();
      } catch (e) {
        fail(e);
      }
    })();
    return () => {
      live = false;
    };
  }, [api, fail, refreshDevices, tz]);

  const save = async (patch) => {
    setError(null);
    setNote(null);
    const before = prefs;
    setPrefs({ ...prefs, ...patch }); // apply at once; roll back if the server refuses
    try {
      setPrefs(await api.updateNotificationPrefs(patch));
      setNote("Saved. These settings apply on all your devices.");
    } catch (e) {
      setPrefs(before);
      fail(e);
    }
  };

  const run = async (name, fn, done) => {
    setBusy(name);
    setError(null);
    setNote(null);
    try {
      await fn();
      if (done) setNote(done);
      await refreshDevices();
    } catch (e) {
      e.status === 401 ? onUnauthorized?.() : setError(e.message);
    } finally {
      setBusy(null);
    }
  };

  if (!prefs) {
    return (
      <Card title="Notifications">
        <ErrorNote error={error} />
        <p className="muted">Loading…</p>
      </Card>
    );
  }

  const toggleLead = (m) => {
    const has = prefs.meeting_lead_minutes.includes(m);
    save({ meeting_lead_minutes: has ? prefs.meeting_lead_minutes.filter((x) => x !== m) : [...prefs.meeting_lead_minutes, m] });
  };
  const serverReady = cfg?.enabled;

  return (
    <Card title="Notifications" id="section-notifications">
      <ErrorNote error={error} />

      <section className="notif-block" aria-label="This device">
        <h3>This device</h3>
        {!serverReady ? (
          <p className="notice">
            Phone and desktop alerts are not set up on the server yet. Your alerts still appear inside Mailpilot. (Admin: run{" "}
            <code>python -m scripts.gen_vapid</code> and add the keys to <code>.env</code>.)
          </p>
        ) : !supported ? (
          <p className="notice">
            {isIOS() && !isStandalone()
              ? "On iPhone, first tap Share → Add to Home Screen, then open Mailpilot from your home screen and turn notifications on there."
              : "This browser can't receive notifications. Try Chrome, Edge, Firefox or Safari (iPhone: add Mailpilot to your Home Screen first)."}
          </p>
        ) : (
          <>
            <p role="status">
              {thisDevice ? <span className="ok-text">● Notifications are on for this device</span> : <span className="muted">Notifications are off for this device</span>}
              {devices.length > 0 && <span className="fine"> · {devices.length} device{devices.length === 1 ? "" : "s"} registered</span>}
            </p>
            <div className="actions">
              {thisDevice ? (
                <>
                  <button className="btn" disabled={!!busy} onClick={() => run("test", () => api.pushTest(), "Test sent. It should appear on this device in a moment.")}>
                    {busy === "test" ? "Sending…" : "Send a test"}
                  </button>
                  <button className="btn btn-ghost" disabled={!!busy} onClick={() => run("off", () => disablePush(api), "Notifications are off for this device.")}>
                    Turn off on this device
                  </button>
                </>
              ) : (
                <button className="btn btn-primary" disabled={!!busy} onClick={() => run("on", () => enablePush(api), "Notifications are on for this device.")}>
                  {busy === "on" ? "Turning on…" : "Turn on notifications"}
                </button>
              )}
            </div>
            {isIOS() && !isStandalone() && <p className="fine">iPhone tip: add Mailpilot to your Home Screen for notifications to work.</p>}
          </>
        )}
      </section>

      <section className="notif-block" aria-label="What to notify me about">
        <h3>What to notify me about</h3>
        <Toggle label="Critical alerts" hint="Urgent emails and high-priority tasks due today, sent right away." checked={prefs.critical_enabled} onChange={(v) => save({ critical_enabled: v })} />
        <Toggle label="Smart reminders" hint="Important emails waiting for a reply, reply deadlines, tasks due today or overdue, and meetings." checked={prefs.reminders_enabled} onChange={(v) => save({ reminders_enabled: v })} />
        <Toggle label="Daily summary" hint="One digest of urgent mail, pending replies, overdue tasks and today's meetings." checked={prefs.summary_enabled} onChange={(v) => save({ summary_enabled: v })} />
        {prefs.summary_enabled && (
          <label className="field inline-field">
            <span>Send my summary at</span>
            <input type="time" value={prefs.summary_time} onChange={(e) => e.target.value && save({ summary_time: e.target.value })} />
          </label>
        )}
        <Toggle label="Follow-up reminders" hint="Remind me when an email I sent is still waiting for an answer. Mailpilot only reminds you, unless you turn on automatic follow-ups below." checked={prefs.followups_enabled} onChange={(v) => save({ followups_enabled: v })} />
        {prefs.followups_enabled && (
          <label className="field inline-field">
            <span>Remind me after</span>
            <select value={prefs.followup_days} onChange={(e) => save({ followup_days: Number(e.target.value) })} aria-label="Follow-up wait">
              {[1, 2, 3, 5, 7, 14].map((d) => (
                <option key={d} value={d}>
                  {d} day{d === 1 ? "" : "s"}
                </option>
              ))}
            </select>
          </label>
        )}
        {prefs.followups_enabled && <AutoFollowUp prefs={prefs} save={save} loginUrl={api.loginUrl} />}
      </section>

      <section className="notif-block" aria-label="Meeting reminders">
        <h3>Meeting reminders</h3>
        <p className="fine">Remind me this long before a meeting starts (pick any).</p>
        <div className="chips" role="group" aria-label="Meeting reminder times">
          {LEADS.map(([m, label]) => (
            <button
              key={m}
              type="button"
              className={`chip ${prefs.meeting_lead_minutes.includes(m) ? "active" : ""}`}
              aria-pressed={prefs.meeting_lead_minutes.includes(m)}
              disabled={!prefs.reminders_enabled}
              onClick={() => toggleLead(m)}
            >
              {label}
            </button>
          ))}
        </div>
        {!prefs.reminders_enabled && <p className="fine">Turn on Smart reminders to use meeting reminders.</p>}
      </section>

      <section className="notif-block" aria-label="Quiet hours">
        <h3>Quiet hours</h3>
        <Toggle label="Pause notifications during quiet hours" hint="They are held and delivered when quiet hours end." checked={prefs.quiet_enabled} onChange={(v) => save({ quiet_enabled: v })} />
        {prefs.quiet_enabled && (
          <>
            <div className="time-pair">
              <label className="field inline-field">
                <span>From</span>
                <input type="time" value={prefs.quiet_start} onChange={(e) => e.target.value && save({ quiet_start: e.target.value })} />
              </label>
              <label className="field inline-field">
                <span>Until</span>
                <input type="time" value={prefs.quiet_end} onChange={(e) => e.target.value && save({ quiet_end: e.target.value })} />
              </label>
            </div>
            <Toggle label="Let critical alerts through" checked={prefs.critical_breaks_quiet} onChange={(v) => save({ critical_breaks_quiet: v })} />
          </>
        )}
        <p className="fine">Times use your time zone: {prefs.timezone}.</p>
      </section>

      <section className="notif-block" aria-label="Weekly summary email">
        <h3>Weekly summary email</h3>
        <Toggle
          label="Email me a weekly summary"
          hint="Once a week Mailpilot sends ONE email from your own Gmail to you, and only you. It lists overdue and upcoming tasks, meetings, replies waiting for you and follow-ups waiting for others. Nothing is ever sent to anyone else."
          checked={!!prefs.weekly_email_enabled}
          onChange={(v) => save({ weekly_email_enabled: v })}
        />
        {prefs.weekly_email_enabled && (
          <div className="time-pair">
            <label className="field inline-field">
              <span>Send it on</span>
              <select value={prefs.weekly_day ?? 0} onChange={(e) => save({ weekly_day: Number(e.target.value) })} aria-label="Weekly summary day">
                {DAYS.map((d, i) => (
                  <option key={d} value={i}>
                    {d}
                  </option>
                ))}
              </select>
            </label>
            <label className="field inline-field">
              <span>at</span>
              <input type="time" value={prefs.weekly_time ?? "08:00"} aria-label="Weekly summary time" onChange={(e) => e.target.value && save({ weekly_time: e.target.value })} />
            </label>
          </div>
        )}
        {!prefs.can_send && (
          <p className="notice">
            Sending needs Gmail permission you haven't granted yet. <a href={api.loginUrl}>Sign in again</a> and accept it.
          </p>
        )}
        <div className="actions">
          <button className="btn" disabled={!!busy} onClick={() => run("preview", async () => setPreview(await api.weeklyPreview()))}>
            {busy === "preview" ? "Loading…" : "Preview"}
          </button>
          <button
            className="btn"
            disabled={!!busy || !prefs.can_send}
            onClick={() => run("weekly", async () => { const r = await api.weeklySendNow(); setNote(`Sent to ${r.sent_to}. Check your inbox.`); })}
          >
            {busy === "weekly" ? "Sending…" : "Send me one now"}
          </button>
        </div>
        {preview && (
          <details open>
            <summary>{preview.subject}</summary>
            <pre className="digest-preview">{preview.text}</pre>
          </details>
        )}
      </section>

      <section className="notif-block" aria-label="Privacy">
        <h3>Privacy</h3>
        <Toggle label="Show sender and subject in notifications" hint="Off by default: notifications say things like “A new urgent email needs your attention” and never show email text on your lock screen." checked={prefs.show_details} onChange={(v) => save({ show_details: v })} />
      </section>

      {note && (
        <p role="status" className="ok-text">
          {note}
        </p>
      )}

      {events.length > 0 && (
        <details>
          <summary>Recent notifications</summary>
          <ul className="event-list">
            {events.map((e) => (
              <li key={e.id}>
                <div>
                  <strong>{e.title}</strong>
                  <span className="fine block">{e.body}</span>
                </div>
                <span className="fine">
                  {STATUS_LABEL[e.status] ?? e.status} · {ago(e.created_at)}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </Card>
  );
}
