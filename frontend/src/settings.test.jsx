import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import App from "./App.jsx";
import { ApiError } from "./api/client.js";

const MEMBERS = [
  { email: "boss@acme.com", role: "admin", status: "active", invited_by: null, created_at: "2026-11-01T00:00:00Z", last_login_at: "2026-11-20T00:00:00Z", is_you: true },
  { email: "amy@gmail.com", role: "member", status: "active", invited_by: "boss@acme.com", created_at: "2026-11-02T00:00:00Z", last_login_at: "2026-11-21T00:00:00Z", is_you: false },
  { email: "ben@gmail.com", role: "member", status: "deactivated", invited_by: "boss@acme.com", created_at: "2026-11-03T00:00:00Z", last_login_at: null, is_you: false },
];

function makeApi({ role = "member", theme = "system", ...over } = {}) {
  return {
    loginUrl: "http://api/auth/login",
    status: vi.fn().mockResolvedValue({ authenticated: true, email: "me@example.com", role, theme }),
    logout: vi.fn().mockResolvedValue({ ok: true }),
    stats: vi.fn().mockResolvedValue({ total_analyzed: 0, important: 0, urgent: 0, pending_replies: 0, upcoming_deadlines: 0, overdue: 0, by_category: {} }),
    emails: vi.fn().mockResolvedValue([]),
    tasks: vi.fn().mockResolvedValue([]),
    drafts: vi.fn().mockResolvedValue([]),
    followups: vi.fn().mockResolvedValue([]),
    notificationPrefs: vi.fn().mockResolvedValue({ critical_enabled: true, reminders_enabled: true, summary_enabled: false, followups_enabled: true, summary_time: "08:00", meeting_lead_minutes: [15], quiet_enabled: false, quiet_start: "22:00", quiet_end: "07:00", critical_breaks_quiet: false, followup_days: 3, show_details: false, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone }),
    updateNotificationPrefs: vi.fn().mockImplementation(async (p) => p),
    pushConfig: vi.fn().mockResolvedValue({ enabled: false, public_key: null }),
    pushDevices: vi.fn().mockResolvedValue([]),
    notificationEvents: vi.fn().mockResolvedValue([]),
    notifications: vi.fn().mockResolvedValue([]),
    monitorStatus: vi.fn().mockResolvedValue(null),
    settings: vi.fn().mockResolvedValue({ email: "me@example.com", role, theme, gmail_connected: true, can_send: false }),
    updateSettings: vi.fn().mockImplementation(async (t) => ({ theme: t })),
    prompts: vi.fn().mockResolvedValue([]),
    style: vi.fn().mockResolvedValue({ enabled: false, status: "none", profile: null, user_edited: false, sample_count: 0, analyzed_at: null, last_error: null }),
    members: vi.fn().mockResolvedValue(MEMBERS),
    inviteMember: vi.fn().mockImplementation(async (email, role) => ({ email, role, status: "invited" })),
    deactivateMember: vi.fn().mockResolvedValue({}),
    reactivateMember: vi.fn().mockResolvedValue({}),
    removeMember: vi.fn().mockResolvedValue({ ok: true }),
    ...over,
  };
}

async function openSettings(api) {
  render(<App api={api} />);
  await userEvent.click(await screen.findByRole("button", { name: /Settings/ }));
  return screen.findByRole("heading", { name: "Settings" });
}

beforeEach(() => {
  delete document.documentElement.dataset.theme;
  window.history.replaceState({}, "", "/");
  localStorage.clear();
});

describe("personal settings", () => {
  it("shows email, Gmail connection and sign out; no admin section for members", async () => {
    const api = makeApi();
    await openSettings(api);
    expect(screen.getByText("me@example.com", { selector: "dd" })).toBeInTheDocument();
    expect(await screen.findByText(/Connected \(read-only\)/)).toBeInTheDocument();
    expect(screen.queryByText("Admin settings")).not.toBeInTheDocument();
    expect(api.members).not.toHaveBeenCalled(); // members never even ask for the admin list
    await userEvent.click(within(screen.getByRole("main")).getByRole("button", { name: "Sign out" }));
    expect(api.logout).toHaveBeenCalled();
  });

  it("applies the saved theme on load and saves a new choice to the server", async () => {
    const api = makeApi({ theme: "dark" });
    await openSettings(api);
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(screen.getByLabelText(/Dark/)).toBeChecked();
    await userEvent.click(screen.getByLabelText(/Light/));
    expect(api.updateSettings).toHaveBeenCalledWith("light");
    expect(document.documentElement.dataset.theme).toBe("light");
    await userEvent.click(screen.getByLabelText(/System/));
    expect(api.updateSettings).toHaveBeenLastCalledWith("system");
    expect(document.documentElement.dataset.theme).toBeUndefined(); // System = follow the OS
  });

  it("rolls the theme back and says so when saving fails", async () => {
    const api = makeApi({ theme: "light", updateSettings: vi.fn().mockRejectedValue(new ApiError(500, "boom")) });
    await openSettings(api);
    await userEvent.click(screen.getByLabelText(/Dark/));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not save your theme");
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(screen.getByLabelText(/Light/)).toBeChecked();
  });
});

