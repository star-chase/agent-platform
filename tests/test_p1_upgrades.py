"""P1 架构升级回归测试：
- P1-1: KV-Cache 静态工具前缀保护、cached_input_tokens 折扣计费、Compaction 摘要成本入账与预算闸门
- P1-2a: 同轮多工具并发执行（提速 + 保持顺序 + 透传 contextvars 日志上下文）
- P1-2b: Lease 心跳租约（过期快回收 + 活跃长任务防误杀 + 执行期自动续约与退出清理）
- P1-2c: Orchestrator Active-Standby 选主与事件驱动唤醒
- P1-2d: SSE 原生异步订阅（不占线程池线程 + 自动调用 aclose 释放连接）
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace

from app.agent_fc_persistent import AgentFCPersistentExecutor
from app.cost import estimate_cache_savings, estimate_cost, task_cost, workflow_cost
from app.db import connect, ensure_schema, utc_after_seconds_ms
from app.events import try_acquire_or_renew_leader
from app.logging_setup import current_context, log_context
from app.orchestrator import WorkflowOrchestrator
from app.recovery import recover_stale_tasks
from app.sse import event_stream
from app.tools import TOOLS
from app.trace import build_trace
from app.worker_runtime import PersistentTaskRuntime
from app.workflow_store import SQLiteWorkflowStore
from tests.test_parallel_tool_calls import FINAL_MESSAGE, FakeClient, FakeMessage, FakeToolCall, make_db


class _RichResponse:
    def __init__(self, message, prompt_tokens=0, completion_tokens=0, cached_tokens=0, openai_style=False):
        self.choices = [SimpleNamespace(message=message)]
        if openai_style:
            self.usage = SimpleNamespace(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                prompt_tokens_details={"cached_tokens": cached_tokens},
            )
        else:
            self.usage = SimpleNamespace(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                prompt_cache_hit_tokens=cached_tokens,
            )


class _RichClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


def test_p1_1_cached_tokens_and_compaction_cost_flow_into_cost_trace_and_budget(tmp_path, monkeypatch):
    """验证 DeepSeek/OpenAI 缓存命中折扣 + Compaction 摘要成本全部计入 task_cost/workflow_cost/trace。"""
    db_path = make_db(tmp_path)
    store = SQLiteWorkflowStore(db_path)
    wf_id = store.create_workflow(
        "汇总报告",
        {"nodes": [{"id": "n1", "description": "查数据", "agent_type": "researcher", "depends_on": []}]},
        status="RUNNING",
        budget_usd=1.0,
        planner_input_tokens=500,
        planner_output_tokens=100,
        planner_duration_ms=120,
    )
    task_id = store.create_node_task(wf_id, "n1", "查三项数据", [], status="PENDING")

    monkeypatch.setitem(TOOLS, "search", lambda query: f"{query}:" + ("甲" * 450))

    def _asst_tool(call_id: str, name: str, args: dict):
        return SimpleNamespace(
            role="assistant",
            content=None,
            tool_calls=[FakeToolCall(call_id, name, json.dumps(args, ensure_ascii=False))],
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

    t1 = _asst_tool("c1", "search", {"query": "指标A"})
    t2 = _asst_tool("c2", "search", {"query": "指标B"})
    comp_summary_msg = SimpleNamespace(content="摘要：已查得指标A与指标B。", tool_calls=None)

    # 顺序：step1(t1) -> step2(t2) -> compaction 摘要调用 -> step3(FINAL_MESSAGE)
    client = _RichClient([
        _RichResponse(t1, prompt_tokens=1000, completion_tokens=100, cached_tokens=0),
        _RichResponse(t2, prompt_tokens=2000, completion_tokens=100, cached_tokens=1000, openai_style=False),
        _RichResponse(comp_summary_msg, prompt_tokens=1500, completion_tokens=200, cached_tokens=500, openai_style=True),
        _RichResponse(FINAL_MESSAGE, prompt_tokens=1000, completion_tokens=100, cached_tokens=800, openai_style=True),
    ])

    executor = AgentFCPersistentExecutor(
        llm_client=client,
        model="deepseek-v4-flash",
        max_iterations=5,
        db_path=db_path,
        max_tool_output_chars=500,
        context_char_budget=1100,
        compaction_trigger_ratio=0.7,
    )
    res = executor.run("汇总指标", task_id=task_id)
    assert res["success"] is True
    assert executor.compaction_count >= 1

    # 前缀 KV-Cache 稳定：所有常规轮次传入的 tools 完全一致
    tool_lists = [[t["function"]["name"] for t in call["tools"]] for call in client.calls if "tools" in call]
    assert len(tool_lists) >= 2
    assert all(tl == tool_lists[0] for tl in tool_lists)
    assert "read_tool_output" in tool_lists[0]

    tc = task_cost(db_path, task_id, "deepseek-v4-flash")
    assert tc["compaction_input_tokens"] == 1500
    assert tc["compaction_output_tokens"] == 200
    assert tc["cached_input_tokens"] == 2300  # 1000 + 500 + 800
    assert tc["cache_saved_usd"] == estimate_cache_savings("deepseek-v4-flash", 2300)
    assert tc["cache_saved_usd"] > 0

    wc = workflow_cost(db_path, wf_id, "deepseek-v4-flash")
    assert wc["input_tokens"] == 500 + 4000 + 1500
    assert wc["output_tokens"] == 100 + 300 + 200
    assert wc["cached_input_tokens"] == 2300
    assert wc["compaction_input_tokens"] == 1500
    assert wc["cost_usd"] == estimate_cost("deepseek-v4-flash", 6000, 600, cached_input_tokens=2300)
    assert wc["cost_usd"] < estimate_cost("deepseek-v4-flash", 6000, 600, cached_input_tokens=0)

    tr = build_trace(store, wf_id, model="deepseek-v4-flash")
    assert tr is not None
    assert tr["compaction"]["input_tokens"] == 1500
    assert tr["cache"]["cached_input_tokens"] == 2300
    assert tr["total_cost_usd"] == wc["cost_usd"]


def test_p1_2a_parallel_tool_calls_execute_concurrently_preserving_order_and_context(tmp_path, monkeypatch):
    """同轮 3 个耗时 0.08s 的工具并发执行：总耗时显著小于串行、结果顺序严格一致、contextvars 透传。"""
    db_path = make_db(tmp_path)
    seen_ctx_task_ids: list[str | None] = []

    def slow_search(query: str) -> str:
        seen_ctx_task_ids.append(current_context().get("task_id"))
        time.sleep(0.08)
        return f"res:{query}"

    monkeypatch.setitem(TOOLS, "search", slow_search)

    multi_turn = FakeMessage(
        tool_calls=[
            FakeToolCall("c1", "search", json.dumps({"query": "Q1"})),
            FakeToolCall("c2", "search", json.dumps({"query": "Q2"})),
            FakeToolCall("c3", "search", json.dumps({"query": "Q3"})),
        ]
    )
    client = FakeClient([multi_turn, FINAL_MESSAGE])
    executor = AgentFCPersistentExecutor(
        llm_client=client, model="fake-model", max_iterations=3, db_path=db_path
    )

    t0 = time.perf_counter()
    with log_context(task_id="ctx-task-42"):
        res = executor.run("同时查三个词")
    elapsed = time.perf_counter() - t0

    assert res["success"] is True
    assert elapsed < 0.21, f"3 个 0.08s 工具未并发执行，耗时 {elapsed:.3f}s"
    assert seen_ctx_task_ids == ["ctx-task-42", "ctx-task-42", "ctx-task-42"]

    second_msgs = client.completions.calls[1]["messages"]
    tool_contents = [m["content"] for m in second_msgs if isinstance(m, dict) and m.get("role") == "tool"]
    assert tool_contents == ["res:Q1", "res:Q2", "res:Q3"]


def test_p1_2b_lease_recovery_fast_detects_dead_worker_and_protects_live_long_task(tmp_path):
    """租约过期立刻回收；持有未过期租约的长任务即使 updated_at 超过 30 分钟也不会被误杀。"""
    db_path = make_db(tmp_path)
    conn = connect(db_path)
    try:
        # 任务 A：租约已过期 5 秒（即使 updated_at 是刚刚），应立即被回收
        conn.execute(
            "INSERT INTO tasks (id, question, status, lease_owner, lease_expires_at, updated_at) "
            "VALUES ('t-expired', 'q', 'RUNNING', 'dead-w', ?, datetime('now'))",
            (utc_after_seconds_ms(-5),),
        )
        # 任务 B：活跃长任务，updated_at 很老（30 分钟前），但 lease_expires_at 还有 60 秒，不应误杀
        conn.execute(
            "INSERT INTO tasks (id, question, status, lease_owner, lease_expires_at, updated_at) "
            "VALUES ('t-live-long', 'q', 'RUNNING', 'alive-w', ?, datetime('now', '-30 minutes'))",
            (utc_after_seconds_ms(60),),
        )
        conn.commit()
    finally:
        conn.close()

    recovered = recover_stale_tasks(db_path, timeout_minutes=15)
    assert recovered == ["t-expired"]

    conn = connect(db_path, row_factory=True)
    try:
        a = dict(conn.execute("SELECT status, lease_owner, lease_expires_at FROM tasks WHERE id = 't-expired'").fetchone())
        b = dict(conn.execute("SELECT status, lease_owner FROM tasks WHERE id = 't-live-long'").fetchone())
    finally:
        conn.close()
    assert a["status"] == "FAILED" and a["lease_owner"] is None and a["lease_expires_at"] is None
    assert b["status"] == "RUNNING" and b["lease_owner"] == "alive-w"


def test_p1_2b_runtime_heartbeat_renews_and_clears_lease(tmp_path):
    """Worker 执行期间后台心跳持续续期 lease_expires_at，结束后清理租约字段。"""
    db_path = make_db(tmp_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, question, status, max_iterations) VALUES ('t-hb', '问题', 'PENDING', 2)"
        )
        conn.commit()
    finally:
        conn.close()

    fake_redis = SimpleNamespace(
        publish=lambda *_a, **_k: None,
        lpush=lambda *_a, **_k: None,
        ltrim=lambda *_a, **_k: None,
    )
    runtime = PersistentTaskRuntime(
        db_path=db_path,
        redis_client=fake_redis,
        worker_id="w-hb-1",
        lease_seconds=0.3,
    )
    claimed = runtime.claim_task("t-hb")
    assert claimed is not None

    conn = connect(db_path, row_factory=True)
    initial_exp = conn.execute("SELECT lease_expires_at FROM tasks WHERE id = 't-hb'").fetchone()["lease_expires_at"]
    conn.close()

    observed_during_run = []

    class SlowFakeClient:
        def __init__(self):
            self.chat = SimpleNamespace(completions=self)

        def create(self, **kwargs):
            time.sleep(0.25)
            c = connect(db_path, row_factory=True)
            observed_during_run.append(
                c.execute("SELECT lease_expires_at FROM tasks WHERE id = 't-hb'").fetchone()["lease_expires_at"]
            )
            c.close()
            return SimpleNamespace(choices=[SimpleNamespace(message=FINAL_MESSAGE)])

    runtime.llm_client = SlowFakeClient()
    runtime.run_task(claimed)

    assert observed_during_run and observed_during_run[0] > initial_exp

    conn = connect(db_path, row_factory=True)
    final_row = dict(conn.execute("SELECT status, lease_owner, lease_expires_at FROM tasks WHERE id = 't-hb'").fetchone())
    conn.close()
    assert final_row["status"] == "COMPLETED"
    assert final_row["lease_owner"] is None and final_row["lease_expires_at"] is None


def test_p1_2c_orchestrator_leader_election_and_wake_hook():
    """备节点拿不到 leader 锁时跳过调度；拿到锁才推进；run_forever 使用 wait_for_wake。"""
    class DummyStore:
        def __init__(self):
            self.listed = 0

        def list_workflow_ids_by_status(self, _status):
            self.listed += 1
            return []

    store = DummyStore()
    wakes: list[float] = []
    ticks = {"n": 0}

    def should_stop():
        ticks["n"] += 1
        return ticks["n"] > 2

    standby = WorkflowOrchestrator(
        store,
        enqueue=lambda _: None,
        poll_interval=1.5,
        should_stop=should_stop,
        wait_for_wake=lambda t: wakes.append(t),
        acquire_leader=lambda: False,
    )
    standby.run_forever()
    assert store.listed == 0
    assert wakes == [1.5, 1.5]

    class FakeLeaderRedis:
        def __init__(self):
            self.store = {}

        def set(self, key, value, nx=False, px=None):
            if nx and key in self.store:
                return False
            self.store[key] = value
            return True

        def eval(self, _script, _numkeys, key, owner, _ttl_ms):
            return 1 if self.store.get(key) == owner else 0

    r = FakeLeaderRedis()
    assert try_acquire_or_renew_leader("orch-1", 10.0, r) is True
    assert try_acquire_or_renew_leader("orch-1", 10.0, r) is True
    assert try_acquire_or_renew_leader("orch-2", 10.0, r) is False


def test_p1_2d_event_stream_awaits_async_subscription_without_threads():
    """原生异步订阅（如 redis.asyncio.PubSub）在事件循环主线程直接 await，不占用线程池且调用 aclose。"""
    main_tid = threading.get_ident()

    class FakeAsyncSub:
        def __init__(self):
            self.msgs = [json.dumps({"type": "node_finished", "node_id": "A", "status": "COMPLETED"})]
            self.tids: list[int] = []
            self.aclosed = False

        async def get_message(self, **_kwargs):
            self.tids.append(threading.get_ident())
            if self.msgs:
                return {"data": self.msgs.pop(0)}
            return None

        async def aclose(self):
            self.aclosed = True

    sub = FakeAsyncSub()
    checks = {"n": 0}

    def is_terminal(_):
        checks["n"] += 1
        return checks["n"] > 1

    async def subscribe_async(_channel):
        return sub

    async def collect():
        return [
            ev
            async for ev in event_stream(
                "wf-async",
                load_history=lambda _: [{"type": "workflow_state", "status": "RUNNING"}],
                subscribe=subscribe_async,
                is_terminal=is_terminal,
            )
        ]

    events = asyncio.run(collect())
    assert [ev["event"] for ev in events] == ["workflow_state", "node_finished"]
    assert sub.tids == [main_tid], "异步订阅应直接在事件循环 await，不消耗线程池线程"
    assert sub.aclosed is True
