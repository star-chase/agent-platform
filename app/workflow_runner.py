"""Workflow 调度主循环（阶段 5-D-3 + Phase 2 L2 黑板与 Critic–Revise 审校修订闭环）。

核心思路：调度器只做"决策 + 记账"，执行永远交给 worker。每一轮：
    读状态 → 判终态 / 审校打回（Critic–Revise）→ 算出该派发谁 → 建 task 行 + 入队 → 等下一轮

Phase 2 新增能力：
1. **L2 共享黑板指针**：派发下游节点时自动读取上游 Artifact 清单，用指针替代 2000 字暴力截断；
2. **受控 Critic–Revise 闭环**：当声明了 `revise_target` 的审校节点返回结构化 `REVISE` 结论时，
   自动把具体违规/缺陷清单回灌上游目标节点触发新一轮修订（受 `max_revisions` 上限保护，超限按
   `on_max_revisions` 走确定性 `FAILED` 或升级 `WAITING_APPROVAL` 交由人类裁决）；
3. **版本新鲜度不变量**：一旦上游目标节点执行了新一轮修订（`latest_seq[target] > latest_seq[reviewer]`），
   审校节点及中间链路节点自动判为 stale，等上游完成后自动重跑审校，全状态由数据库单调序决定，进程重启零丢失。
"""

from __future__ import annotations

import inspect
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from app.artifacts import ArtifactStore, extract_json_payload
from app.dag import DAG
from app.scheduler import build_node_question, dispatch_ready

# tick() 的五种返回值
COMPLETED = "COMPLETED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"
DISPATCHED = "DISPATCHED"
WAITING = "WAITING"


@dataclass(frozen=True)
class ReviewVerdict:
    """审校节点的结构化判定结果。"""

    verdict: str  # "PASS" | "REVISE" | "REJECT"
    summary: str = ""
    issues: list[Any] = field(default_factory=list)
    score: float | None = None


_FALLBACK_VERDICT_RE = re.compile(
    r'"verdict"\s*:\s*"(PASS|APPROVED|OK|REVISE|NEEDS_REVISION|FIX|FAIL_REVISE|REJECT|REJECTED|BLOCKED|FAIL)"',
    re.IGNORECASE,
)


def _normalize_verdict_token(raw: str) -> str | None:
    token = raw.strip().upper()
    if token in ("PASS", "APPROVED", "OK"):
        return "PASS"
    if token in ("REVISE", "NEEDS_REVISION", "FIX", "FAIL_REVISE"):
        return "REVISE"
    if token in ("REJECT", "REJECTED", "BLOCKED", "FAIL"):
        return "REJECT"
    return None


def parse_review_verdict(
    answer: str | None,
    artifact: dict[str, Any] | None = None,
) -> ReviewVerdict | None:
    """从审校节点产出的 L2 Artifact 或文本 JSON 中解析 PASS / REVISE / REJECT 判定。"""
    payload: Any = None
    if isinstance(artifact, dict) and isinstance(artifact.get("content"), dict):
        if "verdict" in artifact["content"]:
            payload = artifact["content"]
    if payload is None:
        extracted = extract_json_payload(answer)
        if isinstance(extracted, dict) and "verdict" in extracted:
            payload = extracted
    if not isinstance(payload, dict):
        # 截断保护：若 JSON 因 max_tokens 截断未能完整解析，但明确包含 verdict 字段，绝不静默丢弃 REVISE/REJECT
        raw_text = answer if isinstance(answer, str) else ""
        if not raw_text and isinstance(artifact, dict):
            art_content = artifact.get("content")
            if isinstance(art_content, dict) and isinstance(art_content.get("text"), str):
                raw_text = art_content["text"]
        match = _FALLBACK_VERDICT_RE.search(raw_text)
        if match:
            normalized = _normalize_verdict_token(match.group(1))
            if normalized:
                return ReviewVerdict(
                    verdict=normalized,
                    summary="（审校 JSON 输出被截断，已按声明的 verdict 字段安全恢复判定）",
                    issues=[],
                    score=None,
                )
        return None

    normalized = _normalize_verdict_token(str(payload.get("verdict") or ""))
    if normalized is None:
        return None

    raw_issues = payload.get("issues")
    issues = list(raw_issues) if isinstance(raw_issues, list) else []
    summary = str(payload.get("summary") or payload.get("reason") or "").strip()
    raw_score = payload.get("score")
    score: float | None = None
    if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool):
        score = float(raw_score)
    return ReviewVerdict(verdict=normalized, summary=summary, issues=issues, score=score)


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


