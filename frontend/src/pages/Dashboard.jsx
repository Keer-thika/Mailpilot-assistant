import { useCallback, useEffect, useMemo, useState } from "react";
import Chat from "../components/Chat.jsx";
import Deadlines from "../components/Deadlines.jsx";
import FollowUps from "../components/FollowUps.jsx";
import Drafts from "../components/Drafts.jsx";
import EmailFeed from "../components/EmailFeed.jsx";
import NotificationBell from "../components/NotificationBell.jsx";
import MonitorBar from "../components/MonitorBar.jsx";
import Settings from "./Settings.jsx";
import Reminders from "../components/Reminders.jsx";
import StatCards from "../components/StatCards.jsx";
import { Card, ErrorNote } from "../components/ui.jsx";
import {
  IconBellSmall, IconChat, IconDashboard, IconFollowUp, IconInbox, IconLogout, IconMail, IconOverview, IconSettings, IconSpark, IconTasks,
} from "../components/icons.jsx";
import { shortReason } from "../lib/reason.js";

// Pill row under the header: jumps to a section of the page (scrolling only; no data or behaviour changes).
const SECTIONS = [
  ["section-stats", "Overview", IconOverview],
  ["section-summaries", "Emails", IconInbox],
  ["section-reminders", "Alerts", IconBellSmall],
  ["section-deadlines", "Tasks", IconTasks],
  ["section-followups", "Follow-ups", IconFollowUp],
  ["section-chat", "Assistant", IconChat],
];

