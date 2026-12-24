import json
import logging
import socket
import sqlite3
import threading
import uuid
from typing import Any
import os

from app.artifacts import ArtifactStore, extract_json_payload
from app.config import get_settings
from app.agent_fc_persistent import AgentFCPersistentExecutor
from app.approvals import create_approval_request
from app.agent_profiles import AgentProfile
from app.db import connect as connect_db, scoped_db_path, utc_after_seconds_ms, utc_now_ms
from app.domains import DEFAULT_DOMAIN_REGISTRY
from app.events import notify_orchestrator_wake, publish_event, publish_workflow_event
from app.logging_setup import log_context
from app.memory import MemoryStore


logger = logging.getLogger(__name__)


class PersistentTaskRuntime:
    """把通用 Worker 和 SQLite/PostgreSQL 持久化 Agent 接起来（含 Lease 心跳续约与事件唤醒）。"""

    def __init__(
        self,
        db_path: str = "agent.db",
        redis_client: Any = None,
        llm_client: Any = None,
        worker_id: str | None = None,
        lease_seconds: float | None = None,
    ):
        self.db_path = db_path
        self.redis_client = redis_client
        self.llm_client = llm_client
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.lease_seconds = (
            float(lease_seconds) if lease_seconds is not None else float(get_settings().task_lease_seconds)
        )

    def load_task(self, task_id: str) -> dict[str, Any] | None:
        """从数据库读取队列任务（含租约持有者与到期时间，供 should_stop 校验）。"""
        conn = connect_db(self.db_path, row_factory=True)
        try:
            row = conn.execute(
                "SELECT id, workflow_id, node_id, question, status, max_iterations, "
                "lease_owner, lease_expires_at "
                "FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def claim_task(self, task_id: str) -> dict[str, Any] | None:
        """原子 CAS 抢占任务并签发 Lease 租约：仅当 status 仍为 PENDING 时置为 RUNNING。"""
        lease_until = utc_after_seconds_ms(self.lease_seconds)
        conn = connect_db(self.db_path, row_factory=True)
        try:
            cur = conn.execute(
                "UPDATE tasks SET status = 'RUNNING', "
                "started_at = COALESCE(started_at, ?), "
                "lease_owner = ?, lease_expires_at = ?, "
                "updated_at = datetime('now') "
                "WHERE id = ? AND status = 'PENDING'",
                (utc_now_ms(), self.worker_id, lease_until, task_id),
            )
            conn.commit()
            if cur.rowcount != 1:
                return None
            row = conn.execute(
                "SELECT id, workflow_id, node_id, question, status, max_iterations, "
                "lease_owner, lease_expires_at "
                "FROM tasks WHERE id = ?",
                (task_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def renew_lease(self, task_id: str) -> bool:
        """续期当前 Worker 持有的任务租约；若任务已退出 RUNNING 或归属变更返回 False。"""
        lease_until = utc_after_seconds_ms(self.lease_seconds)
        conn = connect_db(self.db_path)
        try:
            cur = conn.execute(
                "UPDATE tasks SET lease_expires_at = ?, updated_at = datetime('now') "
                "WHERE id = ? AND status = 'RUNNING' AND lease_owner = ?",
                (lease_until, task_id, self.worker_id),
            )
            conn.commit()
            return cur.rowcount == 1
        finally:
            conn.close()

    def _clear_lease(self, task_id: str) -> None:
        conn = connect_db(self.db_path)
        try:
            conn.execute(
                "UPDATE tasks SET lease_owner = NULL, lease_expires_at = NULL "
                "WHERE id = ? AND lease_owner = ?",
                (task_id, self.worker_id),
            )
            conn.commit()
        finally:
            conn.close()

    def _start_heartbeat(self, task_id: str) -> tuple[threading.Event, threading.Thread]:
        stop_event = threading.Event()
        interval = max(0.05, self.lease_seconds / 3.0)

        def _beat() -> None:
            while not stop_event.wait(interval):
                try:
                    if not self.renew_lease(task_id):
                        break
                except Exception as exc:  # noqa: BLE001
                    logger.warning("lease_renew_failed", extra={"task_id": task_id, "error": str(exc)})

        thread = threading.Thread(
            target=_beat, name=f"lease-{task_id[:8]}", daemon=True
        )
        thread.start()
        return stop_event, thread

    def mark_failed(self, task_id: str, error: Exception) -> None:
        """任务异常退出时的兜底：把还在 PENDING/RUNNING 的任务标记为 FAILED。

        正常情况下执行器自己会写 FAILED；但如果是执行器之外的错误
        （例如数据库锁、序列化失败），这里保证任务不会永远卡在 RUNNING。
        """
        conn = connect_db(self.db_path)
        try:
            conn.execute(
                "UPDATE tasks SET status = 'FAILED', answer = ?, "
                "lease_owner = NULL, lease_expires_at = NULL, updated_at = datetime('now') "
                "WHERE id = ? AND status IN ('PENDING', 'RUNNING') "
                "AND (lease_owner IS NULL OR lease_owner = ?)",
                (f"执行出错: {error}", task_id, self.worker_id),
            )
            conn.commit()
        finally:
            conn.close()

    def _resolve_workflow_node_context(
        self, task: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
        """一次查库取回 (node_cfg, domain, workflow_metadata)，兼顾极简旧表无新列场景。"""
        workflow_id = task.get("workflow_id")
        node_id = task.get("node_id")
        if not workflow_id or not node_id:
            return None, "general", {}
        conn = connect_db(self.db_path, row_factory=True)
        try:
            try:
                row = conn.execute(
                    "SELECT dag, COALESCE(domain, 'general') AS domain, metadata_json, "
                    "COALESCE(execution_mode, 'dag') AS execution_mode "
                    "FROM workflows WHERE id = ?",
                    (workflow_id,),
                ).fetchone()
                has_meta_cols = True
            except Exception:  # noqa: BLE001
                row = conn.execute(
                    "SELECT dag FROM workflows WHERE id = ?", (workflow_id,)
                ).fetchone()
                has_meta_cols = False
        finally:
            conn.close()
        if row is None:
            return None, "general", {}
        dag = json.loads(row["dag"])
        domain = str(row["domain"] or "general") if has_meta_cols else "general"
        raw_meta = row["metadata_json"] if has_meta_cols else None
        metadata = json.loads(raw_meta) if raw_meta else {}
        for node in dag.get("nodes", []):
            if node.get("id") == node_id:
                return node, domain, metadata
        if has_meta_cols and row["execution_mode"] == "actor":
            conn2 = connect_db(self.db_path, row_factory=True)
            try:
                arow = conn2.execute(
                    "SELECT node_id, agent_type, description, output_artifact_type, "
                    "requires_approval, protected "
                    "FROM actor_graph_nodes WHERE workflow_id = ? AND node_id = ?",
                    (workflow_id, node_id),
                ).fetchone()
                if arow is not None:
                    return (
                        {
                            "id": arow["node_id"],
                            "agent_type": arow["agent_type"],
                            "description": arow["description"],
                            "output_artifact_type": arow["output_artifact_type"],
                            "requires_approval": bool(arow["requires_approval"]),
                            "protected": bool(arow["protected"]),
                            "use_blackboard": True,
                            "_execution_mode": "actor",
                        },
                        domain,
                        metadata,
                    )
            except Exception:  # noqa: BLE001
                pass
            finally:
                conn2.close()
        return None, domain, metadata

    def _resolve_node_config(self, task: dict[str, Any]) -> dict[str, Any] | None:
        node_cfg, _domain, _meta = self._resolve_workflow_node_context(task)
        return node_cfg

    def _resolve_profile(self, task: dict[str, Any]) -> AgentProfile | None:
        """按工作流领域 + 节点 agent_type 找出角色档案；查不到返回 None（表示用默认行为）。"""
        node_cfg, domain, _meta = self._resolve_workflow_node_context(task)
        if node_cfg is None:
            return None
        return DEFAULT_DOMAIN_REGISTRY.resolve_profile(domain, node_cfg.get("agent_type"))

    def _build_memory_prompt_prefix(self, metadata: dict[str, Any]) -> str:
        """Phase 3 L3/L4 长期记忆前缀装配：按 brand_id 确定性注入品牌快照与近期审批教训。"""
        brand_id = str((metadata or {}).get("brand_id") or "").strip()
        if not brand_id:
            return ""
        try:
            mem_store = MemoryStore(self.db_path)
            sections: list[str] = []
            snapshot = mem_store.build_brand_snapshot(brand_id)
            if snapshot:
                sections.append(snapshot)
            lessons = mem_store.search_episodic_memories(
                brand_id,
                memory_types=("approval_lesson", "anti_pattern"),
                limit=3,
            )
            if lessons:
                lesson_lines = [f"【历史人工审批教训（L4 Memory | brand_id={brand_id}）】"]
                for item in lessons:
                    lesson_lines.append(f"- {item['title']}：{item['summary']}")
                sections.append("\n".join(lesson_lines))
            return "\n\n".join(sections)
        except Exception as exc:  # noqa: BLE001
            logger.warning("memory_prefix_build_failed", extra={"brand_id": brand_id, "error": str(exc)})
            return ""

    def _should_enable_blackboard(
        self, task: dict[str, Any], node_cfg: dict[str, Any] | None
    ) -> bool:
        workflow_id = task.get("workflow_id")
        if not workflow_id:
            return False
        if node_cfg and (
            node_cfg.get("use_blackboard")
            or node_cfg.get("output_artifact_type")
            or node_cfg.get("revise_target")
        ):
            return True
        try:
            return bool(ArtifactStore(self.db_path).get_latest_by_node(workflow_id))
        except Exception:  # noqa: BLE001
            return False

    def _auto_persist_node_artifact(
        self,
        task: dict[str, Any],
        node_cfg: dict[str, Any] | None,
        result: dict[str, Any] | None,
        status: str | None,
    ) -> None:
        """若节点启用了 L2 黑板且完成时未手动调用 write_artifact，则自动落盘版本化产物。"""
        if status != "COMPLETED":
            return
        workflow_id = task.get("workflow_id")
        node_id = task.get("node_id")
        if not workflow_id or not node_id:
            return
        answer = (result or {}).get("answer")
        if not answer:
            return
        store = ArtifactStore(self.db_path)
        if store.has_artifacts_for_task(task["id"]):
            return
        parsed = extract_json_payload(answer)
        content: Any = parsed if parsed is not None else {"text": answer}
        artifact_type = (
            (node_cfg or {}).get("output_artifact_type") or "node_output"
        )
        store.save_artifact(
            workflow_id,
            node_id,
            content,
            task_id=task["id"],
            artifact_type=str(artifact_type),
        )
      

    def get_status(self, task_id: str) -> str | None:
        task = self.load_task(task_id)
        return task["status"] if task else None

    def should_stop(self, task_id: str) -> bool:
        """任务消失、状态不再为 RUNNING（如被取消或租约过期被回收为 FAILED），
        或租约已被其他 Worker 接管时，在 Agent 安全点立即停止，避免旧 Worker 继续烧 token。
        """
        task = self.load_task(task_id)
        if task is None or task.get("status") != "RUNNING":
            return True
        lease_owner = task.get("lease_owner")
        if lease_owner is not None and lease_owner != self.worker_id:
            return True
        return False

    def _has_steps(self, task_id: str) -> bool:
        """这个任务是否已经有执行记录（= 它是续跑，不是第一次跑）。

        阶段 6-D 用它区分 run / resume 两条路：
        审批回来重新入队的任务，steps 表里已经有历史了。
        """
        conn = connect_db(self.db_path, row_factory=True)
        try:
            row = conn.execute(
                "SELECT 1 FROM steps WHERE task_id = ? LIMIT 1", (task_id,)
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def _mark_task_started(self, task_id: str) -> None:
        """记下这次尝试真正开始的时刻（阶段 7-C）。

        COALESCE 而不是直接赋值：审批暂停后 resume 会再进一次 run_task，
        但"这个任务是什么时候开始干的"应该保持第一次的值 ——
        否则 trace 上会看到同一次执行被切成两段。
        """
        conn = connect_db(self.db_path)
        try:
            conn.execute(
                "UPDATE tasks SET started_at = COALESCE(started_at, ?) WHERE id = ?",
                (utc_now_ms(), task_id),
            )
            conn.commit()
        finally:
            conn.close()

    def _mark_task_finished(self, task_id: str) -> None:
        """记下这次尝试结束的时刻。放在 finally 里：崩了也要留下结束时间。

        不记的后果是 trace 上这一段的耗时显示为"未知"，而"未知"恰恰出现在
        你最需要它的那次（失败的那次）。仅在当前 Worker 仍持有租约或租约为空时写入，
        避免失去租约的旧 Worker 覆盖新接管者的 finished_at。
        """
        conn = connect_db(self.db_path)
        try:
            conn.execute(
                "UPDATE tasks SET finished_at = ? "
                "WHERE id = ? AND (lease_owner = ? OR (lease_owner IS NULL AND finished_at IS NULL))",
                (utc_now_ms(), task_id, self.worker_id),
            )
            conn.commit()
        finally:
            conn.close()

    def run_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """创建持久化执行器并运行一个任务。

        整个方法体绑在 log_context 里：入口绑一次，下面十几层（执行器、工具调用、
        审批、成本闸门）打出来的日志自动带上 task_id / workflow_id / node_id。
        """
        task_id = task["id"]
        # 用 with 而不是 bind_context + clear_context 两行：with 在异常和提前 return
        # 时都会恢复。手写 clear 只要漏在某个 return 之前，上下文就泄漏给下一个任务，
        # 而串号的日志比没有日志更难查（你会照着一份错误的时间线去排查）。
        with log_context(
            task_id=task_id,
            workflow_id=task.get("workflow_id"),
            node_id=task.get("node_id"),
        ):
            logger.info("task_started")
            task_id = task["id"]

            def on_step(event):
                publish_event(task_id, event, client=self.redis_client)

            # 按工作流领域 + 节点角色装配，并注入按 brand_id 隔离的 L3/L4 长期记忆前缀
            node_cfg, domain, workflow_meta = self._resolve_workflow_node_context(task)
            profile = (
                DEFAULT_DOMAIN_REGISTRY.resolve_profile(domain, node_cfg.get("agent_type"))
                if node_cfg is not None
                else None
            )
            enable_blackboard = self._should_enable_blackboard(task, node_cfg)
            is_gateway = hasattr(self.llm_client, "complete")

            base_prompt = profile.system_prompt if profile else None
            memory_prefix = self._build_memory_prompt_prefix(workflow_meta)
            if memory_prefix:
                effective_prompt = (
                    f"{base_prompt}\n\n{memory_prefix}" if base_prompt else memory_prefix
                )
            else:
                effective_prompt = base_prompt

            executor = AgentFCPersistentExecutor(
                llm_client=self.llm_client,
                model=None if is_gateway else get_settings().deepseek_model,
                max_iterations=task["max_iterations"],
                db_path=self.db_path,
                on_step=on_step,
                should_stop=lambda: self.should_stop(task_id),
                system_prompt=effective_prompt,
                tool_names=profile.tools if profile else None,
                workflow_id=task.get("workflow_id"),
                node_id=task.get("node_id"),
                agent_type=profile.name if profile else None,
                model_tier=profile.model_tier if profile else "balanced",
                enable_blackboard=enable_blackboard,
                # 阶段 6-D：Agent 自己请求人工审批时，用它建审批记录
                request_approval=lambda requested_task_id, reason: create_approval_request(
                    self.db_path, requested_task_id, task.get("workflow_id"),
                    task.get("node_id"), reason,
                ),
            )

            # 已经有执行记录 = 续跑（审批批准后重新入队 / 失败重试），必须 resume：
            # run() 会从 iteration 1 重新写 step，直接撞 UNIQUE(task_id, iteration)。
            # 调用方（Worker）已在入口通过 claim_task 原子抢占并置为 RUNNING，因此传 claimed=True。
            self._mark_task_started(task_id)
            hb_stop, hb_thread = self._start_heartbeat(task_id)
            from app.actor.guardrails import ActorGuardrails
            from app.actor.tools import scoped_actor_context

            actor_rules = (
                ActorGuardrails.from_dict(workflow_meta.get("actor_guardrails"))
                if isinstance(workflow_meta.get("actor_guardrails"), dict)
                else None
            )
            is_actor_node = bool(node_cfg and node_cfg.get("_execution_mode") == "actor")
            try:
                with scoped_db_path(self.db_path):
                    with scoped_actor_context(
                        workflow_id=task.get("workflow_id") if is_actor_node else None,
                        node_id=task.get("node_id") if is_actor_node else None,
                        guardrails=actor_rules,
                    ):
                        if self._has_steps(task_id):
                            result = executor.resume(task_id, claimed=True)
                        else:
                            result = executor.run(task["question"], task_id=task_id, claimed=True)
            finally:
                hb_stop.set()
                hb_thread.join(timeout=1.0)
                # 先记结束时间再清租约，保证 _mark_task_finished 的 lease_owner 校验命中
                self._mark_task_finished(task_id)
                self._clear_lease(task_id)

            status = self.get_status(task_id)
            if enable_blackboard:
                self._auto_persist_node_artifact(task, node_cfg, result, status)
            logger.info("task_completed", extra={"status": status})

            if task.get("workflow_id"):
                workflow_id = task["workflow_id"]
                event = {
                    "type": "node_finished",
                    "node_id": task.get("node_id"),
                    "task_id": task_id,
                    "status": status,
                }
                publish_workflow_event(workflow_id, event, client=self.redis_client)
                # 事件驱动唤醒编排器，避免干等 2 秒轮询窗口
                if self.redis_client is not None:
                    notify_orchestrator_wake(reason=f"node_finished:{workflow_id}", client=self.redis_client)
            return result
