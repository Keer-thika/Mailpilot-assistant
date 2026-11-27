"""Quota handling: combined single-request analysis, fail-fast on daily limits, monitor pause."""
from datetime import timedelta

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.db.models import AnalysisRecord, MonitorState, ProcessedMessage, Task
from app.gmail.parser import parse_message
from app.llm.base import (
    LLMError, QUOTA_MARK, QuotaExceeded, is_quota_error, parse_retry_seconds, quota_from_error, quota_retry_seconds,
)
from app.llm.gemini import GeminiClient
from app.monitor.service import MonitorConfig, ai_paused_until, run_cycle
from app.orchestrator.graph import Deps
from app.orchestrator.runner import run_analysis
from app.schemas.analysis import (
    Category, Classification, CombinedAnalysis, Intent, ReplyRequirement, Summary, TaskExtraction,
)
from tests.agents.test_analysis import FakeLLM
from tests.agents.test_monitor import NOW, TODAY, USER, Mailbox
from tests.conftest import raw_message

DAILY_429 = (
    "You exceeded your current quota, please check your plan and billing details. * Quota exceeded for metric: "
    "generativelanguage.googleapis.com/generate_content_free_tier_requests, limit: 20, model: gemini-3.8-flash, "
    "description: Generate content requests per day limit exceeded on Free Tier. Please retry in 22h37m10.427305135s."
)
MODEL = "test-model"


# ------------------------------------------------------------------ error parsing
@pytest.mark.parametrize("text,expected", [
    ("Please retry in 22h37m10.427305135s.", 22 * 3600 + 37 * 60 + 10),
    ("Please retry in 12.5s", 12),
    ("retry in 1m30s", 90),
    ("retry in 2h", 7200),
    ("retry in 500ms", None),
    ("no delay mentioned", None),
    ("", None),
])
def test_parse_retry_seconds(text, expected):
    assert parse_retry_seconds(text) == expected


def test_daily_limit_is_recognised_as_quota():
    q = quota_from_error(DAILY_429)
    assert isinstance(q, QuotaExceeded) and q.retry_after_seconds == 81430
    assert is_quota_error(str(q)) and QUOTA_MARK in str(q)
    assert quota_retry_seconds(str(q)) == 81430
    assert "22h 37m" in str(q)  # readable for people as well as parseable


def test_short_per_minute_limit_is_not_treated_as_a_daily_quota():
    assert quota_from_error("Resource exhausted. Please retry in 12s.") is None


def test_long_wait_or_per_day_wording_counts_even_without_the_other():
    assert quota_from_error("slow down. Please retry in 10m").retry_after_seconds == 600
    q = quota_from_error("requests per day exceeded")
    assert q is not None and q.retry_after_seconds is None and is_quota_error(str(q))


def test_unrelated_text_is_not_a_quota_error():
    assert not is_quota_error("Gemini API error 503: high demand")
    assert quota_retry_seconds("nothing here") is None and quota_retry_seconds(None) is None


# ------------------------------------------------------------------ Gemini client fails fast on a daily limit
class _Resp:
    def __init__(self, text):
        self.text = text


class _Models:
    def __init__(self, outcomes):
        self.outcomes, self.n = list(outcomes), 0

    def generate_content(self, model, contents, config):
        self.n += 1
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return _Resp(o)


class _Client:
    def __init__(self, outcomes):
        self.models = _Models(outcomes)


def api_429(message):
    from google.genai import errors
    return errors.APIError(429, {"error": {"message": message, "code": 429, "status": "RESOURCE_EXHAUSTED"}})


GOOD = '{"needs_reply": false, "reason": "r", "reply_by": null}'


def test_daily_429_raises_immediately_without_retrying():
    sleeps, c = [], _Client([api_429(DAILY_429), GOOD])
    g = GeminiClient(client=c, model="m", sleep=sleeps.append)
    with pytest.raises(QuotaExceeded) as e:
        g.generate_json("s", "p", ReplyRequirement)
    assert c.models.n == 1 and sleeps == []  # no wasted requests, no waiting
    assert e.value.retry_after_seconds == 81430


def test_short_429_is_still_retried():
    sleeps, c = [], _Client([api_429("Please retry in 12s."), GOOD])
    g = GeminiClient(client=c, model="m", sleep=sleeps.append)
    assert g.generate_json("s", "p", ReplyRequirement).needs_reply is False
    assert c.models.n == 2 and sleeps == [2.0]


# ------------------------------------------------------------------ combined analysis: ONE request per email
def combined(category=Category.normal, needs_reply=True):
    return CombinedAnalysis(
        classification=Classification(category=category, intent=Intent.request, confidence=0.9, reason="r"),
        summary=Summary(summary="Combined summary.", key_points=["k"]),
        tasks=TaskExtraction.model_validate({
            "action_items": [{"description": "Send report", "due_date": "2026-11-27", "priority": "HIGH"}],
            "deadlines": [{"description": "Deadline", "date": "2026-11-27"}], "meetings": []}),
        reply=ReplyRequirement(needs_reply=needs_reply, reason="asks a question"),
    )