export default function Dashboard({ api, user, role = "member", theme = "system", onThemeChange = () => {}, onUnauthorized, onLogout }) {
  const [section, setSection] = useState("section-stats");
  const jump = (id) => {
    setSection(id);
    const el = document.getElementById(id);
    if (id === "section-stats") window.scrollTo?.({ top: 0, behavior: "smooth" });
    else el?.scrollIntoView?.({ behavior: "smooth", block: "start" });
  };
  const [view, setViewState] = useState(() => (window.location.hash === "#settings" ? "settings" : "dashboard"));
  const setView = (v) => {
    setViewState(v);
    window.history.replaceState({}, "", v === "settings" ? "#settings" : window.location.pathname + window.location.search);
  };
  const [stats, setStats] = useState(null);
  const [emails, setEmails] = useState([]);
  const [tasks, setTasks] = useState([]);
  const [drafts, setDrafts] = useState([]);
  const [reminders, setReminders] = useState([]);
  const [monitor, setMonitor] = useState(null);
  const [checking, setChecking] = useState(false);
  const [filter, setFilter] = useState("all");
  const [focusId, setFocusId] = useState(null);
  const [tab, setTab] = useState("chat");
  const [loading, setLoading] = useState(true);
  const [syncing, setSyncing] = useState(false);
  const [notice, setNotice] = useState(null);
  const [error, setError] = useState(null);

  // A 401 means the session ended: return to the login screen. Other errors are rethrown.
  const guard = useCallback(
    (e) => {
      if (e.status === 401) onUnauthorized();
      else throw e;
    },
    [onUnauthorized]
  );

  const reload = useCallback(async () => {
    try {
      const [s, e, t, d, n, m] = await Promise.all([
        api.stats(),
        api.emails(),
        api.tasks(),
        api.drafts(),
        // Secondary panels must never take the whole dashboard down.
        api.notifications().catch(() => []),
        api.monitorStatus().catch(() => null),
      ]);
      setStats(s);
      setEmails(e);
      setTasks(t);
      setDrafts(d);
      setReminders(n);
      setMonitor(m);
      setError(null);
    } catch (err) {
      try {
        guard(err);
      } catch (real) {
        setError(real.message);
      }
    } finally {
      setLoading(false);
    }
  }, [api, guard]);

  useEffect(() => {
    reload();
    // Pick up what the background monitor did (new analyses, resolved replies, reminders).
    const timer = setInterval(reload, 60_000);
    return () => clearInterval(timer);
  }, [reload]);

  // Run an action, then refresh. Errors (other than 401) propagate so the calling widget can show them.
  const act =
    (fn) =>
    async (...args) => {
      try {
        const out = await fn(...args);
        await reload();
        return out;
      } catch (e) {
        guard(e);
      }
    };

  const sync = async () => {
    setSyncing(true);
    setNotice(null);
    setError(null);
    try {
      const r = await api.sync(5);
      setNotice(
        `Analyzed ${r.analyzed} new email${r.analyzed === 1 ? "" : "s"}` +
          (r.already_analyzed ? `, ${r.already_analyzed} already analyzed` : "") +
          (r.failed ? `, ${r.failed} failed (${shortReason(r.errors[0]) || "see server log"})` : "") +
          "."
      );
      await reload();
    } catch (e) {
      try {
        guard(e);
      } catch (real) {
        setError(real.message);
      }
    } finally {
      setSyncing(false);
    }
  };

  const dismissReminder = act((id) => api.dismissNotification(id));
  const checkNow = async () => {
    setChecking(true);
    setNotice(null);
    setError(null);
    try {
      const r = await api.runMonitor();
      setNotice(
        `Checked: ${r.analyzed} new email${r.analyzed === 1 ? "" : "s"} analyzed` +
          (r.replies_resolved ? `, ${r.replies_resolved} reply flag${r.replies_resolved === 1 ? "" : "s"} cleared` : "") +
          (r.deferred ? `, ${r.deferred} waiting for the next check` : "") +
          (r.errors?.length ? `. Problem: ${shortReason(r.errors[0])}` : ".")
      );
      await reload();
    } catch (e) {
      try {
        guard(e);
      } catch (real) {
        setError(real.message);
      }
    } finally {
      setChecking(false);
    }
  };

  const suggest = act(async (id) => {
    await api.suggestReply(id);
    setTab("drafts");
    setNotice("Draft ready for your review under Suggested replies.");
  });
  const replied = act((id) => api.markReplied(id));
  // Retry only the stages that failed. A run that fails again still refreshes (attempt counts, reasons)
  // and then throws so the email card can show why.
  const complete = async (id) => {
    let r;
    try {
      r = await api.completeAnalysis(id);
    } catch (e) {
      guard(e);
      return;
    }
    await reload();
    if (r.still_missing?.length) {
      throw new Error(`Still failing: ${shortReason(Object.values(r.errors ?? {})[0]) || "the AI request did not finish"}.`);
    }
    setNotice(r.completed?.length ? "Analysis completed." : "Nothing was missing.");
  };
  const taskDone = act((id) => api.setTaskStatus(id, "done"));
  const decide = act(async (id, decision, body) => {
    await api.decideDraft(id, decision, body);
    setNotice(decision === "reject" ? "Draft rejected." : "Reply approved. It has NOT been sent: use Generate reply to send a reply.");
  });
  const ask = async (q) => {
    try {
      return await api.chat(q);
    } catch (e) {
      guard(e);
      throw e;
    }
  };

  const visible = useMemo(() => {
    if (filter === "all") return emails;
    if (filter === "needs_reply") return emails.filter((e) => e.needs_reply && !e.reply_handled);
    return emails.filter((e) => e.category === filter);
  }, [emails, filter]);

  const openEmail = (id) => {
    setFilter("all");
    setFocusId(null);
    setTimeout(() => setFocusId(id), 0);
  };

  return (
    <div className="app">
      <nav className="rail" aria-label="Main">
        <span className="rail-logo" aria-hidden="true">
          <IconMail width={22} height={22} />
        </span>
        <div className="rail-items">
          <button
            className={`rail-btn ${view === "dashboard" ? "on" : ""}`}
            onClick={() => setView("dashboard")}
            aria-current={view === "dashboard" ? "page" : undefined}
            title="Dashboard"
          >
            <IconDashboard />
            <span className="rail-label">Dashboard</span>
          </button>
          <button
            className={`rail-btn ${view === "settings" ? "on" : ""}`}
            onClick={() => setView("settings")}
            aria-current={view === "settings" ? "page" : undefined}
            title="Settings"
          >
            <IconSettings />
            <span className="rail-label">Settings</span>
          </button>
        </div>
        <button className="rail-btn rail-out" onClick={onLogout} title="Sign out">
          <IconLogout />
          <span className="rail-label">Sign out</span>
        </button>
      </nav>

      <div className="shell">
      <header className="topbar">
        <div className="top-left">
          <span className="logo-sm" aria-hidden="true">
            <IconMail width={18} height={18} />
          </span>
          <div>
            <div className="brand">Mailpilot</div>
            <div className="top-sub">{view === "settings" ? "Your account and preferences" : "Inbox overview"}</div>
          </div>
        </div>
        <div className="topbar-right">
          <NotificationBell stats={stats} onPick={(f) => f && setFilter(f)} />
          <span className="user-chip">
            <span className="avatar" aria-hidden="true">{(user || "?")[0].toUpperCase()}</span>
            <span className="user">{user}</span>
          </span>
          <button className="btn btn-primary" onClick={sync} disabled={syncing}>
            <IconSpark width={16} height={16} />
            <span>{syncing ? "Analyzing…" : "Analyze new emails"}</span>
          </button>
        </div>
      </header>

      {view === "settings" ? (
        <main className="content">
          <h1 className="page-title">Settings</h1>
          <Settings api={api} user={user} role={role} theme={theme} onThemeChange={onThemeChange} onLogout={onLogout} onUnauthorized={onUnauthorized} />
        </main>
      ) : (
      <main className="content">
        {notice && (
          <p role="status" className="notice banner" onClick={() => setNotice(null)}>
            {notice}
          </p>
        )}
        <nav className="pillnav" aria-label="Jump to a section">
          {SECTIONS.map(([id, label, Icon]) => (
            <button key={id} className={`pill ${section === id ? "on" : ""}`} onClick={() => jump(id)}>
              <Icon width={16} height={16} />
              <span>{label}</span>
            </button>
          ))}
        </nav>
        <ErrorNote error={error} />
        <MonitorBar status={monitor} checking={checking} onCheck={checkNow} />
        <StatCards stats={stats} activeFilter={filter} onFilter={(k) => setFilter(filter === k ? "all" : k)} />
        <div className="grid">
          <EmailFeed
            emails={visible}
            userEmail={user}
            filter={filter}
            onFilter={setFilter}
            focusId={focusId}
            api={api}
            onReplySent={reload}
            onReplied={replied}
            onComplete={complete}
            loading={loading}
          />
          <div className="side">
            <Reminders items={reminders} onDismiss={dismissReminder} onOpenEmail={openEmail} />
            <Deadlines tasks={tasks} onDone={taskDone} />
            <FollowUps api={api} onUnauthorized={onUnauthorized} />
            <Card
              id="section-chat"
              right={
                <div className="tabs" role="tablist">
                  <button role="tab" aria-selected={tab === "chat"} className={tab === "chat" ? "active" : ""} onClick={() => setTab("chat")}>
                    Chat
                  </button>
                  <button role="tab" aria-selected={tab === "drafts"} className={tab === "drafts" ? "active" : ""} onClick={() => setTab("drafts")}>
                    Suggested replies{drafts.length ? ` (${drafts.length})` : ""}
                  </button>
                </div>
              }
            >
              {tab === "chat" ? (
                <Chat onAsk={ask} emails={emails} onOpenEmail={openEmail} />
              ) : (
                <Drafts drafts={drafts} onDecide={decide} />
              )}
            </Card>
          </div>
        </div>
      </main>
      )}
      </div>
    </div>
  );
}
