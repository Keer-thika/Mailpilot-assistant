import { useState } from "react";
import { IconMail } from "../components/icons.jsx";

const AUTH_ERRORS = {
  not_invited: "Ask your Mailpilot admin for access. This Google account has not been invited.",
  deactivated: "Ask your Mailpilot admin for access. This account has been deactivated.",
  domain: "Ask your Mailpilot admin for access. This account's email domain is not allowed.",
};

// The backend sends refused sign-ins back as /?auth_error=<code>. Read it once, then clean the URL.
function readAuthError() {
  const code = new URLSearchParams(window.location.search).get("auth_error");
  if (code) window.history.replaceState({}, "", window.location.pathname);
  return code ? (AUTH_ERRORS[code] ?? "Sign-in failed. Ask your Mailpilot admin for access.") : null;
}

export default function Login({ loginUrl, error: apiError }) {
  const [authError] = useState(readAuthError);
  const error = authError ?? apiError;
  return (
    <main className="login">
      <div className="login-card">
        <div className="logo" aria-hidden="true">
          <IconMail width={30} height={30} />
        </div>
        <h1>Mailpilot</h1>
        <p>An AI assistant that triages your Gmail: what matters, what needs a reply, what is due.</p>
        {error && (
          <p role="alert" className="error-note">
            {error}
          </p>
        )}
        <a className="btn btn-primary btn-large" href={loginUrl}>
          Connect Gmail
        </a>
        <p className="fine">
          Mailpilot never deletes email. Replies to other people go out only when you press Send and confirm. Two automatic emails exist, both off until you turn them on: a weekly summary sent to you only, and one follow-up per conversation sent to the person you wrote to.
        </p>
      </div>
    </main>
  );
}
