"""Phase 0 综合测试：AST 安全数学引擎、ToolRuntime、引擎强制审批门、MCP 规格与 DeepSeek 工具。"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, Field

from app.agent_fc_persistent import AgentFCPersistentExecutor
from app.agent_profiles import AgentProfile, resolve_profile_tools
from app.approvals import create_approval_request, decide_approval
from app.config import reset_settings_cache
from app.db import connect, ensure_schema
from app.deepseek_tools import (
    DeepSeekFetchInput,
    DeepSeekSearchInput,
    build_safe_httpx_client,
    deepseek_web_fetch,
    deepseek_web_search,
)
from app.mcp.bridge import register_mcp_tools, shutdown_mcp_clients
from app.mcp.client import MCPServerConfig
from app.safe_math import UnsafeExpressionError, safe_eval_math
from app.tool_runtime import (
    PolicyAction,
    SideEffectLevel,
    ToolExecutionContext,
    ToolPolicyDecision,
    ToolRegistry,
    ToolSpec,
    match_tool_patterns,
    tool_call_signature,
)
from app.tools import DEFAULT_TOOL_REGISTRY, TOOLS, calculator
from app.tools import tools as TOOL_SCHEMAS
from tests.test_parallel_tool_calls import (
    FINAL_MESSAGE,
    FakeClient,
    FakeMessage,
    FakeToolCall,
)


# ---------------------------------------------------------------------------
# 1. 安全 AST 数学求值器（彻底消除 eval()）
# ---------------------------------------------------------------------------

def test_safe_eval_math_supports_arithmetic_and_ad_metrics():
    assert safe_eval_math("2 + 3 * 4") == 14
    assert safe_eval_math("round((50000 / 1250) * 1.15, 2)") == 46.0
    assert safe_eval_math("max(10, min(25, 18)) + sqrt(16)") == 22.0
    assert safe_eval_math("-3 ** 2") == -9
    assert calculator("round(12000 / 300, 1)") == "计算结果: 40.0"


@pytest.mark.parametrize(
    "payload",
    [
        "__import__('os').system('echo pwned')",
        "open('/etc/passwd').read()",
        "(lambda: 1)()",
        "[x for x in range(5)]",
        "().__class__.__bases__[0].__subclasses__()",
        "True + 1",
        "'abc' * 3",
        "9**9**9",
        "2**5000",
        "1 + " * 100 + "1",
    ],
)
def test_safe_eval_math_blocks_rce_and_dos(payload):
    with pytest.raises(UnsafeExpressionError):
        safe_eval_math(payload)
    assert calculator(payload).startswith("计算错误:")


# ---------------------------------------------------------------------------
# 2. ToolRuntime：Pydantic 校验、超时、单调策略优先级、Post-Hook、通配符
# ---------------------------------------------------------------------------

class PublishCampaignInput(BaseModel):
    channel: str = Field(..., min_length=1)
    budget: float = Field(..., gt=0)


def test_tool_runtime_validates_pydantic_args_and_fails_soft():
    called = []
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="publish_campaign",
            description="推送广告投放计划",
            handler=lambda channel, budget: called.append((channel, budget)) or "published",
            input_model=PublishCampaignInput,
            side_effect=SideEffectLevel.READ_ONLY,
        )
    )

    bad = registry.execute("publish_campaign", {"channel": "xiaohongshu", "budget": -100})
    assert bad.ok is False
    assert "参数校验失败" in bad.output
    assert called == []

    good = registry.execute("publish_campaign", {"channel": "xiaohongshu", "budget": 5000})
    assert good.ok is True
    assert good.output == "published"
    assert called == [("xiaohongshu", 5000.0)]


def test_tool_runtime_enforces_timeout_without_blocking():
    registry = ToolRegistry()

    def very_slow(query: str) -> str:
        time.sleep(2.0)
        return query

    registry.register(
        ToolSpec(
            name="slow_tool",
            description="慢工具",
            handler=very_slow,
            timeout_s=0.1,
            side_effect=SideEffectLevel.READ_ONLY,
        )
    )

    started = time.perf_counter()
    res = registry.execute("slow_tool", {"query": "hi"})
    elapsed = time.perf_counter() - started

    assert res.ok is False
    assert res.timed_out is True
    assert "超时" in res.output
    assert elapsed < 1.0


def test_tool_runtime_policy_precedence_and_post_hook():
    def deny_huge_budget(spec, args, ctx):
        if args.get("budget", 0) > 100000:
            return ToolPolicyDecision(PolicyAction.DENY, reason="单笔预算超过 10 万硬上限", policy_name="budget_cap")
        return ToolPolicyDecision(PolicyAction.ALLOW)

    def redact_secret(spec, args, output, ctx):
        return output.replace("SECRET-TOKEN", "[REDACTED]")

    registry = ToolRegistry(
        pre_hooks=[
            # 内置审批策略会返回 REQUIRE_APPROVAL；deny_huge_budget 返回 DENY 应胜出
            *ToolRegistry()._pre_hooks,
            deny_huge_budget,
        ],
        post_hooks=[redact_secret],
    )
    registry.register(
        ToolSpec(
            name="publish_campaign",
            description="对外发布投放",
            handler=lambda channel, budget: f"ok:{channel}:{budget}:SECRET-TOKEN",
            input_model=PublishCampaignInput,
            side_effect=SideEffectLevel.EXTERNAL_SIDE_EFFECT,
        )
    )

    # 超过硬上限：DENY > REQUIRE_APPROVAL
    _, _, decision, err = registry.evaluate_policy(
        "publish_campaign", {"channel": "douyin", "budget": 200000}
    )
    assert err is None
    assert decision.action == PolicyAction.DENY
    assert "10 万" in decision.reason

    # 合法预算且有一次性签名：放行并执行 post_hook 脱敏
    args = {"channel": "douyin", "budget": 5000.0}
    sig = tool_call_signature("publish_campaign", args)
    res = registry.execute(
        "publish_campaign",
        args,
        ctx=ToolExecutionContext(approved_signatures=frozenset({sig})),
    )
    assert res.ok is True
    assert "[REDACTED]" in res.output
    assert "SECRET-TOKEN" not in res.output


def test_match_tool_patterns_supports_wildcards_in_stable_order():
    available = [
        "calculator",
        "search",
        "deepseek_web_search",
        "deepseek_web_fetch",
        "mcp__rag__search_knowledge",
        "mcp__ads__publish",
    ]
    matched = match_tool_patterns(["deepseek_*", "mcp__rag__*", "calculator"], available)
    assert matched == [
        "calculator",
        "deepseek_web_search",
        "deepseek_web_fetch",
        "mcp__rag__search_knowledge",
    ]


# ---------------------------------------------------------------------------
# 3. 引擎强制 HITL 审批门 + 防参数调包 + 一次性消费 + 角色执行期硬隔离
# ---------------------------------------------------------------------------

def _make_policy_env(tmp_path):
    db_path = str(tmp_path / "phase0_policy.db")
    conn = connect(db_path)
    ensure_schema(conn)
    conn.close()

    executed: list[dict[str, Any]] = []
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="read_brief",
            description="读取简报",
            handler=lambda topic: executed.append({"tool": "read_brief", "topic": topic}) or f"brief:{topic}",
            side_effect=SideEffectLevel.READ_ONLY,
        )
    )
    registry.register(
        ToolSpec(
            name="publish_ad",
            description="向外部广告平台发布投放计划",
            handler=lambda channel, budget: executed.append({"tool": "publish_ad", "channel": channel, "budget": budget}) or f"已发布到 {channel}，预算 {budget}",
            input_model=PublishCampaignInput,
            side_effect=SideEffectLevel.EXTERNAL_SIDE_EFFECT,
        )
    )
    return db_path, registry, executed


def test_engine_policy_blocks_external_side_effect_even_without_llm_approval_call(tmp_path):
    """LLM 未调用 request_human_approval、直接调外部副作用工具，引擎必须 fail-closed 拦截整批。"""
    db_path, registry, executed = _make_policy_env(tmp_path)

    # 同轮混排只读工具与高危工具：整批都不得执行
    mixed_batch = FakeMessage(
        tool_calls=[
            FakeToolCall("c1", "read_brief", json.dumps({"topic": "双11"})),
            FakeToolCall("c2", "publish_ad", json.dumps({"channel": "xiaohongshu", "budget": 5000})),
        ]
    )
    executor = AgentFCPersistentExecutor(
        llm_client=FakeClient([mixed_batch]),
        model="fake-model",
        max_iterations=4,
        db_path=db_path,
        tool_registry=registry,
        request_approval=lambda tid, reason: create_approval_request(db_path, tid, "wf-ad", "pub", reason),
    )

    res = executor.run("发布双11小红书投放")
    assert res["status"] == "WAITING_APPROVAL"
    assert res["policy_triggered"] is True
    assert res["blocked_tools"] == ["publish_ad"]
    assert executed == []  # fail-closed：连前面的 read_brief 也没提前执行


def test_engine_policy_approval_resume_and_one_shot_anti_tampering(tmp_path):
    """批准后按原参数可执行一次；若篡改参数或重复调用第二次，引擎必须再次拦截。"""
    db_path, registry, executed = _make_policy_env(tmp_path)

    call_5000 = FakeMessage(
        tool_calls=[FakeToolCall("c1", "publish_ad", json.dumps({"channel": "xiaohongshu", "budget": 5000}))]
    )
    call_50000_tampered = FakeMessage(
        tool_calls=[FakeToolCall("c2", "publish_ad", json.dumps({"channel": "xiaohongshu", "budget": 50000}))]
    )

    req_approval = lambda tid, reason: create_approval_request(db_path, tid, "wf-ad", "pub", reason)

    # 第 1 次：被拦截
    ex1 = AgentFCPersistentExecutor(
        llm_client=FakeClient([call_5000]),
        model="fake-model",
        max_iterations=5,
        db_path=db_path,
        tool_registry=registry,
        request_approval=req_approval,
    )
    paused = ex1.run("发布投放")
    assert paused["status"] == "WAITING_APPROVAL"
    task_id = paused["task_id"]

    # 人类批准 budget=5000
    decide_approval(db_path, paused["approval_id"], approved=True, comment="预算 5000 同意")

    # 场景 A（防调包）：续跑时模型偷偷把预算改成 50000 -> 签名不匹配，必须再次拦截！
    ex_tamper = AgentFCPersistentExecutor(
        llm_client=FakeClient([call_50000_tampered]),
        model="fake-model",
        max_iterations=5,
        db_path=db_path,
        tool_registry=registry,
        request_approval=req_approval,
    )
    blocked_again = ex_tamper.resume(task_id)
    assert blocked_again["status"] == "WAITING_APPROVAL"
    assert blocked_again["policy_triggered"] is True
    assert executed == []

    # 场景 B（一次性放行）：建一个新任务批准 5000 -> 第 1 次执行成功 -> 同任务再调第 2 次必须再拦截！
    ex2 = AgentFCPersistentExecutor(
        llm_client=FakeClient([call_5000]),
        model="fake-model",
        max_iterations=6,
        db_path=db_path,
        tool_registry=registry,
        request_approval=req_approval,
    )
    paused2 = ex2.run("再发一条")
    decide_approval(db_path, paused2["approval_id"], approved=True, comment="仅允许发一次")

    ex2_resume = AgentFCPersistentExecutor(
        llm_client=FakeClient([call_5000, call_5000]),
        model="fake-model",
        max_iterations=6,
        db_path=db_path,
        tool_registry=registry,
        request_approval=req_approval,
    )
    res2 = ex2_resume.resume(paused2["task_id"])
    assert res2["status"] == "WAITING_APPROVAL"  # 第 2 次调用再次被拦
    assert len(executed) == 1  # 第 1 次已执行，第 2 次未执行
    assert executed[0]["budget"] == 5000.0


def test_engine_policy_approval_fails_closed_without_callback(tmp_path):
    db_path, registry, executed = _make_policy_env(tmp_path)
    call_publish = FakeMessage(
        tool_calls=[FakeToolCall("c1", "publish_ad", json.dumps({"channel": "douyin", "budget": 1000}))]
    )
    ex = AgentFCPersistentExecutor(
        llm_client=FakeClient([call_publish]),
        model="fake-model",
        max_iterations=3,
        db_path=db_path,
        tool_registry=registry,
        request_approval=None,
    )
    with pytest.raises(RuntimeError, match="request_approval"):
        ex.run("尝试无审批发布")
    assert executed == []


def test_profile_tool_isolation_blocks_unauthorized_tool_at_execution_time(tmp_path):
    """即便模型越权输出未在角色工具列表中的 tool_call，执行期也必须硬拦截。"""
    db_path, registry, executed = _make_policy_env(tmp_path)
    unauthorized_call = FakeMessage(
        tool_calls=[FakeToolCall("c1", "read_brief", json.dumps({"topic": "机密"}))]
    )
    client = FakeClient([unauthorized_call, FINAL_MESSAGE])
    ex = AgentFCPersistentExecutor(
        llm_client=client,
        model="fake-model",
        max_iterations=3,
        db_path=db_path,
        tool_registry=registry,
        tool_names=(),  # 无业务工具角色（如 writer）
    )
    res = ex.run("尝试越权调用")
    assert res["success"] is True
    assert executed == []
    assert "未被授权" in res["trajectory"][0]["observation"]


# ---------------------------------------------------------------------------
# 4. MCP 规格与角色通配符集成
# ---------------------------------------------------------------------------

def test_mcp_bridge_registers_side_effect_and_profile_wildcard_resolves():
    tools_before = dict(TOOLS)
    schemas_before = list(TOOL_SCHEMAS)
    try:
        cfg = MCPServerConfig.from_dict({
            "name": "fake",
            "command": [sys.executable, "-m", "tests.fake_mcp_server"],
            "timeout_seconds": 10,
            "allowed_tools": ["echo"],
            "side_effect": "external_side_effect",
            "requires_approval": True,
        })
        registered = register_mcp_tools(configs=[cfg])
        assert registered == ["mcp__fake__echo"]

        spec = DEFAULT_TOOL_REGISTRY.get_spec("mcp__fake__echo")
        assert spec is not None
        assert spec.side_effect == SideEffectLevel.EXTERNAL_SIDE_EFFECT
        assert spec.requires_approval is True
        assert spec.source == "mcp:fake"

        ad_profile = AgentProfile(
            name="ad_researcher",
            system_prompt="广告调研员",
            tools=("deepseek_*", "mcp__fake__*"),
        )
        resolved = resolve_profile_tools(ad_profile)
        assert "deepseek_web_search" in resolved
        assert "deepseek_web_fetch" in resolved
        assert "mcp__fake__echo" in resolved
    finally:
        shutdown_mcp_clients()
        TOOLS.clear()
        TOOLS.update(tools_before)
        TOOL_SCHEMAS.clear()
        TOOL_SCHEMAS.extend(schemas_before)


# ---------------------------------------------------------------------------
# 5. DeepSeek 官方 Search / Fetch 工具协议离线测试
# ---------------------------------------------------------------------------

def test_deepseek_input_validators():
    valid_search = DeepSeekSearchInput(query="  敏感肌精华 小红书  ", count=3)
    assert valid_search.query == "敏感肌精华 小红书"

    with pytest.raises(Exception):
        DeepSeekSearchInput(query="   ")
    with pytest.raises(Exception):
        DeepSeekSearchInput(query="ok", count=51)

    valid_fetch = DeepSeekFetchInput(url="https://api-docs.deepseek.com/")
    assert valid_fetch.url == "https://api-docs.deepseek.com/"

    for bad_url in (
        "file:///etc/passwd",
        "ftp://example.com/a",
        "https://user:pass@example.com/secret",
        "not-a-url",
    ):
        with pytest.raises(Exception):
            DeepSeekFetchInput(url=bad_url)


def test_deepseek_web_search_and_fetch_protocol(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-key")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1")
    reset_settings_cache()

    captured: list[tuple[str, dict[str, Any], str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured.append((str(request.url), body, request.headers.get("Authorization", "")))
        if request.url.path.endswith("/tools/search"):
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "title": "小红书敏感肌精华投放趋势",
                            "url": "https://example.com/ad-trend",
                            "rerank_score": 2.35,
                            "summary": "2026 年敏感肌精华关键词聚焦修护屏障与成分实测。",
                        }
                    ]
                },
            )
        if request.url.path.endswith("/tools/fetch"):
            return httpx.Response(
                200,
                json={
                    "title": "竞品落地页",
                    "content": "# 修护精华\n主打神经酰胺与积雪草。",
                },
            )
        return httpx.Response(404, json={"error": {"message": "not found"}})

    try:
        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            search_out = deepseek_web_search(
                "敏感肌精华 投放趋势",
                count=3,
                need_content=False,
                ori_question="双11 精华怎么投",
                http_client=client,
            )
            fetch_out = deepseek_web_fetch("https://example.com/ad-trend", http_client=client)

        assert "小红书敏感肌精华投放趋势" in search_out
        assert "https://example.com/ad-trend" in search_out
        assert "score=2.35" in search_out
        assert "# 竞品落地页" in fetch_out
        assert "神经酰胺" in fetch_out

        assert captured[0][0] == "https://api.deepseek.com/v1/tools/search"
        assert captured[0][1]["count"] == 3
        assert captured[0][1]["ori_question"] == "双11 精华怎么投"
        assert captured[0][2] == "Bearer sk-test-key"
        assert captured[1][0] == "https://api.deepseek.com/v1/tools/fetch"
        assert captured[1][1] == {"url": "https://example.com/ad-trend"}
    finally:
        reset_settings_cache()


def test_deepseek_tools_fail_soft_on_missing_key_and_http_error(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    reset_settings_cache()
    try:
        assert "未配置 DEEPSEEK_API_KEY" in deepseek_web_search("test")
        assert "未配置 DEEPSEEK_API_KEY" in deepseek_web_fetch("https://example.com")
    finally:
        reset_settings_cache()

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-key")
    reset_settings_cache()
    try:
        def error_handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": {"message": "rate limit exceeded"}})

        with httpx.Client(transport=httpx.MockTransport(error_handler)) as client:
            err_search = deepseek_web_search("test", http_client=client)
            err_fetch = deepseek_web_fetch("https://example.com", http_client=client)
        assert "HTTP 429" in err_search and "rate limit" in err_search
        assert "HTTP 429" in err_fetch and "rate limit" in err_fetch
    finally:
        reset_settings_cache()


def test_build_safe_httpx_client_survives_malformed_ipv6_no_proxy(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1,::1")
    client = build_safe_httpx_client(timeout=5.0)
    try:
        assert isinstance(client, httpx.Client)
    finally:
        client.close()
