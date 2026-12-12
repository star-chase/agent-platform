"""双协议多模型 LLM 网关层（Phase 1：OpenAI `O/` + Anthropic `A/`）。"""

from app.llm.adapters import (
    AnthropicMessagesAdapter,
    OpenAICompatibleAdapter,
    translate_messages_to_anthropic,
    translate_tool_choice_to_anthropic,
    translate_tools_to_anthropic,
)
from app.llm.cassette import (
    CassetteMissError,
    CassetteMode,
    CassetteStore,
    DEFAULT_REPLAYABLE_TOOLS,
    compute_request_digest,
)
from app.llm.gateway import LLMGateway
from app.llm.router import ModelRouter, route_from_dict
from app.llm.types import (
    CanonicalChoice,
    CanonicalMessage,
    CanonicalToolCall,
    CanonicalToolFunction,
    CanonicalUsage,
    LLMError,
    LLMResponse,
    ModelRoute,
    ProtocolType,
)

__all__ = [
    "AnthropicMessagesAdapter",
    "CanonicalChoice",
    "CanonicalMessage",
    "CanonicalToolCall",
    "CanonicalToolFunction",
    "CanonicalUsage",
    "CassetteMissError",
    "CassetteMode",
    "CassetteStore",
    "DEFAULT_REPLAYABLE_TOOLS",
    "LLMError",
    "LLMGateway",
    "LLMResponse",
    "ModelRoute",
    "ModelRouter",
    "OpenAICompatibleAdapter",
    "ProtocolType",
    "compute_request_digest",
    "route_from_dict",
    "translate_messages_to_anthropic",
    "translate_tool_choice_to_anthropic",
    "translate_tools_to_anthropic",
]
