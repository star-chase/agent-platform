"""LLM 与外部工具轨迹录制/回放子系统（Phase 4 Cassette Record & Replay）。

设计要点：
1. **零密钥落盘**：仅录制规范化消息摘要、模型响应（文本/tool_calls/usage）与指定外部联网工具输出，
   绝不写入 API Key / Authorization 头；
2. **局部真实执行（Hybrid Replay）**：回放模式下，仅对 LLM 调用与外部非确定性工具
   （默认 `deepseek_web_search`、`deepseek_web_fetch`）返回录制结果，本地确定性工具
   （广告法合规引擎、预算测算、品牌记忆隔离、策略审批门）依然 100% 真实运行，确保 CI 能立刻捕获逻辑退化；
3. **线程安全与容错匹配**：支持并行 DAG 节点与并发工具调用；LLM 回放优先按 `(role, digest)` 精确匹配，
   再回落到同 `role` 顺序队列，兼容时间戳/UUID 变化。
"""

from __future__ import annotations

import hashlib
import json
import threading
from enum import Enum
from pathlib import Path
from typing import Any

from app.db import utc_now_ms
from app.llm.types import (
    CanonicalMessage,
    CanonicalToolCall,
    CanonicalToolFunction,
    CanonicalUsage,
    LLMResponse,
    ProtocolType,
)

DEFAULT_REPLAYABLE_TOOLS: frozenset[str] = frozenset({
    "deepseek_web_search",
    "deepseek_web_fetch",
})


class CassetteMode(str, Enum):
    OFF = "off"
    RECORD = "record"
    REPLAY = "replay"


class CassetteMissError(RuntimeError):
    """回放模式下找不到对应的已录制交互。"""


