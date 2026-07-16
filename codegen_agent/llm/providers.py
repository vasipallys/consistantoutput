"""Chat-model factory for every supported provider.

Providers with first-party LangChain integrations use them (Groq, Gemini,
Claude, OpenAI). KIMI (Moonshot), GLM (Zhipu) and the local LM Studio SLM
(Qwen2.5-1.5B) expose OpenAI-compatible APIs, so they reuse ``ChatOpenAI``
with a custom ``base_url`` — the "provider adapter behind graph tools"
isolation rule from the source docs: the graph never knows which vendor
served a call.

Consistency defaults: temperature 0 everywhere ("the determinism boundary:
temperature 0, JSON schema everywhere").
"""

from __future__ import annotations

import os
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel

from ..config import DEFAULT_MODELS, OPENAI_COMPATIBLE_BASE_URLS


def make_llm(provider: str, model: str | None = None, **overrides: Any) -> BaseChatModel:
    """Build a chat model for ``provider``. Raises if the SDK or key is missing."""
    provider = provider.lower()
    model = model or DEFAULT_MODELS[provider]
    kwargs: dict[str, Any] = {"temperature": 0, **overrides}

    if provider == "groq":
        from langchain_groq import ChatGroq

        return ChatGroq(model=model, **kwargs)

    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(model=model, **kwargs)

    if provider == "claude":
        from langchain_anthropic import ChatAnthropic

        return ChatAnthropic(model=model, **kwargs)

    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=model, **kwargs)

    if provider in ("kimi", "glm", "local"):
        from langchain_openai import ChatOpenAI

        api_key = os.getenv(
            {"kimi": "KIMI_API_KEY", "glm": "GLM_API_KEY"}.get(provider, ""),
            "lm-studio",  # LM Studio accepts any non-empty key
        )
        return ChatOpenAI(
            model=model,
            base_url=OPENAI_COMPATIBLE_BASE_URLS[provider],
            api_key=api_key,
            **kwargs,
        )

    raise ValueError(f"Unsupported provider: {provider}")
