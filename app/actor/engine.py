"""动态图 / Actor 调度引擎（与旧静态 DAG WorkflowScheduler 双轨并存）。

核心职责（仍然遵循“调度器只做决策 + 记账，执行交给 worker”）：
1. 从 `actor_graph_nodes` 读出当前图拓扑（允许节点在运行时被任意 Actor 动态新增/改图/取消）；
2. 强制执行 `ActorGuardrails`：全局并发上限、预算上限、不可绕过受保护门禁；
3. 自动把未读 `actor_messages` 信箱与上游 L2 Blackboard 清单拼装进被派发节点的任务上下文；
4. 节点依赖满足（已完成或被显式取消的非受保护依赖）时创建 task 并入队，无进展/死锁时安全收口。
"""

from __future__ import annotations

import json
from typing import Any, Callable

from app.actor.guardrails import ActorGuardrails
from app.actor.store import ActorGraphStore
from app.artifacts import ArtifactStore, format_blackboard_manifest
from app.workflow_runner import CANCELLED, COMPLETED, DISPATCHED, FAILED, WAITING


class ActorGraphEngine:
    """动态 Actor 工作流调度引擎。"""

    def __init__(
        self,
        store: Any,
        actor_store: ActorGraphStore,
        enqueue: Callable[[str], None],
        *,
        guardrails: ActorGuardrails | None = None,
        request_approval: Callable[[str, str, str, str | None], None] | None = None,
        max_node_attempts: int = 3,
    ) -> None:
        self.store = store
        self.actor_store = actor_store
        self.enqueue = enqueue
        self.guardrails = guardrails or ActorGuardrails()
        self.request_approval = request_approval
        self.max_node_attempts = max(1, int(max_node_attempts))
        self.last_dispatched: list[str] = []
        self.last_waiting_approval: list[str] = []
        self.last_revisions: list[dict[str, Any]] = []

    def _compose_actor_question(
        self,
        workflow_id: str,
        node: dict[str, Any],
        upstream_outputs: dict[str, str],
        inbox_messages: list[dict[str, Any]],
    ) -> str:
        sections: list[str] = [str(node["description"])]
        if node.get("protected"):
            sections.append("【引擎护栏声明】本节点属于受保护门禁节点，任何动态改图均不可删除或绕过。")

        db_path = getattr(self.store, "db_path", None)
        if db_path and node.get("depends_on"):
            try:
                latest_arts = ArtifactStore(db_path).get_latest_by_node(workflow_id)
                dep_arts = {
                    dep: latest_arts[dep]
                    for dep in node["depends_on"]
                    if dep in latest_arts
                }
                manifest = format_blackboard_manifest(dep_arts)
                if manifest:
                    sections.append(manifest)
            except Exception:  # noqa: BLE001
                pass

        if inbox_messages:
            lines = ["【Actor 信箱来信（Inbox）】"]
            for msg in inbox_messages:
                body = json.dumps(msg["payload"], ensure_ascii=False)
                lines.append(f"- 来自 {msg['from_node_id']} [{msg['msg_type']}]：{body[:600]}")
            sections.append("\n".join(lines))

        if upstream_outputs:
            lines = ["【上游节点摘要】"]
            for dep_id, text in upstream_outputs.items():
                lines.append(f"- {dep_id}: {str(text)[:400]}")
            sections.append("\n".join(lines))

        return "\n\n".join(sections)

    def _collect_final_output(
        self, nodes: list[dict[str, Any]], outputs: dict[str, str]
    ) -> str:
        depended_on: set[str] = set()
        for node in nodes:
            if node["status"] != "CANCELLED":
                depended_on.update(node.get("depends_on") or [])
        sinks = [
            n["node_id"]
            for n in nodes
            if n["status"] == "COMPLETED" and n["node_id"] not in depended_on
        ]
        if not sinks:
            sinks = [n["node_id"] for n in nodes if n["node_id"] in outputs]
        return "\n\n".join(outputs[nid] for nid in sinks if nid in outputs)

    def tick(self, workflow_id: str) -> str:
        """执行一轮动态图状态同步与就绪 Actor 派发。"""
        self.last_dispatched = []
        self.last_waiting_approval = []
        self.last_revisions = []

        wf = self.store.get_workflow(workflow_id)
        if wf is None:
            return FAILED
        if wf.get("status") == "CANCELLED":
            return CANCELLED

        meta = wf.get("metadata") or {}
        effective_rules = (
            ActorGuardrails.from_dict(meta["actor_guardrails"])
            if isinstance(meta.get("actor_guardrails"), dict)
            else self.guardrails
        )

        nodes = self.actor_store.list_nodes(workflow_id)
        if not nodes:
            self.store.update_workflow_status(workflow_id, FAILED, "动态图为空，无可调度 Actor")
            return FAILED

        sched = self.store.get_scheduling_state(workflow_id)
        completed: set[str] = set(sched.get("completed") or set())
        failed: set[str] = set(sched.get("failed") or set())
        fatal: set[str] = set(sched.get("fatal") or set())
        cancelled_tasks: set[str] = set(sched.get("cancelled") or set())
        dispatched: set[str] = set(sched.get("dispatched") or set())
        outputs: dict[str, str] = dict(sched.get("outputs") or {})
        attempts: dict[str, int] = dict(sched.get("attempts") or {})

        # 同步 task 状态回 actor_graph_nodes（仅更新实际变更）
        nodes_by_id: dict[str, dict[str, Any]] = {}
        active_running = 0
        for node in nodes:
            nid = node["node_id"]
            nodes_by_id[nid] = node
            if node["status"] == "CANCELLED":
                continue
            if nid in completed and node["status"] != "COMPLETED":
                self.actor_store.update_node_status(workflow_id, nid, "COMPLETED")
                node["status"] = "COMPLETED"
            elif nid in fatal:
                self.actor_store.update_node_status(workflow_id, nid, "BUDGET_EXCEEDED")
                node["status"] = "BUDGET_EXCEEDED"
            elif nid in failed and attempts.get(nid, 0) >= self.max_node_attempts:
                self.actor_store.update_node_status(workflow_id, nid, "FAILED")
                node["status"] = "FAILED"
            elif nid in cancelled_tasks and node["status"] != "CANCELLED":
                # 若是受保护节点任务被人类取消，则终止整条工作流
                if effective_rules.is_protected(
                    agent_type=node.get("agent_type"),
                    protected_flag=bool(node.get("protected")),
                ):
                    self.store.update_workflow_status(workflow_id, CANCELLED, "受保护门禁节点已取消")
                    return CANCELLED
                self.actor_store.update_node_status(workflow_id, nid, "CANCELLED")
                node["status"] = "CANCELLED"
            elif node["status"] in ("RUNNING", "WAITING_APPROVAL"):
                active_running += 1
            elif nid in dispatched and nid not in completed and nid not in failed:
                active_running += 1

        # 任一受保护节点预算耗尽或彻底失败 -> 工作流失败（绝不带病完成）
        for node in nodes:
            if node["status"] == "BUDGET_EXCEEDED":
                self.store.update_workflow_status(
                    workflow_id, FAILED, f"Actor 节点 '{node['node_id']}' 超出预算上限"
                )
                return FAILED
            if node["status"] == "FAILED" and effective_rules.is_protected(
                agent_type=node.get("agent_type"),
                protected_flag=bool(node.get("protected")),
            ):
                self.store.update_workflow_status(
                    workflow_id, FAILED, f"受保护门禁节点 '{node['node_id']}' 执行失败"
                )
                return FAILED

        # 计算哪些节点已完成或非受保护已取消（可满足依赖）
        terminal_ok_or_culled = {
            nid
            for nid, node in nodes_by_id.items()
            if node["status"] == "COMPLETED"
            or (
                node["status"] == "CANCELLED"
                and not effective_rules.is_protected(
                    agent_type=node.get("agent_type"),
                    protected_flag=bool(node.get("protected")),
                )
            )
        }
        non_cancelled_nodes = [n for n in nodes if n["status"] != "CANCELLED"]
        if non_cancelled_nodes and all(
            n["status"] in ("COMPLETED", "FAILED") for n in non_cancelled_nodes
        ):
            final_text = self._collect_final_output(nodes, outputs)
            self.store.update_workflow_status(workflow_id, COMPLETED, final_text)
            return COMPLETED

        # 并发上限内的就绪节点派发（含失败重试）
        dispatched_any = False
        slots = max(0, effective_rules.max_concurrent_nodes - active_running)
        for node in nodes:
            if slots <= 0:
                break
            nid = node["node_id"]
            if node["status"] == "CANCELLED" or nid in completed or nid in fatal:
                continue
            if nid in dispatched and nid not in failed:
                continue
            if nid in failed and attempts.get(nid, 0) >= self.max_node_attempts:
                continue
            deps = list(node.get("depends_on") or [])
            if not all(dep in terminal_ok_or_culled for dep in deps):
                continue

            upstream_out = {dep: outputs[dep] for dep in deps if dep in outputs}
            inbox = self.actor_store.pop_unread_messages(workflow_id, nid, mark_read=True)
            question = self._compose_actor_question(workflow_id, node, upstream_out, inbox)
            requires_approval = bool(node.get("requires_approval"))
            if requires_approval and self.request_approval is None:
                raise RuntimeError(
                    f"受保护审批节点 '{nid}' 要求人工审批，但调度器未注入 request_approval（fail-closed）"
                )
            task_status = "WAITING_APPROVAL" if requires_approval else "PENDING"
            task_id = self.store.create_node_task(
                workflow_id,
                nid,
                question,
                deps,
                upstream_outputs=upstream_out,
                status=task_status,
            )
            if requires_approval:
                self.request_approval(
                    workflow_id, nid, task_id, f"Actor 受保护节点 '{nid}' 请求执行审批"
                )
                self.actor_store.update_node_status(workflow_id, nid, "WAITING_APPROVAL")
                self.last_waiting_approval.append(nid)
            else:
                self.enqueue(task_id)
                self.actor_store.update_node_status(workflow_id, nid, "RUNNING")
                self.last_dispatched.append(nid)
            dispatched_any = True
            slots -= 1

        if dispatched_any:
            return DISPATCHED

        # 死锁保护：没有运行中节点，也没有可派发节点，仍有未完成节点
        if active_running == 0:
            self.store.update_workflow_status(
                workflow_id, FAILED, "动态图出现无法满足的依赖死锁，调度已终止"
            )
            return FAILED
        return WAITING
