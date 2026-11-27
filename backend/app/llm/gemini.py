"""Gemini client with structured (JSON-schema constrained) output, retries and validation."""
import time
from typing import Callable

import httpx
from google import genai
from google.genai import errors, types
from pydantic import ValidationError

from app.core.config import get_settings
from app.llm.base import LLMError, T, quota_from_error

# google-genai does its networking through `httpx2`, whose exceptions do NOT inherit from `httpx`'s,
# so both families (plus the builtins) must be treated as transient network failures.
try:
    import httpx2

    _NETWORK_ERRORS: tuple = (httpx.HTTPError, httpx2.HTTPError, TimeoutError, ConnectionError)
except ImportError:  # pragma: no cover
    _NETWORK_ERRORS = (httpx.HTTPError, TimeoutError, ConnectionError)


class GeminiClient:
    def __init__(
        self,
        api_key: str | None = None,
        model: str | None = None,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
        client=None,
    ):
        s = get_settings()
        key = api_key or s.gemini_api_key
        if client is None:
            if not key:
                raise LLMError("GEMINI_API_KEY is not set")
            client = genai.Client(
                api_key=key,
                http_options=types.HttpOptions(timeout=s.gemini_timeout_seconds * 1000),  # milliseconds
            )
        self._client = client
        self.model = model or s.gemini_model
        self.max_retries = max_retries
        self._sleep = sleep

    def _call(self, system: str, prompt: str, schema: type[T]) -> str:
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_schema=schema,
            temperature=0.0,
            max_output_tokens=4096,
        )
        delay = 2.0
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._client.models.generate_content(
                    model=self.model, contents=prompt, config=config
                )
                if not resp.text:
                    raise LLMError("Empty response (possibly blocked by safety filters)")
                return resp.text
            except errors.APIError as exc:
                if exc.code == 429:
                    quota = quota_from_error(exc.message or str(exc))
                    if quota is not None:  # daily limit (or a very long wait): do not burn retries on it
                        raise quota from exc
                # 429 = short rate limit; 5xx = transient. Anything else is permanent.
                retryable = exc.code == 429 or (exc.code or 0) >= 500
                if not retryable or attempt == self.max_retries:
                    raise LLMError(f"Gemini API error {exc.code}: {exc.message}") from exc
                self._sleep(delay)
                delay *= 2
            except _NETWORK_ERRORS as exc:
                # Timeouts, dropped connections, DNS failures: transient, so retry with backoff.
                if attempt == self.max_retries:
                    raise LLMError(f"Gemini request failed ({type(exc).__name__}): {exc}") from exc
                self._sleep(delay)
                delay *= 2
        raise LLMError("unreachable")

    def generate_json(self, system: str, prompt: str, schema: type[T]) -> T:
        last: Exception | None = None
        for _ in range(2):  # one re-ask if the model returns invalid JSON
            text = self._call(system, prompt, schema)
            try:
                return schema.model_validate_json(text)
            except ValidationError as exc:
                last = exc
        raise LLMError(f"Model output failed schema validation: {last}")
