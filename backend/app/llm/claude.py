"""Claude client with structured (schema-validated) output. Same `generate_json` contract as GeminiClient."""
import anthropic

from app.core.config import get_settings
from app.llm.base import LLMError, QuotaExceeded, T

_OUT_OF_CREDIT = "credit balance"  # Anthropic's 400 text when the prepaid balance is used up
_LONG_WAIT_SECONDS = 120  # a rate-limit wait longer than this is treated like an exhausted quota


class ClaudeClient:
    def __init__(self, api_key: str | None = None, model: str | None = None, max_retries: int = 3, client=None):
        s = get_settings()
        key = api_key or s.anthropic_api_key
        if client is None:
            if not key:
                raise LLMError("ANTHROPIC_API_KEY is not set")
            # The SDK retries connection errors, 408/409/429 and 5xx with backoff on its own.
            client = anthropic.Anthropic(api_key=key, timeout=float(s.claude_timeout_seconds), max_retries=max_retries)
        self._client = client
        self.model = model or s.claude_model

    def _parse(self, system: str, prompt: str, schema: type[T]) -> T:
        try:
            resp = self._client.messages.parse(
                model=self.model,
                # Room for the model's own reasoning (thinking is on by default) plus the JSON answer.
                max_tokens=8192,
                system=system,
                messages=[{"role": "user", "content": prompt}],
                output_format=schema,
            )
        except anthropic.RateLimitError as exc:
            wait = _retry_after(exc)
            if wait is not None and wait > _LONG_WAIT_SECONDS:
                raise QuotaExceeded(wait, provider="Claude") from exc
            raise LLMError(f"Claude rate limit: {exc.message}") from exc
        except anthropic.AuthenticationError as exc:
            raise LLMError("Claude API key is invalid") from exc
        except anthropic.BadRequestError as exc:
            if _OUT_OF_CREDIT in (exc.message or "").lower():
                raise QuotaExceeded(None, provider="Claude") from exc
            raise LLMError(f"Claude request rejected: {exc.message}") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Claude API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError(f"Claude request failed ({type(exc).__name__}): {exc}") from exc

        if resp.stop_reason == "refusal":
            raise LLMError("Claude declined to answer this request")
        if resp.stop_reason == "max_tokens":
            raise LLMError("Claude's answer was cut off (max_tokens)")
        if resp.parsed_output is None:
            raise LLMError("Empty or invalid structured response from Claude")
        return resp.parsed_output

    def generate_json(self, system: str, prompt: str, schema: type[T]) -> T:
        try:
            return self._parse(system, prompt, schema)
        except LLMError:
            raise
        except Exception as exc:  # schema validation errors from the SDK's parsing
            raise LLMError(f"Model output failed schema validation: {exc}") from exc


def _retry_after(exc: "anthropic.RateLimitError") -> int | None:
    try:
        return int(float(exc.response.headers.get("retry-after", "")))
    except (ValueError, TypeError, AttributeError):
        return None
