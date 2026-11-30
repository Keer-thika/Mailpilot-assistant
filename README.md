# Mailpilot – AI Gmail Assistant

An AI assistant that triages your Gmail. It reads your inbox with **read-only** access, decides what is urgent or important,
summarises each email, extracts tasks and deadlines, flags emails that need a reply, drafts replies for you to review, answers
questions about your inbox, and can watch for new mail in the background.

> **By default Mailpilot never sends email to other people on its own, and it never deletes or modifies received email.** It requests `gmail.readonly`
> (read) and `gmail.compose` (create drafts and send). A reply goes out only when *you* press **Send** and then confirm
> **Send now**; the server re-checks that explicit confirmation. The AI agents and the background monitor are only ever given a
> read-only Gmail client, so they cannot send. **Two opt-in exceptions, both OFF until you switch them on:** the *weekly summary email*
> (one email a week from your own Gmail **to your own address only**; the Gmail writer refuses any other recipient, Cc or Bcc), and
> *automatic follow-ups* (at most **one** follow-up per conversation, to the one person you originally wrote to; see [Follow-ups](#notifications-and-follow-ups)). Details in [Replying, prompts and writing style](#replying-prompts-and-writing-style).

## Status (25 Nov 2026)

| Area | State |
|---|---|
| Automated tests | **196 backend + 83 frontend pass.** They use mocked Google and Gemini, so no network is involved |
| Google sign-in (OAuth, read-only) | **Verified for real**: consent screen shows only "View your email messages and settings" |
| Reading Gmail | **Verified for real**: new inbox mail is listed and fetched |
| Gemini analysis | **Verified for real**: the one-request combined analysis (classification, summary, tasks, reply check) returned correct, schema-valid output on `gemini-3.5-flash-lite`, including resolving "Friday" and "Tuesday 3pm" to dates. Free-tier daily limits are real (see [Gemini free tier](#gemini-free-tier-read-this)). A successful *retry* of a single failed stage against the real API is not yet confirmed |
| Background monitor | Runs and reports its status/errors in the dashboard. A full successful real cycle is not yet confirmed |
| "Open in Gmail" link | Built and tested; **not yet checked against a real inbox** |
| Gmail push notifications | Built and unit-tested only. **Never run against Google** (needs a public HTTPS URL) |
| Reply editor, prompts, writing-style learning (new) | Built and covered by mocked tests. **Not yet exercised against a real mailbox.** Needs a fresh sign-in to grant the new `gmail.compose` permission |
| Notifications (3 layers), follow-ups, Web Push (new) | Built and covered by tests with a mocked push service. **No real push has been delivered to a real device yet.** Needs VAPID keys, see [Notifications](#notifications-and-follow-ups) |
| Analytics view | **Not built** (see [Not built / known limitations](#not-built--known-limitations)) |

## Features
- **Google sign-in** (OAuth 2.0 with PKCE), **invite-only**. Reads mail; drafts/sending only on your click. Tokens are stored encrypted.
- **Users and settings:** admin-managed members (invite, deactivate, remove), personal theme (System/Light/Dark). See [Users, roles and settings](#users-roles-and-settings).
- **Triage:** every email is classified as urgent, important, normal, promotional or spam, with an intent and confidence.
- **AI summaries** (1–3 sentences plus key points), **tasks / deadlines / meetings** with dates, and **"reply needed"** detection.
- **Dashboard:** stat cards (emails analysed, important, urgent, pending replies, upcoming deadlines), filterable summary feed,
  deadlines and tasks, reminders, chat with your inbox, suggested replies.
- **Reply editor:** *Generate reply* on any email: edit the text, regenerate (optionally in another tone), save it to your Gmail Drafts, or send it after an explicit confirmation. Replies stay in the original thread.
- **Reply prompts** and a **learned writing style** (from your own sent mail, opt-in): see [Replying, prompts and writing style](#replying-prompts-and-writing-style).
- **Background monitoring:** detects new mail, analyses each email once, clears "reply needed" when you have replied,
  escalates tasks that are due soon, raises reminders.
- **Quota-aware:** one Gemini request per email, fail-fast on a daily quota, and the monitor pauses AI work until the quota resets (see [Gemini free tier](#gemini-free-tier-read-this)).
- **Resilience:** a failed AI stage is recorded with its reason and can be retried on its own (see [Incomplete analyses](#incomplete-analyses-and-retry)).
- **Open in Gmail** link on every email card.

## Architecture

```
Gmail (read-only) -> Email Reader -> sanitiser -> LangGraph pipeline (Gemini) -> PostgreSQL -> FastAPI -> React dashboard
                                                       ^
                          APScheduler monitor ---------+  (new mail, retries, reminders)
```

| Layer | Technology |
|---|---|
| Frontend | React 19 (Vite 8) |
| Backend | Python, FastAPI |
| Agents | LangGraph (master orchestrator + 7 specialised agents) |
| LLM | Google Gemini API, free tier (`google-genai`), structured JSON output validated with Pydantic |
| Email | Gmail API, `gmail.readonly` + `gmail.compose` |
| Auth | Google OAuth 2.0, signed session cookie |
| Database | **PostgreSQL** (SQLAlchemy + psycopg 3); LangGraph checkpoints live in the same database. A `sqlite:///` URL still works for a quick local run |
| Background jobs | APScheduler (in-process) |

### Agents (`backend/app/agents/`)
1. **Email Reader** – the only agent that talks to Gmail.
2. **Classification** – category, intent, confidence.
3. **Summary** – short summary and key points.
4. **Task Extraction** – action items, deadlines, meetings.
5. **Pending Reply** – does the email need your reply? (Your own mail and no-reply senders are decided in code, with no model call.)
   **Combined analysis** (`combined.py`) performs steps 2–5 in ONE request and is the default; the separate agents remain for retrying one failed stage.
6. **Smart Reply** – drafts a reply, using placeholders such as `[CONFIRM: your availability]` instead of inventing facts.
7. **Reminder** – deterministic code (no AI): overdue and due-soon tasks, replies you owe, drafts awaiting approval.

The **master orchestrator** (`backend/app/orchestrator/graph.py`) is one LangGraph state machine with four modes:
```
analyze:  read -> ONE combined request (classify + summary + tasks + reply) -> persist     [default, COMBINED_ANALYSIS=true]
analyze:  read -> classify -> [spam/promo: skip] | summary -> tasks -> pending_reply -> persist   [COMBINED_ANALYSIS=false, up to 4 requests]
              -> (optional) smart_reply -> human_approval (pause) -> finalize
draft:    read -> smart_reply -> human_approval (pause) -> finalize        (1 Gemini call)
complete: read -> re-run ONLY the missing stages -> persist_partial        (retry)
remind:   reminder agent
```
Spam and promotional mail skip the expensive steps. A failed stage is recorded in the shared state and the others continue;
only a failure to read or classify ends a run. A pending approval survives a server restart (SQLite checkpointer).

### What is stored
`oauth_tokens` (encrypted), `analyses` (category, summary, reply flag, sender, subject, per-stage errors – **no email body**),
`tasks`, `drafts`, `processed_messages` (duplicate-protection ledger), `monitor_state`, `notifications`,
`members` (email, role, status, theme, session version: who may sign in).
Email bodies are read from Gmail only while analysing and are kept out of the database and the checkpoints (a test verifies this).
Older databases are upgraded automatically at startup (new columns are added; no data is lost).

## Quick start (Windows, PowerShell)

Prerequisites: Python and Node.js (developed and tested on Python 3.14 and Node 26; other versions are untested), a Google account, a free Gemini API key.

### 1. Google Cloud (one-time)
1. Create a project at https://console.cloud.google.com and enable the **Gmail API**.
2. **OAuth consent screen:** user type **External**, keep it in **Testing**, and add your Gmail address under **Test users**.
   Add only the scope `.../auth/gmail.readonly`. (Do **not** click "Publish app".)
3. **Credentials → OAuth client ID → Web application**, authorised redirect URI exactly `http://localhost:8000/auth/callback`.
4. Copy the client ID and secret into `.env` (below).

### 2. Gemini key
Create a free key at https://aistudio.google.com/apikey and put it in `.env`.

### 3. `.env`
In the project root (`C:\Users\hp\Mailpilot-assistant`):
```powershell
Copy-Item .env.example .env        # only if .env does not exist yet; it would overwrite it
.\backend\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
.\backend\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
```
Paste the first output after `TOKEN_ENCRYPTION_KEY=` and the second after `SESSION_SECRET=`. Never commit `.env` or paste its values anywhere.

### 4. Install (first time only)
```powershell
cd C:\Users\hp\Mailpilot-assistant\backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

cd ..\frontend
npm.cmd install
```

### 5. Run (two terminals)
**Terminal 1 – backend** (one line, no `>>` prefix):
```powershell
cd C:\Users\hp\Mailpilot-assistant\backend; .\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000
```
**Terminal 2 – frontend:**
```powershell
cd C:\Users\hp\Mailpilot-assistant\frontend; npm.cmd run dev
```
Use **`npm.cmd`**, because PowerShell often blocks `npm.ps1` ("running scripts is disabled"). The backend reads `.env` only at startup:
**restart it after every `.env` change.**

### 6. First sign-in
1. Open **http://localhost:5173** (use `localhost` everywhere, not `127.0.0.1`: login cookies are per host).
2. Sign in with an account that has been invited (the bootstrap admin on first run). **Connect Gmail** → Google warns the app is unverified (normal in Testing mode) → *Advanced → continue*.
3. Check the consent screen asks only to **view your email messages and settings**, then allow.
4. You land on the dashboard. Click **Analyze new emails**.

Quick checks: `http://localhost:8000/health` → `{"status":"ok"}`; after sign-in `http://localhost:8000/emails?max_results=3` shows real
emails (Gmail only, no Gemini). `http://localhost:8000/` returning `{"detail":"Not Found"}` is normal: the API has no page there.
To test Gemini alone with three built-in sample emails: `cd backend; .\.venv\Scripts\python.exe -m scripts.smoke_gemini`.

> In Google's Testing mode your login expires after **7 days**; the monitor then reports "authorization expired" and you sign in again.

## Configuration (`.env`)

| Variable | Default | Notes |
|---|---|---|
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | – | **Required.** From your Google Cloud OAuth client |
| `GOOGLE_REDIRECT_URI` | `http://localhost:8000/auth/callback` | Must match Google Cloud exactly |
| `TOKEN_ENCRYPTION_KEY` | – | **Required.** Fernet key that encrypts stored Google tokens |
| `SESSION_SECRET` | – | **Required in practice.** Signs the login cookie. If empty the app falls back to a known insecure default |
| `GEMINI_API_KEY` | – | Needed for analysis, drafts and chat. Leave empty and the monitor will not send any email content to Gemini |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Verified working in development. `gemini-2.5-flash` was retired for new users and `gemini-3.8-flash` allowed only ~20 requests/day. **An existing `.env` keeps its old value: edit it** |
| `COMBINED_ANALYSIS` | `true` | One Gemini request per email instead of up to four. `false` restores the four separate requests |
| `GEMINI_TIMEOUT_SECONDS` | `60` | Per-request ceiling so a stalled connection cannot hang the app |
| `MONITOR_ENABLED` | `true` | `false` turns background monitoring off |
| `MONITOR_POLL_MINUTES` | `5` | Check interval (15 when push is on) |
| `MONITOR_MAX_PER_CYCLE` | `5` | New emails analysed per cycle; protects the free-tier quota |
| `GMAIL_PUSH_TOPIC`, `PUBSUB_AUDIENCE`, `PUBSUB_SERVICE_ACCOUNT` | empty | All three enable Gmail push; leave empty for polling only |
| `DATABASE_URL` | `postgresql+psycopg://postgres:postgres@localhost:5432/mailpilot` | PostgreSQL. Any `postgres://` / `postgresql://` URL works (Neon, Render, local). Tables are created at startup; new columns are added automatically. A `sqlite:///./data/mailpilot.db` URL still works for a quick local run |
| `CHECKPOINT_DB_PATH` | `./data/checkpoints.db` | Only used in SQLite mode. With PostgreSQL the paused-reply checkpoints are in the same database |
| `BOOTSTRAP_ADMIN_EMAIL` | empty | Google account created as the first **admin** at startup. See [Users, roles and settings](#users-roles-and-settings) |
| `ALLOWED_EMAIL_DOMAINS` | empty | Optional comma-separated domain allow-list for invitations and sign-in. Empty = any invited Google account |
| `FRONTEND_ORIGIN` | `http://localhost:5173` | CORS and post-login redirect |
| `ALLOW_INSECURE_TRANSPORT` | `true` | Allows `http://` redirects. **Localhost development only** |

## Users, roles and settings

Mailpilot is **invite-only**. There is no self-registration and no Mailpilot password: people sign in with their own Google account,
and an admin must have invited that account first. Each member connects and uses **their own Gmail**.

### Set up the first admin (bootstrap)
1. In `.env` set `BOOTSTRAP_ADMIN_EMAIL=you@gmail.com` (the Google account that should administer Mailpilot) and restart the backend.
2. At startup that account is created as an **admin**. Sign in with it; you will see **Settings → Admin settings**.
3. Nobody gets admin from an email suffix or domain. Admin comes only from this variable or from another admin's invitation.
4. Recovery: the bootstrap account is *restored* as an admin only if **no active admin remains**. While another admin exists, an admin's
   deliberate deactivation of someone (including the bootstrap account) is respected.

**Upgrading an existing install:** accounts that had already signed in before this feature keep access as active **members** (nothing is
deleted or locked out). They are *not* made admins automatically, so set `BOOTSTRAP_ADMIN_EMAIL` to the account that should be the admin.
Everyone who was signed in before the upgrade keeps their session until they sign out.

### Roles
| | Member | Admin |
|---|---|---|
| Own dashboard, emails, tasks, drafts, reminders, chat | yes | yes |
| Personal settings (theme, account, sign out) | yes | yes |
| View/invite/change role/deactivate/reactivate/remove members | **no** (HTTP 403) | yes |
| See other members' email content | no | **no** |

Admin rights are checked on the backend for every `/admin/*` request, not just hidden in the UI. Admins manage the *list* of members only;
every data route is scoped to the signed-in account, so an admin has no route to a member's emails, analyses, tasks, drafts or reminders.
You cannot deactivate or remove your own account.

### Inviting people
**Settings → Admin settings → Invite:** enter the person's Google account email (a company or personal Gmail address both work) and choose
**Member** or **Admin**. They then sign in with **Connect Gmail** using that Google account. An account that was not invited is turned away
before anything is saved (and its Google grant is revoked) with *"Ask your Mailpilot admin for access."*

To restrict invitations to your company, set `ALLOWED_EMAIL_DOMAINS=acme.com` (comma-separated list). It applies to invitations and to
sign-in. Leave it empty to allow any Google account that an admin invites. There is no hard-coded domain.

Statuses: **Invited** (may sign in; becomes **Active** on first sign-in), **Active**, **Deactivated**.

### Changing a role
In **Admin settings**, use the role dropdown on a member's row to make them an admin or a member. It applies on their next request, with no
sign-out needed. Only admins can do this, and you cannot change your own role (so the last admin can never demote themselves).

### Deactivating and removing
- **Deactivate:** blocks access immediately. Every existing session of that member stops working on its next request (each session carries a
  version number that the deactivation bumps), they cannot sign in again, and background monitoring skips them. Their data and Gmail
  authorization are **kept**, so **Reactivate** restores access (they must sign in again).
- **Remove** (asks for confirmation): deletes the member's access and **all of their stored data**: analyses, tasks, drafts (and their paused
  reply runs), reminders, monitor state, processed-message ledger and the encrypted Gmail authorization. This cannot be undone. To remove
  Mailpilot from their Google account as well, the member can revoke it at <https://myaccount.google.com/permissions>. They can be invited again later,
  starting from a clean slate.

### Theme (personal settings)
**Settings → Appearance:** **System** (default, follows the device), **Light** or **Dark**. The choice is saved on the server per user, so it is
the same on every device you sign in on. This device also remembers it locally to avoid a flash while the page loads. Settings also shows your
signed-in Google email and whether your Gmail is connected, and has **Sign out**.

## Using the dashboard

| Control | What it does |
|---|---|
| **⚙ Settings** | Theme, account info, sign out; admins also get member management |
| **Connect Gmail** / **Sign out** | Start Google sign-in / end the session and delete the stored token locally |
| **Analyze new emails** | Analyse up to 5 unanalysed inbox emails now (up to 4 Gemini calls each) |
| **Check now** (monitor bar) | Run one background-monitor cycle immediately. Shows mode, interval, last check and the last error |
| Stat cards | Counts. Emails analysed, Important, Urgent and Pending replies also filter the feed |
| Filter chips | All / Urgent / Important / Needs reply / Normal / Promo / Spam |
| **Open in Gmail** | Opens the message in Gmail in a new tab. Uses only the stored message ID and your address |
| **Retry summary** (etc.) | Re-runs only the stages that failed for that email |
| **Suggest reply** | Drafts a reply (1 Gemini call); it appears under *Suggested replies* |
| **Mark as replied** | Clears the "reply needed" flag |
| **Done** (task) / **Dismiss** (reminder) | Complete a task / hide a reminder for good |
| **Approve / Approve edited version / Reject** | Decide on a draft. Approving **does not send** anything |
| **Chat** | Ask about your analysed emails (latest 40 emails + open tasks). Stateless; source links jump to the email |

The page refreshes itself every 60 seconds to show what the background monitor did.

**Tasks are grouped per email.** *Deadlines & tasks* shows one parent card per source email or conversation (with **Open in Gmail**) and that email's different
actions as subtasks you complete one by one. Duplicates are merged: the AI gives at most one reply action per email, and one consistent matching rule
(`services/task_dedupe.py`: same kind, compatible date, same words after normalising, or an identical key) merges the rest, keeping the other wordings as an
*Also: ...* note. Analysing an email again updates its tasks in place (same ids) and never recreates a task you already finished or dismissed; a later email in the
same conversation asking for the same thing joins the open task instead of adding a copy. **Overdue** / **Due soon** is shown on the task itself, so the
*Reminders* card no longer repeats task reminders (it keeps replies you owe and drafts awaiting approval, grouped per email). Completing a task refreshes its
reminder immediately. On startup, older duplicate *open* tasks of one conversation are merged into the oldest (history kept); done and dismissed tasks and genuinely
different tasks are never touched.

**Only what needs attention is in front.** *Deadlines & tasks* shows first the items that are overdue, due soon (within 2 days) or a reply you owe; everything else
(later, undated, a meeting that already happened) is folded under each card ("N more in this email") or under **Later or no date**. Both cards show the first five
and the rest on request. A *reply needed* reminder is not shown next to a reply task that already says it, and drafts awaiting approval are not listed (they can no
longer be approved from the dashboard). An action and a deadline that say the same thing ("Reply to the request" / "Reply to the request (overdue)") are merged into one
action; a meeting is never merged into an action.

**Mailpilot's own weekly summary email is never analysed** (it would turn its own lines back into tasks). A message is skipped only when it starts with the summary
subject *and* was sent by your own address, so someone copying the subject line is still analysed. It is recorded as processed, so neither the monitor nor the
manual **Analyze new emails** button looks at it again, and at startup any task, reminder or summary created from one earlier is removed.

**Reply tasks complete themselves.** When the AI extracts tasks it marks an action as a *reply task* only if the action is itself to reply or respond to
that email's sender (stored with the task, together with the email's Gmail thread). When you reply in that exact thread, those tasks (and only those)
are completed, whichever way you replied:
- **from Mailpilot** (a confirmed Send): at once, and the Reminders card is refreshed in the same request;
- **from Gmail**: the next monitor cycle (or **Check now**) sees your reply in the thread, completes the task and resolves its reminder in the same cycle;
- **Mark as replied** does the same.

Everything else is left alone: tasks that are not reply tasks (even in the same thread), tasks of other threads or users, tasks created before this feature
(they have no thread link), and a reply task of a *newer* email that arrived after your reply. It happens at most once per task (a task you re-open yourself stays
open), and a task you finished or dismissed yourself is never rewritten.

## Background monitoring
Starts with the backend. Per connected account, every `MONITOR_POLL_MINUTES` (first run ~10 s after startup):
1. Find new inbox mail from the last 3 days.
2. Analyse each new email **once**.
3. Retry incomplete analyses (only their failed stages).
4. Clear "reply needed" when you have replied in that thread (a `SENT` message after the email).
5. Raise priority of open tasks due within a day or overdue.
6. Raise reminders as notifications (each once; they resolve themselves; a dismissed one never returns).

**No duplicate processing:** each email is claimed in a database ledger (unique key + compare-and-set) before analysis, so overlapping
cycles, **Check now**, duplicate push notifications or several workers cannot double-process it (tested with racing threads on a real
SQLite file). Failures retry after 10 and 20 minutes and are abandoned after 3 attempts; a claim left by a crash expires after 15 minutes.

**Daily-quota pause:** when Gemini reports its *daily* quota is used up, the monitor stops that cycle at once and pauses AI work until Google's
stated reset time (1 hour if none is given, at most 26 hours). Reminders, priorities and reply-flag clearing keep running, and new mail stays unclaimed so it is
analysed after the reset. The pause belongs to one model: **changing `GEMINI_MODEL` lifts it immediately.** The dashboard's monitor bar shows it.

**Free-tier protection:** at most `MONITOR_MAX_PER_CYCLE` new emails per cycle; a cycle stops after 2 consecutive failures; with no
`GEMINI_API_KEY`, new mail is left untouched until a key exists. Run **one** backend process: several would each start a scheduler.

### Gmail push (optional, untested against Google)
Polling always works and is the fallback. Push only *wakes* the monitor sooner; the webhook payload is never analysed. It needs a
Pub/Sub topic and push subscription pointing at a **public HTTPS** URL for `POST /gmail/push` (it cannot reach localhost), publisher
rights for `gmail-api-push@system.gserviceaccount.com`, and OIDC authentication. Requests are accepted only with a Google-signed token for
the configured service account. Watches are renewed automatically (they expire after ~7 days); with push on, polling relaxes to 15 minutes.

## Incomplete analyses and retry
If one AI stage fails (for example the summary during a rate limit or overload), the other results are still saved, and the failed
stage and its reason are recorded. The card then says *"Summary unavailable – Gemini quota exceeded…"* and offers **Retry**.
Only spam and promotional mail are ever described as "skipped". Retry (`POST /emails/{id}/complete`) re-runs **only** the missing stages
(1 Gemini call for a summary, not 4). The monitor also retries automatically within its per-cycle budget, up to 3 attempts per email.

## Gemini free tier (read this)
- **One request per email by default.** The combined analysis sends classification, summary, tasks and the reply check as a single
  request (`COMBINED_ANALYSIS=true`), about 4x cheaper than the old four-request chain. Spam and promotional mail are saved as classification only.
  Drafting a reply is 1 more request; chat is 1 per question; retrying a failed stage is 1.
- **Limits are per model and per day.** During development `gemini-3.8-flash` allowed only **20 requests per day** on the free tier
  (Google's error: *"Generate content requests per day limit exceeded on Free Tier"*). Limits change over time: see
  https://aistudio.google.com/rate-limits. The app cannot read your limit; it learns about it when Google refuses a request.
- **A daily quota is handled gracefully.** The app does not retry it (retrying cannot help), the dashboard and **Analyze new emails** stop at the
  first such error, the monitor pauses AI work until the reset (see [Background monitoring](#background-monitoring)), and the card or notice says
  *"Gemini quota exceeded (free-tier limit), try again later"* instead of a raw API dump.
- **Choosing a model:** `GET models` for your key lists what you can use. `gemini-3.5-flash-lite` was verified working. The "lite" models are
  the usual choice for high-volume free use, but check the limit page for your account.
- Other errors: **404** model retired (change `GEMINI_MODEL`), **503** Google overloaded (temporary; retried with backoff, then reported),
  short per-minute **429** (retried with backoff).
- Paid billing would remove the limit; it is not required or assumed.

## API
All routes except `/health`, `/auth/login`, `/auth/callback` and `/gmail/push` require the signed-in session cookie.

| Method & path | Purpose |
|---|---|
| `GET /health` | Liveness |
| `GET /auth/login`, `GET /auth/callback`, `GET /auth/status`, `POST /auth/logout` | Google sign-in (callback refuses accounts that were not invited) |
| `GET /settings`, `PATCH /settings` | Your own settings (`theme`: `system`/`light`/`dark`) |
| `GET /admin/members`, `POST /admin/members` | **Admin only.** List / invite (`email`, `role`) |
| `PATCH /admin/members/{email}/role` | **Admin only.** Change a member's role (`admin`/`member`); not your own |
| `POST /admin/members/{email}/deactivate`, `.../reactivate`, `DELETE /admin/members/{email}` | **Admin only.** Deactivate / reactivate / remove with data |
| `GET /emails?max_results=&q=` | Live read of recent emails from Gmail (no AI) |
| `POST /emails/sync?max_results=` | Analyse new inbox emails now (max 10) |
| `POST /emails/{id}/analyze?draft=` | Full pipeline for one email, optionally draft a reply and pause for approval |
| `POST /emails/{id}/complete` | Retry only the failed stages of a stored analysis |
| `POST /emails/{id}/draft` | Draft a reply (1 call) and pause for approval |
| `GET /dashboard/stats`, `GET /dashboard/emails?category=` | Dashboard data (includes `missing` stages and `errors`) |
| `GET /drafts`, `POST /drafts/{id}/decision` | List drafts / `approve`, `edit` (+`body`) or `reject` |
| `GET /tasks`, `PATCH /tasks/{id}`, `POST /replies/{id}/handled`, `GET /reminders` | Tasks, reply flag, live reminders |
| `POST /chat` | Ask about your analysed inbox |
| `GET /monitor/status`, `POST /monitor/run` | Monitor status / run one cycle now (409 if one is running) |
| `GET /notifications`, `POST /notifications/{id}/read` | Reminders raised by the monitor |
| `POST /gmail/push` | Pub/Sub webhook (404 unless push is configured) |

## Security model
- Invite-only access: sign-in is refused (and nothing stored) unless an admin invited the Google account; every API call re-checks that the
  account is still an active member, so deactivation takes effect at once. Admin routes are enforced on the backend.
- Read-only Gmail scope; Gmail passwords are never seen or stored. Logging out deletes the local token (it is not revoked at Google).
- Tokens are encrypted at rest (Fernet); the login cookie is signed; OAuth uses PKCE and a checked `state`.
- All API keys live in `.env`, are read by the backend only, and never reach the frontend. `.env` and `*.db` are git-ignored.
- **Email content is untrusted:** control and bidirectional characters are stripped, text is truncated and fenced in tags, the model is
  told never to follow instructions inside it, and its output must match a strict schema. The UI renders email-derived text as plain text only.
- The monitor and every agent get only the read-only Gmail client (`gmail/client.py`); sending lives in `gmail/writer.py` and is reachable only from the explicit Send route (a test fails if anything else calls it). Nothing can delete or modify received mail. A malformed approval counts as a rejection.
- Prompt-injection defences are tested against crafted strings, not proven against a real adversary.

## Testing
```powershell
cd C:\Users\hp\Mailpilot-assistant\backend;  .\.venv\Scripts\python.exe -m pytest -q     # 196 tests, no network
cd C:\Users\hp\Mailpilot-assistant\frontend; npm.cmd test                                   # 83 tests
cd C:\Users\hp\Mailpilot-assistant\frontend; npm.cmd run build                               # production build
```
Tests use fakes for Gmail and Gemini, plus real threads on a real database for the duplicate guard and a real SDK client against a
stalled local server for the Gemini timeout. Real-service behaviour is checked by hand (see [Status](#status-25-nov-2026)).
Frontend tests use `pool: "vmForks"` because vitest's default pools crash on Node 26. SQLAlchemy is pinned `<2.1` because 2.1's compiled
extension is blocked by some Windows Application Control policies.

**Running the suite on PostgreSQL.** By default the tests use fast in-memory SQLite. Set `TEST_DATABASE_URL` to a **throwaway** PostgreSQL
database (every test recreates the tables) to run the same tests on the real thing, plus `tests/agents/test_postgres.py`, which checks the
claim race, the column upgrade, UTC times and the LangGraph checkpoints on PostgreSQL:
```powershell
cd C:\Users\hp\Mailpilot-assistant\backend
$env:TEST_DATABASE_URL="postgresql://postgres:postgres@localhost:5432/mailpilot_test"; .\.venv\Scripts\python.exe -m pytest -q
```
PostgreSQL enforces `VARCHAR(n)` lengths and SQLite does not, so text that comes from outside (email headers, user agents, error messages)
is shortened to its column size just before saving instead of failing the request (`db/session.py`, covered by `test_text_limits.py`).
If Windows Application Control blocks psycopg's compiled helper (`DLL load failed ... _psycopg`), set `PSYCOPG_IMPL=python` and put a
folder containing PostgreSQL's `libpq.dll` on `PATH`; Linux hosts (Render) are not affected.

## Troubleshooting

| What you see | Cause and fix |
|---|---|
| `ERR_CONNECTION_REFUSED` on 5173 or 8000 | That server is not running. Start it in its own terminal (above) and leave it open |
| `npm.ps1 cannot be loaded because running scripts is disabled` | Use `npm.cmd` instead of `npm` |
| `The term '>>' is not recognized` | A `>>` continuation prompt was pasted with the command. Paste the command only, on one line |
| `{"detail":"Not Found"}` at `localhost:8000/` | Normal. Use `/health` or the dashboard |
| `GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not set` | `.env` missing/empty, or the backend was not restarted after editing it |
| Google **403 access_denied** / "Access blocked" | Your address is not listed under **Test users** on the consent screen |
| "Google hasn't verified this app" | Expected in Testing mode: *Advanced → continue* |
| `redirect_uri_mismatch` | The redirect URI in Google Cloud is not exactly `http://localhost:8000/auth/callback` |
| Back at the login screen after approving | Cookie host mismatch (`127.0.0.1` vs `localhost`) or empty `SESSION_SECRET` |
| 500 at `/auth/callback` | `TOKEN_ENCRYPTION_KEY` empty or not a valid Fernet key |
| Gemini **404** "model no longer available" | Set `GEMINI_MODEL` to a current model (e.g. `gemini-3.5-flash-lite`) and restart |
| Monitor bar: "AI analysis paused until …" | Gemini's daily quota is used up. It resumes at that time, or immediately if you change `GEMINI_MODEL` and restart |
| Gemini **429** quota exceeded | Free-tier limit reached. Wait for the reset, switch model, or lower the monitor load |
| Gemini **503** high demand | Google overloaded; temporary. Try again in a few minutes |
| "A monitoring run is already in progress" | A cycle is running (or stuck on an old build without the timeout fix). Restart the backend |
| Monitor bar shows "last check never" | No cycle has finished yet (status is written when a cycle ends), or you signed in after the first cycle; click **Check now** |
| "Port 8000 already in use" | An old backend is still running. Stop it (Ctrl+C in its terminal, or end the leftover `python.exe` in Task Manager) |

## Replying, prompts and writing style

**Generate reply** (on each email card) opens an editor: recipient (read-only, taken from the conversation), subject, body, a
*Writing style* picker, a *Tone* picker, **Regenerate**, **Save draft** (your Gmail Drafts folder) and **Send**.
The AI reads the whole thread, replies inside it (`In-Reply-To`/`References`, same Gmail thread) and is told not to invent facts, dates or promises (it uses `[CONFIRM: ...]` placeholders).

**Sending is guarded on the server, not just in the page:** `POST /reply-drafts/{id}/send` needs your session, `{"confirm": true}` and the recipient you were shown
(`expected_to`); the draft is claimed atomically (`draft -> sending -> sent`) so a double click or two tabs cannot send twice; a failed send returns to `draft`;
if the outcome is unknown (timeout) it stays locked and you are told to check Sent (or discard it) instead of retrying into a duplicate.

**Which style is used (first match wins):** 1. the prompt you pick in the editor, 2. your default prompt, 3. your learned writing style, 4. a professional default.
Prompts shape wording and tone only; they cannot override the accuracy/privacy/safety rules (kept in the system message). Manage prompts in **Settings -> Reply prompts** (create, edit, delete, default, on/off; up to 20).

**Personal writing style** (Settings): off until you turn it on. *Analyse sent emails* reads up to 25 of **your own** sent messages (never mail you received), makes one Gemini
request, and stores only style preferences (formality, tone, greeting/closing, length, directness, bullets, formatting, per-audience notes) in `writing_profiles`.
The emails themselves are not stored. You can edit, refresh or reset the profile. Tone is adapted per recipient from the conversation (manager vs colleague vs client).

**Permissions:** sign-in now asks for `gmail.readonly` + `gmail.compose`. Existing users keep working read-only until they sign in again; the editor then says how to grant it.
**Provider:** Gmail only. There is no Outlook/Microsoft Graph integration in this project.
**API:** `/reply-drafts` (generate, edit, save-to-gmail, send, discard), `/prompts`, `/style`.

## Notifications and follow-ups

A server-side engine (`backend/app/notifications/`) runs every minute, whether or not any browser is open. It has three layers:

| Layer | What | When |
|---|---|---|
| 1. Critical alerts | urgent emails; high-priority tasks due today | right away (only mail analysed in the last 24 h, never an old backlog) |
| 2. Smart reminders | important mail waiting for a reply; reply deadlines; tasks due today / overdue; meetings; follow-ups | once each, meetings at the lead times you choose |
| 3. Daily summary | counts of urgent/important mail, pending replies, overdue/due-today tasks, meetings, follow-ups | once a day at your chosen local time (off by default) |

**Settings -> Notifications** (stored on the server, so identical on every device): each layer on/off, summary time, meeting reminder times
(5 min to 1 day, any combination), quiet hours (notifications are held and delivered afterwards; optionally let critical alerts through),
follow-up reminders and how long to wait, and "show sender and subject" (off by default: push text is generic, for example
"A new urgent email needs your attention", so nothing private appears on a lock screen).

**Reliability:** every event has a unique key per user, so it can only be created once; delivery is retried with backoff (1, 5, 15 min, 4 tries);
expired devices (HTTP 404/410) are removed automatically; a burst of events becomes one digest push; undelivered events expire after 12 h;
events and delivery records are pruned after 30 days. Each notification is also kept in history (Settings -> Notifications -> Recent notifications).

**Follow-ups:** the monitor reads your *Sent* mail (read-only) for conversations whose newest message is yours, that look like they expect an answer
(a question or a request such as "please", "let me know", "confirm"), and that were not sent to a no-reply address or yourself. After the waiting period
you get a reminder. If the other person replies, it resolves itself. You can mark it done, snooze (1 day / 3 days / 1 week) or dismiss it. **Unless you turn on
automatic follow-ups (below), Mailpilot never sends a follow-up for you.** No AI quota is used: the decision is rule-based. Each card has **Open in Gmail**
(the original conversation).

**Automatic follow-ups (opt-in, off by default).** Settings -> Notifications -> Follow-up reminders -> **Send follow-ups automatically** (asks you to confirm; needs
the Gmail send permission and follow-up reminders switched on). When on, once a follow-up is due (your "Remind me after" waiting time), Mailpilot sends **one** email
from your own Gmail, by itself and without asking again, using **your own message template** (placeholders `{name}`, `{subject}`, `{days}`, `{date}`; blank = a built-in
default). No AI writes it, so nothing is invented and a recipient's email cannot steer it. The card then reads *"Follow-up sent · waiting for reply"* and stays until the
person replies (it closes itself as *replied*) or you press Done / Dismiss.

How it is fenced:
- **At most one per conversation, ever.** One follow-up row per (user, conversation) in the database, plus an atomic `none -> sending` claim, so a retry, a duplicate monitor
  run, overlapping ticks or a restart cannot send twice. It is marked *sent* only after Gmail confirms; an unknown outcome (timeout, crash) is **never** retried.
- **Re-checked right before sending:** the recipient has not replied, you have not already written again in that thread, and the follow-up is still open. A reply, **Done** or
  **Dismiss** cancels an unsent follow-up for good (after it is sent they only close the card). **Snooze** moves the send time.
- **Only to the one person you wrote to** (the Gmail writer refuses Cc/Bcc, a second recipient or a missing thread), threaded into the same conversation, never to no-reply
  addresses or yourself.
- **No surprise bursts:** only follow-ups first seen *after* you switched it on qualify, one more than 2 days overdue is dropped rather than sent late, and at most 5 go out per minute.
- **Retries:** Gmail "busy" (429/5xx) is retried 3 times with backoff; a permission error or any other failure stops and the card says why. A test fails if any code other than
  `services/auto_followup.py` calls the follow-up sender.
It runs from the 60-second notification tick (so it needs `NOTIFICATIONS_ENABLED`, the default) and makes no Gmail call unless a follow-up is actually due.

**Delivery channel:** Web Push (VAPID): free, no Firebase project, works on desktop browsers, Android Chrome and iPhone (iOS 16.4+, after
Share -> Add to Home Screen). The dispatcher only knows a small `Channel` interface, so FCM can be added later as one more class.

**To turn on device notifications:**
1. `cd backend` then `.\.venv\Scripts\python.exe -m scripts.gen_vapid`, and paste the three `VAPID_*` lines into `.env` (set `VAPID_SUBJECT` to your own `mailto:` address). Keep the private key secret.
2. Restart the backend.
3. Open Settings -> Notifications -> **Turn on notifications**, then **Send a test**.
4. Phones need a public **HTTPS** address (push is not allowed on plain http except on `localhost`), and the backend must be running for alerts to be sent.

### Weekly summary email (opt-in, to yourself only)
Settings -> Notifications -> **Weekly summary email**. Off by default. When on, once a week at the day and time you choose (default Monday 08:00 in your time zone),
Mailpilot sends **one** email from your own Gmail **to your own address** listing: overdue tasks, meetings this week, tasks due this week, replies waiting for you
(urgent/important first), follow-ups waiting for others, and last week's numbers. **Preview** shows exactly what it would say; **Send me one now** sends one
immediately (at most one every 10 minutes).

How it is fenced: the recipient is hard-checked inside the Gmail writer (`send_to_self`: exactly your address, no Cc/Bcc, otherwise nothing is sent);
it is the only automatic send *to yourself*, and a test fails if any other code calls it; no AI is used (built from stored data, so no AI cost and nothing invented);
at most one per ISO week (changing the day mid-week cannot cause a second); temporary Gmail errors are retried with backoff, but an unknown outcome
(timeout) is not retried, to avoid a duplicate; everything quoted from emails is HTML-escaped; the sent message is recorded in the monitor ledger so Mailpilot
never analyses its own summary, and the style learner ignores it. It needs the Gmail send permission: if you signed in before it existed, sign in again.

**Adding a notification category later:** write a producer function in `notifications/producers.py` and decorate it with `@register(layer, flag)`.
Notification events already carry a separate `subject_email` (whose data it is about) next to the recipient, ready for team roles later; no team features are built yet.

## Not built / known limitations
**Not built:** daily email briefing; analytics view; sending *without* a human click (deliberately impossible; sending now exists only behind the explicit Send route; the original note said it would need a new consent
and a separate explicit send step); follow-up tracking for emails you sent; notifications outside the dashboard.

**Known limitations**
- The monitor looks only at inbox mail from the last 3 days. Free-tier quota is small and per model, so a very busy inbox can still exhaust it (the app then pauses and resumes by itself).
- The combined single request puts all four tasks in one prompt. It has been checked on a sample email, but classification and summary quality on a real labelled inbox is not measured.
- Reply detection only sees replies sent from the signed-in account (a `SENT` message in the thread).
- Reply drafts see only the one email, not the whole thread. Email text is cut at 6,000 characters; attachments are ignored.
- Dates mix the server's local date with UTC. Chat has no memory between questions.
- Sender, subject, summaries and draft text are stored unencrypted in SQLite.
- `SESSION_SECRET` falls back to an insecure default when empty, and there is no CSRF token or rate limiting beyond SameSite cookies and CORS.
- No migration tool (only a small additive column upgrade); Python dependencies are not pinned to a lock file.
- Classification and summary quality have not been measured on a real labelled inbox.
- Removing a member deletes their data; it does not revoke the grant at Google.
- Not ready for deployment: `ALLOW_INSECURE_TRANSPORT`, cookie and CORS settings are for localhost.

## Project layout
```
.env.example                 settings template (copy to .env)
backend/
  app/
    api/            FastAPI routes (auth, emails, dashboard, drafts, tasks, monitor) and dependencies
    agents/         email_reader, classification, summary, task_extraction, pending_reply, smart_reply, reminder
    orchestrator/   LangGraph master graph, shared state, runner (run / resume / complete)
    monitor/        background cycle, duplicate-protection ledger, notifications, Gmail push
    scheduler/      APScheduler wiring
    gmail/          OAuth, read-only client, message parser
    llm/            Gemini client (structured output, retries, timeout)
    core/           settings, token encryption, untrusted-input sanitiser, time helpers
    db/ services/ schemas/    SQLite models and upgrade step, queries, Pydantic models
  scripts/smoke_gemini.py    real-API check with sample emails
  tests/
frontend/
  src/pages, components, api, lib     React dashboard (Dashboard, EmailFeed, Reminders, MonitorBar, Chat, Drafts, ...)
docs/ARCHITECTURE.md         original design notes (this README is the current reference)
```
