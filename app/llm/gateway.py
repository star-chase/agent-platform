"""统一双协议 LLMGateway（Phase 1：重试 + Fallback 降级 + OpenAI 鸭子类型兼容）。"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

import httpx

from app.config import Settings, get_settings
from app.llm.adapters import AnthropicMessagesAdapter, OpenAICompatibleAdapter
from app.llm.cassette import CassetteMode, CassetteStore, compute_request_digest
from app.llm.router import ModelRouter
from app.llm.types import LLMError, LLMResponse, ModelRoute, ProtocolType
from app.retry import is_retryable_error, retry_with_backoff

logger = logging.getLogger(__name__)


def _is_retryable_llm_exception(error: Exception) -> bool:
    if isinstance(error, LLMError):
        return bool(error.retryable)
    return is_retryable_error(error)


class _CompletionsCompatProxy:
    """兼容旧代码 `client.chat.completions.create(...)` 调用形状，内部转发至 LLMGateway。"""

    def __init__(self, gateway: "LLMGateway") -> None:
        self._gateway = gateway

    def create(
        self,
        *,
        model: str | None = None,
        messages: list[Any],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        role: str | None = None,
        tier: str | None = None,
        **_extra: Any,
    ) -> LLMResponse:
        return self._gateway.complete(
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            role=role,
            tier=tier,
            override_model=model,
            max_tokens=max_tokens,
            temperature=temperature,
        )


class _ChatCompatProxy:
    def __init__(self, gateway: "LLMGateway") -> None:
        self.completions = _CompletionsCompatProxy(gateway)


class LLMGateway:
    """多厂商、双协议（O/ + A/）统一调用入口。

    特性：
    - 根据 `role` / `tier` 从 `ModelRouter` 获取主模型与降级链；
    - 单条路由遇到 429 / 5xx / 超时自动执行指数退避重试；
    - 主路由耗尽重试或返回不可恢复错误时，若存在备选路由则自动 Fallback；
    - 同时暴露 `.complete(...)` 与 OpenAI 兼容 `.chat.completions.create(...)`。
    """

    def __init__(
        self,
        router: ModelRouter,
        *,
        max_retries: int = 2,
        retry_base_delay: float = 0.5,
        openai_adapter: OpenAICompatibleAdapter | None = None,
        anthropic_adapter: AnthropicMessagesAdapter | None = None,
        http_client: httpx.Client | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        cassette: CassetteStore | None = None,
    ) -> None:
        self.router = router
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay
        self._adapters = {
            ProtocolType.OPENAI: openai_adapter or OpenAICompatibleAdapter(),
            ProtocolType.ANTHROPIC: anthropic_adapter or AnthropicMessagesAdapter(),
        }
        self._http_client = http_client
        self._sleep_fn = sleep_fn
        self.cassette = cassette
        self.chat = _ChatCompatProxy(self)

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        http_client: httpx.Client | None = None,
        cassette: CassetteStore | None = None,
    ) -> LLMGateway:
        cfg = settings or get_settings()
        return cls(
            router=ModelRouter.from_settings(cfg),
            max_retries=cfg.llm_max_retries,
            retry_base_delay=cfg.llm_retry_base_delay,
            http_client=http_client,
            cassette=cassette,
        )

    def resolve_route(
        self,
        *,
        role: str | None = None,
        tier: str | None = None,
        override_model: str | None = None,
    ) -> ModelRoute:
        return self.router.resolve(role=role, tier=tier, override_model=override_model)[0]

    def _call_single_route(
        self,
        route: ModelRoute,
        messages: list[Any],
        *,
        tools: list[dict[str, Any]] | None,
        tool_choice: Any,
        max_tokens: int | None,
        temperature: float | None,
    ) -> LLMResponse:
        adapter = self._adapters[route.protocol]

        def _once() -> LLMResponse:
            return adapter.complete(
                route,
                messages,
                tools=tools,
                tool_choice=tool_choice,
                max_tokens=max_tokens,
                temperature=temperature,
                http_client=self._http_client,
            )

        return retry_with_backoff(
            _once,
            max_retries=self.max_retries,
            base_delay=self.retry_base_delay,
            sleep_fn=self._sleep_fn,
            jitter_fn=lambda: 0.0,
        )

    def complete(
        self,
        messages: list[Any],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        role: str | None = None,
        tier: str | None = None,
        route: ModelRoute | None = None,
        override_model: str | None = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
    ) -> LLMResponse:
        digest = (
            compute_request_digest(messages, role=role, tools=tools)
            if self.cassette is not None and self.cassette.mode != CassetteMode.OFF
            else ""
        )
        if self.cassette is not None and self.cassette.mode == CassetteMode.REPLAY:
            return self.cassette.replay_llm(role=role, request_digest=digest)

        candidates = (
            [route]
            if route is not None
            else self.router.resolve(role=role, tier=tier, override_model=override_model)
        )
        last_error: Exception | None = None

        for idx, candidate in enumerate(candidates):
            started = time.perf_counter()
            try:
                response = self._call_single_route(
                    candidate,
                    messages,
                    tools=tools,
                    tool_choice=tool_choice,
                    max_tokens=max_tokens,
                    temperature=temperature,
                )
                response.fallback_used = idx > 0
                if self.cassette is not None and self.cassette.mode == CassetteMode.RECORD:
                    self.cassette.record_llm(
                        role=role,
                        tier=tier,
                        request_digest=digest,
                        response=response,
                    )
                duration_ms = int((time.perf_counter() - started) * 1000)
                logger.info(
                    "llm_call_completed",
                    extra={
                        "provider": response.provider,
                        "protocol": response.protocol.value,
                        "model": response.model,
                        "role": role,
                        "tier": tier,
                        "duration_ms": duration_ms,
                        "input_tokens": response.usage.prompt_tokens,
                        "output_tokens": response.usage.completion_tokens,
                        "cached_input_tokens": response.usage.prompt_cache_hit_tokens,
                        "fallback_used": response.fallback_used,
                    },
                )
                return response
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                has_next = idx + 1 < len(candidates)
                if has_next:
                    next_route = candidates[idx + 1]
                    logger.warning(
                        "llm_route_fallback",
                        extra={
                            "failed_provider": candidate.provider,
                            "failed_model": candidate.model,
                            "next_provider": next_route.provider,
                            "next_model": next_route.model,
                            "error": str(exc),
                        },
                    )
                    continue
                raise

        assert last_error is not None
        raise last_error