def compute_request_digest(
    messages: list[Any],
    *,
    role: str | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> str:
    """为单次 LLM 请求生成稳定摘要（仅用于回放精确匹配，不存敏感密钥）。"""
    normalized_msgs = []
    for msg in messages:
        if isinstance(msg, dict):
            normalized_msgs.append({"role": msg.get("role"), "content": str(msg.get("content") or "")[:500]})
        else:
            normalized_msgs.append({
                "role": getattr(msg, "role", None),
                "content": str(getattr(msg, "content", None) or "")[:500],
            })
    tool_names = [
        (t.get("function") or {}).get("name")
        for t in (tools or [])
        if isinstance(t, dict)
    ]
    payload = json.dumps(
        {"role": role, "tools": tool_names, "messages": normalized_msgs},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def serialize_llm_response(response: LLMResponse) -> dict[str, Any]:
    return {
        "provider": response.provider,
        "protocol": response.protocol.value,
        "model": response.model,
        "finish_reason": response.finish_reason,
        "fallback_used": bool(response.fallback_used),
        "message": response.message.model_dump(),
        "usage": {
            "prompt_tokens": response.usage.prompt_tokens,
            "completion_tokens": response.usage.completion_tokens,
            "prompt_cache_hit_tokens": response.usage.prompt_cache_hit_tokens,
            "cache_creation_input_tokens": response.usage.cache_creation_input_tokens,
        },
    }


def deserialize_llm_response(data: dict[str, Any]) -> LLMResponse:
    raw_msg = data.get("message") or {}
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
                    id=str(tc.get("id") or f"call_replay_{idx}"),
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
    usage = CanonicalUsage(
        prompt_tokens=int(raw_usage.get("prompt_tokens") or 0),
        completion_tokens=int(raw_usage.get("completion_tokens") or 0),
        prompt_cache_hit_tokens=int(raw_usage.get("prompt_cache_hit_tokens") or 0),
        cache_creation_input_tokens=int(raw_usage.get("cache_creation_input_tokens") or 0),
    )
    return LLMResponse(
        provider=str(data.get("provider") or "replay"),
        protocol=ProtocolType(str(data.get("protocol") or "openai")),
        model=str(data.get("model") or "deepseek-v4-flash"),
        message=message,
        usage=usage,
        finish_reason=data.get("finish_reason"),
        fallback_used=bool(data.get("fallback_used", False)),
    )


class CassetteStore:
    """线程安全的 LLM & 外部工具录制/回放磁带。"""

    def __init__(
        self,
        *,
        mode: CassetteMode = CassetteMode.OFF,
        scenario_id: str = "",
        llm_interactions: list[dict[str, Any]] | None = None,
        tool_interactions: list[dict[str, Any]] | None = None,
        replayable_tools: frozenset[str] | set[str] | None = None,
        recorded_at: str | None = None,
    ) -> None:
        self.mode = mode
        self.scenario_id = scenario_id
        self.recorded_at = recorded_at or utc_now_ms()
        self.llm_interactions: list[dict[str, Any]] = list(llm_interactions or [])
        self.tool_interactions: list[dict[str, Any]] = list(tool_interactions or [])
        self.replayable_tools: frozenset[str] = (
            frozenset(replayable_tools)
            if replayable_tools is not None
            else DEFAULT_REPLAYABLE_TOOLS
        )
        self._lock = threading.Lock()
        self._consumed_llm: set[int] = set()
        self._consumed_tools: set[int] = set()

    def should_replay_tool(self, tool_name: str) -> bool:
        return self.mode == CassetteMode.REPLAY and tool_name in self.replayable_tools

    def should_record_tool(self, tool_name: str) -> bool:
        return self.mode == CassetteMode.RECORD and tool_name in self.replayable_tools

    def record_llm(
        self,
        *,
        role: str | None,
        tier: str | None,
        request_digest: str,
        response: LLMResponse,
    ) -> None:
        with self._lock:
            self.llm_interactions.append({
                "index": len(self.llm_interactions),
                "role": role,
                "tier": tier,
                "request_digest": request_digest,
                "response": serialize_llm_response(response),
            })

    def replay_llm(
        self,
        *,
        role: str | None,
        request_digest: str,
    ) -> LLMResponse:
        with self._lock:
            # 1. 优先 (role, request_digest) 精确命中
            for idx, entry in enumerate(self.llm_interactions):
                if idx in self._consumed_llm:
                    continue
                if entry.get("role") == role and entry.get("request_digest") == request_digest:
                    self._consumed_llm.add(idx)
                    return deserialize_llm_response(entry["response"])

            # 2. 次选同 role 的下一条未消费记录（容忍 prompt 中动态 artifact_id/时间戳差异）
            for idx, entry in enumerate(self.llm_interactions):
                if idx in self._consumed_llm:
                    continue
                if entry.get("role") == role:
                    self._consumed_llm.add(idx)
                    return deserialize_llm_response(entry["response"])

            # 3. 兜底按全局顺序消费下一条
            for idx, entry in enumerate(self.llm_interactions):
                if idx not in self._consumed_llm:
                    self._consumed_llm.add(idx)
                    return deserialize_llm_response(entry["response"])

        raise CassetteMissError(
            f"Cassette({self.scenario_id}) 回放耗尽：找不到 role={role!r} 的录制 LLM 响应"
        )

    def record_tool(
        self,
        tool_name: str,
        args: dict[str, Any],
        output: str,
        *,
        ok: bool = True,
    ) -> None:
        with self._lock:
            self.tool_interactions.append({
                "index": len(self.tool_interactions),
                "tool_name": tool_name,
                "args": args,
                "output": output,
                "ok": ok,
            })

    def replay_tool(self, tool_name: str, args: dict[str, Any]) -> tuple[str, bool]:
        canonical_args = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
        with self._lock:
            # 1. 优先 (tool_name, args) 精确匹配
            for idx, entry in enumerate(self.tool_interactions):
                if idx in self._consumed_tools:
                    continue
                if entry.get("tool_name") == tool_name:
                    rec_args = json.dumps(
                        entry.get("args") or {}, sort_keys=True, ensure_ascii=False, default=str
                    )
                    if rec_args == canonical_args:
                        self._consumed_tools.add(idx)
                        return str(entry.get("output") or ""), bool(entry.get("ok", True))

            # 2. 次选同 tool_name 的下一条未消费记录
            for idx, entry in enumerate(self.tool_interactions):
                if idx in self._consumed_tools:
                    continue
                if entry.get("tool_name") == tool_name:
                    self._consumed_tools.add(idx)
                    return str(entry.get("output") or ""), bool(entry.get("ok", True))

        raise CassetteMissError(
            f"Cassette({self.scenario_id}) 回放耗尽：找不到工具 {tool_name!r} 的录制结果"
        )

    def to_dict(self) -> dict[str, Any]:
        with self._lock:
            return {
                "version": 1,
                "scenario_id": self.scenario_id,
                "recorded_at": self.recorded_at,
                "replayable_tools": sorted(self.replayable_tools),
                "llm_interactions": list(self.llm_interactions),
                "tool_interactions": list(self.tool_interactions),
            }

    def save(self, path: str | Path) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return target

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        mode: CassetteMode = CassetteMode.REPLAY,
    ) -> CassetteStore:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(
            mode=mode,
            scenario_id=str(data.get("scenario_id") or Path(path).stem),
            llm_interactions=data.get("llm_interactions") or [],
            tool_interactions=data.get("tool_interactions") or [],
            replayable_tools=set(data.get("replayable_tools") or DEFAULT_REPLAYABLE_TOOLS),
            recorded_at=data.get("recorded_at"),
        )
