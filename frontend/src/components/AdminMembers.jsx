import { useCallback, useEffect, useState } from "react";
import { Card, ErrorNote, fmtDate } from "./ui.jsx";

const STATUS_LABEL = { invited: "Invited", active: "Active", deactivated: "Deactivated" };

// Admin-only. Manages WHO may use Mailpilot; it never shows anyone's email content.
export default function AdminMembers({ api, onUnauthorized }) {
  const [members, setMembers] = useState(null);
  const [error, setError] = useState(null);
  const [notice, setNotice] = useState(null);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState("member");
  const [inviting, setInviting] = useState(false);
  const [busy, setBusy] = useState(null);
  const [confirming, setConfirming] = useState(null);

  const fail = useCallback(
    (e) => {
      if (e.status === 401) onUnauthorized?.();
      else setError(e.message);
    },
    [onUnauthorized]
  );

  const load = useCallback(async () => {
    try {
      setMembers(await api.members());
      setError(null);
    } catch (e) {
      fail(e);
    }
  }, [api, fail]);

  useEffect(() => {
    load();
  }, [load]);

  const invite = async (ev) => {
    ev.preventDefault();
    const value = email.trim();
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(value)) {
      setError("Enter a valid Google account email address.");
      return;
    }
    setInviting(true);
    setError(null);
    setNotice(null);
    try {
      const m = await api.inviteMember(value, role);
      setNotice(`Invited ${m.email} as ${m.role === "admin" ? "an admin" : "a member"}. They can now sign in with Google.`);
      setEmail("");
      setRole("member");
      await load();
    } catch (e) {
      fail(e);
    } finally {
      setInviting(false);
    }
  };

  const run = async (m, action, done) => {
    setBusy(m.email);
    setError(null);
    setNotice(null);
    try {
      await action(m.email);
      setNotice(done);
      setConfirming(null);
      await load();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card title="Admin settings" className="admin-card">
      <p className="fine">
        Invite the Google accounts that may use Mailpilot. Each member connects their own Gmail; admins cannot see members' emails.
      </p>

      <form className="invite" onSubmit={invite} noValidate>
        <label className="field grow">
          <span>Google account email</span>
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="name@gmail.com" autoComplete="off" />
        </label>
        <label className="field">
          <span>Role</span>
          <select value={role} onChange={(e) => setRole(e.target.value)}>
            <option value="member">Member</option>
            <option value="admin">Admin</option>
          </select>
        </label>
        <button className="btn btn-primary" type="submit" disabled={inviting}>
          {inviting ? "Inviting…" : "Invite"}
        </button>
      </form>

      <ErrorNote error={error} />
      {notice && (
        <p role="status" className="notice">
          {notice}
        </p>
      )}

      {members === null ? (
        <p className="empty">Loading members…</p>
      ) : (
        <ul className="members" aria-label="Members">
          {members.map((m) => (
            <li key={m.email} className={`member member-${m.status}`}>
              <div className="member-main">
                <strong className="member-email">{m.email}</strong>
                {m.is_you && <span className="tag">You</span>}
                {m.is_you ? (
                  <span className={`tag tag-${m.role}`}>{m.role === "admin" ? "Admin" : "Member"}</span>
                ) : (
                  <select
                    className="role-select"
                    aria-label={`Role for ${m.email}`}
                    value={m.role}
                    disabled={busy === m.email}
                    onChange={(e) => run(m, (addr) => api.changeMemberRole(addr, e.target.value), `${m.email} is now ${e.target.value === "admin" ? "an admin" : "a member"}.`)}
                  >
                    <option value="member">Member</option>
                    <option value="admin">Admin</option>
                  </select>
                )}
                <span className={`tag tag-status-${m.status}`}>{STATUS_LABEL[m.status]}</span>
                <span className="fine member-meta">
                  {m.last_login_at ? `Last sign-in ${fmtDate(m.last_login_at)}` : `Invited ${fmtDate(m.created_at)}`}
                </span>
              </div>

              {!m.is_you &&
                (confirming === m.email ? (
                  <div className="confirm" role="alertdialog" aria-label={`Confirm removing ${m.email}`}>
                    <p>
                      Remove <strong>{m.email}</strong>? This deletes their Mailpilot data (analyses, tasks, drafts, reminders) and
                      their stored Gmail connection. It cannot be undone.
                    </p>
                    <div className="row-actions">
                      <button className="btn btn-small" onClick={() => setConfirming(null)} disabled={busy === m.email}>
                        Cancel
                      </button>
                      <button
                        className="btn btn-small btn-danger"
                        disabled={busy === m.email}
                        onClick={() => run(m, api.removeMember, `Removed ${m.email} and their data.`)}
                      >
                        Yes, remove
                      </button>
                    </div>
                  </div>
                ) : (
                  <div className="row-actions">
                    {m.status === "deactivated" ? (
                      <button
                        className="btn btn-small"
                        disabled={busy === m.email}
                        onClick={() => run(m, api.reactivateMember, `Reactivated ${m.email}.`)}
                      >
                        Reactivate
                      </button>
                    ) : (
                      <button
                        className="btn btn-small"
                        disabled={busy === m.email}
                        onClick={() => run(m, api.deactivateMember, `Deactivated ${m.email}. Their sessions have ended.`)}
                      >
                        Deactivate
                      </button>
                    )}
                    <button className="btn btn-small btn-danger-outline" disabled={busy === m.email} onClick={() => setConfirming(m.email)}>
                      Remove
                    </button>
                  </div>
                ))}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
