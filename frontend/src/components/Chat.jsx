import { useEffect, useRef, useState } from "react";

const SUGGESTIONS = ["What needs my attention today?", "Which emails need a reply?", "What deadlines are coming up?"];

export default function Chat({ onAsk, emails, onOpenEmail }) {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const endRef = useRef(null);

  useEffect(() => {
    endRef.current?.scrollIntoView?.({ block: "end" });
  }, [messages, busy]);

  const subjectOf = (id) => emails.find((e) => e.message_id === id)?.subject ?? id;

  const send = async (text) => {
    const q = text.trim();
    if (!q || busy) return;
    setInput("");
    setBusy(true);
    setMessages((m) => [...m, { role: "user", text: q }]);
    try {
      const a = await onAsk(q);
      setMessages((m) => [...m, { role: "ai", text: a.answer, ids: a.message_ids }]);
    } catch (e) {
      setMessages((m) => [...m, { role: "error", text: e.message }]);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="chat">
      <div className="chat-log" aria-live="polite">
        {messages.length === 0 && (
          <div className="chat-empty">
            <p>Ask about your analysed emails.</p>
            {SUGGESTIONS.map((s) => (
              <button key={s} className="chip" onClick={() => send(s)}>
                {s}
              </button>
            ))}
          </div>
        )}
        {messages.map((m, i) => (
          <div key={i} className={`msg msg-${m.role}`}>
            <p>{m.text}</p>
            {m.ids?.length > 0 && (
              <p className="sources">
                {m.ids.map((id) => (
                  <button key={id} className="source" onClick={() => onOpenEmail(id)}>
                    {subjectOf(id)}
                  </button>
                ))}
              </p>
            )}
          </div>
        ))}
        {busy && <div className="msg msg-ai muted">Thinking…</div>}
        <div ref={endRef} />
      </div>
      <form
        className="chat-form"
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
      >
        <label className="sr-only" htmlFor="chat-input">
          Ask your inbox
        </label>
        <input
          id="chat-input"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask your inbox…"
          maxLength={500}
          disabled={busy}
        />
        <button className="btn btn-primary" disabled={busy || !input.trim()}>
          Send
        </button>
      </form>
    </div>
  );
}
