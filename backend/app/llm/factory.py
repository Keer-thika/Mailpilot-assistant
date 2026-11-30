"""Single place that chooses the AI provider (LLM_PROVIDER=gemini|claude)."""
from app.core.config import get_settings
from app.llm.base import LLMClient, LLMError


def build_llm() -> LLMClient:
    """Return the configured client, or raise LLMError (for example when its API key is missing)."""
    provider = get_settings().llm_provider.strip().lower()
    if provider == "claude":
        from app.llm.claude import ClaudeClient

        return ClaudeClient()
    if provider == "gemini":
        from app.llm.gemini import GeminiClient

        return GeminiClient()
    raise LLMError(f"Unknown LLM_PROVIDER '{provider}' (use 'gemini' or 'claude')")
