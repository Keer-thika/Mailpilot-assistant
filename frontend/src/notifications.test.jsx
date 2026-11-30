import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import FollowUps from "./components/FollowUps.jsx";
import NotificationSettings from "./components/NotificationSettings.jsx";
import { ApiError } from "./api/client.js";
import * as push from "./lib/push.js";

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
  followup_days: 3, show_details: false, timezone: TZ,
  weekly_email_enabled: false, weekly_day: 0, weekly_time: "08:00", can_send: true,
  auto_followup_enabled: false, auto_followup_template: "Hi {name}, default text", auto_followup_default_template: "Hi {name}, default text",
};

function settingsApi(over = {}) {
  return {
    notificationPrefs: vi.fn().mockResolvedValue({ ...PREFS }),
    updateNotificationPrefs: vi.fn().mockImplementation(async (patch) => ({ ...PREFS, ...patch })),
    pushConfig: vi.fn().mockResolvedValue({ enabled: true, public_key: "KEY" }),
    pushDevices: vi.fn().mockResolvedValue([]),
    pushTest: vi.fn().mockResolvedValue({ sent: 1, failed: 0 }),
    notificationEvents: vi.fn().mockResolvedValue([]),
    weeklyPreview: vi.fn().mockResolvedValue({ subject: "Mailpilot weekly summary · week of 30 Nov", text: "OVERDUE - Pay invoice (was due 20 Nov)", counts: {} }),
    weeklySendNow: vi.fn().mockResolvedValue({ ok: true, sent_to: "me@example.com", subject: "x" }),
    loginUrl: "http://api/auth/login",
    ...over,
  };
}

async function open(api) {
  render(<NotificationSettings api={api} />);
  await screen.findByText("What to notify me about");
}

beforeEach(() => {
  vi.clearAllMocks();
  push.pushSupported.mockReturnValue(true);
  push.isIOS.mockReturnValue(false);
  push.currentSubscription.mockResolvedValue(null);
});

