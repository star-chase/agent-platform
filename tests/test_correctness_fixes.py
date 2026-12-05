"""正确性 Bug 修复回归测试（对应评审清单 1、2、3、4、8）：
1. 取消节点后 workflow 立刻收敛为 CANCELLED、取消其余 PENDING 节点、不派发新节点且 SSE 识别终态；
2. recover_stale_tasks 在 SELECT 与 UPDATE 之间任务已完成或续约时，不误标为 FAILED；
3. 租约过期/任务被改回 FAILED 或被其他 Worker 接管后，旧 Worker 在下一轮循环立刻退出不再烧 token；
4. run() 与 resume() 条件 CAS 抢占与 claimed=True 契约（活跃 RUNNING 任务不可被 resume 抢走）；
8. 自定义 compaction_summarizer 返回 (summary, usage) 时成本正确入账。
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from app.agent_fc_persistent import AgentFCPersistentExecutor
from app.cost import task_cost, workflow_cost
from app.db import connect, ensure_schema, utc_after_seconds_ms
from app.orchestrator import WorkflowOrchestrator
import app.recovery as recovery_mod
from app.recovery import recover_stale_tasks
from app.tools import TOOLS
from app.worker_runtime import PersistentTaskRuntime
from app.workflow_events import TERMINAL_WORKFLOW_STATUSES, is_terminal_workflow
from app.workflow_model import WORKFLOW_STATUSES
from app.workflow_runner import CANCELLED, DISPATCHED, WorkflowScheduler
from app.workflow_store import SQLiteWorkflowStore
from tests.test_parallel_tool_calls import (
    FINAL_MESSAGE,
    FakeClient,
    FakeMessage,
    FakeToolCall,
    make_db,
    seed_failed_parallel_task,
)
from tests.test_workflow_runner import FakeStore, diamond_dag, make_scheduler


# ---------------------------------------------------------------------------
# 1. 取消节点后 workflow 收敛为 CANCELLED 且关闭 SSE
# ---------------------------------------------------------------------------

def test_cancel_node_cancels_diamond_workflow_and_dispatches_nothing():
    """菱形 DAG：A 被标成 CANCELLED 后 tick 一次，workflow 变成 CANCELLED 且不派发新节点。"""
    store = FakeStore()
    scheduler, enqueued = make_scheduler(store)

    assert scheduler.tick("wf-1") == DISPATCHED
    assert enqueued == ["task-1"]

    store.cancel("A")
    assert scheduler.tick("wf-1") == CANCELLED
    assert store.workflow["status"] == CANCELLED
    assert enqueued == ["task-1"]
    assert scheduler.last_dispatched == []
    assert "CANCELLED" in WORKFLOW_STATUSES
    assert "CANCELLED" in TERMINAL_WORKFLOW_STATUSES
    assert is_terminal_workflow("CANCELLED") is True


def test_cancel_node_cancels_remaining_pending_nodes_and_publishes_terminal_event(tmp_path):
    """真实 SQLiteWorkflowStore + Orchestrator：B 取消后 workflow 变 CANCELLED、同层 PENDING 节点 C 一并取消并推 workflow_finished。"""
    db_path = str(tmp_path / "cancel_wf.db")
    store = SQLiteWorkflowStore(db_path)
    dag = {
        "nodes": [
            {"id": "A", "description": "收集", "agent_type": "researcher", "depends_on": []},
            {"id": "B", "description": "分析1", "agent_type": "analyst", "depends_on": ["A"]},
            {"id": "C", "description": "分析2", "agent_type": "analyst", "depends_on": ["A"]},
            {"id": "D", "description": "汇总", "agent_type": "writer", "depends_on": ["B", "C"]},
        ]
    }
    wf_id = store.create_workflow("菱形取消测试", dag, status="RUNNING")
    enqueued: list[str] = []
    published: list[tuple[str, dict]] = []
    orchestrator = WorkflowOrchestrator(
        store,
        enqueue=enqueued.append,
        poll_interval=0,
        publish=lambda wid, ev: published.append((wid, ev)),
    )

    assert orchestrator.run_once() == [(wf_id, DISPATCHED)]
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE tasks SET status = 'COMPLETED', answer = 'A产出' WHERE workflow_id = ? AND node_id = 'A'",
            (wf_id,),
        )
        conn.commit()
    finally:
        conn.close()

    assert orchestrator.run_once() == [(wf_id, DISPATCHED)]
    assert len(enqueued) == 3  # A, B, C

    # 把 B 标记为 CANCELLED，C 仍为 PENDING
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE tasks SET status = 'CANCELLED' WHERE workflow_id = ? AND node_id = 'B'",
            (wf_id,),
        )
        conn.commit()
    finally:
        conn.close()

    assert orchestrator.run_once() == [(wf_id, CANCELLED)]
    assert store.get_workflow(wf_id)["status"] == CANCELLED
    assert len(enqueued) == 3  # 没有派发 D

    tasks_by_node = {t["node_id"]: t["status"] for t in store.list_node_tasks(wf_id)}
    assert tasks_by_node["B"] == "CANCELLED"
    assert tasks_by_node["C"] == "CANCELLED"  # 同层仍在 PENDING 的节点一并取消

    assert published[-1] == (
        wf_id,
        {"type": "workflow_finished", "workflow_id": wf_id, "status": CANCELLED},
    )


# ---------------------------------------------------------------------------
# 2. recover_stale_tasks TOCTOU 竞态保护
# ---------------------------------------------------------------------------

def test_recover_stale_tasks_skips_task_completed_between_select_and_update(tmp_path, monkeypatch):
    """在 SELECT 之后、UPDATE 之前任务被改成 COMPLETED，回收必须跳过且状态保持 COMPLETED。"""
    db_path = make_db(tmp_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, question, status, lease_owner, lease_expires_at, updated_at) "
            "VALUES ('t-race-done', '问题', 'RUNNING', 'w-1', ?, datetime('now'))",
            (utc_after_seconds_ms(-10),),
        )
        conn.commit()
    finally:
        conn.close()

    real_connect = recovery_mod.connect

    class _RaceConn:
        def __init__(self, inner):
            self._inner = inner
            self._raced = False

        def execute(self, sql, params=()):
            cur = self._inner.execute(sql, params)
            if not self._raced and sql.lstrip().upper().startswith("SELECT"):
                self._raced = True
                # 拦截 SELECT 结果返回之后、UPDATE 执行之前，由并发 Worker 把任务标为 COMPLETED
                rows = cur.fetchall()
                other = real_connect(db_path)
                try:
                    other.execute(
                        "UPDATE tasks SET status = 'COMPLETED', answer = '正常完成答案', "
                        "lease_owner = NULL, lease_expires_at = NULL WHERE id = 't-race-done'"
                    )
                    other.commit()
                finally:
                    other.close()
                return SimpleNamespace(fetchall=lambda: rows)
            return cur

        def commit(self):
            return self._inner.commit()

        def close(self):
            return self._inner.close()

    monkeypatch.setattr(recovery_mod, "connect", lambda path=None: _RaceConn(real_connect(path)))

    recovered = recover_stale_tasks(db_path, timeout_minutes=15)
    assert recovered == []

    check = real_connect(db_path, row_factory=True)
    try:
        row = dict(check.execute("SELECT status, answer FROM tasks WHERE id = 't-race-done'").fetchone())
    finally:
        check.close()
    assert row["status"] == "COMPLETED"
    assert row["answer"] == "正常完成答案"


def test_recover_stale_tasks_skips_task_whose_lease_was_renewed_mid_recovery(tmp_path, monkeypatch):
    """在 SELECT 之后租约被心跳续期，回收必须跳过且保留 RUNNING。"""
    db_path = make_db(tmp_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, question, status, lease_owner, lease_expires_at, updated_at) "
            "VALUES ('t-race-renew', '问题', 'RUNNING', 'w-1', ?, datetime('now'))",
            (utc_after_seconds_ms(-5),),
        )
        conn.commit()
    finally:
        conn.close()

    real_connect = recovery_mod.connect

    class _RenewConn:
        def __init__(self, inner):
            self._inner = inner
            self._raced = False

        def execute(self, sql, params=()):
            cur = self._inner.execute(sql, params)
            if not self._raced and sql.lstrip().upper().startswith("SELECT"):
                self._raced = True
                rows = cur.fetchall()
                other = real_connect(db_path)
                try:
                    other.execute(
                        "UPDATE tasks SET lease_expires_at = ? WHERE id = 't-race-renew'",
                        (utc_after_seconds_ms(60),),
                    )
                    other.commit()
                finally:
                    other.close()
                return SimpleNamespace(fetchall=lambda: rows)
            return cur

        def commit(self):
            return self._inner.commit()

        def close(self):
            return self._inner.close()

    monkeypatch.setattr(recovery_mod, "connect", lambda path=None: _RenewConn(real_connect(path)))

    assert recover_stale_tasks(db_path, timeout_minutes=15) == []
    check = real_connect(db_path, row_factory=True)
    try:
        row = dict(check.execute("SELECT status, lease_owner FROM tasks WHERE id = 't-race-renew'").fetchone())
    finally:
        check.close()
    assert row["status"] == "RUNNING"
    assert row["lease_owner"] == "w-1"


# ---------------------------------------------------------------------------
# 3. 租约过期 / 状态改为 FAILED 后旧 Worker 在下一轮循环立刻停止
# ---------------------------------------------------------------------------

def test_worker_stops_next_iteration_when_task_marked_failed_mid_run(tmp_path, monkeypatch):
    """任务跑到一半被回收标成 FAILED，旧 Worker 下一轮循环立刻退出，不再继续调 LLM 烧 token。"""
    db_path = make_db(tmp_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, question, status, max_iterations) VALUES ('t-mid-fail', '查北京', 'PENDING', 5)"
        )
        conn.commit()
    finally:
        conn.close()

    def _search_and_expire(query: str) -> str:
        # 模拟工具执行期间租约过期、recover_stale_tasks 把任务改成 FAILED
        c = connect(db_path)
        try:
            c.execute(
                "UPDATE tasks SET status = 'FAILED', answer = 'Worker 租约已过期', "
                "lease_owner = NULL, lease_expires_at = NULL WHERE id = 't-mid-fail'"
            )
            c.commit()
        finally:
            c.close()
        return f"结果:{query}"

    monkeypatch.setitem(TOOLS, "search", _search_and_expire)

    step1 = FakeMessage(
        tool_calls=[FakeToolCall("c1", "search", json.dumps({"query": "北京"}))]
    )
    client = FakeClient([step1, FINAL_MESSAGE])
    runtime = PersistentTaskRuntime(
        db_path=db_path,
        redis_client=SimpleNamespace(publish=lambda *_a, **_k: None, lpush=lambda *_a, **_k: None, ltrim=lambda *_a, **_k: None),
        llm_client=client,
        worker_id="worker-old",
        lease_seconds=30.0,
    )
    claimed = runtime.claim_task("t-mid-fail")
    assert claimed is not None

    result = runtime.run_task(claimed)
    assert result["success"] is False
    assert result["cancelled"] is True
    assert result["iterations"] == 1
    assert len(client.completions.calls) == 1  # 第 2 轮 LLM 绝不被调用

    c = connect(db_path, row_factory=True)
    try:
        row = dict(c.execute("SELECT status, answer FROM tasks WHERE id = 't-mid-fail'").fetchone())
    finally:
        c.close()
    assert row["status"] == "FAILED"
    assert "租约已过期" in row["answer"]


# ---------------------------------------------------------------------------
# 4. run() 与 resume() 的抢占防重（rowcount 校验 & 保护活跃 RUNNING 任务）
# ---------------------------------------------------------------------------

def test_run_skips_when_task_already_claimed_unless_claimed_flag_is_true(tmp_path):
    """直接调 run(task_id=...) 对非 PENDING 任务应跳过；传 claimed=True 才沿用调用方已抢占的 RUNNING。"""
    db_path = make_db(tmp_path)
    conn = connect(db_path)
    try:
        conn.execute(
            "INSERT INTO tasks (id, question, status, max_iterations) VALUES ('t-run-cas', '你好', 'PENDING', 2)"
        )
        conn.commit()
    finally:
        conn.close()

    runtime = PersistentTaskRuntime(db_path=db_path, worker_id="w-owner")
    assert runtime.claim_task("t-run-cas") is not None

    # 未传 claimed=True：任务已经是 RUNNING，必须跳过且不调 LLM
    client_skipped = FakeClient([FINAL_MESSAGE])
    exec_skipped = AgentFCPersistentExecutor(client_skipped, model="fake-model", db_path=db_path)
    res_skipped = exec_skipped.run("你好", task_id="t-run-cas")
    assert res_skipped["success"] is False
    assert res_skipped.get("skipped") is True
    assert client_skipped.completions.calls == []

    # 传 claimed=True（Worker 路径）：正常执行
    client_ok = FakeClient([FINAL_MESSAGE])
    exec_ok = AgentFCPersistentExecutor(client_ok, model="fake-model", db_path=db_path)
    res_ok = exec_ok.run("你好", task_id="t-run-cas", claimed=True)
    assert res_ok["success"] is True
    assert len(client_ok.completions.calls) == 1


def test_resume_rejects_active_running_task_and_allows_expired_lease_running_task(tmp_path):
    """resume() 不能抢走正在活跃执行的 RUNNING 任务，但允许续跑租约已过期的 RUNNING 任务。"""
    dir_a = tmp_path / "active"
    dir_b = tmp_path / "expired"
    dir_a.mkdir()
    dir_b.mkdir()
    db_active = make_db(dir_a)
    db_expired = make_db(dir_b)
    seed_failed_parallel_task(db_active, task_id="task-active")
    seed_failed_parallel_task(db_expired, task_id="task-expired")

    conn = connect(db_active)
    try:
        # 活跃 RUNNING 任务（租约 60 秒后才过期）
        conn.execute(
            "UPDATE tasks SET status = 'RUNNING', lease_owner = 'w-alive', lease_expires_at = ? "
            "WHERE id = 'task-active'",
            (utc_after_seconds_ms(60),),
        )
        conn.commit()
    finally:
        conn.close()

    conn = connect(db_expired)
    try:
        # 租约已过期的 RUNNING 任务（10 秒前已过期）
        conn.execute(
            "UPDATE tasks SET status = 'RUNNING', lease_owner = 'w-dead', lease_expires_at = ? "
            "WHERE id = 'task-expired'",
            (utc_after_seconds_ms(-10),),
        )
        conn.commit()
    finally:
        conn.close()

    # 1. 活跃 RUNNING 任务不可被 resume 抢走
    c_active = FakeClient([FINAL_MESSAGE])
    res_active = AgentFCPersistentExecutor(c_active, model="fake-model", db_path=db_active).resume("task-active")
    assert res_active["success"] is False
    assert res_active.get("skipped") is True
    assert c_active.completions.calls == []

    # 2. 租约已过期的 RUNNING 任务允许续跑
    c_expired = FakeClient([FINAL_MESSAGE])
    res_expired = AgentFCPersistentExecutor(c_expired, model="fake-model", db_path=db_expired).resume("task-expired")
    assert res_expired["success"] is True
    assert len(c_expired.completions.calls) == 1


# ---------------------------------------------------------------------------
# 8. 自定义 compaction_summarizer 记账支持
# ---------------------------------------------------------------------------

def test_custom_compaction_summarizer_with_usage_is_billed(tmp_path, monkeypatch):
    """自定义 compaction_summarizer 返回 (summary, usage) 时，token 成本正确记入 task_cost 与 workflow_cost。"""
    db_path = make_db(tmp_path)
    store = SQLiteWorkflowStore(db_path)
    wf_id = store.create_workflow(
        "测试自定义摘要记账",
        {"nodes": [{"id": "n1", "description": "查数", "agent_type": "researcher", "depends_on": []}]},
        status="RUNNING",
    )
    task_id = store.create_node_task(wf_id, "n1", "查数", [], status="PENDING")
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

    client = FakeClient([
        _asst_tool("c1", "search", {"query": "A"}),
        _asst_tool("c2", "search", {"query": "B"}),
        FINAL_MESSAGE,
    ])
    executor = AgentFCPersistentExecutor(
        llm_client=client,
        model="deepseek-v4-flash",
        max_iterations=5,
        db_path=db_path,
        max_tool_output_chars=500,
        context_char_budget=1100,
        compaction_trigger_ratio=0.7,
        compaction_summarizer=lambda _t: ("自定义摘要：已查 A/B", (800, 120, 300)),
    )
    res = executor.run("汇总", task_id=task_id)
    assert res["success"] is True
    assert executor.compaction_count >= 1

    tc = task_cost(db_path, task_id, "deepseek-v4-flash")
    assert tc["compaction_input_tokens"] == 800
    assert tc["compaction_output_tokens"] == 120
    assert tc["cached_input_tokens"] == 300

    wc = workflow_cost(db_path, wf_id, "deepseek-v4-flash")
    assert wc["compaction_input_tokens"] == 800
    assert wc["compaction_output_tokens"] == 120
