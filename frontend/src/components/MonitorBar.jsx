import { shortReason } from "../lib/reason.js";
import { ago } from "./ui.jsx";

// "today 22:37" / "Thu 22:37": when AI work resumes, in the viewer's local time.
function resumeLabel(iso, now = new Date()) {
  const d = new Date(iso);
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === now.toDateString()
    ? `today ${time}`
    : `${d.toLocaleDateString([], { weekday: "short" })} ${time}`;
}

export default function MonitorBar({ status, checking, onCheck }) {
  if (!status) return null;
  const off = !status.enabled;
  const paused = status.ai_paused_until && new Date(status.ai_paused_until) > new Date();
  const warn = status.last_error || paused;
  return (
    <div className={`monitor ${warn ? "monitor-warn" : ""}`} data-testid="monitor-bar">
      <span className={`dot ${off ? "dot-off" : warn ? "dot-warn" : "dot-ok"}`} aria-hidden="true" />
      <span>
        {off ? (
          <strong>Background monitoring is off.</strong>
        ) : (
          <>
            <strong>Monitoring</strong> ({status.mode}, every {status.poll_minutes} min) · last check{" "}
            {ago(status.last_run_at)}
          </>
        )}
        {paused && (
          <span className="monitor-error">
            {" "}
            · AI analysis paused until {resumeLabel(status.ai_paused_until)} (Gemini daily quota used up)
          </span>
        )}
        {status.last_error && !paused && <span className="monitor-error"> · {shortReason(status.last_error)}</span>}
      </span>
      <button className="btn btn-small" onClick={onCheck} disabled={checking}>
        {checking ? "Checking…" : "Check now"}
      </button>
    </div>
  );
}
