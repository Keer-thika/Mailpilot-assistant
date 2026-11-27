import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import EmailFeed from "./components/EmailFeed.jsx";
import { gmailUrl } from "./lib/gmail.js";

const email = (o = {}) => ({
  message_id: "1a2118b0d7888194", thread_id: "t1", sender: "Bob <bob@x.com>", subject: "Q3 report",
  received_at: "2026-11-20T10:00:00Z", category: "normal", intent: "request", confidence: 0.9,
  summary: "A summary.", key_points: [], needs_reply: false, reply_reason: null, reply_by: null,
  reply_handled: false, ...o,
});

const renderFeed = (emails, userEmail = "me@gmail.com") =>
  render(
    <EmailFeed emails={emails} userEmail={userEmail} filter="all" onFilter={() => {}} focusId={null}
      onSuggest={vi.fn()} onReplied={vi.fn()} loading={false} />
  );

describe("gmailUrl", () => {
  it("builds an All Mail link for the right account", () => {
    expect(gmailUrl("1a2118b0d7888194", "me@gmail.com")).toBe(
      "https://mail.google.com/mail/?authuser=me%40gmail.com#all/1a2118b0d7888194"
    );
  });

  it("falls back to the default account when the address is missing or malformed", () => {
    const fallback = "https://mail.google.com/mail/u/0/#all/abc123";
    expect(gmailUrl("abc123", undefined)).toBe(fallback);
    expect(gmailUrl("abc123", "")).toBe(fallback);
    expect(gmailUrl("abc123", "not an address")).toBe(fallback);
    expect(gmailUrl("abc123", 'x@y.com"><script>')).toBe(fallback);
  });

  it.each([
    ["path traversal", "../../evil"],
    ["fragment injection", "abc#all/other"],
    ["query injection", "abc?authuser=x"],
    ["javascript scheme", "javascript:alert(1)"],
    ["quote / html", 'abc"onmouseover="x'],
    ["whitespace", "abc def"],
    ["slash", "a/b"],
    ["unicode lookalike", "abc‮def"],
    ["empty", ""],
    ["too long", "a".repeat(65)],
    ["null", null],
    ["undefined", undefined],
    ["number", 12345],
    ["object", { toString: () => "abc" }],
  ])("refuses a hostile or malformed message id: %s", (_label, id) => {
    expect(gmailUrl(id, "me@gmail.com")).toBeNull();
  });

  it("only ever points at mail.google.com over https", () => {
    for (const id of ["a", "0123456789abcdef", "A".repeat(64)]) {
      const u = new URL(gmailUrl(id, "me@gmail.com"));
      expect(u.protocol).toBe("https:");
      expect(u.hostname).toBe("mail.google.com");
      expect(u.hash).toBe(`#all/${id}`);
    }
  });
});

describe("Open in Gmail link in the feed", () => {
  it("is shown on every email, not just ones needing a reply", () => {
    renderFeed([email()]);
    const link = screen.getByRole("link", { name: /open in gmail/i });
    expect(link).toHaveAttribute("href", "https://mail.google.com/mail/?authuser=me%40gmail.com#all/1a2118b0d7888194");
  });

  it("opens in a new tab and isolates the new page from the dashboard", () => {
    renderFeed([email()]);
    const link = screen.getByRole("link", { name: /open in gmail/i });
    expect(link).toHaveAttribute("target", "_blank");
    const rel = link.getAttribute("rel").split(/\s+/);
    expect(rel).toContain("noopener");
    expect(rel).toContain("noreferrer");
    expect(link).toHaveTextContent(/opens in a new tab/i); // announced to screen readers
  });

  it("sits next to the reply actions when a reply is needed", () => {
    renderFeed([email({ needs_reply: true })]);
    const card = within(screen.getByTestId("email-1a2118b0d7888194"));
    expect(card.getByRole("button", { name: /generate reply/i })).toBeInTheDocument();
    expect(card.getByRole("link", { name: /open in gmail/i })).toBeInTheDocument();
  });

  it("is not rendered at all for a malformed message id", () => {
    renderFeed([email({ message_id: "abc#all/evil" })]);
    expect(screen.queryByRole("link", { name: /open in gmail/i })).not.toBeInTheDocument();
  });

  it("does not put any email content in the link", () => {
    renderFeed([email({ subject: "SECRET-SUBJECT", summary: "SECRET-SUMMARY", sender: "Alice <alice@secret.example>" })]);
    const href = screen.getByRole("link", { name: /open in gmail/i }).getAttribute("href");
    expect(href).not.toMatch(/SECRET|alice|secret/i);
  });
});
