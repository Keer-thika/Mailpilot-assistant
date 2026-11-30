"""One consistent way to decide that two tasks from the same email (or conversation) mean the same thing.

Pure functions, no database and no AI: the same text always gives the same answer, so re-analysing an email can never
create a second copy of a task, and existing duplicates can be merged the same way (services/repo.py uses both).

The rules, in order:
  * all REPLY actions of one email are ONE task (you answer an email once, however many ways it asks: "Respond to the
    meeting request" + "Confirm attendance by replying" = one reply task);
  * any other two tasks of the same kind are the same when their dates are compatible (equal, or one is missing) and
    their wording is the same after normalising (lower-case, no filler words, simple stemming, "respond"="reply"):
    an identical key, or a word overlap (Jaccard) of at least 0.7;
  * everything else stays a separate task: genuinely different actions are never merged.
"""
import hashlib
import re
from dataclasses import dataclass, field

SIMILARITY = 0.7
MAX_ALTS = 5
PRIORITY_RANK = {"low": 0, "medium": 1, "high": 2}

_STOP = frozenset(
    "a an the to of for by on in at with and or you your we our i my is be are will can could would should please kindly "
    "regarding about this that it as from into via per just also".split()
)
_SYNONYMS = {
    "respond": "reply", "response": "reply", "answer": "reply", "repl": "reply", "replies": "reply", "replied": "reply",
    "meet": "meeting", "attendance": "attend", "attending": "attend", "confirmation": "confirm", "confirming": "confirm",
}
_LOOKS_LIKE_REPLY = re.compile(
    r"\b(repl(y|ies|ied|ying)|respon(d|ds|ded|ding|se)|answer(ing|s)?|get back to|write back|email back|"
    r"confirm\b.*\b(by )?(repl|respon|email|writing|back))",
    re.I,
)


def tokens(text: str | None) -> list[str]:
    """Normalised words of a task description (see module docstring)."""
    out = []
    for w in re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split():
        if w in _STOP:
            continue
        if len(w) > 5 and w.endswith("ing"):
            w = w[:-3]
        elif len(w) > 4 and w.endswith("ed"):
            w = w[:-2]
        elif len(w) > 3 and w.endswith("es"):
            w = w[:-2]
        elif len(w) > 3 and w.endswith("s"):
            w = w[:-1]
        out.append(_SYNONYMS.get(w, w))
    return out


def task_key(kind: str, is_reply: bool, description: str | None) -> str:
    """A stable identity for matching: every reply action of a conversation shares one key."""
    if is_reply:
        return "reply"
    return hashlib.sha1(f"{kind}:{' '.join(sorted(set(tokens(description))))}".encode()).hexdigest()[:32]


def looks_like_reply(description: str | None) -> bool:
    """Only used to tidy OLD records that were saved before the AI classified reply tasks. It never marks a task as a
    reply task (so it can never trigger automatic completion); it only lets two reply-sounding duplicates be merged."""
    return bool(_LOOKS_LIKE_REPLY.search(description or ""))


def similar(a: str | None, b: str | None) -> bool:
    ta, tb = set(tokens(a)), set(tokens(b))
    if not ta or not tb:
        return (a or "").strip().lower() == (b or "").strip().lower()
    return len(ta & tb) / len(ta | tb) >= SIMILARITY


def due_compatible(a: str | None, b: str | None) -> bool:
    """Same day, or at least one of them has no date. Two different dates are two different deadlines."""
    return not a or not b or a[:10] == b[:10]


def earliest(a: str | None, b: str | None) -> str | None:
    dated = [d for d in (a, b) if d]
    return min(dated) if dated else None


def higher(a: str | None, b: str | None) -> str:
    return max((a or "medium", b or "medium"), key=lambda p: PRIORITY_RANK.get(p, 1))


def add_alts(current: list | None, new: list[str], keep_out: str | None = None) -> list[str]:
    """Merged wordings, kept as history: unique, in order, never the task's own description, bounded."""
    seen = {(keep_out or "").strip().lower()}
    out: list[str] = []
    for text in [*(current or []), *new]:
        t = (text or "").strip()[:300]
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[:MAX_ALTS]


@dataclass
class Item:
    """One extracted task before it is stored."""

    kind: str  # action | deadline | meeting
    description: str
    due: str | None = None
    priority: str = "medium"
    is_reply: bool = False
    alts: list[str] = field(default_factory=list)

    @property
    def key(self) -> str:
        return task_key(self.kind, self.is_reply, self.description)


def kinds_match(a: str, b: str) -> bool:
    """An action and a deadline can be the same thing said twice ("Reply by Friday" / "Reply to Ann"); a meeting is an
    event, not an action, so it only ever matches another meeting."""
    return a == b or {a, b} == {"action", "deadline"}


def same_item(a: Item, b: Item) -> bool:
    if not kinds_match(a.kind, b.kind):
        return False
    if a.is_reply and b.is_reply:
        return True  # one reply per email
    return due_compatible(a.due, b.due) and (a.key == b.key or similar(a.description, b.description))


def _primary(items: list[Item]) -> Item:
    """The wording kept when several mean the same: the first one given (stable, so re-analysis picks the same one).
    The earliest date and the highest priority of the whole set are carried over by combine()."""
    return items[0]


def combine(items: list[Item]) -> Item:
    """Merge items that mean the same thing into one, remembering the other wordings."""
    main = _primary(items)
    others = [i for i in items if i is not main]
    alts = add_alts(main.alts, [x for i in others for x in [i.description, *i.alts]], keep_out=main.description)
    due = main.due
    prio = main.priority
    for i in others:
        due, prio = earliest(due, i.due), higher(prio, i.priority)
    kind = "action" if any(i.kind == "action" for i in items) else main.kind
    return Item(kind, main.description, due, prio, any(i.is_reply for i in items), alts)


def merge_items(items: list[Item]) -> list[Item]:
    """Collapse the duplicates inside ONE email's extraction. Different actions stay separate, in their original order."""
    groups: list[list[Item]] = []
    for it in items:
        for g in groups:
            if same_item(g[0], it):
                g.append(it)
                break
        else:
            groups.append([it])
    return [combine(g) if len(g) > 1 else g[0] for g in groups]
