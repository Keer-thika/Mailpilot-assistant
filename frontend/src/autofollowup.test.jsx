import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import FollowUps from "./components/FollowUps.jsx";
import NotificationSettings from "./components/NotificationSettings.jsx";
import { ApiError } from "./api/client.js";

vi.mock("./lib/push.js", async (orig) => {
  const real = await orig();
  return {
    ...real,
    pushSupported: vi.fn(() => true),
    isIOS: vi.fn(() => false),
    isStandalone: vi.fn(() => false),
    currentSubscription: vi.fn(async () => null),
    enablePush: vi.fn(async () => ({})),
    disablePush: vi.fn(async () => {}),
  };
});

const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone;
const PREFS = {
  critical_enabled: true, reminders_enabled: true, summary_enabled: false, followups_enabled: true, summary_time: "08:00",
  meeting_lead_minutes: [15], quiet_enabled: false, quiet_start: "22:00", quiet_end: "07:00", critical_breaks_quiet: false,
  followup_days: 3, show_details: false, timezone: TZ, weekly_email_enabled: false, weekly_day: 0, weekly_time: "08:00",
  can_send: true, auto_followup_enabled: false, auto_followup_template: "Hi {name}, default text",
  auto_followup_default_template: "Hi {name}, default text",
};

function settingsApi(prefs = {}, over = {}) {
  return {
    notificationPrefs: vi.fn().mockResolvedValue({ ...PREFS, ...prefs }),
    updateNotificationPrefs: vi.fn().mockImplementation(async (patch) => ({ ...PREFS, ...prefs, ...patch })),
    pushConfig: vi.fn().mockResolvedValue({ enabled: true, public_key: "KEY" }),
    pushDevices: vi.fn().mockResolvedValue([]),
    notificationEvents: vi.fn().mockResolvedValue([]),
    loginUrl: "http://api/auth/login",
    ...over,
  };
}

async function open(api) {
  render(<NotificationSettings api={api} />);
  await screen.findByText("What to notify me about");
}

const auto = () => screen.getByRole("checkbox", { name: /send follow-ups automatically/i });

beforeEach(() => vi.clearAllMocks());

