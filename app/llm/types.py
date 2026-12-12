"""双协议 LLM 统一类型定义（Phase 1：OpenAI `O/` + Anthropic `A/`）。

设计目标：
- 对外暴露强类型字段（`provider`、`protocol`、`model`、`usage`、`message`），同时保持与
  OpenAI SDK `response.choices[0].message` / `response.usage` 的鸭子类型兼容；
- 这样既有执行器（`AgentFCPersistentExecutor`）、规划器（`PlannerAgent`）与单测 `FakeClient`
  零摩擦共存，且底层无论走 OpenAI 兼容端点还是 Anthropic Messages 端点都能落库精准计费。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ProtocolType(str, Enum):
    OPENAI = "openai"          # O/：OpenAI Chat Completions 兼容协议（OpenAI / DeepSeek / OpenRouter / vLLM）
    ANTHROPIC = "anthropic"    # A/：Anthropic Messages API 协议（Claude / DeepSeek Anthropic 端点）


class LLMError(RuntimeError):
    """统一的 LLM 调用异常，携带 status_code 供 retry_with_backoff 与 Fallback 判定。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        provider: str = "",
        model: str = "",
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.provider = provider
        self.model = model
        if retryable is None:
            self.retryable = status_code == 429 or (status_code is not None and status_code >= 500)
        else:
            self.retryable = retryable


@dataclass(frozen=True)
class ModelRoute:
    """单条模型路由目标配置。"""

    provider: str
    protocol: ProtocolType
    model: str
    base_url: str
    api_key: str | None = None
    max_tokens: int = 2048
    temperature: float | None = None
    timeout_seconds: float = 60.0
    anthropic_version: str = "2023-06-01"
    enable_prompt_cache: bool = True
    extra_headers: dict[str, str] = field(default_factory=dict)

    @property
    def route_key(self) -> tuple[str, str, str]:
        return (self.provider, self.protocol.value, self.model)


@dataclass
class CanonicalToolFunction:
    name: str
    arguments: str

    def model_dump(self) -> dict[str, Any]:
        return {"name": self.name, "arguments": self.arguments}


@dataclass
class CanonicalToolCall:
    id: str
    function: CanonicalToolFunction
    type: str = "function"

    def model_dump(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "type": self.type,
            "function": self.function.model_dump(),
        }


@dataclass
class CanonicalMessage:
    role: str = "assistant"
    content: str | None = None
    tool_calls: list[CanonicalToolCall] | None = None
    reasoning_content: str | None = None

    def model_dump(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "role": self.role,
            "content": self.content,
        }
        if self.tool_calls:
            payload["tool_calls"] = [tc.model_dump() for tc in self.tool_calls]
        if self.reasoning_content:
            payload["reasoning_content"] = self.reasoning_content
        return payload


@dataclass
class CanonicalChoice:
    message: CanonicalMessage
    finish_reason: str | None = None
    index: int = 0


@dataclass
class CanonicalUsage:
    """统一用量结构（同时兼容 OpenAI 与 Anthropic 的缓存字段语义）。

    约定：
    - `prompt_tokens` 始终代表**总输入 token**（对于 Anthropic = input_tokens + cache_read + cache_creation）；
    - `prompt_cache_hit_tokens` 代表**缓存命中的输入 token**（DeepSeek `prompt_cache_hit_tokens` /
      OpenAI `prompt_tokens_details.cached_tokens` / Anthropic `cache_read_input_tokens`）；
    - `cache_creation_input_tokens` 额外保留 Anthropic 缓存写入 token 供精细观测。
    """

    prompt_tokens: int = 0
    completion_tokens: int = 0
    prompt_cache_hit_tokens: int = 0
    cache_creation_input_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def prompt_tokens_details(self) -> dict[str, int]:
        return {"cached_tokens": self.prompt_cache_hit_tokens}


@dataclass
class LLMResponse:
    """统一 LLM 响应对象（同时提供 `.choices[0].message` 与 `.provider/.protocol/.model`）。"""

    provider: str
    protocol: ProtocolType
    model: str
    message: CanonicalMessage
    usage: CanonicalUsage
    finish_reason: str | None = None
    raw: dict[str, Any] | None = None
    fallback_used: bool = False

    @property
    def choices(self) -> list[CanonicalChoice]:
        return [CanonicalChoice(message=self.message, finish_reason=self.finish_reason, index=0)]
