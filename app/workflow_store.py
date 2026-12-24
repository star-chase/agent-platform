"""Workflow 与子任务的 SQLite 存储层。

阶段 5-D-2：调度器不直接写 SQL，所有"查库/建行"都经过这一层。
好处：5-D-3 的调度主循环可以注入一个假 store 做纯离线测试，
也把 SQL 细节和调度逻辑解耦（和阶段 4-C 给执行器注入 on_step 是同一个思路）。
"""

import json
import sqlite3
import uuid
from typing import Any

from app.db import connect as connect_db
from app.db import ensure_schema
from app.workflow_model import TASK_STATUSES, WORKFLOW_STATUSES


def ensure_workflow_schema(conn: sqlite3.Connection) -> None:
    """幂等地建表（保留旧名字，实际逻辑已合并进 `app.db.ensure_schema`）。"""
    ensure_schema(conn)


class SQLiteWorkflowStore:
    """workflows 表 + tasks 表（workflow 部分）的读写。"""

    def __init__(self, db_path: str = "agent.db"):
        self.db_path = db_path
        conn = connect_db(db_path)
        try:
            ensure_schema(conn)
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        return connect_db(self.db_path, row_factory=True)

    def create_workflow(
        self, goal: str, dag: dict[str, Any], status: str = "PLANNING",
        budget_usd: float | None = None,
        planner_input_tokens: int = 0,
        planner_output_tokens: int = 0,
        planner_duration_ms: int = 0,
        planner_model: str | None = None,
        planner_provider: str | None = None,
        domain: str = "general",
        playbook_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        execution_mode: str = "dag",
    ) -> str:
        """创建一个 workflow，返回 workflow_id。

        budget_usd（阶段 7-A-2）：整个 workflow 的成本上限，None = 不限量。
        预算挂在 workflow 上而不是散在节点上：一条流水线是一个"预算单元"，
        按节点各设一份既没人算得清总额，也没法在派发下一个节点前判断还剩多少。
        """
        if not goal or not goal.strip():
            raise ValueError("goal 不能为空")
        if status not in WORKFLOW_STATUSES:
            raise ValueError(f"非法 workflow 状态：{status}")
        if execution_mode not in ("dag", "actor"):
            raise ValueError(f"非法 execution_mode：{execution_mode}")
        workflow_id = str(uuid.uuid4())
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO workflows "
                "(id, goal, status, dag, budget_usd, planner_input_tokens, planner_output_tokens, "
                "planner_duration_ms, planner_model, planner_provider, domain, playbook_id, "
                "metadata_json, execution_mode) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    workflow_id,
                    goal,
                    status,
                    json.dumps(dag, ensure_ascii=False),
                    budget_usd,
                    int(planner_input_tokens or 0),
                    int(planner_output_tokens or 0),
                    int(planner_duration_ms or 0),
                    planner_model,
                    planner_provider,
                    domain or "general",
                    playbook_id,
                    json.dumps(metadata, ensure_ascii=False) if metadata is not None else None,
                    execution_mode,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return workflow_id

    def get_workflow(self, workflow_id: str) -> dict[str, Any] | None:
        """读取 workflow，dag 字段已还原成 dict；不存在返回 None。"""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, goal, status, dag, final_output, created_at, updated_at, budget_usd, "
                "COALESCE(planner_input_tokens, 0) AS planner_input_tokens, "
                "COALESCE(planner_output_tokens, 0) AS planner_output_tokens, "
                "COALESCE(planner_duration_ms, 0) AS planner_duration_ms, "
                "planner_model, planner_provider, "
                "COALESCE(domain, 'general') AS domain, playbook_id, metadata_json, "
                "COALESCE(execution_mode, 'dag') AS execution_mode "
                "FROM workflows WHERE id = ?",
                (workflow_id,),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        workflow = dict(row)
        workflow["dag"] = json.loads(workflow["dag"])
        raw_meta = workflow.pop("metadata_json", None)
        workflow["metadata"] = json.loads(raw_meta) if raw_meta else {}
        return workflow

    def update_workflow_status(
        self, workflow_id: str, status: str, final_output: str | None = None
    ) -> None:
        """更新 workflow 状态（可选同时写 final_output）。"""
        if status not in WORKFLOW_STATUSES:
            raise ValueError(f"非法 workflow 状态：{status}")
        conn = self._connect()
        try:
            conn.execute(
                "UPDATE workflows SET status = ?, final_output = COALESCE(?, final_output), "
                "updated_at = datetime('now') WHERE id = ?",
                (status, final_output, workflow_id),
            )
            conn.commit()
        finally:
            conn.close()

    def create_node_task(
        self,
        workflow_id: str,
        node_id: str,
        question: str,
        depends_on: list[str],
        upstream_outputs: dict[str, str] | None = None,
        max_iterations: int = 5,
        status: str = "PENDING",
        revision_round: int = 0,
    ) -> str:
        """为 DAG 的一个节点创建子任务，返回 task_id。

        depends_on / upstream_outputs 是 Python 对象，SQLite 只能存文本，
        所以用 json.dumps(..., ensure_ascii=False) 序列化（换 PG 时这两个字段变 JSONB，
        对外接口不变）。

        status 默认 PENDING；阶段 6-B 需要用 "WAITING_APPROVAL" 建行
        —— 节点需要人工审批时，它**一出生就在等人**，而不是先入队再暂停。
        """
        # 白名单式入口：不能让任意字符串写进状态列
        if status not in TASK_STATUSES:
            raise ValueError(f"非法 task 状态：{status}")
        task_id = str(uuid.uuid4())
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO tasks (id, question, status, max_iterations, workflow_id, node_id, "
                "depends_on, upstream_outputs, revision_round) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    task_id, question, status, max_iterations, workflow_id, node_id,
                    json.dumps(depends_on, ensure_ascii=False),
                    json.dumps(upstream_outputs or {}, ensure_ascii=False),
                    int(revision_round or 0),
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return task_id

    def list_node_tasks(self, workflow_id: str) -> list[dict[str, Any]]:
        """列出某个 workflow 的所有子任务（depends_on/upstream_outputs 还原成对象）。"""
        conn = self._connect()
        try:
            rows = conn.execute(
                # rowid 做次级排序键：created_at 只精确到秒，同一秒内建的多条
                # 尝试顺序不确定——而"最新一次尝试"必须严格按插入顺序判定。
                "SELECT rowid, id, node_id, question, status, answer, depends_on, "
                "upstream_outputs, started_at, finished_at, model, provider, "
                "COALESCE(revision_round, 0) AS revision_round "
                "FROM tasks WHERE workflow_id = ? ORDER BY created_at ASC, rowid ASC",
                (workflow_id,),
            ).fetchall()
        finally:
            conn.close()
        tasks = []
        for row in rows:
            task = dict(row)
            task["depends_on"] = json.loads(task["depends_on"] or "[]")
            task["upstream_outputs"] = json.loads(task["upstream_outputs"] or "{}")
            tasks.append(task)
        return tasks

    def get_scheduling_state(self, workflow_id: str) -> dict[str, Any]:
        """汇总调度器需要的全部信息（保持既定 7 键契约不变）。"""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT rowid, node_id, status, answer FROM tasks "
                "WHERE workflow_id = ? ORDER BY rowid ASC",
                (workflow_id,),
            ).fetchall()
        finally:
            conn.close()
        completed, failed, dispatched, outputs, attempts = set(), set(), set(), {}, {}
        fatal: set[str] = set()          # 7-A-2：BUDGET_EXCEEDED 的节点
        cancelled: set[str] = set()      # 节点被取消 -> 取消整条 workflow
        for row in rows:
            if row["node_id"] is None:
                continue
            node_id = row["node_id"]
            dispatched.add(node_id)
            attempts[node_id] = attempts.get(node_id, 0) + 1
            if row["status"] == "COMPLETED":
                completed.add(node_id)
                failed.discard(node_id)
                fatal.discard(node_id)
                cancelled.discard(node_id)
                if row["answer"]:
                    outputs[node_id] = row["answer"]
            elif row["status"] == "FAILED":
                failed.add(node_id)
                completed.discard(node_id)
                fatal.discard(node_id)
                cancelled.discard(node_id)
                outputs.pop(node_id, None)
            elif row["status"] == "BUDGET_EXCEEDED":
                fatal.add(node_id)
                completed.discard(node_id)
                failed.discard(node_id)
                cancelled.discard(node_id)
                outputs.pop(node_id, None)
            elif row["status"] == "CANCELLED":
                cancelled.add(node_id)
                completed.discard(node_id)
                failed.discard(node_id)
                fatal.discard(node_id)
                outputs.pop(node_id, None)
            else:
                completed.discard(node_id)
                failed.discard(node_id)
                fatal.discard(node_id)
                cancelled.discard(node_id)
                outputs.pop(node_id, None)
        return {
            "completed": completed,
            "failed": failed,
            "fatal": fatal,
            "cancelled": cancelled,
            "dispatched": dispatched,
            "outputs": outputs,
            "attempts": attempts,
        }

    def get_revision_state(self, workflow_id: str) -> dict[str, dict[str, int]]:
        """Phase 2 扩展：按插入单调序追踪每个节点的最新序、最高修订轮次与当前轮尝试次数。"""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT rowid, node_id, COALESCE(revision_round, 0) AS revision_round "
                "FROM tasks WHERE workflow_id = ? ORDER BY rowid ASC",
                (workflow_id,),
            ).fetchall()
        finally:
            conn.close()
        latest_seq: dict[str, int] = {}
        revision_rounds: dict[str, int] = {}
        round_attempts: dict[str, int] = {}
        for seq_idx, row in enumerate(rows, start=1):
            node_id = row["node_id"]
            if node_id is None:
                continue
            rev_round = int(row["revision_round"] or 0)
            prev_rev = revision_rounds.get(node_id)
            if prev_rev is None or rev_round != prev_rev:
                round_attempts[node_id] = 1
            else:
                round_attempts[node_id] = round_attempts.get(node_id, 0) + 1
            revision_rounds[node_id] = max(prev_rev or 0, rev_round)
            latest_seq[node_id] = seq_idx
        return {
            "latest_seq": latest_seq,
            "revision_rounds": revision_rounds,
            "round_attempts": round_attempts,
        }

    def cancel_pending_tasks(self, workflow_id: str) -> int:
        """把该 workflow 下仍处于 PENDING 的子任务一并取消，返回受影响行数。"""
        conn = self._connect()
        try:
            cur = conn.execute(
                "UPDATE tasks SET status = 'CANCELLED', "
                "answer = COALESCE(answer, '所属 workflow 已取消'), "
                "updated_at = datetime('now') "
                "WHERE workflow_id = ? AND status = 'PENDING'",
                (workflow_id,),
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    def list_recent(self, limit: int = 20) -> list[dict[str, Any]]:
        """返回最近的 workflow 摘要，供首页列表使用。

        不读 dag：列表只需要目标、状态和预算。
        排序只用 created_at。不能写 rowid —— PostgreSQL 的 workflows 表没有 seq，
        而 app/db.py 会把 SQL 里的 rowid 改写成 seq，这条查询会直接失败。
        """
        try:
            bounded = int(limit)
        except (TypeError, ValueError):
            bounded = 20
        bounded = min(50, max(1, bounded))
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, goal, status, budget_usd, created_at, updated_at "
                "FROM workflows ORDER BY created_at DESC LIMIT ?",
                (bounded,),
            ).fetchall()
        finally:
            conn.close()
        return [dict(row) for row in rows]

    def list_recent_summaries(
        self,
        limit: int = 20,
        *,
        domain: str | None = None,
        brand_id: str | None = None,
        allowed_brands: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        """供 API / 前端列表使用：返回摘要 + domain/playbook/brand_id 元信息，并支持租户品牌过滤。"""
        try:
            bounded = int(limit)
        except (TypeError, ValueError):
            bounded = 20
        bounded = min(50, max(1, bounded))
        # 当需要按租户/品牌过滤时多取一些行再做过滤
        fetch_limit = 200 if (domain or brand_id or allowed_brands is not None) else bounded
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, goal, status, budget_usd, COALESCE(domain, 'general') AS domain, "
                "playbook_id, metadata_json, COALESCE(execution_mode, 'dag') AS execution_mode, "
                "created_at, updated_at "
                "FROM workflows ORDER BY created_at DESC LIMIT ?",
                (fetch_limit,),
            ).fetchall()
        finally:
            conn.close()

        wildcard = allowed_brands is None or "*" in allowed_brands
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            raw_meta = item.pop("metadata_json", None)
            meta = json.loads(raw_meta) if raw_meta else {}
            wf_brand = str(meta.get("brand_id") or "").strip() or None
            wf_domain = str(item.get("domain") or "general")
            if domain and wf_domain != domain:
                continue
            if brand_id and wf_brand != brand_id:
                continue
            if not wildcard and (not wf_brand or wf_brand not in allowed_brands):
                continue
            item["brand_id"] = wf_brand
            out.append(item)
            if len(out) >= bounded:
                break
        return out

    def list_workflow_ids_by_status(self, status: str) -> list[str]:
        """列出某个状态的所有 workflow id（编排进程用它找出待推进的 workflow）。"""
        if status not in WORKFLOW_STATUSES:
            raise ValueError(f"非法 workflow 状态：{status}")
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id FROM workflows WHERE status = ? ORDER BY created_at ASC",
                (status,),
            ).fetchall()
        finally:
            conn.close()
        return [row["id"] for row in rows]

