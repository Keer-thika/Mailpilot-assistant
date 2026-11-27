// Turns raw backend/Gemini error text into one short sentence a person can act on.
export function shortReason(raw) {
  const m = String(raw ?? "");
  if (!m) return "";
  if (/429|quota|rate.?limit|resource.?exhausted/i.test(m)) return "Gemini quota exceeded (free-tier limit), try again later";
  if (/503|high demand|overloaded|unavailable/i.test(m)) return "Gemini is overloaded right now";
  if (/timed? ?out|timeout|connecterror|connection/i.test(m)) return "the Gemini request timed out";
  if (/model/i.test(m) && /404|no longer available|not found/i.test(m)) return "the configured Gemini model is not available";
  if (/api key|permission|\b401\b|\b403\b/i.test(m)) return "Gemini rejected the API key";
  return m.length > 120 ? `${m.slice(0, 117)}…` : m;
}

export const STAGE_LABEL = { summary: "summary", tasks: "task extraction", reply: "reply check" };

export const stageList = (stages) => stages.map((s) => STAGE_LABEL[s] ?? s).join(", ");
