"""双协议 HTTP 适配器：OpenAI 兼容（`O/`）与 Anthropic Messages（`A/`）。

设计原则：
1. 复用 `build_safe_httpx_client`，免疫 WSL `NO_PROXY=::1` 等代理环境坑；
2. 不额外引入重型 SDK 依赖，直接用清晰可测试的协议翻译层处理两套规范差异；
3. Anthropic 协议完整支持：
   - 顶层 `system` 块 + `cache_control: {"type": "ephemeral"}` Prefix KV-Cache 断点；
   - `assistant(tool_calls)` ↔ `tool_use`、`role=tool` ↔ `user[tool_result]` 自动转换；
   - 相邻 `user` 消息自动合并（确保压缩摘要、审批注入、无进展提示永不违反 Anthropic 交替角色约束）；
   - `usage` 总输入与 `cache_read_input_tokens` / `cache_creation_input_tokens` 精确归一化。
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.deepseek_tools import build_safe_httpx_client
from app.llm.types import (
    CanonicalMessage,
    CanonicalToolCall,
    CanonicalToolFunction,
    CanonicalUsage,
    LLMError,
    LLMResponse,
    ModelRoute,
    ProtocolType,
)


def _normalize_message_dict(msg: Any) -> dict[str, Any]:
    if isinstance(msg, dict):
        return msg
    if hasattr(msg, "model_dump"):
        return msg.model_dump()
    result: dict[str, Any] = {
        "role": getattr(msg, "role", "assistant"),
        "content": getattr(msg, "content", None),
    }
    tool_calls = getattr(msg, "tool_calls", None)
    if tool_calls:
        serialized = []
        for tc in tool_calls:
            if isinstance(tc, dict):
                serialized.append(tc)
            elif hasattr(tc, "model_dump"):
                serialized.append(tc.model_dump())
            else:
                fn = getattr(tc, "function", None)
                serialized.append({
                    "id": getattr(tc, "id", ""),
                    "type": getattr(tc, "type", "function"),
                    "function": {
                        "name": getattr(fn, "name", "") if fn else "",
                        "arguments": getattr(fn, "arguments", "{}") if fn else "{}",
                    },
                })
        result["tool_calls"] = serialized
    reasoning = getattr(msg, "reasoning_content", None)
    if reasoning:
        result["reasoning_content"] = reasoning
    return result


def _extract_error_detail(response: httpx.Response) -> str:
    try:
        data = response.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err)
            return str(data.get("message") or data.get("detail") or data)
    except Exception:  # noqa: BLE001
        pass
    return response.text.strip()[:400]


# ---------------------------------------------------------------------------
# O/ OpenAI-Compatible Adapter (Chat Completions)
# ---------------------------------------------------------------------------

def _openai_endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _parse_openai_response(data: dict[str, Any], route: ModelRoute) -> LLMResponse:
    choices = data.get("choices") or []
    if not choices:
        raise LLMError(
            f"OpenAI 协议响应缺少 choices 字段（model={route.model}）",
            provider=route.provider,
            model=route.model,
            retryable=True,
        )
    first = choices[0] or {}
    raw_msg = first.get("message") or {}

    raw_calls = raw_msg.get("tool_calls") or []
    tool_calls: list[CanonicalToolCall] | None = None
    if raw_calls:
        tool_calls = []
        for idx, tc in enumerate(raw_calls):
            fn = tc.get("function") or {}
            args = fn.get("arguments", "{}")
            if not isinstance(args, str):
                args = json.dumps(args, ensure_ascii=False)
            tool_calls.append(
                CanonicalToolCall(
                    id=str(tc.get("id") or f"call_{idx}"),
                    type=str(tc.get("type") or "function"),
                    function=CanonicalToolFunction(
                        name=str(fn.get("name") or ""),
                        arguments=args,
                    ),
                )
            )

    message = CanonicalMessage(
        role=str(raw_msg.get("role") or "assistant"),
        content=raw_msg.get("content"),
        tool_calls=tool_calls,
        reasoning_content=raw_msg.get("reasoning_content"),
    )

    raw_usage = data.get("usage") or {}
    prompt_tokens = int(raw_usage.get("prompt_tokens") or 0)
    completion_tokens = int(raw_usage.get("completion_tokens") or 0)
    cached = raw_usage.get("prompt_cache_hit_tokens")
    if cached is None:
        details = raw_usage.get("prompt_tokens_details") or {}
        if isinstance(details, dict):
            cached = details.get("cached_tokens", 0)
    cached_tokens = max(0, min(int(cached or 0), prompt_tokens))

    usage = CanonicalUsage(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        prompt_cache_hit_tokens=cached_tokens,
    )
    return LLMResponse(
        provider=route.provider,
        protocol=ProtocolType.OPENAI,
        model=str(data.get("model") or route.model),
        message=message,
        usage=usage,
        finish_reason=first.get("finish_reason"),
        raw=data,
    )


class OpenAICompatibleAdapter:
    """OpenAI Chat Completions 兼容协议适配器（`O/`）。"""

    def complete(
        self,
        route: ModelRoute,
        messages: list[Any],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        http_client: httpx.Client | None = None,
    ) -> LLMResponse:
        if not route.api_key:
            raise LLMError(
                f"未配置 {route.provider} API Key，无法调用模型 {route.model}",
                status_code=401,
                provider=route.provider,
                model=route.model,
                retryable=False,
            )

        payload: dict[str, Any] = {
            "model": route.model,
            "messages": [_normalize_message_dict(m) for m in messages],
            "max_tokens": int(max_tokens if max_tokens is not None else route.max_tokens),
        }
        effective_temp = temperature if temperature is not None else route.temperature
        if effective_temp is not None:
            payload["temperature"] = effective_temp
        if tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice

        headers = {
            "Authorization": f"Bearer {route.api_key}",
            "Content-Type": "application/json",
            **route.extra_headers,
        }
        endpoint = _openai_endpoint(route.base_url)

        owned = http_client is None
        client = http_client or build_safe_httpx_client(timeout=route.timeout_seconds)
        try:
            response = client.post(endpoint, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"LLM 请求超时（provider={route.provider}, model={route.model}）：{exc}",
                provider=route.provider,
                model=route.model,
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(
                f"LLM 网络异常（provider={route.provider}, model={route.model}）：{exc}",
                provider=route.provider,
                model=route.model,
                retryable=True,
            ) from exc
        finally:
            if owned:
                client.close()

        if response.status_code != 200:
            detail = _extract_error_detail(response)
            raise LLMError(
                f"LLM 接口错误 HTTP {response.status_code}（provider={route.provider}, model={route.model}）：{detail}",
                status_code=response.status_code,
                provider=route.provider,
                model=route.model,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError(
                f"LLM 响应非合法 JSON（provider={route.provider}, model={route.model}）",
                provider=route.provider,
                model=route.model,
                retryable=True,
            ) from exc
        return _parse_openai_response(data, route)


# ---------------------------------------------------------------------------
# A/ Anthropic Messages Adapter
# ---------------------------------------------------------------------------

def _anthropic_endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/messages"):
        return base
    if base.endswith("/v1"):
        return f"{base}/messages"
    return f"{base}/v1/messages"


def _parse_json_object_args(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, dict):
        return raw_args
    if not raw_args:
        return {}
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                return parsed
            return {"_value": parsed}
        except json.JSONDecodeError:
            return {"_raw": raw_args}
    return {"_value": raw_args}


def translate_tools_to_anthropic(
    tools: list[dict[str, Any]], *, enable_prompt_cache: bool = True
) -> list[dict[str, Any]]:
    """把 OpenAI Function Calling 工具数组转为 Anthropic `tools` 格式（并挂载末尾缓存断点）。"""
    translated: list[dict[str, Any]] = []
    for item in tools:
        fn = item.get("function") if item.get("type") == "function" else item
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        input_schema = fn.get("parameters") or fn.get("input_schema") or {"type": "object", "properties": {}}
        translated.append({
            "name": fn["name"],
            "description": fn.get("description") or "",
            "input_schema": input_schema,
        })
    if translated and enable_prompt_cache:
        translated[-1] = {**translated[-1], "cache_control": {"type": "ephemeral"}}
    return translated


def translate_tool_choice_to_anthropic(tool_choice: Any) -> dict[str, Any] | None:
    if tool_choice is None:
        return None
    if isinstance(tool_choice, str):
        if tool_choice == "auto":
            return {"type": "auto"}
        if tool_choice == "required":
            return {"type": "any"}
        if tool_choice == "none":
            return None
    if isinstance(tool_choice, dict):
        if tool_choice.get("type") == "function":
            fn_name = (tool_choice.get("function") or {}).get("name")
            if fn_name:
                return {"type": "tool", "name": fn_name}
        if tool_choice.get("type") in ("auto", "any", "tool"):
            return tool_choice
    return None


def _append_anthropic_message(
    out: list[dict[str, Any]], role: str, blocks: list[dict[str, Any]]
) -> None:
    """追加消息并在同角色连续出现时合并 content blocks，保证 Anthropic 严格交替约束。"""
    if not blocks:
        return
    if out and out[-1]["role"] == role:
        out[-1]["content"].extend(blocks)
    else:
        out.append({"role": role, "content": list(blocks)})


def translate_messages_to_anthropic(
    messages: list[Any], *, enable_prompt_cache: bool = True
) -> tuple[list[dict[str, Any]] | None, list[dict[str, Any]]]:
    """把规范消息序列转为 Anthropic `(system_blocks, messages)`。"""
    system_texts: list[str] = []
    anth_messages: list[dict[str, Any]] = []

    for raw in messages:
        msg = _normalize_message_dict(raw)
        role = str(msg.get("role") or "user")
        content = msg.get("content")

        if role == "system":
            if content:
                system_texts.append(str(content))
            continue

        if role == "tool":
            tool_call_id = str(msg.get("tool_call_id") or "")
            tool_text = "" if content is None else str(content)
            _append_anthropic_message(
                anth_messages,
                "user",
                [{
                    "type": "tool_result",
                    "tool_call_id": tool_call_id,
                    "content": tool_text,
                }],
            )
            continue

        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            if content:
                blocks.append({"type": "text", "text": str(content)})
            for idx, tc in enumerate(msg.get("tool_calls") or []):
                fn = tc.get("function") or {}
                blocks.append({
                    "type": "tool_use",
                    "id": str(tc.get("id") or f"toolu_{idx}"),
                    "name": str(fn.get("name") or ""),
                    "input": _parse_json_object_args(fn.get("arguments")),
                })
            if not blocks:
                blocks.append({"type": "text", "text": ""})
            _append_anthropic_message(anth_messages, "assistant", blocks)
            continue

        # user（或其他非 system/assistant/tool 角色归一为 user）
        if isinstance(content, list):
            blocks = content
        else:
            blocks = [{"type": "text", "text": "" if content is None else str(content)}]
        _append_anthropic_message(anth_messages, "user", blocks)

    # Anthropic 要求首条消息必须是 user
    if not anth_messages:
        anth_messages.append({"role": "user", "content": [{"type": "text", "text": "请继续。"}]})

    system_blocks: list[dict[str, Any]] | None = None
    if system_texts:
        system_blocks = [{"type": "text", "text": "\n\n".join(system_texts)}]
        if enable_prompt_cache:
            system_blocks[-1]["cache_control"] = {"type": "ephemeral"}

    return system_blocks, anth_messages


def _parse_anthropic_response(data: dict[str, Any], route: ModelRoute) -> LLMResponse:
    content_blocks = data.get("content") or []
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    tool_calls: list[CanonicalToolCall] = []

    for idx, block in enumerate(content_blocks):
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text = block.get("text")
            if text:
                text_parts.append(str(text))
        elif btype == "thinking":
            thinking = block.get("thinking")
            if thinking:
                thinking_parts.append(str(thinking))
        elif btype == "tool_use":
            args_json = json.dumps(block.get("input") or {}, ensure_ascii=False)
            tool_calls.append(
                CanonicalToolCall(
                    id=str(block.get("id") or f"toolu_{idx}"),
                    type="function",
                    function=CanonicalToolFunction(
                        name=str(block.get("name") or ""),
                        arguments=args_json,
                    ),
                )
            )

    message = CanonicalMessage(
        role="assistant",
        content="\n".join(text_parts) if text_parts else None,
        tool_calls=tool_calls or None,
        reasoning_content="\n".join(thinking_parts) if thinking_parts else None,
    )

    raw_usage = data.get("usage") or {}
    uncached_input = int(raw_usage.get("input_tokens") or 0)
    cache_read = int(raw_usage.get("cache_read_input_tokens") or 0)
    cache_creation = int(raw_usage.get("cache_creation_input_tokens") or 0)
    total_input = uncached_input + cache_read + cache_creation
    output_tokens = int(raw_usage.get("output_tokens") or 0)

    usage = CanonicalUsage(
        prompt_tokens=total_input,
        completion_tokens=output_tokens,
        prompt_cache_hit_tokens=cache_read,
        cache_creation_input_tokens=cache_creation,
    )

    return LLMResponse(
        provider=route.provider,
        protocol=ProtocolType.ANTHROPIC,
        model=str(data.get("model") or route.model),
        message=message,
        usage=usage,
        finish_reason=data.get("stop_reason"),
        raw=data,
    )


class AnthropicMessagesAdapter:
    """Anthropic Messages API 协议适配器（`A/`）。"""

    def complete(
        self,
        route: ModelRoute,
        messages: list[Any],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
        max_tokens: int | None = None,
        temperature: float | None = None,
        http_client: httpx.Client | None = None,
    ) -> LLMResponse:
        if not route.api_key:
            raise LLMError(
                f"未配置 {route.provider} API Key，无法调用 Anthropic 协议模型 {route.model}",
                status_code=401,
                provider=route.provider,
                model=route.model,
                retryable=False,
            )

        system_blocks, anth_messages = translate_messages_to_anthropic(
            messages, enable_prompt_cache=route.enable_prompt_cache
        )
        payload: dict[str, Any] = {
            "model": route.model,
            "messages": anth_messages,
            "max_tokens": int(max_tokens if max_tokens is not None else route.max_tokens),
        }
        if system_blocks:
            payload["system"] = system_blocks
        effective_temp = temperature if temperature is not None else route.temperature
        if effective_temp is not None:
            payload["temperature"] = effective_temp

        if tools:
            anth_tools = translate_tools_to_anthropic(
                tools, enable_prompt_cache=route.enable_prompt_cache
            )
            if anth_tools:
                payload["tools"] = anth_tools
                anth_choice = translate_tool_choice_to_anthropic(tool_choice)
                if anth_choice is not None:
                    payload["tool_choice"] = anth_choice

        headers = {
            "x-api-key": route.api_key,
            "anthropic-version": route.anthropic_version,
            "content-type": "application/json",
            **route.extra_headers,
        }
        endpoint = _anthropic_endpoint(route.base_url)

        owned = http_client is None
        client = http_client or build_safe_httpx_client(timeout=route.timeout_seconds)
        try:
            response = client.post(endpoint, headers=headers, json=payload)
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"Anthropic 请求超时（provider={route.provider}, model={route.model}）：{exc}",
                provider=route.provider,
                model=route.model,
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(
                f"Anthropic 网络异常（provider={route.provider}, model={route.model}）：{exc}",
                provider=route.provider,
                model=route.model,
                retryable=True,
            ) from exc
        finally:
            if owned:
                client.close()

        if response.status_code != 200:
            detail = _extract_error_detail(response)
            raise LLMError(
                f"Anthropic 接口错误 HTTP {response.status_code}（provider={route.provider}, model={route.model}）：{detail}",
                status_code=response.status_code,
                provider=route.provider,
                model=route.model,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError(
                f"Anthropic 响应非合法 JSON（provider={route.provider}, model={route.model}）",
                provider=route.provider,
                model=route.model,
                retryable=True,
            ) from exc
        return _parse_anthropic_response(data, route)