class CombinedLLM:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result or combined(), error, []

    def generate_json(self, system, prompt, schema):
        self.calls.append(schema.__name__)
        if self.error:
            raise self.error
        assert schema is CombinedAnalysis, f"combined mode must not make a separate {schema.__name__} request"
        return self.result


def run_combined(sf, llm, box=None, mid="m1", user=USER):
    deps = Deps(session_factory=sf, llm=llm, gmail=box or Mailbox([mid]), combined=True)
    return run_analysis(deps, MemorySaver(), user, mid)


def test_one_request_produces_the_whole_analysis(session_factory, db):
    llm = CombinedLLM()
    r = run_combined(session_factory, llm)
    assert llm.calls == ["CombinedAnalysis"]  # was up to four requests
    assert r.status == "done" and r.errors == {}
    rec = db.get(AnalysisRecord, (USER, "m1"))
    assert rec.category == "normal" and rec.summary == "Combined summary." and rec.needs_reply is True
    assert rec.errors == {}
    assert sorted(t.kind for t in db.query(Task)) == ["action", "deadline"]
    assert db.query(Task).filter_by(kind="action").one().priority == "high"  # validators still normalise values


@pytest.mark.parametrize("cat", [Category.spam, Category.promotional])
def test_spam_and_promo_keep_only_the_classification(session_factory, db, cat):
    r = run_combined(session_factory, CombinedLLM(combined(cat)))
    assert r.analysis.skipped == ["summary", "tasks", "reply"] and r.analysis.summary is None
    rec = db.get(AnalysisRecord, (USER, "m1"))
    assert rec.summary is None and rec.needs_reply is False and db.query(Task).count() == 0


def test_no_reply_and_own_mail_are_decided_in_code_not_by_the_model(session_factory, db):
    def box_from(sender, labels=None):
        raw = raw_message("m1", "t1")
        raw["payload"]["headers"][0]["value"] = sender
        if labels:
            raw["labelIds"] = labels
        b = Mailbox([])
        b.msgs = {"m1": parse_message(raw)}
        return b

    run_combined(session_factory, CombinedLLM(combined(needs_reply=True)), box_from("noreply@shop.com"))
    rec = db.get(AnalysisRecord, (USER, "m1"))
    assert rec.needs_reply is False and "no-reply" in rec.reply_reason.lower()

    run_combined(session_factory, CombinedLLM(combined(needs_reply=True)), box_from("Me <me@example.com>"))
    db.expire_all()
    rec = db.get(AnalysisRecord, (USER, "m1"))
    assert rec.needs_reply is False and "sent by the user" in rec.reply_reason.lower()


def test_ordinary_sender_keeps_the_models_reply_decision(session_factory, db):
    run_combined(session_factory, CombinedLLM(combined(needs_reply=True)))
    assert db.get(AnalysisRecord, (USER, "m1")).needs_reply is True


def test_failed_combined_request_is_a_clean_failure_and_stores_nothing(session_factory, db):
    llm = CombinedLLM(error=LLMError("boom"))
    r = run_combined(session_factory, llm)
    assert r.status == "failed" and r.errors == {"classification": "boom"} and r.analysis is None
    assert db.query(AnalysisRecord).count() == 0 and len(llm.calls) == 1


def test_quota_error_surfaces_with_its_marker(session_factory, db):
    r = run_combined(session_factory, CombinedLLM(error=QuotaExceeded(81430)))
    assert r.status == "failed" and is_quota_error(r.errors["classification"])
    assert quota_retry_seconds(r.errors["classification"]) == 81430


def test_chain_mode_still_available_and_costs_more(session_factory, db):
    llm = FakeLLM()
    deps = Deps(session_factory=session_factory, llm=llm, gmail=Mailbox(["m1"]), combined=False)
    run_analysis(deps, MemorySaver(), USER, "m1")
    assert len(llm.calls) == 4  # classification, summary, tasks, reply: the cost the combined mode removes


def test_combined_result_can_be_retried_stage_by_stage_like_any_other(session_factory, db):
    from app.orchestrator.runner import run_complete
    from app.services import repo

    run_combined(session_factory, CombinedLLM())
    rec = db.get(AnalysisRecord, (USER, "m1"))
    rec.summary = None
    db.commit()
    assert repo.missing_stages(rec) == ["summary"]
    llm = FakeLLM()
    res = run_complete(Deps(session_factory=session_factory, llm=llm, gmail=Mailbox(["m1"])), MemorySaver(), USER, "m1")
    assert res.completed == ["summary"] and len(llm.calls) == 1


# ------------------------------------------------------------------ monitor: pause on a daily quota, resume later
class QuotaLLM:
    def __init__(self, seconds=81430):
        self.calls, self.seconds = 0, seconds

    def generate_json(self, system, prompt, schema):
        self.calls += 1
        raise QuotaExceeded(self.seconds)


