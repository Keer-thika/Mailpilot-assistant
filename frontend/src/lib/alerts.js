// Alert categories shown in the notification bell, and the user's saved preferences.
export const ALERTS = [
  { key: "urgent", label: "Urgent mails", stat: "urgent", singular: "urgent mail", plural: "urgent mails", filter: "urgent" },
  { key: "important", label: "Important mails", stat: "important", singular: "important mail", plural: "important mails", filter: "important" },
  { key: "replies", label: "Pending replies", stat: "pending_replies", singular: "pending reply", plural: "pending replies", filter: "needs_reply" },
  { key: "deadlines", label: "Upcoming deadlines", stat: "upcoming_deadlines", singular: "upcoming deadline", plural: "upcoming deadlines", filter: null },
];

const PREFS_KEY = "mailpilot.alertPrefs";
const DEFAULT_PREFS = { urgent: true, important: true, replies: true, deadlines: true, system: true };

export function loadPrefs(storage = globalThis.localStorage) {
  try {
    return { ...DEFAULT_PREFS, ...JSON.parse(storage?.getItem(PREFS_KEY) ?? "{}") };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

export function savePrefs(prefs, storage = globalThis.localStorage) {
  try {
    storage?.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch {
    /* storage unavailable (private mode): preferences just last for this session */
  }
}

// Counts for each enabled alert category, plus their total (the number on the badge).
export function alertCounts(stats, prefs) {
  const rows = ALERTS.map((a) => ({ ...a, count: stats?.[a.stat] ?? 0, enabled: !!prefs[a.key] }));
  const total = rows.reduce((n, r) => n + (r.enabled ? r.count : 0), 0);
  return { rows, total };
}

// Categories whose count went up since `prev`, as human text: "2 new urgent mails".
export function increases(prevRows, rows) {
  if (!prevRows) return [];
  const before = Object.fromEntries(prevRows.map((r) => [r.key, r.count]));
  return rows
    .filter((r) => r.enabled && r.count > (before[r.key] ?? 0))
    .map((r) => {
      const d = r.count - (before[r.key] ?? 0);
      return `${d} new ${d === 1 ? r.singular : r.plural}`;
    });
}
