// Builds a link that opens one message in the Gmail web app. No email content is involved:
// only the message ID the backend already stores, plus the signed-in account address.

// Gmail API message IDs are short hex strings. Anything else is refused rather than escaped,
// so a malformed value can never end up inside a URL.
const ID_RE = /^[A-Za-z0-9]{1,64}$/;
const EMAIL_RE = /^[^\s@<>"'\\/#?]+@[^\s@<>"'\\/#?]+$/;

export function gmailUrl(messageId, accountEmail) {
  if (typeof messageId !== "string" || !ID_RE.test(messageId)) return null;
  // authuser selects the right account when the browser is signed in to several.
  const base = EMAIL_RE.test(accountEmail ?? "")
    ? `https://mail.google.com/mail/?authuser=${encodeURIComponent(accountEmail)}`
    : "https://mail.google.com/mail/u/0/";
  return `${base}#all/${messageId}`; // "all" = All Mail, so it works whatever the message's label
}