def cycle(sf, box, llm, now=NOW, model=MODEL, cfg=None):
    return run_cycle(USER, sf, box, llm, now=now, cfg=cfg or MonitorConfig(), today=TODAY, model_name=model)


def test_daily_quota_stops_the_cycle_at_once_and_pauses_ai(session_factory, db):
    box, llm = Mailbox(["a", "b", "c"]), QuotaLLM()
    r = cycle(session_factory, box, llm)
    assert llm.calls == 1  # not 2, not 3: the quota will not recover mid-cycle
    assert r.failed == 1 and r.deferred == 2
    assert any("paused until" in n for n in r.notes)
    st = db.get(MonitorState, USER)
    assert st.ai_paused_model == MODEL
    assert st.ai_paused_until.replace(tzinfo=NOW.tzinfo) == NOW + timedelta(seconds=81430)


def test_paused_monitor_makes_no_ai_requests_but_still_does_local_work(session_factory, db):
    box = Mailbox(["a"])
    cycle(session_factory, box, QuotaLLM())
    db.add(Task(user_email=USER, message_id="a", kind="action", description="t", due="2026-01-06", priority="low"))
    db.commit()
    spare = QuotaLLM()
    r = cycle(session_factory, box, spare, now=NOW + timedelta(hours=1))
    assert spare.calls == 0
    assert any("paused until" in n for n in r.notes) and r.analyzed == 0
    assert r.tasks_escalated == 1  # reminders / priorities still maintained
    assert not any("not configured" in n for n in r.notes)  # honest reason, not "no API key"


def test_paused_new_mail_is_left_unclaimed_so_it_is_analysed_after_the_reset(session_factory, db):
    box = Mailbox(["a"])
    cycle(session_factory, box, QuotaLLM())
    claimed = db.query(ProcessedMessage).count()
    cycle(session_factory, box, QuotaLLM(), now=NOW + timedelta(hours=2))
    assert db.query(ProcessedMessage).count() == claimed  # no new claims while paused


def test_monitor_resumes_after_the_reset_time(session_factory, db):
    box = Mailbox(["a"])
    cycle(session_factory, box, QuotaLLM(seconds=3600))
    llm = FakeLLM()
    r = cycle(session_factory, box, llm, now=NOW + timedelta(seconds=3601), cfg=MonitorConfig(backoff_minutes=0))
    assert len(llm.calls) > 0  # AI work is back
    assert not any("paused until" in n for n in r.notes)


def test_switching_model_lifts_the_pause_immediately(session_factory, db):
    box = Mailbox(["a"])
    cycle(session_factory, box, QuotaLLM(), model="model-one")
    llm = FakeLLM()
    cycle(session_factory, box, llm, now=NOW + timedelta(minutes=30), model="model-two",
          cfg=MonitorConfig(backoff_minutes=0))
    assert len(llm.calls) > 0  # quota is per model, so a different model is not paused


def test_pause_helper_reports_only_for_the_paused_model(session_factory, db):
    cycle(session_factory, Mailbox(["a"]), QuotaLLM())
    with session_factory() as s:
        assert ai_paused_until(s, USER, NOW, MODEL) is not None
        assert ai_paused_until(s, USER, NOW, "other-model") is None
        assert ai_paused_until(s, USER, NOW + timedelta(days=2), MODEL) is None  # expired


def test_unknown_reset_time_defaults_to_an_hour_and_huge_ones_are_capped(session_factory, db):
    class NoTime(QuotaLLM):
        def generate_json(self, *a):
            self.calls += 1
            raise QuotaExceeded(None)

    cycle(session_factory, Mailbox(["a"]), NoTime())
    assert db.get(MonitorState, USER).ai_paused_until.replace(tzinfo=NOW.tzinfo) == NOW + timedelta(hours=1)
    db.query(MonitorState).delete()
    db.commit()
    cycle(session_factory, Mailbox(["a2"]), QuotaLLM(seconds=10 * 24 * 3600))
    db.expire_all()
    assert db.get(MonitorState, USER).ai_paused_until.replace(tzinfo=NOW.tzinfo) == NOW + timedelta(hours=26)


def test_ordinary_failures_do_not_pause_the_monitor(session_factory, db):
    cycle(session_factory, Mailbox(["a"]), FakeLLM(fail={"Classification"}))
    st = db.get(MonitorState, USER)
    assert st.ai_paused_until is None


def test_quota_error_while_retrying_an_incomplete_analysis_also_pauses(session_factory, db):
    box = Mailbox(["m1"])
    run_analysis(Deps(session_factory=session_factory, llm=FakeLLM(fail={"Summary"}), gmail=box, combined=False),
                 MemorySaver(), USER, "m1")
    llm = QuotaLLM()
    r = cycle(session_factory, box, llm)
    assert llm.calls == 1 and any("paused until" in n for n in r.notes)
    assert db.get(MonitorState, USER).ai_paused_until is not None