describe("notification preferences", () => {
  it("shows the three layers and saves each switch on its own", async () => {
    const api = settingsApi();
    await open(api);
    await userEvent.click(screen.getByRole("checkbox", { name: /critical alerts/i }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ critical_enabled: false });
    await userEvent.click(screen.getByRole("checkbox", { name: /smart reminders/i }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ reminders_enabled: false });
    await userEvent.click(screen.getByRole("checkbox", { name: /daily summary/i }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ summary_enabled: true });
    expect(await screen.findByText(/apply on all your devices/i)).toBeInTheDocument();
  });

  it("lets the user pick the summary time, only once the summary is on", async () => {
    const api = settingsApi();
    await open(api);
    expect(screen.queryByLabelText(/send my summary at/i)).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /daily summary/i }));
    const time = await screen.findByLabelText(/send my summary at/i);
    expect(time).toHaveValue("08:00");
    fireEvent.change(time, { target: { value: "07:30" } });
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ summary_time: "07:30" });
  });

  it("toggles meeting reminder intervals", async () => {
    const api = settingsApi();
    await open(api);
    const group = within(screen.getByRole("group", { name: /meeting reminder times/i }));
    expect(group.getByRole("button", { name: "15 min" })).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(group.getByRole("button", { name: "1 hour" }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ meeting_lead_minutes: [15, 60] });
    await userEvent.click(group.getByRole("button", { name: "15 min" }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ meeting_lead_minutes: [60] });
  });

  it("disables meeting reminders when smart reminders are off", async () => {
    const api = settingsApi({ notificationPrefs: vi.fn().mockResolvedValue({ ...PREFS, reminders_enabled: false }) });
    await open(api);
    expect(screen.getByRole("button", { name: "1 hour" })).toBeDisabled();
  });

  it("configures quiet hours and lets critical alerts through", async () => {
    const api = settingsApi();
    await open(api);
    expect(screen.queryByLabelText("From")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("checkbox", { name: /pause notifications during quiet hours/i }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ quiet_enabled: true });
    expect(await screen.findByLabelText("From")).toHaveValue("22:00");
    expect(screen.getByLabelText("Until")).toHaveValue("07:00");
    await userEvent.click(screen.getByRole("checkbox", { name: /let critical alerts through/i }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ critical_breaks_quiet: true });
  });

  it("controls follow-up reminders and the waiting period", async () => {
    const api = settingsApi();
    await open(api);
    await userEvent.selectOptions(screen.getByLabelText("Follow-up wait"), "5");
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ followup_days: 5 });
    await userEvent.click(screen.getByRole("checkbox", { name: /follow-up reminders/i }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ followups_enabled: false });
    expect(screen.queryByLabelText("Follow-up wait")).not.toBeInTheDocument();
  });

  it("keeps details private by default and explains it", async () => {
    const api = settingsApi();
    await open(api);
    const box = screen.getByRole("checkbox", { name: /show sender and subject/i });
    expect(box).not.toBeChecked();
    expect(screen.getByText(/never show email text on your lock screen/i)).toBeInTheDocument();
    await userEvent.click(box);
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ show_details: true });
  });

  it("rolls a switch back and shows why when saving fails", async () => {
    const api = settingsApi({ updateNotificationPrefs: vi.fn().mockRejectedValue(new ApiError(500, "Server error")) });
    await open(api);
    await userEvent.click(screen.getByRole("checkbox", { name: /critical alerts/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Server error");
    expect(screen.getByRole("checkbox", { name: /critical alerts/i })).toBeChecked();
  });

  it("keeps the user's time zone up to date for quiet hours and the summary", async () => {
    const api = settingsApi({ notificationPrefs: vi.fn().mockResolvedValue({ ...PREFS, timezone: "UTC-elsewhere" }) });
    await open(api);
    await waitFor(() => expect(api.updateNotificationPrefs).toHaveBeenCalledWith({ timezone: TZ }));
  });
});

describe("weekly summary email", () => {
  it("is off by default and explains that it only ever goes to the user", async () => {
    const api = settingsApi();
    await open(api);
    const box = screen.getByRole("checkbox", { name: /email me a weekly summary/i });
    expect(box).not.toBeChecked();
    expect(screen.getByText(/ONE email from your own Gmail to you, and only you/)).toBeInTheDocument();
    expect(screen.getByText(/Nothing is ever sent to anyone else/)).toBeInTheDocument();
    expect(screen.queryByLabelText("Weekly summary day")).not.toBeInTheDocument();
  });

  it("turns on, then lets the user choose the day and time", async () => {
    let saved = { ...PREFS };
    const api = settingsApi({ updateNotificationPrefs: vi.fn().mockImplementation(async (patch) => (saved = { ...saved, ...patch })) });
    await open(api);
    await userEvent.click(screen.getByRole("checkbox", { name: /email me a weekly summary/i }));
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ weekly_email_enabled: true });
    const day = await screen.findByLabelText("Weekly summary day");
    expect(day).toHaveValue("0");
    await userEvent.selectOptions(day, "Friday");
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ weekly_day: 4 });
    fireEvent.change(screen.getByLabelText("Weekly summary time"), { target: { value: "17:30" } });
    expect(api.updateNotificationPrefs).toHaveBeenLastCalledWith({ weekly_time: "17:30" });
  });

  it("previews the email without sending anything", async () => {
    const api = settingsApi();
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Preview" }));
    expect(await screen.findByText(/Pay invoice \(was due 20 Nov\)/)).toBeInTheDocument();
    expect(api.weeklySendNow).not.toHaveBeenCalled();
  });

  it("sends one now on request and says where it went", async () => {
    const api = settingsApi();
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Send me one now" }));
    expect(api.weeklySendNow).toHaveBeenCalledTimes(1);
    expect(await screen.findByText(/Sent to me@example.com\. Check your inbox/)).toBeInTheDocument();
  });

  it("shows the server's reason when it can't send (for example too soon)", async () => {
    const api = settingsApi({ weeklySendNow: vi.fn().mockRejectedValue(new ApiError(429, "A summary was just sent. Wait a few minutes before asking for another.")) });
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Send me one now" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wait a few minutes");
  });

  it("asks the user to grant the Gmail permission first, and blocks sending until then", async () => {
    const api = settingsApi({ notificationPrefs: vi.fn().mockResolvedValue({ ...PREFS, can_send: false }) });
    await open(api);
    expect(screen.getByText(/Sending needs Gmail permission/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /sign in again/i })).toHaveAttribute("href", "http://api/auth/login");
    expect(screen.getByRole("button", { name: "Send me one now" })).toBeDisabled();
  });

  it("rolls the switch back when saving fails", async () => {
    const api = settingsApi({ updateNotificationPrefs: vi.fn().mockRejectedValue(new ApiError(500, "Server error")) });
    await open(api);
    await userEvent.click(screen.getByRole("checkbox", { name: /email me a weekly summary/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Server error");
    expect(screen.getByRole("checkbox", { name: /email me a weekly summary/i })).not.toBeChecked();
  });
});

describe("this device", () => {
  it("turns notifications on, then offers a test and turn-off", async () => {
    const api = settingsApi();
    push.enablePush.mockImplementation(async () => {
      push.currentSubscription.mockResolvedValue({ endpoint: "https://x" });
    });
    await open(api);
    await userEvent.click(screen.getByRole("button", { name: "Turn on notifications" }));
    expect(push.enablePush).toHaveBeenCalledWith(api);
    expect((await screen.findAllByText(/notifications are on for this device/i)).length).toBeGreaterThan(0);
    await userEvent.click(screen.getByRole("button", { name: "Send a test" }));
    expect(api.pushTest).toHaveBeenCalled();
    expect(await screen.findByText(/test sent/i)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /turn off on this device/i }));
    expect(push.disablePush).toHaveBeenCalledWith(api);
  });

  it("shows the reason when permission is refused", async () => {
    push.enablePush.mockRejectedValue(new Error("Notifications are blocked. Allow them in your browser."));
    await open(settingsApi());
    await userEvent.click(screen.getByRole("button", { name: "Turn on notifications" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("blocked");
  });

  it("says plainly when the server has no push keys, and still shows the preferences", async () => {
    await open(settingsApi({ pushConfig: vi.fn().mockResolvedValue({ enabled: false, public_key: null }) }));
    expect(screen.getByText(/not set up on the server yet/i)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Turn on notifications" })).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /critical alerts/i })).toBeInTheDocument();
  });

  it("guides iPhone users to add the app to the Home Screen", async () => {
    push.pushSupported.mockReturnValue(false);
    push.isIOS.mockReturnValue(true);
    await open(settingsApi());
    expect(screen.getByText(/Share → Add to Home Screen/)).toBeInTheDocument();
  });

  it("lists recent notifications with their delivery status", async () => {
    const api = settingsApi({
      notificationEvents: vi.fn().mockResolvedValue([
        { id: 1, layer: "critical", kind: "urgent_email", title: "Urgent email", body: "A new urgent email needs your attention.", status: "sent", created_at: new Date().toISOString(), sent_at: null },
      ]),
    });
    await open(api);
    await userEvent.click(screen.getByText("Recent notifications"));
    expect(screen.getByText("Urgent email")).toBeInTheDocument();
    expect(screen.getByText(/Sent ·/)).toBeInTheDocument();
  });
});

describe("browser push helper", () => {
  const real = vi.importActual("./lib/push.js");

  it("decodes the server's VAPID key to bytes", async () => {
    const { keyToBytes } = await real;
    expect(Array.from(keyToBytes("AQID"))).toEqual([1, 2, 3]);
    expect(Array.from(keyToBytes("-_8"))).toEqual([251, 255]); // base64url characters, no padding
  });

  it("enablePush subscribes this browser and registers it with the server", async () => {
    const { enablePush } = await real;
    const sub = { toJSON: () => ({ endpoint: "https://push.example/abc", keys: { p256dh: "pp", auth: "aa" } }) };
    const subscribe = vi.fn().mockResolvedValue(sub);
    const reg = { pushManager: { getSubscription: vi.fn().mockResolvedValue(null), subscribe } };
    vi.stubGlobal("Notification", { requestPermission: vi.fn().mockResolvedValue("granted") });
    Object.defineProperty(window, "PushManager", { value: function () {}, configurable: true });
    Object.defineProperty(navigator, "serviceWorker", {
      value: { getRegistration: vi.fn().mockResolvedValue(reg), ready: Promise.resolve(reg), register: vi.fn() },
      configurable: true,
    });
    const api = { pushConfig: vi.fn().mockResolvedValue({ enabled: true, public_key: "AQID" }), pushSubscribe: vi.fn().mockResolvedValue({}) };
    await enablePush(api);
    expect(subscribe).toHaveBeenCalledWith(expect.objectContaining({ userVisibleOnly: true }));
    expect(api.pushSubscribe).toHaveBeenCalledWith({ endpoint: "https://push.example/abc", keys: { p256dh: "pp", auth: "aa" } });
  });

  it("enablePush stops cleanly when the user denies permission", async () => {
    const { enablePush } = await real;
    vi.stubGlobal("Notification", { requestPermission: vi.fn().mockResolvedValue("denied") });
    const api = { pushConfig: vi.fn().mockResolvedValue({ enabled: true, public_key: "AQID" }), pushSubscribe: vi.fn() };
    await expect(enablePush(api)).rejects.toThrow(/blocked/i);
    expect(api.pushSubscribe).not.toHaveBeenCalled();
  });
});

describe("follow-ups card", () => {
  const day = 86400000;
  const F = (o) => ({ id: 1, to_addr: "Ann Lee <ann@x.com>", subject: "Quote for Q4", sent_at: new Date(Date.now() - 4 * day).toISOString(), due_at: new Date(Date.now() - day).toISOString(), due: true, snooze_count: 0, ...o });
  const fApi = (list = [F()]) => ({
    followups: vi.fn().mockResolvedValueOnce(list).mockResolvedValue([]),
    followupDone: vi.fn().mockResolvedValue({}),
    followupDismiss: vi.fn().mockResolvedValue({}),
    followupSnooze: vi.fn().mockResolvedValue({}),
  });

  it("lists sent emails waiting for an answer and says Mailpilot will not send anything", async () => {
    render(<FollowUps api={fApi()} />);
    expect(await screen.findByText("Quote for Q4")).toBeInTheDocument();
    expect(screen.getByText(/To Ann Lee · sent 4 days ago/)).toBeInTheDocument();
    expect(screen.getByText("Follow up now")).toBeInTheDocument();
    expect(screen.getByText(/write the follow-up yourself/i)).toBeInTheDocument();
  });

  it("shows when a follow-up is not due yet", async () => {
    render(<FollowUps api={fApi([F({ due: false, due_at: new Date(Date.now() + 2 * day).toISOString() })])} />);
    expect(await screen.findByText(/Due in \d days?|Due tomorrow/)).toBeInTheDocument();
  });

  it("marks done, snoozes and dismisses", async () => {
    const api = fApi();
    api.followups = vi.fn().mockResolvedValue([F()]);
    render(<FollowUps api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /mark follow-up done/i }));
    expect(api.followupDone).toHaveBeenCalledWith(1);
    await userEvent.selectOptions(await screen.findByLabelText(/snooze follow-up/i), "3");
    expect(api.followupSnooze).toHaveBeenCalledWith(1, 3);
    await userEvent.click(await screen.findByRole("button", { name: /dismiss follow-up/i }));
    expect(api.followupDismiss).toHaveBeenCalledWith(1);
  });

  it("is empty and calm when nothing is waiting", async () => {
    render(<FollowUps api={{ followups: vi.fn().mockResolvedValue([]) }} />);
    expect(await screen.findByText(/no sent emails are waiting/i)).toBeInTheDocument();
  });

  it("shows the server's error", async () => {
    render(<FollowUps api={{ followups: vi.fn().mockRejectedValue(new ApiError(500, "Server error")) }} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Server error");
  });
});