describe("settings load failure", () => {
  it("shows one banner with Retry instead of stacked errors, then recovers", async () => {
    const settings = vi
      .fn()
      .mockRejectedValueOnce(new ApiError(0, "Cannot reach the server. Is the backend running?"))
      .mockResolvedValue({ email: "me@example.com", role: "member", theme: "system", gmail_connected: true, can_send: true });
    const api = makeApi({ settings });
    await openSettings(api);
    expect(await screen.findByRole("alert")).toHaveTextContent("Cannot reach the server");
    expect(screen.getAllByRole("alert")).toHaveLength(1);
    expect(screen.queryByText("Loading…")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(await screen.findByText(/Gmail: Connected/)).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("admin settings", () => {
  it("lists members with role and status, and flags you", async () => {
    await openSettings(makeApi({ role: "admin" }));
    const list = await screen.findByRole("list", { name: "Members" });
    const rows = within(list).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByText("You")).toBeInTheDocument();
    expect(within(rows[0]).queryByRole("button")).not.toBeInTheDocument(); // cannot act on yourself
    expect(within(rows[1]).getByRole("button", { name: "Deactivate" })).toBeInTheDocument();
    expect(within(rows[2]).getByText("Deactivated")).toBeInTheDocument();
    expect(within(rows[2]).getByRole("button", { name: "Reactivate" })).toBeInTheDocument();
  });

  it("validates then invites with the chosen role", async () => {
    const api = makeApi({ role: "admin" });
    await openSettings(api);
    await userEvent.click(await screen.findByRole("button", { name: "Invite" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("valid Google account email");
    expect(api.inviteMember).not.toHaveBeenCalled();
    await userEvent.type(screen.getByLabelText("Google account email"), "new@gmail.com");
    await userEvent.selectOptions(screen.getByLabelText("Role"), "admin");
    await userEvent.click(screen.getByRole("button", { name: "Invite" }));
    expect(api.inviteMember).toHaveBeenCalledWith("new@gmail.com", "admin");
    expect(await screen.findByText(/Invited new@gmail\.com as an admin/)).toBeInTheDocument();
  });

  it("shows the server's reason when an invite is refused", async () => {
    const api = makeApi({ role: "admin", inviteMember: vi.fn().mockRejectedValue(new ApiError(409, "amy@gmail.com is already a member.")) });
    await openSettings(api);
    await userEvent.type(await screen.findByLabelText("Google account email"), "amy@gmail.com");
    await userEvent.click(screen.getByRole("button", { name: "Invite" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("already a member");
  });

  it("changes a member's role from the list (not your own)", async () => {
    const api = makeApi({ role: "admin", changeMemberRole: vi.fn().mockResolvedValue({}) });
    await openSettings(api);
    const amy = (await screen.findByText("amy@gmail.com")).closest("li");
    await userEvent.selectOptions(within(amy).getByLabelText("Role for amy@gmail.com"), "admin");
    await waitFor(() => expect(api.changeMemberRole).toHaveBeenCalledWith("amy@gmail.com", "admin"));
    expect(await screen.findByText("amy@gmail.com is now an admin.")).toBeInTheDocument();
    const you = screen.getByText("boss@acme.com").closest("li");
    expect(within(you).queryByRole("combobox")).not.toBeInTheDocument();
  });

  it("deactivates and reactivates", async () => {
    const api = makeApi({ role: "admin" });
    await openSettings(api);
    await userEvent.click(await screen.findByRole("button", { name: "Deactivate" }));
    await waitFor(() => expect(api.deactivateMember).toHaveBeenCalledWith("amy@gmail.com"));
    await userEvent.click(screen.getByRole("button", { name: "Reactivate" }));
    await waitFor(() => expect(api.reactivateMember).toHaveBeenCalledWith("ben@gmail.com"));
  });

  it("requires explicit confirmation before removing, and cancel does nothing", async () => {
    const api = makeApi({ role: "admin" });
    await openSettings(api);
    const amy = (await screen.findByText("amy@gmail.com")).closest("li");
    await userEvent.click(within(amy).getByRole("button", { name: "Remove" }));
    expect(api.removeMember).not.toHaveBeenCalled();
    const dialog = within(amy).getByRole("alertdialog");
    expect(dialog).toHaveTextContent("deletes their Mailpilot data");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(api.removeMember).not.toHaveBeenCalled();
    await userEvent.click(within(amy).getByRole("button", { name: "Remove" }));
    await userEvent.click(within(amy).getByRole("button", { name: "Yes, remove" }));
    await waitFor(() => expect(api.removeMember).toHaveBeenCalledWith("amy@gmail.com"));
  });

  it("returns to sign-in if the admin session has ended", async () => {
    const api = makeApi({ role: "admin", members: vi.fn().mockRejectedValue(new ApiError(401, "Not authenticated")) });
    render(<App api={api} />);
    await userEvent.click(await screen.findByRole("button", { name: /Settings/ }));
    expect(await screen.findByRole("link", { name: "Connect Gmail" })).toBeInTheDocument();
  });
});

describe("sign-in refusal", () => {
  it("tells an uninvited account to ask the admin, then cleans the URL", async () => {
    window.history.replaceState({}, "", "/?auth_error=not_invited");
    const api = makeApi({ status: vi.fn().mockResolvedValue({ authenticated: false, email: null }) });
    render(<App api={api} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Ask your Mailpilot admin for access");
    expect(window.location.search).toBe("");
  });
});
