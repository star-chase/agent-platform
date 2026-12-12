"""上下文压缩与工具大输出截断（Context Compaction）。

对照 docs/harness-dsh.md 的结论，只做两件高杠杆的事，不改数据库表结构、不上独立压缩服务：
1. 工具输出超阈值时截断并附带回读指针，完整原文仍留在 SQLite steps.observation，
   模型可按需调用 read_tool_output(step, tool_index, offset, limit) 分段回读；
2. 接近上下文窗口阈值时，把早期消息摘要为一条紧凑上下文，**严格禁止拆开一对
   assistant(tool_calls) 与其配对的 role=tool 消息**（toolPairingBalanced 不变量）。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any, Callable

from app.db import connect as connect_db

logger = logging.getLogger(__name__)

# 控制面只读工具：仅在当前任务至少发生过一次工具输出截断后才动态挂入 tools，
# 常规短输出任务零 schema token 成本，也不影响既有角色档案测试。
READ_TOOL_OUTPUT_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "read_tool_output",
        "description": (
            "按偏移量回读此前被截断的工具完整输出。"
            "仅当某条工具结果提示被截断且你需要查看省略区间时调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "step": {"type": "integer", "description": "被截断工具结果所在的 step 编号（从 1 开始）"},
                "tool_index": {
                    "type": "integer",
                    "description": "同一轮并行调用多个工具时的下标（从 0 开始，默认 0）",
                },
                "offset": {"type": "integer", "description": "起始字符偏移量（从 0 开始，默认 0）"},
                "limit": {"type": "integer", "description": "本次读取的字符数上限（默认 2000）"},
            },
            "required": ["step"],
        },
    },
}

COMPACTION_SYSTEM_PROMPT = (
    "你是 Agent 运行时的上下文压缩器。请把下面较早的交互记录压缩成一份简洁、准确的工作备忘录。\n"
    "要求：\n"
    "1. 保留所有已查明的关键事实、精确数值、实体名、工具调用结论与尚未解决的子问题；\n"
    "2. 删除重复信息、冗长噪音和过程性寒暄；\n"
    "3. 控制在 400 字以内，使用清晰的分点列表，不要编造原文中没有的信息。"
)


@dataclass(frozen=True)
class CompactionResult:
    messages: list[Any]
    compacted: bool
    before_chars: int
    after_chars: int
    compacted_groups: int = 0
    summary: str = ""


def truncate_tool_output(
    text: str,
    max_chars: int,
    *,
    step: int,
    tool_index: int = 0,
) -> tuple[str, bool]:
    """超阈值截断工具输出并附带回读指针，返回 (处理后文本, 是否发生截断)。"""
    raw = str(text)
    if max_chars <= 0 or len(raw) <= max_chars:
        return raw, False

    total = len(raw)
    # 先用占位计算提示语长度，再按剩余预算分配首尾保留区间（70% 头部 + 30% 尾部）
    probe_notice = (
        f"\n... [已截断：原始 {total} 字符，省略 {total} 字符；"
        f"如需查看完整区间，可调用 read_tool_output(step={step}, tool_index={tool_index}, "
        f"offset={total}, limit=2000)] ...\n"
    )
    available = max_chars - len(probe_notice)
    if available <= 40:
        # 极端小阈值兜底：仍保证不超过 max_chars 且尽量保留指针
        short_notice = f"... [截断: step={step}, tool_index={tool_index}, len={total}]"
        head_budget = max(0, max_chars - len(short_notice))
        if head_budget == 0:
            return short_notice[:max_chars], True
        return raw[:head_budget] + short_notice, True

    head_len = int(available * 0.7)
    tail_len = available - head_len
    omitted = total - head_len - tail_len
    notice = (
        f"\n... [已截断：原始 {total} 字符，省略 {omitted} 字符；"
        f"如需查看完整区间，可调用 read_tool_output(step={step}, tool_index={tool_index}, "
        f"offset={head_len}, limit=2000)] ...\n"
    )
    tail_part = raw[-tail_len:] if tail_len > 0 else ""
    result = f"{raw[:head_len]}{notice}{tail_part}"
    return result[:max_chars], True


def read_persisted_tool_output(
    db_path: str | None,
    task_id: str | None,
    step: int,
    tool_index: int = 0,
    offset: int = 0,
    limit: int = 2000,
    *,
    max_limit: int = 4000,
) -> str:
    """从 SQLite steps.observation 按区间回读完整工具输出。"""
    if not task_id:
        return "错误：当前任务尚未落库，无法回读工具输出。"
    if not isinstance(step, int) or step < 1:
        return "错误：step 必须是 >= 1 的整数。"
    if not isinstance(tool_index, int) or tool_index < 0:
        return "错误：tool_index 必须是 >= 0 的整数。"
    if not isinstance(offset, int) or offset < 0:
        return "错误：offset 必须是 >= 0 的整数。"
    if not isinstance(limit, int) or limit < 1:
        return "错误：limit 必须是 >= 1 的整数。"

    effective_limit = min(limit, max_limit)
    conn = connect_db(db_path)
    try:
        row = conn.execute(
            "SELECT observation, llm_message_json FROM steps "
            "WHERE task_id = ? AND iteration = ? AND type = 'tool_call'",
            (task_id, step),
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        return f"错误：未找到 step={step} 的工具调用记录。"

    observation, llm_message_json = row
    if observation is None:
        return f"错误：step={step} 没有保存工具输出。"

    tool_calls_count = 1
    if llm_message_json:
        try:
            msg_dict = json.loads(llm_message_json)
            tool_calls_count = max(1, len(msg_dict.get("tool_calls") or []))
        except json.JSONDecodeError:
            tool_calls_count = 1

    if tool_calls_count > 1:
        try:
            observations = json.loads(observation)
        except json.JSONDecodeError:
            observations = [observation]
    else:
        observations = [observation]

    if tool_index >= len(observations):
        return f"错误：step={step} 仅有 {len(observations)} 个工具输出，tool_index={tool_index} 越界。"

    full_text = str(observations[tool_index])
    total = len(full_text)
    if offset >= total:
        return f"已到达输出末尾（原始总长度 {total} 字符，请求 offset={offset}）。"

    end = min(total, offset + effective_limit)
    chunk = full_text[offset:end]
    remaining = total - end
    footer = (
        f"\n[回读范围 {offset}:{end} / 共 {total} 字符；剩余 {remaining} 字符]"
        if remaining > 0
        else f"\n[回读范围 {offset}:{end} / 共 {total} 字符；已读完]"
    )
    return chunk + footer


def _get_role(msg: Any) -> str:
    if isinstance(msg, dict):
        return str(msg.get("role", ""))
    role = getattr(msg, "role", None)
    if role:
        return str(role)
    if hasattr(msg, "model_dump"):
        dumped = msg.model_dump()
        if isinstance(dumped, dict) and dumped.get("role"):
            return str(dumped["role"])
    return ""


def _get_content(msg: Any) -> str:
    if isinstance(msg, dict):
        val = msg.get("content")
    else:
        val = getattr(msg, "content", None)
    return "" if val is None else str(val)


def _get_tool_calls(msg: Any) -> list[Any]:
    if isinstance(msg, dict):
        calls = msg.get("tool_calls")
    else:
        calls = getattr(msg, "tool_calls", None)
    return list(calls) if calls else []


def _get_tool_call_id(call_or_msg: Any) -> str | None:
    if isinstance(call_or_msg, dict):
        return call_or_msg.get("tool_call_id") or call_or_msg.get("id")
    return getattr(call_or_msg, "tool_call_id", None) or getattr(call_or_msg, "id", None)


def _serialize_tool_call(call: Any) -> str:
    if isinstance(call, dict):
        fn = call.get("function") or {}
        name = fn.get("name", "")
        args = fn.get("arguments", "")
    else:
        fn = getattr(call, "function", None)
        name = getattr(fn, "name", "") if fn else ""
        args = getattr(fn, "arguments", "") if fn else ""
    return f"{name}({args})"


def is_tool_pairing_balanced(messages: list[Any]) -> bool:
    """校验消息序列中每一对 assistant(tool_calls) 与 role=tool 是否完整配对、无孤儿。"""
    i = 0
    n = len(messages)
    while i < n:
        msg = messages[i]
        role = _get_role(msg)
        if role == "tool":
            return False
        if role == "assistant":
            calls = _get_tool_calls(msg)
            if calls:
                expected_ids = {_get_tool_call_id(c) for c in calls}
                expected_ids.discard(None)
                seen_ids: set[str] = set()
                j = i + 1
                tool_count = 0
                while j < n and _get_role(messages[j]) == "tool":
                    tid = _get_tool_call_id(messages[j])
                    if tid:
                        seen_ids.add(tid)
                    tool_count += 1
                    j += 1
                if tool_count != len(calls):
                    return False
                if expected_ids and seen_ids != expected_ids:
                    return False
                i = j
                continue
        i += 1
    return True


def group_atomic_messages(messages: list[Any]) -> list[list[Any]]:
    """把消息切成不可拆分的原子组：assistant(tool_calls) 与紧随其后的 role=tool 永远在同一组。"""
    groups: list[list[Any]] = []
    i = 0
    n = len(messages)
    while i < n:
        msg = messages[i]
        if _get_role(msg) == "assistant" and _get_tool_calls(msg):
            group = [msg]
            i += 1
            while i < n and _get_role(messages[i]) == "tool":
                group.append(messages[i])
                i += 1
            groups.append(group)
        else:
            groups.append([msg])
            i += 1
    return groups


def estimate_message_chars(msg: Any) -> int:
    total = len(_get_content(msg)) + 16
    for call in _get_tool_calls(msg):
        total += len(_serialize_tool_call(call)) + 16
    return total


def estimate_messages_chars(system_prompt: str, messages: list[Any]) -> int:
    return len(system_prompt) + sum(estimate_message_chars(m) for m in messages)


def _excerpt_head_tail(text: str, max_chars: int = 1200) -> str:
    if len(text) <= max_chars:
        return text
    half = max(100, (max_chars - 12) // 2)
    return f"{text[:half]}\n...（略）...\n{text[-half:]}"


def _format_groups_for_summary(groups: list[list[Any]]) -> str:
    lines: list[str] = []
    for idx, group in enumerate(groups, start=1):
        lines.append(f"--- 历史片段 {idx} ---")
        for msg in group:
            role = _get_role(msg)
            content = _get_content(msg)
            calls = _get_tool_calls(msg)
            if calls:
                call_desc = "; ".join(_serialize_tool_call(c) for c in calls)
                lines.append(f"assistant 调用工具: {call_desc}")
                if content:
                    lines.append(f"assistant 说明: {_excerpt_head_tail(content, 400)}")
            elif role == "tool":
                lines.append(f"tool 返回: {_excerpt_head_tail(content, 1200)}")
            else:
                lines.append(f"{role}: {_excerpt_head_tail(content, 600)}")
    return "\n".join(lines)


def _extractive_fallback_summary(groups: list[list[Any]], max_chars: int = 1200) -> str:
    """当未提供 LLM 摘要器或摘要调用失败时的确定性兜底摘要。"""
    bullets: list[str] = []
    for group in groups:
        for msg in group:
            role = _get_role(msg)
            calls = _get_tool_calls(msg)
            content = _get_content(msg).strip().replace("\n", " ")
            if calls:
                names = ", ".join(_serialize_tool_call(c)[:80] for c in calls)
                bullets.append(f"- 调用工具：{names}")
            elif role == "tool" and content:
                bullets.append(f"- 工具结果摘要：{content[:180]}")
            elif content:
                bullets.append(f"- {role}：{content[:160]}")
    joined = "\n".join(bullets)
    return joined[:max_chars] if len(joined) > max_chars else joined


def compact_messages(
    system_prompt: str,
    messages: list[Any],
    *,
    char_budget: int,
    trigger_ratio: float = 0.8,
    keep_recent_ratio: float = 0.35,
    summarizer: Callable[[str], str] | None = None,
) -> CompactionResult:
    """接近窗口阈值时，在原子组边界压缩较早历史，严格保持 tool_call/tool 配对完整。"""
    before_chars = estimate_messages_chars(system_prompt, messages)
    if char_budget <= 0 or len(messages) < 3:
        return CompactionResult(messages=messages, compacted=False, before_chars=before_chars, after_chars=before_chars)

    threshold = int(char_budget * trigger_ratio)
    if before_chars < threshold:
        return CompactionResult(messages=messages, compacted=False, before_chars=before_chars, after_chars=before_chars)

    head_msg = messages[0]
    tail_groups = group_atomic_messages(messages[1:])
    if len(tail_groups) < 2:
        return CompactionResult(messages=messages, compacted=False, before_chars=before_chars, after_chars=before_chars)

    keep_budget = max(256, int(char_budget * keep_recent_ratio))
    kept_groups: list[list[Any]] = []
    kept_chars = 0
    for group in reversed(tail_groups):
        group_chars = sum(estimate_message_chars(m) for m in group)
        if not kept_groups or (len(tail_groups) - len(kept_groups) > 1 and kept_chars + group_chars <= keep_budget):
            kept_groups.append(group)
            kept_chars += group_chars
        else:
            break
    kept_groups.reverse()

    old_count = len(tail_groups) - len(kept_groups)
    if old_count <= 0:
        return CompactionResult(messages=messages, compacted=False, before_chars=before_chars, after_chars=before_chars)

    old_groups = tail_groups[:old_count]
    transcript = _format_groups_for_summary(old_groups)

    summary_text = ""
    if summarizer is not None:
        try:
            summary_text = (summarizer(transcript) or "").strip()
        except Exception as exc:  # noqa: BLE001
            logger.warning("context_compaction_summarizer_failed: %s", exc)
            summary_text = ""
    if not summary_text:
        summary_text = _extractive_fallback_summary(old_groups)

    summary_msg = {
        "role": "user",
        "content": (
            f"【上下文摘要（已压缩较早的 {old_count} 组交互，原始工具输出仍保存在持久化步骤中）】\n"
            f"{summary_text}"
        ),
    }
    recent_flat = [m for g in kept_groups for m in g]
    new_messages = [head_msg, summary_msg, *recent_flat]

    if not is_tool_pairing_balanced(new_messages):
        logger.error("context_compaction_unbalanced_abort")
        return CompactionResult(messages=messages, compacted=False, before_chars=before_chars, after_chars=before_chars)

    after_chars = estimate_messages_chars(system_prompt, new_messages)
    return CompactionResult(
        messages=new_messages,
        compacted=True,
        before_chars=before_chars,
        after_chars=after_chars,
        compacted_groups=old_count,
        summary=summary_text,
    )