def sink_nodes(dag: DAG) -> list[str]:
    """末端节点：不被任何其他节点依赖的节点，它们的输出就是 workflow 的最终产出。"""
    depended_on: set[str] = set()
    for dependencies in dag.dependencies.values():
        depended_on |= dependencies
    return sorted(node_id for node_id in dag.nodes if node_id not in depended_on)


def collect_final_output(dag: DAG, outputs: dict[str, str]) -> str:
    """把末端节点的输出拼成 workflow 的 final_output。"""
    return "\n\n".join(
        outputs[node_id] for node_id in sink_nodes(dag) if node_id in outputs
    )


class WorkflowScheduler:
    """按 DAG 依赖派发子任务，支持 Critic–Revise 审校修订闭环，并跟踪 workflow 直到终态。"""

    def __init__(
        self,
        store: Any,
        dag: DAG,
        enqueue: Callable[[str], None],
        poll_interval: float = 2.0,
        max_ticks: int | None = None,
        max_node_attempts: int = 3,
        request_approval: Callable[[str, str, str, str | None], None] | None = None,
    ):
        self.store = store
        self.dag = dag
        self.enqueue = enqueue
        self.request_approval = request_approval
        self.poll_interval = poll_interval
        self.max_ticks = max_ticks
        if max_node_attempts < 1:
            raise ValueError("max_node_attempts 必须 >= 1")
        self.last_dispatched: list[str] = []
        self.last_waiting_approval: list[str] = []
        # Phase 2：本轮触发的 Critic–Revise 修订事件列表（供编排器发 SSE 事件）
        self.last_revisions: list[dict[str, Any]] = []
        self.max_node_attempts = max_node_attempts

    def _load_artifacts(self, workflow_id: str) -> dict[str, dict[str, Any]]:
        if hasattr(self.store, "get_latest_artifacts"):
            return self.store.get_latest_artifacts(workflow_id) or {}
        db_path = getattr(self.store, "db_path", None)
        if not db_path:
            return {}
        try:
            return ArtifactStore(db_path).get_latest_by_node(workflow_id)
        except Exception:  # noqa: BLE001
            return {}

    def _compute_stale_nodes(self, latest_seq: dict[str, int]) -> set[str]:
        """若某节点任一祖先节点的最新任务序大于自身最新任务序，则本节点结果已过期需重跑。"""
        if not latest_seq:
            return set()
        has_revision_edges = any(
            isinstance(payload, dict) and payload.get("revise_target")
            for payload in self.dag.nodes.values()
        )
        if not has_revision_edges:
            return set()
        stale: set[str] = set()
        for node_id in self.dag.nodes:
            node_seq = latest_seq.get(node_id)
            if node_seq is None:
                continue
            for anc in self.dag.ancestors(node_id):
                anc_seq = latest_seq.get(anc)
                if anc_seq is not None and anc_seq > node_seq:
                    stale.add(node_id)
                    break
        return stale

    def _create_node_task(
        self,
        workflow_id: str,
        node_id: str,
        question: str,
        depends_on: list[str],
        *,
        status: str = "PENDING",
        upstream_outputs: dict[str, str] | None = None,
        revision_round: int = 0,
    ) -> str:
        kwargs: dict[str, Any] = {
            "status": status,
            "upstream_outputs": upstream_outputs,
        }
        node_cfg = self.dag.nodes.get(node_id)
        if isinstance(node_cfg, dict) and node_cfg.get("max_iterations") is not None:
            if _accepts_kwarg(self.store.create_node_task, "max_iterations"):
                kwargs["max_iterations"] = int(node_cfg["max_iterations"])
        if revision_round and _accepts_kwarg(self.store.create_node_task, "revision_round"):
            kwargs["revision_round"] = revision_round
        return self.store.create_node_task(workflow_id, node_id, question, depends_on, **kwargs)

    def _verify_domain_review_verdict(
        self,
        workflow: dict[str, Any] | None,
        *,
        node_id: str,
        revise_target: str,
        verdict: ReviewVerdict | None,
        target_artifact: dict[str, Any] | None,
        target_output: str | None,
    ) -> ReviewVerdict | None:
        """若工作流所属 DomainPack 注册了确定性审校钩子，强制执行二次硬复核。"""
        if not isinstance(workflow, dict):
            return verdict
        domain = str(workflow.get("domain") or "general").strip()
        if not domain or domain == "general":
            return verdict
        from app.domains import DEFAULT_DOMAIN_REGISTRY

        pack = DEFAULT_DOMAIN_REGISTRY.get_optional(domain)
        if pack is None or pack.verify_review_verdict is None:
            return verdict
        return pack.verify_review_verdict(
            node_id=node_id,
            revise_target=revise_target,
            verdict=verdict,
            target_artifact=target_artifact,
            target_output=target_output,
            workflow_meta=workflow.get("metadata") or {},
            db_path=getattr(self.store, "db_path", None),
        )

    def tick(self, workflow_id: str) -> str:
        """执行一轮调度，返回本轮结果：COMPLETED / FAILED / CANCELLED / DISPATCHED / WAITING。"""
        self.last_dispatched = []
        self.last_waiting_approval = []
        self.last_revisions = []

        # 终态幂等守卫
        wf: dict[str, Any] | None = None
        if hasattr(self.store, "get_workflow"):
            wf = self.store.get_workflow(workflow_id)
            if wf is not None and wf.get("status") in (COMPLETED, FAILED, CANCELLED):
                return wf["status"]

        state = self.store.get_scheduling_state(workflow_id)
        rev_state = (
            self.store.get_revision_state(workflow_id)
            if hasattr(self.store, "get_revision_state")
            else {}
        )
        latest_seq = rev_state.get("latest_seq") or state.get("latest_seq") or {}
        revision_rounds = rev_state.get("revision_rounds") or state.get("revision_rounds") or {}
        round_attempts = (
            rev_state.get("round_attempts")
            or state.get("round_attempts")
            or state.get("attempts")
            or {}
        )
        stale_nodes = self._compute_stale_nodes(latest_seq)

        effective_completed = set(state["completed"]) - stale_nodes
        effective_failed = set(state["failed"]) - stale_nodes
        effective_fatal = set(state["fatal"]) - stale_nodes

        artifacts_by_node = self._load_artifacts(workflow_id)

        # ---- Phase 2：Critic–Revise 审校判定（在判全部完成之前，确保 REVISE/REJECT 绝不会被误判 COMPLETED）----
        for node_id in sorted(effective_completed):
            node_cfg = self.dag.nodes[node_id]
            if not isinstance(node_cfg, dict):
                continue
            revise_target = node_cfg.get("revise_target")
            if not revise_target or revise_target not in self.dag.nodes:
                continue

            verdict = parse_review_verdict(
                state["outputs"].get(node_id),
                artifacts_by_node.get(node_id),
            )
            verdict = self._verify_domain_review_verdict(
                wf,
                node_id=node_id,
                revise_target=revise_target,
                verdict=verdict,
                target_artifact=artifacts_by_node.get(revise_target),
                target_output=state["outputs"].get(revise_target),
            )
            if verdict is None or verdict.verdict == "PASS":
                continue

            if verdict.verdict == "REJECT":
                self.store.update_workflow_status(
                    workflow_id, FAILED, state["outputs"].get(node_id)
                )
                return FAILED

            # verdict == "REVISE"：检查修订额度并回弹到 revise_target
            max_revisions = int(node_cfg.get("max_revisions", 2))
            current_rev = int(revision_rounds.get(revise_target, 0))
            on_max = str(node_cfg.get("on_max_revisions") or "fail").lower()

            target_depends = sorted(self.dag.dependencies[revise_target])
            target_upstream = {
                dep: state["outputs"][dep]
                for dep in target_depends
                if dep in state["outputs"]
            }

            if current_rev < max_revisions:
                next_rev = current_rev + 1
                feedback = {
                    "from_node": node_id,
                    "revision_round": next_rev,
                    "summary": verdict.summary,
                    "issues": verdict.issues,
                    "previous_output": state["outputs"].get(revise_target),
                    "previous_artifact": artifacts_by_node.get(revise_target),
                    "reviewer_artifact": artifacts_by_node.get(node_id),
                }
                question = build_node_question(
                    self.dag,
                    revise_target,
                    state["outputs"],
                    upstream_artifacts=artifacts_by_node,
                    revision_feedback=feedback,
                )
                task_id = self._create_node_task(
                    workflow_id,
                    revise_target,
                    question,
                    target_depends,
                    status="PENDING",
                    upstream_outputs=target_upstream,
                    revision_round=next_rev,
                )
                self.enqueue(task_id)
                self.last_dispatched = [revise_target]
                self.last_revisions = [{
                    "from_node": node_id,
                    "target_node": revise_target,
                    "revision_round": next_rev,
                    "max_revisions": max_revisions,
                    "summary": verdict.summary,
                    "issues_count": len(verdict.issues),
                }]
                return DISPATCHED

            # 超出自动修订上限：按配置升级人工审批（仅升格一次）或确定性失败
            if on_max == "approval" and current_rev == max_revisions:
                if self.request_approval is None:
                    raise RuntimeError(
                        f"节点 {node_id} 超过最大修订次数（{max_revisions}）需升级人工审批，"
                        "但调度器未注入 request_approval"
                    )
                next_rev = current_rev + 1
                feedback = {
                    "from_node": node_id,
                    "revision_round": next_rev,
                    "summary": f"已达自动修订上限（{max_revisions} 轮），需人类裁决：{verdict.summary}",
                    "issues": verdict.issues,
                    "previous_output": state["outputs"].get(revise_target),
                    "previous_artifact": artifacts_by_node.get(revise_target),
                    "reviewer_artifact": artifacts_by_node.get(node_id),
                }
                question = build_node_question(
                    self.dag,
                    revise_target,
                    state["outputs"],
                    upstream_artifacts=artifacts_by_node,
                    revision_feedback=feedback,
                )
                task_id = self._create_node_task(
                    workflow_id,
                    revise_target,
                    question,
                    target_depends,
                    status="WAITING_APPROVAL",
                    upstream_outputs=target_upstream,
                    revision_round=next_rev,
                )
                reason = (
                    f"审校节点 {node_id} 在 {max_revisions} 轮自动修订后仍要求修改"
                    f"（问题数：{len(verdict.issues)}）：{verdict.summary or '请人工裁决并给出修订指导'}"
                )
                self.request_approval(workflow_id, revise_target, task_id, reason)
                self.last_waiting_approval = [revise_target]
                self.last_revisions = [{
                    "from_node": node_id,
                    "target_node": revise_target,
                    "revision_round": next_rev,
                    "max_revisions": max_revisions,
                    "escalated_to_approval": True,
                    "summary": verdict.summary,
                    "issues_count": len(verdict.issues),
                }]
                return DISPATCHED

            self.store.update_workflow_status(
                workflow_id, FAILED, state["outputs"].get(node_id)
            )
            return FAILED

        if set(self.dag.nodes) <= effective_completed:
            final_output = collect_final_output(self.dag, state["outputs"])
            self.store.update_workflow_status(workflow_id, COMPLETED, final_output)
            return COMPLETED

        if state.get("cancelled"):
            if hasattr(self.store, "cancel_pending_tasks"):
                self.store.cancel_pending_tasks(workflow_id)
            self.store.update_workflow_status(workflow_id, CANCELLED)
            return CANCELLED

        if effective_fatal:
            self.store.update_workflow_status(workflow_id, FAILED)
            return FAILED

        retryable: set[str] = set()
        if effective_failed:
            retryable = {
                node_id
                for node_id in effective_failed
                if round_attempts.get(node_id, 0) < self.max_node_attempts
            }
            exhausted = effective_failed - retryable
            if exhausted:
                self.store.update_workflow_status(workflow_id, FAILED)
                return FAILED

        ready = dispatch_ready(
            self.dag,
            effective_completed,
            state["dispatched"],
            retryable=retryable | stale_nodes,
        )
        waiting: list[str] = []
        for node_id in ready:
            question = build_node_question(
                self.dag,
                node_id,
                state["outputs"],
                upstream_artifacts=artifacts_by_node,
            )
            depends_on = sorted(self.dag.dependencies[node_id])
            upstream = {
                dep: state["outputs"][dep]
                for dep in depends_on
                if dep in state["outputs"]
            }
            requires_approval = bool(self.dag.nodes[node_id].get("requires_approval"))

            if requires_approval and self.request_approval is None:
                raise RuntimeError(
                    f"节点 {node_id} 要求人工审批，但调度器没有注入 request_approval"
                )

            # 若因上游修订导致下游审校节点重跑，继承上游最新 revision_round，保持轮次对齐
            inherited_rev = max(
                (int(revision_rounds.get(dep, 0)) for dep in depends_on),
                default=int(revision_rounds.get(node_id, 0)),
            )

            task_id = self._create_node_task(
                workflow_id,
                node_id,
                question,
                depends_on,
                status="WAITING_APPROVAL" if requires_approval else "PENDING",
                upstream_outputs=upstream,
                revision_round=inherited_rev,
            )

            if requires_approval:
                self.request_approval(
                    workflow_id, node_id, task_id,
                    self.dag.nodes[node_id].get("description"),
                )
                waiting.append(node_id)
            else:
                self.enqueue(task_id)

        self.last_dispatched = [node_id for node_id in ready if node_id not in waiting]
        self.last_waiting_approval = waiting
        return DISPATCHED if ready else WAITING

    def run_until_terminal(self, workflow_id: str) -> str:
        """反复 tick 直到 workflow 进入终态，返回最终状态。"""
        ticks = 0
        while self.max_ticks is None or ticks < self.max_ticks:
            ticks += 1
            status = self.tick(workflow_id)
            if status in (COMPLETED, FAILED, CANCELLED):
                return status
            time.sleep(self.poll_interval)
        raise RuntimeError(
            f"workflow {workflow_id} 超过 max_ticks={self.max_ticks} 轮仍未进入终态"
        )
