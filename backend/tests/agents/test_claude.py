from types import SimpleNamespace

import anthropic
import httpx
import pytest
from pydantic import BaseModel

from app.llm.base import LLMError, QuotaExceeded
from app.llm.claude import ClaudeClient
from app.llm.factory import build_llm


class Out(BaseModel):
    summary: str


class FakeMessages:
    def __init__(self, result=None, error=None):
        self.result, self.error, self.calls = result, error, []

    def parse(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        return self.result


def _client(result=None, error=None):
    msgs = FakeMessages(result, error)
    return ClaudeClient(client=SimpleNamespace(messages=msgs), model="m"), msgs


def _resp(parsed=None, stop="end_turn"):
    return SimpleNamespace(parsed_output=parsed, stop_reason=stop)


def _status_error(cls, status, message, headers=None):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(message, response=httpx.Response(status, request=req, headers=headers or {}), body=None)


def test_returns_parsed_output_and_sends_schema():
    c, msgs = _client(_resp(Out(summary="ok")))
    assert c.generate_json("sys", "prompt", Out) == Out(summary="ok")
    call = msgs.calls[0]
    assert call["output_format"] is Out and call["system"] == "sys" and call["model"] == "m"
    assert "temperature" not in call  # rejected by current Claude models


@pytest.mark.parametrize("stop,text", [("refusal", "declined"), ("max_tokens", "cut off")])
def test_bad_stop_reasons_raise(stop, text):
    c, _ = _client(_resp(Out(summary="x"), stop=stop))
    with pytest.raises(LLMError, match=text):
        c.generate_json("s", "p", Out)


def test_missing_parsed_output_raises():
    c, _ = _client(_resp(None))
    with pytest.raises(LLMError, match="Empty or invalid"):
        c.generate_json("s", "p", Out)


def test_out_of_credit_is_quota():
    err = _status_error(anthropic.BadRequestError, 400, "Your credit balance is too low to access the API")
    c, _ = _client(error=err)
    with pytest.raises(QuotaExceeded) as e:
        c.generate_json("s", "p", Out)
    assert "Claude daily quota exceeded" in str(e.value)


def test_long_rate_limit_is_quota_short_is_plain_error():
    long = _status_error(anthropic.RateLimitError, 429, "slow down", {"retry-after": "3600"})
    with pytest.raises(QuotaExceeded):
        _client(error=long)[0].generate_json("s", "p", Out)
    short = _status_error(anthropic.RateLimitError, 429, "slow down", {"retry-after": "5"})
    with pytest.raises(LLMError) as e:
        _client(error=short)[0].generate_json("s", "p", Out)
    assert not isinstance(e.value, QuotaExceeded)


def test_auth_error_message():
    err = _status_error(anthropic.AuthenticationError, 401, "invalid x-api-key")
    with pytest.raises(LLMError, match="invalid"):
        _client(error=err)[0].generate_json("s", "p", Out)


def test_missing_key_raises(monkeypatch):
    from app.core import config

    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    config.get_settings.cache_clear()
    try:
        with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
            ClaudeClient()
    finally:
        config.get_settings.cache_clear()


def test_factory_selects_provider(monkeypatch):
    from app.core import config

    try:
        monkeypatch.setenv("LLM_PROVIDER", "claude")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
        config.get_settings.cache_clear()
        assert isinstance(build_llm(), ClaudeClient)
        monkeypatch.setenv("LLM_PROVIDER", "nope")
        config.get_settings.cache_clear()
        with pytest.raises(LLMError, match="Unknown LLM_PROVIDER"):
            build_llm()
    finally:
        config.get_settings.cache_clear()
