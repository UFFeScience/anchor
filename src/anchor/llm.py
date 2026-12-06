from __future__ import annotations

import asyncio
import os
import re
from typing import Any

from beeai_framework.backend.chat import ChatModel
from beeai_framework.adapters.openai.backend.chat import OpenAIChatModel


class GroqCompatibleOpenAIChatModel(OpenAIChatModel):
    """OpenAI-compatible Groq model with BeeAI reasoning-field compatibility."""

    def _transform_output(self, chunk: Any) -> Any:
        choices = getattr(chunk, "choices", None) or []
        if choices:
            choice = choices[0]
            update = getattr(choice, "delta", None) or getattr(choice, "message", None)
            if update is not None and not hasattr(update, "reasoning_content"):
                object.__setattr__(update, "reasoning_content", None)
        return super()._transform_output(chunk)


class RateLimitRetryChatModel:
    """Add delayed retries for provider rate limits around a BeeAI chat model."""

    def __init__(self, model: ChatModel) -> None:
        self._model = model

    def run(self, input: Any, /, **kwargs: Any) -> Any:
        return _RateLimitRetryRun(self._model, input, kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._model, name)

    async def clone(self) -> "RateLimitRetryChatModel":
        clone = await self._model.clone()
        return RateLimitRetryChatModel(clone)


class _RateLimitRetryRun:
    def __init__(self, model: ChatModel, input: Any, kwargs: dict[str, Any]) -> None:
        self._model = model
        self._input = input
        self._kwargs = kwargs

    async def middleware(self, middleware: Any) -> Any:
        return await self._execute(middleware)

    def __aiter__(self):
        """Proxy streaming model runs for LiteAgent's ``async for`` loop."""
        return self._iterate()

    async def _iterate(self):
        kwargs = self._prepared_kwargs()
        retries = int(os.getenv("ANCHOR_LLM_RATE_LIMIT_RETRIES", "5"))
        base_delay = float(os.getenv("ANCHOR_LLM_RATE_LIMIT_RETRY_SECONDS", "10"))
        for attempt in range(retries + 1):
            try:
                async for item in self._model.run(self._input, **kwargs):
                    yield item
                return
            except Exception as error:
                if not _is_rate_limit(error) or attempt >= retries:
                    raise
                delay = _retry_after_seconds(error) or min(base_delay * (2**attempt), 120.0)
                await asyncio.sleep(delay)

    async def _execute(self, middleware: Any) -> Any:
        retries = int(os.getenv("ANCHOR_LLM_RATE_LIMIT_RETRIES", "5"))
        base_delay = float(os.getenv("ANCHOR_LLM_RATE_LIMIT_RETRY_SECONDS", "10"))
        kwargs = self._prepared_kwargs()

        for attempt in range(retries + 1):
            try:
                return await self._model.run(self._input, **kwargs).middleware(middleware)
            except Exception as error:
                if not _is_rate_limit(error) or attempt >= retries:
                    raise
                delay = _retry_after_seconds(error) or min(base_delay * (2**attempt), 120.0)
                await asyncio.sleep(delay)

    def _prepared_kwargs(self) -> dict[str, Any]:
        max_tokens = int(os.getenv("ANCHOR_LLM_MAX_TOKENS", "1024"))
        kwargs = dict(self._kwargs)
        kwargs["max_retries"] = 0
        requested_tokens = kwargs.get("max_tokens")
        kwargs["max_tokens"] = max_tokens if requested_tokens is None else min(int(requested_tokens), max_tokens)
        return kwargs

def create_resilient_llm(name: str) -> RateLimitRetryChatModel:
    if name.startswith("groq:"):
        model_id = name.removeprefix("groq:")
        model = GroqCompatibleOpenAIChatModel(
            model_id,
            api_key=os.getenv("GROQ_API_KEY"),
            base_url=os.getenv("GROQ_API_BASE", "https://api.groq.com/openai/v1"),
            tool_call_fallback_via_response_format=False,
            use_strict_tool_schema=False,
            use_strict_model_schema=False,
            tool_choice_support={"none", "single", "auto"},
            reasoning_effort=os.getenv("ANCHOR_LLM_REASONING_EFFORT", "low"),
            allow_prompt_caching=False,
        )
    else:
        model = ChatModel.from_name(name)
    return RateLimitRetryChatModel(model)


def _is_rate_limit(error: Exception) -> bool:
    return any(
        token in text
        for text in _exception_texts(error)
        for token in ("429", "rate limit", "rate_limit_exceeded")
    )


def _retry_after_seconds(error: Exception) -> float | None:
    for text in _exception_texts(error):
        match = re.search(r"retry[- ]after[^0-9]*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
        if not match:
            match = re.search(r"try again in\s+(\d+(?:\.\d+)?)s", text, re.IGNORECASE)
        if match:
            return float(match.group(1))
    return None


def _exception_texts(error: Exception):
    """Yield messages from wrapped provider/framework exceptions once each."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        yield str(current).lower()
        current = current.__cause__ or current.__context__
