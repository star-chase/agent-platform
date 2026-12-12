"""Phase 1 综合测试：OpenAI(O/) + Anthropic(A/) 双协议网关、角色路由、重试降级、多模型计费与 L1 压缩快照持久化。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.agent_fc_persistent import AgentFCPersistentExecutor
from app.approvals import create_approval_request, decide_approval
from app.config import get_settings, reset_settings_cache
from app.cost import estimate_cost, task_budget_status, workflow_cost
from app.db import connect, ensure_schema
from app.llm import (
    AnthropicMessagesAdapter,
    LLMError,
    LLMGateway,
    ModelRoute,
    ModelRouter,
    OpenAICompatibleAdapter,
    ProtocolType,
    translate_messages_to_anthropic,
    translate_tools_to_anthropic,
)
from app.planner import PlannerAgent
from app.tools import TOOLS
from app.trace import build_trace
from app.workflow_store import SQLiteWorkflowStore
from app.workflow_submit import create_workflow_from_goal
from tests.test_parallel_tool_calls import (
    FINAL_MESSAGE,
    FakeClient,
    FakeMessage,
    FakeToolCall,
    make_db,
)


# ---------------------------------------------------------------------------
# 1. OpenAI (O/) 与 Anthropic (A/) 双协议适配器测试
# ---------------------------------------------------------------------------

def test_openai_adapter_normalizes_tool_calls_and_cache_tokens():
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append({"url": str(request.url), "auth": request.headers.get("Authorization"), "body": body})
        return httpx.Response(
            200,
            json={
                "model": "gpt-4.1-mini",
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_oa_1",
                                    "type": "function",
                                    "function": {
                                        "name": "calculator",
                                        "arguments": '{"expression": "2 + 3"}',
                                    },
                                }
                            ],
                        },
                    }
                ],
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 50,
                    "prompt_tokens_details": {"cached_tokens": 600},
                },
            },
        )

    route = ModelRoute(
        provider="openai",
        protocol=ProtocolType.OPENAI,
        model="gpt-4.1-mini",
        base_url="https://api.openai.com/v1",
        api_key="sk-oa-test",
        max_tokens=1500,
    )
    adapter = OpenAICompatibleAdapter()
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        resp = adapter.complete(
            route,
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "算 2+3"}],
            tools=[{"type": "function", "function": {"name": "calculator", "parameters": {"type": "object"}}}],
            http_client=client,
        )

    assert captured[0]["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured[0]["auth"] == "Bearer sk-oa-test"
    assert captured[0]["body"]["max_tokens"] == 1500
    assert resp.provider == "openai"
    assert resp.protocol == ProtocolType.OPENAI
    assert resp.model == "gpt-4.1-mini"
    assert resp.choices[0].message.tool_calls[0].function.name == "calculator"
    assert resp.usage.prompt_tokens == 1000
    assert resp.usage.completion_tokens == 50
    assert resp.usage.prompt_cache_hit_tokens == 600


def test_anthropic_translation_merges_adjacent_users_and_adds_cache_control():
    messages = [
        {"role": "system", "content": "你是广告合规审核专家"},
        {"role": "user", "content": "审一下这篇文案"},
        {
            "role": "assistant",
            "content": "我先查下规则",
            "tool_calls": [
                {"id": "toolu_1", "type": "function", "function": {"name": "search", "arguments": '{"query": "北京"}'}}
            ],
        },
        {"role": "tool", "tool_call_id": "toolu_1", "content": "北京人口2100万"},
        {"role": "user", "content": "【人工审批】已批准"},  # 紧跟 tool_result 必须合并成同一条 user 消息
    ]
    system_blocks, anth_messages = translate_messages_to_anthropic(messages, enable_prompt_cache=True)

    assert system_blocks == [
        {"type": "text", "text": "你是广告合规审核专家", "cache_control": {"type": "ephemeral"}}
    ]
    assert [m["role"] for m in anth_messages] == ["user", "assistant", "user"]
    # 第 2 条 assistant 含 text + tool_use
    assert [b["type"] for b in anth_messages[1]["content"]] == ["text", "tool_use"]
    assert anth_messages[1]["content"][1]["input"] == {"query": "北京"}
    # 第 3 条 user 合并了 tool_result + 紧邻 user 文本
    assert [b["type"] for b in anth_messages[2]["content"]] == ["tool_result", "text"]

    anth_tools = translate_tools_to_anthropic(
        [
            {"type": "function", "function": {"name": "search", "description": "搜", "parameters": {"type": "object"}}},
            {"type": "function", "function": {"name": "calculator", "description": "算", "parameters": {"type": "object"}}},
        ],
        enable_prompt_cache=True,
    )
    assert "cache_control" not in anth_tools[0]
    assert anth_tools[1]["cache_control"] == {"type": "ephemeral"}
    assert anth_tools[1]["input_schema"] == {"type": "object"}


def test_anthropic_adapter_roundtrip_and_usage_normalization():
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append({
            "url": str(request.url),
            "x_api_key": request.headers.get("x-api-key"),
            "version": request.headers.get("anthropic-version"),
            "body": json.loads(request.content.decode("utf-8")),
        })
        return httpx.Response(
            200,
            json={
                "id": "msg_123",
                "type": "message",
                "role": "assistant",
                "model": "claude-sonnet-4-5",
                "stop_reason": "tool_use",
                "content": [
                    {"type": "thinking", "thinking": "先计算 ROI"},
                    {"type": "text", "text": "正在计算"},
                    {
                        "type": "tool_use",
                        "id": "toolu_abc",
                        "name": "calculator",
                        "input": {"expression": "10000 / 250"},
                    },
                ],
                "usage": {
                    "input_tokens": 300,
                    "cache_read_input_tokens": 700,
                    "cache_creation_input_tokens": 100,
                    "output_tokens": 120,
                },
            },
        )

    route = ModelRoute(
        provider="anthropic",
        protocol=ProtocolType.ANTHROPIC,
        model="claude-sonnet-4-5",
        base_url="https://api.anthropic.com",
        api_key="sk-ant-test",
        max_tokens=4096,
    )
    adapter = AnthropicMessagesAdapter()
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        resp = adapter.complete(
            route,
            [{"role": "system", "content": "sys"}, {"role": "user", "content": "算 ROI"}],
            tools=[{"type": "function", "function": {"name": "calculator", "parameters": {"type": "object"}}}],
            tool_choice="auto",
            http_client=client,
        )

    assert captured[0]["url"] == "https://api.anthropic.com/v1/messages"
    assert captured[0]["x_api_key"] == "sk-ant-test"
    assert captured[0]["version"] == "2023-06-01"
    assert captured[0]["body"]["tool_choice"] == {"type": "auto"}

    assert resp.protocol == ProtocolType.ANTHROPIC
    assert resp.provider == "anthropic"
    assert resp.model == "claude-sonnet-4-5"
    msg = resp.choices[0].message
    assert msg.reasoning_content == "先计算 ROI"
    assert msg.content == "正在计算"
    assert msg.tool_calls[0].id == "toolu_abc"
    assert json.loads(msg.tool_calls[0].function.arguments) == {"expression": "10000 / 250"}
    # 总输入 = 300 uncached + 700 cache_read + 100 cache_creation = 1100
    assert resp.usage.prompt_tokens == 1100
    assert resp.usage.prompt_cache_hit_tokens == 700
    assert resp.usage.cache_creation_input_tokens == 100
    assert resp.usage.completion_tokens == 120


# ---------------------------------------------------------------------------
# 2. ModelRouter + 重试 + 跨协议 Fallback（A/ -> O/）
# ---------------------------------------------------------------------------

def test_model_router_resolves_role_over_tier_over_default(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-oa")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setenv(
        "LLM_ROLE_ROUTES",
        json.dumps({
            "planner": {"provider": "anthropic", "model": "claude-sonnet-4-5", "max_tokens": 4096},
            "reasoning": {"provider": "openai", "model": "gpt-4.1"},
            "fast": {"provider": "deepseek", "model": "deepseek-v4-flash"},
        }),
    )
    monkeypatch.setenv(
        "LLM_FALLBACK_ROUTES",
        json.dumps([{"provider": "deepseek", "model": "deepseek-v4-flash"}]),
    )
    reset_settings_cache()
    try:
        router = ModelRouter.from_settings(get_settings())
        planner_chain = router.resolve(role="planner", tier="reasoning")
        assert [(r.provider, r.protocol, r.model) for r in planner_chain] == [
            ("anthropic", ProtocolType.ANTHROPIC, "claude-sonnet-4-5"),
            ("deepseek", ProtocolType.OPENAI, "deepseek-v4-flash"),
        ]
        assert planner_chain[0].max_tokens == 4096

        analyst_chain = router.resolve(role="analyst", tier="reasoning")
        assert analyst_chain[0].provider == "openai"
        assert analyst_chain[0].model == "gpt-4.1"

        writer_chain = router.resolve(role="writer", tier="balanced")
        assert writer_chain[0].provider == "deepseek"
    finally:
        reset_settings_cache()


def test_gateway_retries_429_and_falls_back_across_protocols():
    attempts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request.url.host)
        if request.url.host == "api.anthropic.com":
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(
            200,
            json={
                "model": "deepseek-v4-flash",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "降级成功"}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    primary = ModelRoute(
        provider="anthropic",
        protocol=ProtocolType.ANTHROPIC,
        model="claude-sonnet-4-5",
        base_url="https://api.anthropic.com",
        api_key="sk-ant",
    )
    fallback = ModelRoute(
        provider="deepseek",
        protocol=ProtocolType.OPENAI,
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-ds",
    )
    router = ModelRouter(default_route=primary, global_fallbacks=[fallback])
    sleeps: list[float] = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        gw = LLMGateway(router, max_retries=1, retry_base_delay=0.1, http_client=client, sleep_fn=sleeps.append)
        resp = gw.complete([{"role": "user", "content": "hi"}])

    # 主路由重试 1 次（共 2 次），随后降级到 deepseek 1 次成功
    assert attempts == ["api.anthropic.com", "api.anthropic.com", "api.deepseek.com"]
    assert len(sleeps) == 1
    assert resp.fallback_used is True
    assert resp.provider == "deepseek"
    assert resp.choices[0].message.content == "降级成功"


# ---------------------------------------------------------------------------
# 3. 执行器 + Planner 端到端走 Anthropic (A/) + 多模型精确计费对账
# ---------------------------------------------------------------------------

def test_executor_and_planner_end_to_end_multi_model_cost_and_trace(tmp_path):
    db_path = make_db(tmp_path)
    store = SQLiteWorkflowStore(db_path)

    call_log: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        call_log.append(f"{request.url.host}{request.url.path}")
        if request.url.host == "api.anthropic.com":
            # Planner 调用 Anthropic Messages API 返回 submit_plan tool_use
            return httpx.Response(
                200,
                json={
                    "model": "claude-sonnet-4-5",
                    "stop_reason": "tool_use",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "toolu_plan_1",
                            "name": "submit_plan",
                            "input": {
                                "nodes": [
                                    {"id": "calc", "description": "计算预算", "agent_type": "analyst", "depends_on": []}
                                ]
                            },
                        }
                    ],
                    "usage": {"input_tokens": 1000, "output_tokens": 200},
                },
            )
        # Worker 节点调用 OpenAI 协议 DeepSeek：先调 calculator，再输出最终答案
        body = json.loads(request.content.decode("utf-8"))
        has_tool_result = any(m.get("role") == "tool" for m in body["messages"])
        if not has_tool_result:
            return httpx.Response(
                200,
                json={
                    "model": "deepseek-v4-flash",
                    "choices": [
                        {
                            "finish_reason": "tool_calls",
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_calc_1",
                                        "type": "function",
                                        "function": {"name": "calculator", "arguments": '{"expression": "50000 / 250"}'},
                                    }
                                ],
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 500, "completion_tokens": 40, "prompt_cache_hit_tokens": 200},
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "deepseek-v4-flash",
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "单次获客成本 CPA 为 200 元。"},
                    }
                ],
                "usage": {"prompt_tokens": 800, "completion_tokens": 60, "prompt_cache_hit_tokens": 500},
            },
        )

    anth_route = ModelRoute(
        provider="anthropic",
        protocol=ProtocolType.ANTHROPIC,
        model="claude-sonnet-4-5",
        base_url="https://api.anthropic.com",
        api_key="sk-ant",
    )
    ds_route = ModelRoute(
        provider="deepseek",
        protocol=ProtocolType.OPENAI,
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-ds",
    )
    router = ModelRouter(
        default_route=ds_route,
        role_routes={"planner": [anth_route], "analyst": [ds_route]},
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        gw = LLMGateway(router, http_client=client)
        planner = PlannerAgent(gw, model=None)
        created = create_workflow_from_goal("测算 CPA", planner, store, budget_usd=1.0)
        wf_id = created["workflow_id"]

        task_id = store.create_node_task(wf_id, "calc", "计算 50000 / 250", [])
        executor = AgentFCPersistentExecutor(
            llm_client=gw,
            model=None,
            db_path=db_path,
            workflow_id=wf_id,
            node_id="calc",
            agent_type="analyst",
            tool_names=("calculator",),
        )
        res = executor.run("计算 50000 / 250", task_id=task_id)

    assert res["success"] is True
    assert "200" in res["answer"]
    assert call_log == [
        "api.anthropic.com/v1/messages",
        "api.deepseek.com/v1/chat/completions",
        "api.deepseek.com/v1/chat/completions",
    ]

    # 验证多模型精确计费与 trace 对账完全一致
    cost = workflow_cost(db_path, wf_id, model="deepseek-v4-flash")
    expected_planner = estimate_cost("claude-sonnet-4-5", 1000, 200)
    expected_exec = estimate_cost("deepseek-v4-flash", 1300, 100, cached_input_tokens=700)
    assert cost["planner_model"] == "claude-sonnet-4-5"
    assert cost["planner_cost_usd"] == expected_planner
    assert cost["execution_cost_usd"] == expected_exec
    assert cost["cost_usd"] == round(expected_planner + expected_exec, 6)
    assert set(cost["by_model"]) == {"claude-sonnet-4-5", "deepseek-v4-flash"}

    trace = build_trace(store, wf_id, model="deepseek-v4-flash")
    assert trace["planner"]["model"] == "claude-sonnet-4-5"
    assert trace["attempts"][0]["model"] == "deepseek-v4-flash"
    assert trace["total_cost_usd"] == cost["cost_usd"]


def test_model_price_override_from_env(monkeypatch):
    monkeypatch.setenv(
        "LLM_MODEL_PRICES_JSON",
        json.dumps({"custom-ad-model": {"input": 10.0, "cached_input": 1.0, "output": 20.0}}),
    )
    reset_settings_cache()
    try:
        assert estimate_cost("custom-ad-model", 1_000_000, 500_000, cached_input_tokens=500_000) == 15.5
    finally:
        reset_settings_cache()


# ---------------------------------------------------------------------------
# 4. L1 短期记忆：压缩快照持久化（tasks.compaction_checkpoint_json）与 resume 零重复压缩
# ---------------------------------------------------------------------------

def test_l1_compaction_checkpoint_persists_and_skips_reexpansion_on_resume(tmp_path, monkeypatch):
    db_path = make_db(tmp_path)
    monkeypatch.setitem(TOOLS, "search", lambda query: f"结果({query}):" + ("详" * 420))

    # 3 轮工具调用触发压缩 -> 第 4 轮请求人工审批暂停 -> 批准后 resume
    step1 = FakeMessage(tool_calls=[FakeToolCall("c1", "search", json.dumps({"query": "竞品A"}))])
    step2 = FakeMessage(tool_calls=[FakeToolCall("c2", "search", json.dumps({"query": "竞品B"}))])
    step3 = FakeMessage(tool_calls=[FakeToolCall("c3", "search", json.dumps({"query": "竞品C"}))])
    ask_approval = FakeMessage(
        tool_calls=[
            FakeToolCall(
                "c4",
                "request_human_approval",
                json.dumps({"reason": "准备输出最终投放方案", "proposed_action": "推送投放草稿"}),
            )
        ]
    )

    summarizer_calls: list[str] = []

    def fake_summarizer(transcript: str):
        summarizer_calls.append(transcript)
        return "摘要：已调研竞品A与竞品B核心卖点。", (120, 40, 0)

    req_approval = lambda tid, reason: create_approval_request(db_path, tid, "wf-mem", "research", reason)

    ex1 = AgentFCPersistentExecutor(
        llm_client=FakeClient([step1, step2, step3, ask_approval]),
        model="deepseek-v4-flash",
        max_iterations=8,
        db_path=db_path,
        context_char_budget=1400,
        compaction_trigger_ratio=0.7,
        compaction_summarizer=fake_summarizer,
        request_approval=req_approval,
    )
    paused = ex1.run("分析竞品并准备投放")
    assert paused["status"] == "WAITING_APPROVAL"
    assert ex1.compaction_count >= 1
    assert len(summarizer_calls) >= 1

    # 确认数据库已落盘 L1 压缩快照
    conn = connect(db_path, row_factory=True)
    try:
        row = conn.execute(
            "SELECT compaction_checkpoint_json FROM tasks WHERE id = ?",
            (paused["task_id"],),
        ).fetchone()
    finally:
        conn.close()
    assert row is not None and row["compaction_checkpoint_json"]
    ckpt = json.loads(row["compaction_checkpoint_json"])
    assert ckpt["up_to_iteration"] >= 1
    assert "竞品A" in ckpt["summary"]

    # 批准后使用新的执行器实例续跑：应当直接复用持久化快照，**绝不再次调用摘要器**
    decide_approval(db_path, paused["approval_id"], approved=True, comment="同意继续")

    resume_summarizer_calls: list[str] = []

    def should_not_resummarize(transcript: str):
        resume_summarizer_calls.append(transcript)
        return "不应被再次触发", (10, 10, 0)

    client2 = FakeClient([FINAL_MESSAGE])
    ex2 = AgentFCPersistentExecutor(
        llm_client=client2,
        model="deepseek-v4-flash",
        max_iterations=8,
        db_path=db_path,
        context_char_budget=1400,
        compaction_trigger_ratio=0.7,
        compaction_summarizer=should_not_resummarize,
        request_approval=req_approval,
    )
    resumed = ex2.resume(paused["task_id"])

    assert resumed["success"] is True
    assert resume_summarizer_calls == []  # 关键断言：resume 直接命中持久化快照，零重复压缩！
    sent_messages = client2.completions.calls[0]["messages"]
    joined = "\n".join(str(m.get("content") or "") for m in sent_messages)
    assert "已从持久化快照恢复" in joined
    assert "竞品A与竞品B核心卖点" in joined
    assert "【人工审批】已批准" in joined
    # 确认早期已压缩的原始工具输出（竞品A/竞品B）不再被重新展开塞回上下文
    assert "结果(竞品A):" not in joined
    assert "结果(竞品B):" not in joined
