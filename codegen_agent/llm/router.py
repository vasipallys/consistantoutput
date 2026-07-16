"""Resilient multi-provider LLM router.

Resilience patterns applied (from the source docs' production-controls
sections): retry with exponential backoff, ordered fallback chain across
providers, per-provider circuit breaker with cooldown, and structured-output
with a JSON-repair fallback so small local models (Qwen2.5-1.5B) that cannot
do native tool-calling still return schema-valid objects.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Type, TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from opentelemetry import trace
from pydantic import BaseModel

from ..config import SETTINGS
from .providers import make_llm

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

_CIRCUIT_FAILURE_THRESHOLD = 3
_CIRCUIT_COOLDOWN_S = 120.0


class _CircuitBreaker:
    """Skips a provider for a cooldown window after repeated failures."""

    def __init__(self) -> None:
        self._failures: dict[str, int] = {}
        self._opened_at: dict[str, float] = {}

    def is_open(self, provider: str) -> bool:
        opened = self._opened_at.get(provider)
        if opened is None:
            return False
        if time.monotonic() - opened > _CIRCUIT_COOLDOWN_S:
            # half-open: allow one probe
            del self._opened_at[provider]
            self._failures[provider] = _CIRCUIT_FAILURE_THRESHOLD - 1
            return False
        return True

    def record_failure(self, provider: str) -> None:
        self._failures[provider] = self._failures.get(provider, 0) + 1
        if self._failures[provider] >= _CIRCUIT_FAILURE_THRESHOLD:
            self._opened_at[provider] = time.monotonic()
            logger.warning("Circuit OPEN for provider %s", provider)

    def record_success(self, provider: str) -> None:
        self._failures.pop(provider, None)
        self._opened_at.pop(provider, None)


_BREAKER = _CircuitBreaker()


class ResilientLLM:
    """Invokes an ordered chain of providers with retries and fallback."""

    def __init__(self, role: str, chain: list[str]) -> None:
        self.role = role
        self.chain = chain
        self._cache: dict[str, BaseChatModel] = {}

    # -- plain text ---------------------------------------------------------

    def invoke(self, messages: list[BaseMessage] | str) -> BaseMessage:
        return self._run(lambda llm: llm.invoke(messages))

    # -- structured output --------------------------------------------------

    def invoke_structured(self, messages: list[BaseMessage] | str, schema: Type[T]) -> T:
        """Native structured output first; JSON-extraction repair as fallback."""

        def attempt(llm: BaseChatModel) -> T:
            try:
                result = llm.with_structured_output(schema).invoke(messages)
                if isinstance(result, schema):
                    return result
                if isinstance(result, dict):
                    return schema.model_validate(result)
            except Exception as exc:
                logger.debug("Native structured output failed (%s); trying JSON repair", exc)
            # Fallback path for models without tool-calling (local SLM):
            # ask for raw JSON and extract/validate it ourselves.
            prompt = self._json_prompt(messages, schema)
            raw = llm.invoke(prompt)
            return _extract_json(str(raw.content), schema)

        return self._run(attempt)

    @staticmethod
    def _json_prompt(messages: list[BaseMessage] | str, schema: Type[BaseModel]) -> str:
        base = messages if isinstance(messages, str) else "\n".join(
            str(m.content) for m in messages
        )
        return (
            f"{base}\n\n"
            "Respond with ONLY a JSON object (no markdown fences, no prose) "
            f"matching this JSON schema:\n{json.dumps(schema.model_json_schema(), indent=2)}"
        )

    # -- core execution loop --------------------------------------------------

    def _run(self, fn):
        span = trace.get_current_span()
        errors: list[str] = []
        for provider in self.chain:
            if _BREAKER.is_open(provider):
                errors.append(f"{provider}: circuit open")
                continue
            for attempt_no in range(1 + SETTINGS.llm_max_retries):
                try:
                    llm = self._get(provider)
                    result = fn(llm)
                    _BREAKER.record_success(provider)
                    span.set_attribute("codegen.llm.provider", provider)
                    span.set_attribute("codegen.llm.role", self.role)
                    return result
                except Exception as exc:
                    errors.append(f"{provider}#{attempt_no}: {exc}")
                    _BREAKER.record_failure(provider)
                    backoff = min(2 ** attempt_no, 8)
                    logger.warning(
                        "[%s] %s attempt %d failed: %s (backoff %ss)",
                        self.role, provider, attempt_no, exc, backoff,
                    )
                    time.sleep(backoff)
            logger.warning("[%s] provider %s exhausted; falling back", self.role, provider)
        raise RuntimeError(
            f"All providers failed for role '{self.role}'. Errors: {errors}"
        )

    def _get(self, provider: str) -> BaseChatModel:
        if provider not in self._cache:
            self._cache[provider] = make_llm(provider)
        return self._cache[provider]


def _extract_json(text: str, schema: Type[T]) -> T:
    """Pull the first JSON object out of possibly-noisy SLM output."""
    text = re.sub(r"```(?:json)?", "", text).strip("` \n")
    start = text.find("{")
    if start == -1:
        raise ValueError(f"No JSON object in model output: {text[:200]}")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return schema.model_validate(json.loads(text[start : i + 1]))
    raise ValueError("Unbalanced JSON in model output")


def llm_for_role(role: str) -> ResilientLLM:
    """Role-based routing: gate/planner/coder/critic each get their own chain."""
    return ResilientLLM(role, SETTINGS.chain_for_role(role))
