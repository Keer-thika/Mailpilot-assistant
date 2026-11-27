export const CATEGORY_LABEL = {
  urgent: "Urgent",
  important: "Important",
  normal: "Normal",
  promotional: "Promo",
  spam: "Spam",
};

export function Badge({ category }) {
  return <span className={`badge badge-${category}`}>{CATEGORY_LABEL[category] ?? category}</span>;
}

export function ErrorNote({ error }) {
  if (!error) return null;
  return (
    <p role="alert" className="error-note">
      {error}
    </p>
  );
}

export function Card({ title, right, children, className = "", id }) {
  return (
    <section id={id} className={`card ${className}`}>
      {(title || right) && (
        <header className="card-head">
          <h2>{title}</h2>
          {right}
        </header>
      )}
      {children}
    </section>
  );
}

export const fmtDate = (iso) =>
  iso ? new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "";

// "Name <addr@x.com>" -> "Name"
export const senderName = (s) => (s || "").replace(/<.*>/, "").replace(/"/g, "").trim() || s;

// "3 min ago" style label for a past ISO timestamp
export function ago(iso, now = Date.now()) {
  if (!iso) return "never";
  const t = new Date(iso.endsWith("Z") || /[+-]\d\d:\d\d$/.test(iso) ? iso : iso + "Z").getTime();
  const m = Math.max(0, Math.round((now - t) / 60000));
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  return h < 48 ? `${h} h ago` : `${Math.round(h / 24)} days ago`;
}
