"""上下文工程测试：工具大输出截断 + 回读指针 + 工具配对安全压缩 + resume 恢复。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from app.agent_fc_persistent import AgentFCPersistentExecutor
from app.context_compaction import (
    compact_messages,
    group_atomic_messages,
    is_tool_pairing_balanced,
    read_persisted_tool_output,
    truncate_tool_output,
)
from app.tools import TOOLS
from tests.test_parallel_tool_calls import FINAL_MESSAGE, FakeClient, make_db


def _make_tool_call(call_id: str, name: str, args: dict):
    return SimpleNamespace(
        id=call_id,
        type="function",
        function=SimpleNamespace(name=name, arguments=json.dumps(args, ensure_ascii=False)),
    )


def _assistant_tool_msg(call_id: str, name: str, args: dict):
    return SimpleNamespace(
        role="assistant",
        content=None,
        tool_calls=[_make_tool_call(call_id, name, args)],
        model_dump=lambda: {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                }
            ],
        },
    )


def test_truncate_tool_output_adds_pointer_and_respects_budget():
    short = "短文本"
    out, truncated = truncate_tool_output(short, max_chars=200, step=1, tool_index=0)
    assert out == short and truncated is False

    big = "HEAD-" + ("X" * 3000) + "-TAIL"
    out, truncated = truncate_tool_output(big, max_chars=400, step=2, tool_index=1)
    assert truncated is True
    assert len(out) <= 400
    assert "read_tool_output(step=2, tool_index=1" in out
    assert out.startswith("HEAD-")
    assert out.endswith("-TAIL")


def test_tool_pairing_balance_and_atomic_grouping():
    balanced = [
        {"role": "user", "content": "问题"},
        _assistant_tool_msg("c1", "search", {"query": "北京"}),
        {"role": "tool", "tool_call_id": "c1", "content": "结果1"},
        {"role": "user", "content": "追问"},
    ]
    assert is_tool_pairing_balanced(balanced) is True
    groups = group_atomic_messages(balanced[1:])
    assert len(groups) == 2
    assert len(groups[0]) == 2

    orphan = [
        {"role": "user", "content": "问题"},
        {"role": "tool", "tool_call_id": "c1", "content": "孤儿结果"},
    ]
    assert is_tool_pairing_balanced(orphan) is False

    missing_result = [
        {"role": "user", "content": "问题"},
        _assistant_tool_msg("c1", "search", {"query": "北京"}),
        {"role": "user", "content": "下一句"},
    ]
    assert is_tool_pairing_balanced(missing_result) is False


def test_compact_messages_never_splits_tool_pairs_and_shrinks_context():
    messages = [{"role": "user", "content": "原始任务目标"}]
    for i in range(1, 5):
        messages.append(_assistant_tool_msg(f"call_{i}", "search", {"query": f"q{i}"}))
        messages.append({"role": "tool", "tool_call_id": f"call_{i}", "content": f"R{i}:" + ("内" * 500)})

    summaries_seen = []

    def fake_summarizer(transcript: str) -> str:
        summaries_seen.append(transcript)
        return "摘要：已查明 q1、q2、q3 的关键事实。"

    res = compact_messages(
        "sys",
        messages,
        char_budget=1800,
        trigger_ratio=0.8,
        keep_recent_ratio=0.4,
        summarizer=fake_summarizer,
    )
    assert res.compacted is True
    assert res.after_chars < res.before_chars
    assert res.compacted_groups >= 1
    assert len(summaries_seen) == 1
    assert res.messages[0]["content"] == "原始任务目标"
    assert "上下文摘要" in res.messages[1]["content"]
    assert is_tool_pairing_balanced(res.messages) is True


def test_compact_messages_falls_back_when_summarizer_raises():
    messages = [{"role": "user", "content": "原始目标"}]
    for i in range(1, 4):
        messages.append(_assistant_tool_msg(f"c{i}", "search", {"query": f"k{i}"}))
        messages.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"数据{i}:" + ("甲" * 400)})

    def broken(_text: str) -> str:
        raise RuntimeError("llm down")

    res = compact_messages("sys", messages, char_budget=1000, trigger_ratio=0.7, summarizer=broken)
    assert res.compacted is True
    assert is_tool_pairing_balanced(res.messages) is True
    assert "上下文摘要" in res.messages[1]["content"]


def test_executor_truncates_huge_tool_output_and_supports_read_tool_output(tmp_path, monkeypatch):
    """端到端：工具返回超大文本 -> 模型看到截断+指针并动态获得 read_tool_output -> 按偏移回读完整原文。"""
    db_path = make_db(tmp_path)
    secret_marker = "SECRET-KEY-9527"
    huge_payload = ("A" * 600) + secret_marker + ("B" * 600)

    monkeypatch.setitem(TOOLS, "search", lambda query: huge_payload)

    step1_msg = _assistant_tool_msg("c1", "search", {"query": "huge"})
    step2_msg = _assistant_tool_msg(
        "c2",
        "read_tool_output",
        {"step": 1, "tool_index": 0, "offset": 580, "limit": 80},
    )
    client = FakeClient([step1_msg, step2_msg, FINAL_MESSAGE])

    executor = AgentFCPersistentExecutor(
        llm_client=client,
        model="fake-model",
        max_iterations=5,
        db_path=db_path,
        max_tool_output_chars=300,
    )
    result = executor.run("查找密钥")

    assert result["success"] is True
    assert executor.truncation_count == 1
    first_call_tools = [t["function"]["name"] for t in client.completions.calls[0]["tools"]]
    second_call_tools = [t["function"]["name"] for t in client.completions.calls[1]["tools"]]
    # KV-Cache 前缀保护：read_tool_output 从第 0 轮静态挂载，截断前后 tools schema 字节级不变
    assert "read_tool_output" in first_call_tools
    assert first_call_tools == second_call_tools

    second_call_tool_msg = client.completions.calls[1]["messages"][-1]["content"]
    assert len(second_call_tool_msg) <= 300
    assert "read_tool_output(step=1, tool_index=0" in second_call_tool_msg
    assert secret_marker not in second_call_tool_msg

    third_call_tool_msg = client.completions.calls[2]["messages"][-1]["content"]
    assert secret_marker in third_call_tool_msg

    raw_slice = read_persisted_tool_output(db_path, result["task_id"], step=1, offset=600, limit=30)
    assert secret_marker in raw_slice


def test_executor_compacts_history_without_breaking_tool_pairing(tmp_path, monkeypatch):
    """多轮大工具输出触发自动压缩，保持 tool 配对合法，且数据库保留全部原始 steps。"""
    db_path = make_db(tmp_path)
    monkeypatch.setitem(TOOLS, "search", lambda query: f"{query}:" + ("数" * 450))

    m1 = _assistant_tool_msg("c1", "search", {"query": "指标一"})
    m2 = _assistant_tool_msg("c2", "search", {"query": "指标二"})
    m3 = _assistant_tool_msg("c3", "search", {"query": "指标三"})
    client = FakeClient([m1, m2, m3, FINAL_MESSAGE])

    executor = AgentFCPersistentExecutor(
        llm_client=client,
        model="fake-model",
        max_iterations=6,
        db_path=db_path,
        max_tool_output_chars=500,
        context_char_budget=1400,
        compaction_trigger_ratio=0.75,
        compaction_summarizer=lambda _t: "已收集指标一与指标二。",
    )
    res = executor.run("汇总三项指标")

    assert res["success"] is True
    assert executor.compaction_count >= 1
    last_sent = client.completions.calls[-1]["messages"][1:]
    assert is_tool_pairing_balanced(last_sent) is True
    assert any("上下文摘要" in str(m.get("content", "")) for m in last_sent if isinstance(m, dict))
