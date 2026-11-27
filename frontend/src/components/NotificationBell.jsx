import { useEffect, useRef, useState } from "react";
import { ALERTS, alertCounts, increases, loadPrefs, savePrefs } from "../lib/alerts.js";

const canNotify = () => typeof Notification !== "undefined";

// WhatsApp-style bell: a red number for everything needing attention, a per-category breakdown,
// and (optionally) device notifications + an app-icon badge when new items arrive.
export default function NotificationBell({ stats, onPick }) {
  const [prefs, setPrefs] = useState(() => loadPrefs());
  const [open, setOpen] = useState(false);
  const [permission, setPermission] = useState(canNotify() ? Notification.permission : "unsupported");
  const prevRows = useRef(null);
  const box = useRef(null);

  const { rows, total } = alertCounts(stats, prefs);

  // Tab title "(3) Mailpilot" and the installed-app icon badge.
  useEffect(() => {
    document.title = total ? `(${total}) Mailpilot` : "Mailpilot";
    if (navigator.setAppBadge) {
      (total ? navigator.setAppBadge(total) : navigator.clearAppBadge?.())?.catch?.(() => {});
    }
  }, [total]);

  // Device notification when a category's count goes up (never on first load).
  useEffect(() => {
    if (!stats) return;
    const news = increases(prevRows.current, rows);
    prevRows.current = rows;
    if (news.length && permission === "granted" && prefs.system && document.visibilityState !== "visible") {
      new Notification("Mailpilot", { body: news.join(", "), tag: "mailpilot-alerts" });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stats]);

  // Close on outside click / Escape.
  useEffect(() => {
    if (!open) return;
    const away = (e) => !box.current?.contains(e.target) && setOpen(false);
    const esc = (e) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", esc);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", esc);
    };
  }, [open]);

  const toggle = (key) => {
    const next = { ...prefs, [key]: !prefs[key] };
    setPrefs(next);
    savePrefs(next);
  };

  const enableSystem = async () => {
    if (!canNotify()) return;
    const result = await Notification.requestPermission();
    setPermission(result);
  };

  return (
    <div className="bell-wrap" ref={box}>
      <button
        className="btn btn-ghost bell"
        aria-label={`Notifications${total ? `, ${total} need attention` : ""}`}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <span aria-hidden="true">🔔</span>
        {total > 0 && <span className="bell-badge">{total > 99 ? "99+" : total}</span>}
      </button>

      {open && (
        <div className="bell-panel" role="dialog" aria-label="Notification settings">
          <h3>Needs your attention</h3>
          <ul className="bell-list">
            {rows.map((r) => (
              <li key={r.key} className={r.enabled ? "" : "off"}>
                <button
                  className="bell-row"
                  disabled={!r.enabled}
                  onClick={() => {
                    onPick?.(r.filter);
                    setOpen(false);
                  }}
                >
                  <span>{r.label}</span>
                  <span className={`bell-count ${r.count && r.enabled ? "on" : ""}`}>{r.count}</span>
                </button>
                <label className="bell-switch">
                  <input type="checkbox" checked={r.enabled} onChange={() => toggle(r.key)} aria-label={`Count ${r.label}`} />
                </label>
              </li>
            ))}
          </ul>

          <div className="bell-foot">
            {permission === "unsupported" ? (
              <p className="fine">This browser can't show device notifications.</p>
            ) : permission === "granted" ? (
              <label className="bell-check">
                <input type="checkbox" checked={prefs.system} onChange={() => toggle("system")} /> Device notifications for new items
              </label>
            ) : permission === "denied" ? (
              <p className="fine">Notifications are blocked in your browser settings for this site.</p>
            ) : (
              <button className="btn btn-small" onClick={enableSystem}>
                Turn on device notifications
              </button>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
