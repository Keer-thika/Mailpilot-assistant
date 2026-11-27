// All communication with the FastAPI backend. No secrets live in the frontend:
// authentication is an HTTP-only session cookie set by the backend.
const BASE = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function request(path, { method = "GET", body } = {}) {
  let res;
  try {
    res = await fetch(BASE + path, {
      method,
      credentials: "include",
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(0, "Cannot reach the server. Is the backend running?");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      if (typeof j.detail === "string") detail = j.detail;
      else if (j.detail) detail = "Invalid request";
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(res.status, detail);
  }
  return res.json();
}

const qs = (params) => {
  const s = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => v != null && v !== "" && s.set(k, v));
  const out = s.toString();
  return out ? `?${out}` : "";
};

export const api = {
  loginUrl: `${BASE}/auth/login`,
  status: () => request("/auth/status"),
  logout: () => request("/auth/logout", { method: "POST" }),
  stats: () => request("/dashboard/stats"),
  emails: (category) => request(`/dashboard/emails${qs({ category, limit: 100 })}`),
  tasks: () => request("/tasks?status=open"),
  setTaskStatus: (id, status) => request(`/tasks/${id}`, { method: "PATCH", body: { status } }),
  markReplied: (messageId) =>
    request(`/replies/${encodeURIComponent(messageId)}/handled`, { method: "POST" }),
  sync: (n = 5) => request(`/emails/sync${qs({ max_results: n })}`, { method: "POST" }),
  suggestReply: (messageId, instructions) =>
    request(`/emails/${encodeURIComponent(messageId)}/draft${qs({ instructions })}`, { method: "POST" }),
  completeAnalysis: (messageId) =>
    request(`/emails/${encodeURIComponent(messageId)}/complete`, { method: "POST" }),
  drafts: () => request("/drafts?status=pending_approval"),
  decideDraft: (id, decision, body) =>
    request(`/drafts/${id}/decision`, { method: "POST", body: { decision, ...(body ? { body } : {}) } }),
  monitorStatus: () => request("/monitor/status"),
  runMonitor: () => request("/monitor/run", { method: "POST" }),
  notifications: () => request("/notifications"),
  dismissNotification: (id) => request(`/notifications/${id}/read`, { method: "POST" }),
  settings: () => request("/settings"),
  updateSettings: (theme) => request("/settings", { method: "PATCH", body: { theme } }),
  members: () => request("/admin/members"),
  inviteMember: (email, role) => request("/admin/members", { method: "POST", body: { email, role } }),
  changeMemberRole: (email, role) => request(`/admin/members/${encodeURIComponent(email)}/role`, { method: "PATCH", body: { role } }),
  deactivateMember: (email) => request(`/admin/members/${encodeURIComponent(email)}/deactivate`, { method: "POST" }),
  reactivateMember: (email) => request(`/admin/members/${encodeURIComponent(email)}/reactivate`, { method: "POST" }),
  removeMember: (email) => request(`/admin/members/${encodeURIComponent(email)}`, { method: "DELETE" }),
  // Reply editor: nothing is saved to Gmail or sent until the user clicks Save draft / Send.
  replyDrafts: (messageId) => request(`/reply-drafts${qs({ message_id: messageId })}`),
  generateReply: (body) => request("/reply-drafts/generate", { method: "POST", body }),
  editReplyDraft: (id, body) => request(`/reply-drafts/${id}`, { method: "PATCH", body }),
  saveReplyToGmail: (id) => request(`/reply-drafts/${id}/save-to-gmail`, { method: "POST" }),
  sendReply: (id, expectedTo) =>
    request(`/reply-drafts/${id}/send`, { method: "POST", body: { confirm: true, expected_to: expectedTo } }),
  discardReplyDraft: (id) => request(`/reply-drafts/${id}`, { method: "DELETE" }),
  // Prompt management and personal writing style
  prompts: () => request("/prompts"),
  createPrompt: (body) => request("/prompts", { method: "POST", body }),
  updatePrompt: (id, body) => request(`/prompts/${id}`, { method: "PATCH", body }),
  deletePrompt: (id) => request(`/prompts/${id}`, { method: "DELETE" }),
  style: () => request("/style"),
  updateStyle: (body) => request("/style", { method: "PATCH", body }),
  analyzeStyle: () => request("/style/analyze", { method: "POST" }),
  resetStyle: () => request("/style", { method: "DELETE" }),
  // Notifications: preferences, this device, history and follow-ups
  notificationPrefs: () => request("/notification-prefs"),
  updateNotificationPrefs: (body) => request("/notification-prefs", { method: "PATCH", body }),
  pushConfig: () => request("/push/config"),
  pushSubscribe: (body) => request("/push/subscribe", { method: "POST", body }),
  pushUnsubscribe: (endpoint) => request("/push/unsubscribe", { method: "POST", body: { endpoint } }),
  pushDevices: () => request("/push/devices"),
  pushTest: () => request("/push/test", { method: "POST" }),
  notificationEvents: () => request("/notification-events?limit=10"),
  weeklyPreview: () => request("/weekly-summary/preview"),
  weeklySendNow: () => request("/weekly-summary/send-now", { method: "POST" }),
  followups: () => request("/followups"),
  followupDone: (id) => request(`/followups/${id}/done`, { method: "POST" }),
  followupDismiss: (id) => request(`/followups/${id}/dismiss`, { method: "POST" }),
  followupSnooze: (id, days) => request(`/followups/${id}/snooze`, { method: "POST", body: { days } }),
  chat: (question) => request("/chat", { method: "POST", body: { question } }),
};
