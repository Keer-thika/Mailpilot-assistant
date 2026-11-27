const scrollTo = (id) =>
  setTimeout(() => document.getElementById(id)?.scrollIntoView?.({ behavior: "smooth", block: "start" }), 50);

export default function StatCards({ stats, activeFilter, onFilter }) {
  const s = stats ?? {};
  const items = [
    { key: "all", label: "Emails analyzed", value: s.total_analyzed, tone: "neutral" },
    { key: "important", label: "Important", value: s.important, tone: "important" },
    { key: "urgent", label: "Urgent", value: s.urgent, tone: "urgent" },
    { key: "needs_reply", label: "Pending replies", value: s.pending_replies, tone: "reply" },
    {
      key: null,
      label: "Upcoming deadlines",
      value: s.upcoming_deadlines,
      tone: "deadline",
      note: s.overdue ? `${s.overdue} overdue` : "next 7 days",
      noteBad: !!s.overdue,
    },
  ];
  return (
    <div className="stats" id="section-stats">
      {items.map((it) => {
        const body = (
          <>
            <span className="stat-label">{it.label}</span>
            <span className="stat-value">{stats ? it.value : "–"}</span>
            {it.note && <span className={`stat-note ${it.noteBad ? "bad" : ""}`}>{it.note}</span>}
          </>
        );
        return it.key ? (
          <button
            key={it.label}
            className={`stat stat-${it.tone} ${activeFilter === it.key ? "active" : ""}`}
            onClick={() => {
              onFilter(it.key);
              scrollTo("section-summaries");
            }}
            aria-pressed={activeFilter === it.key}
          >
            {body}
          </button>
        ) : (
          <button
            key={it.label}
            className={`stat stat-${it.tone}`}
            onClick={() => scrollTo("section-deadlines")}
          >
            {body}
          </button>
        );
      })}
    </div>
  );
}
