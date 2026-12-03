"""P0 架构隐患回归测试：
- P0-1: 前端 EventSource 显式订阅后端发送的全部具名 workflow SSE 事件
- P0-5a: Worker 原子 CAS 抢占任务（PENDING -> RUNNING），防并发/重投重复执行
- P0-5b: 多 tool_call 同轮出现 request_human_approval（非下标 0）时按 fail-closed 拦截
- P0-5c: 模型输出畸形 tool arguments JSON 时按 fail-soft 回喂自纠而非判死任务
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from app.agent_fc_persistent import AgentFCPersistentExecutor
from app.approvals import create_approval_request
from app.db import connect, ensure_schema
from app.worker import Worker
from app.worker_runtime import PersistentTaskRuntime
from tests.test_parallel_tool_calls import (
    FINAL_MESSAGE,
    FakeClient,
    FakeMessage,
    FakeToolCall,
)
from tests.test_worker import FakeRedis


REPO_ROOT = Path(__file__).resolve().parent.parent


def _init_task_db(tmp_path, task_id="task-cas-1", status="PENDING") -> str:
    db_path = str(tmp_path / "p0.db")
    conn = connect(db_path)
    try:
        ensure_schema(conn)
        conn.execute(
            "INSERT INTO tasks (id, question, status, max_iterations) VALUES (?, '测试任务', ?, 5)",
            (task_id, status),
        )
        conn.commit()
    finally:
        conn.close()
    return db_path


def test_p0_1_frontend_sse_subscribes_all_named_workflow_events():
    """后端 app/sse.py 发具名 SSE 事件，前端必须通过 addEventListener 订阅全部事件名。"""
    expected_events = [
        "workflow_state",
        "node_state",
        "node_dispatched",
        "node_waiting_approval",
        "node_finished",
        "workflow_finished",
    ]
    client_ts = (REPO_ROOT / "frontend" / "src" / "api" / "client.ts").read_text(encoding="utf-8")
    assert "addEventListener" in client_ts
    for event_name in expected_events:
        assert f'"{event_name}"' in client_ts

    # 构建产物 web/assets/*.js 也应同步包含 addEventListener 与所有事件名
    bundles = list((REPO_ROOT / "web" / "assets").glob("*.js"))
    assert bundles, "缺少构建后的前端 JS 产物，请运行 pnpm build"
    bundle_text = "\n".join(p.read_text(encoding="utf-8") for p in bundles)
    assert "addEventListener" in bundle_text
    for event_name in expected_events:
        assert event_name in bundle_text


def test_p0_5a_claim_task_is_atomic_under_concurrent_workers(tmp_path):
    """8 个并发线程争抢同一个 PENDING 任务，原子 CAS 保证严格只有 1 个赢家。"""
    db_path = _init_task_db(tmp_path, task_id="task-race", status="PENDING")
    runtime = PersistentTaskRuntime(db_path=db_path)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: runtime.claim_task("task-race"), range(8)))

    winners = [r for r in results if r is not None]
    assert len(winners) == 1
    assert winners[0]["id"] == "task-race"
    assert winners[0]["status"] == "RUNNING"


def test_p0_5a_worker_skips_duplicate_queued_task_via_atomic_claim(tmp_path):
    """队列里出现重复 task_id（如孤儿补偿重投）时，Worker 只会真正执行一次。"""
    db_path = _init_task_db(tmp_path, task_id="task-dup", status="PENDING")
    runtime = PersistentTaskRuntime(db_path=db_path)
    executed: list[str] = []

    worker = Worker(
        load_task=runtime.load_task,
        run_task=lambda task: executed.append(task["id"]),
        queue_client=FakeRedis(["task-dup", "task-dup"]),
        claim_task=runtime.claim_task,
    )

    assert worker.run_once() is True
    assert worker.run_once() is False
    assert executed == ["task-dup"]


def test_p0_5b_approval_at_non_zero_index_fails_closed(tmp_path, monkeypatch):
    """同一轮 tool_calls 中 request_human_approval 出现在下标 >= 1 时，必须立即挂起且不执行前序工具。"""
    db_path = str(tmp_path / "approval_multi.db")
    conn = connect(db_path)
    ensure_schema(conn)
    conn.close()

    called_tools: list[str] = []
    monkeypatch.setitem(
        __import__("app.agent_fc_persistent", fromlist=["TOOLS"]).TOOLS,
        "search",
        lambda **kwargs: called_tools.append("search") or "ok",
    )

    mixed_turn = FakeMessage(
        tool_calls=[
            FakeToolCall("c1", "search", json.dumps({"query": "北京"})),
            FakeToolCall(
                "c2",
                "request_human_approval",
                json.dumps({"reason": "需要外发敏感数据", "proposed_action": "发送外部通知"}),
            ),
        ]
    )
    executor = AgentFCPersistentExecutor(
        llm_client=FakeClient([mixed_turn]),
        model="fake-model",
        max_iterations=3,
        db_path=db_path,
        request_approval=lambda task_id, reason: create_approval_request(
            db_path, task_id, "wf-1", "node-1", reason
        ),
    )

    result = executor.run("查完后直接外发")
    assert result["status"] == "WAITING_APPROVAL"
    assert called_tools == [], "存在审批请求时不应抢先执行同轮其他工具"

    conn = connect(db_path, row_factory=True)
    try:
        approval = dict(conn.execute("SELECT * FROM approvals").fetchone())
    finally:
        conn.close()
    assert "需要外发敏感数据" in approval["reason"]
    assert "search" in approval["reason"]


def test_p0_5c_malformed_tool_json_recovers_fail_soft(tmp_path):
    """模型输出不合法 JSON 或非对象 JSON 作为工具参数时，应回喂错误观察值让模型下一轮自纠。"""
    db_path = str(tmp_path / "malformed_json.db")
    conn = connect(db_path)
    ensure_schema(conn)
    conn.close()

    bad_json_turn = FakeMessage(
        tool_calls=[
            FakeToolCall("c-bad-1", "search", '{"query": "北京"'),
            FakeToolCall("c-bad-2", "search", '["not-a-dict"]'),
        ]
    )
    client = FakeClient([bad_json_turn, FINAL_MESSAGE])
    executor = AgentFCPersistentExecutor(
        llm_client=client,
        model="fake-model",
        max_iterations=3,
        db_path=db_path,
    )

    result = executor.run("查询北京人口")
    assert result["success"] is True
    assert result["answer"] == FINAL_MESSAGE.content

    # 验证第二次调用 LLM 时收到了两条 fail-soft 工具错误观察值
    second_call_messages = client.completions.calls[1]["messages"]
    tool_msgs = [m for m in second_call_messages if isinstance(m, dict) and m.get("role") == "tool"]
    assert len(tool_msgs) == 2
    assert "JSON 解析失败" in tool_msgs[0]["content"]
    assert "JSON 对象" in tool_msgs[1]["content"]