describe("automatic follow-up settings", () => {
  it("is off by default and says plainly that Mailpilot sends the email itself", async () => {
    await open(settingsApi());
    expect(auto()).not.toBeChecked();
    expect(screen.getByText(/sends ONE follow-up email from your Gmail, by itself and without asking you/i)).toBeInTheDocument();
    expect(screen.queryByLabelText("Follow-up message")).not.toBeInTheDocument();
  });

  it("asks for explicit confirmation before turning it on, and Cancel changes nothing", async () => {
    const api = settingsApi();
    await open(api);
    await userEvent.click(auto());
    const dialog = screen.getByRole("alertdialog", { name: /confirm automatic follow-ups/i });
    expect(dialog).toHaveTextContent(/send emails from your Gmail by itself/i);
    expect(dialog).toHaveTextContent(/Done or Dismiss/);
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(api.updateNotificationPrefs).not.toHaveBeenCalled();
    expect(auto()).not.toBeChecked();
    await userEvent.click(auto());
    await userEvent.click(screen.getByRole("button", { name: /yes, send automatically/i }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ auto_followup_enabled: true });
    expect(await screen.findByLabelText("Follow-up message")).toHaveValue("Hi {name}, default text");
    expect(auto()).toBeChecked();
  });

  it("turns off at once, with no confirmation", async () => {
    const api = settingsApi({ auto_followup_enabled: true });
    await open(api);
    await userEvent.click(auto());
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ auto_followup_enabled: false });
    await waitFor(() => expect(screen.queryByLabelText("Follow-up message")).not.toBeInTheDocument());
  });

  it("edits, saves and resets the message that gets sent", async () => {
    const api = settingsApi({ auto_followup_enabled: true });
    await open(api);
    const box = await screen.findByLabelText("Follow-up message");
    const save = screen.getByRole("button", { name: "Save message" });
    expect(save).toBeDisabled();
    await userEvent.clear(box);
    await userEvent.type(box, "Any news on {{subject}?"); // {{ types one literal brace
    await userEvent.click(save);
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ auto_followup_template: "Any news on {subject}?" });
    await userEvent.click(screen.getByRole("button", { name: /reset to default/i }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ auto_followup_template: "" });
    expect(screen.getByText(/\{name\}, \{subject\}, \{days\}, \{date\}/)).toBeInTheDocument();
  });

  it("shows the server's reason when the message is refused", async () => {
    const refuse = new ApiError(422, "Unknown placeholder {secret}. You can use {name}, {subject}, {days}, {date}.");
    const api = settingsApi({ auto_followup_enabled: true }, { updateNotificationPrefs: vi.fn().mockRejectedValue(refuse) });
    await open(api);
    await userEvent.type(await screen.findByLabelText("Follow-up message"), " more");
    await userEvent.click(screen.getByRole("button", { name: "Save message" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Unknown placeholder");
  });

  it("cannot be turned on without Gmail's send permission, and says how to fix it", async () => {
    await open(settingsApi({ can_send: false }));
    expect(auto()).toBeDisabled();
    expect(screen.getByRole("link", { name: /reconnect gmail/i })).toHaveAttribute("href", "http://api/auth/login");
  });

  it("is only offered while follow-up reminders are on", async () => {
    await open(settingsApi({ followups_enabled: false }));
    expect(screen.queryByRole("checkbox", { name: /send follow-ups automatically/i })).not.toBeInTheDocument();
  });
});

describe("follow-ups card with automatic follow-ups", () => {
  const day = 86400000;
  const F = (o) => ({
    id: 1, to_addr: "Ann Lee <ann@x.com>", subject: "Quote for Q4", message_id: "18c2f0aa11", thread_id: "t1",
    sent_at: new Date(Date.now() - 4 * day).toISOString(), due_at: new Date(Date.now() - day).toISOString(), due: true,
    snooze_count: 0, auto_state: "none", auto_scheduled: false, auto_sent_at: null, auto_note: null, ...o,
  });
  const fApi = (list) => ({ followups: vi.fn().mockResolvedValue(list), followupDone: vi.fn(), followupDismiss: vi.fn(), followupSnooze: vi.fn() });

  it("links each card to the original conversation in the right Gmail account", async () => {
    render(<FollowUps api={fApi([F()])} userEmail="me@example.com" />);
    const link = await screen.findByRole("link", { name: /open in gmail: quote for q4/i });
    expect(link).toHaveAttribute("href", "https://mail.google.com/mail/?authuser=me%40example.com#all/18c2f0aa11");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
  });

  it("shows a scheduled automatic follow-up and explains Done, Dismiss and Snooze", async () => {
    render(<FollowUps api={fApi([F({ due: false, due_at: new Date(Date.now() + 2 * day).toISOString(), auto_scheduled: true })])} />);
    expect(await screen.findByText("Automatic follow-up scheduled")).toBeInTheDocument();
    expect(screen.getByText(/Done or Dismiss cancels an automatic follow-up that has not been sent yet/)).toBeInTheDocument();
    expect(screen.getByText(/Snooze moves its send time/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /mark follow-up done/i })).toHaveAttribute("title", expect.stringMatching(/will not be sent/));
    expect(screen.queryByText(/write the follow-up yourself/i)).not.toBeInTheDocument();
  });

  it("keeps a sent follow-up visible as 'Follow-up sent · waiting for reply' with all three actions", async () => {
    render(<FollowUps api={fApi([F({ auto_state: "sent", auto_sent_at: new Date().toISOString() })])} />);
    expect(await screen.findByText(/Follow-up sent · waiting for reply/)).toBeInTheDocument();
    expect(screen.queryByText("Follow up now")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /mark follow-up done/i })).toBeInTheDocument();
    expect(screen.getByLabelText(/snooze follow-up/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /dismiss follow-up/i })).toBeInTheDocument();
    expect(screen.queryByText(/write the follow-up yourself/i)).not.toBeInTheDocument();
  });

  it("says when the automatic follow-up could not be sent, and why", async () => {
    render(<FollowUps api={fApi([F({ auto_state: "failed", auto_note: "Gmail refused to send (permission)." })])} />);
    expect(await screen.findByText(/Automatic follow-up not sent\. Gmail refused to send/)).toBeInTheDocument();
  });

  it("still tells people to write it themselves when automation is not involved", async () => {
    render(<FollowUps api={fApi([F()])} />);
    expect(await screen.findByText(/write the follow-up yourself/i)).toBeInTheDocument();
    expect(screen.queryByText(/cancels an automatic follow-up/)).not.toBeInTheDocument();
  });
});
