"""动态图 / Actor 引擎的确定性安全护栏（Guardrails）。

设计铁律：
- 安全边界永远由 Python 引擎硬强制，不靠 Prompt 叮嘱；
- 任何 Agent 在运行时调用 spawn / fork / splice / cancel 时，都必须通过这里的校验；
- 合规审校节点与 HITL 对外发布节点一旦标记 `protected=True`（或属于受保护角色），
  禁止被任何运行时改图操作删除、取消、降级或绕过。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


class GuardrailViolationError(RuntimeError):
    """动态图/Actor 操作违反引擎硬护栏时抛出。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


DEFAULT_PROTECTED_AGENT_TYPES: frozenset[str] = frozenset({
    "ad_compliance_auditor",
    "campaign_publisher",
})


@dataclass(frozen=True)
class ActorGuardrails:
    """动态 Actor 工作流的硬上限与不可绕过策略。"""

    max_depth: int = 4
    max_total_nodes: int = 48
    max_concurrent_nodes: int = 8
    max_generations: int = 3
    max_splices_per_actor: int = 6
    max_fork_width: int = 6
    global_budget_usd: float | None = None
    protected_agent_types: frozenset[str] = field(
        default_factory=lambda: DEFAULT_PROTECTED_AGENT_TYPES
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_depth": self.max_depth,
            "max_total_nodes": self.max_total_nodes,
            "max_concurrent_nodes": self.max_concurrent_nodes,
            "max_generations": self.max_generations,
            "max_splices_per_actor": self.max_splices_per_actor,
            "max_fork_width": self.max_fork_width,
            "global_budget_usd": self.global_budget_usd,
            "protected_agent_types": sorted(self.protected_agent_types),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ActorGuardrails":
        if not data:
            return cls()
        protected = data.get("protected_agent_types")
        return cls(
            max_depth=max(1, int(data.get("max_depth", 4))),
            max_total_nodes=max(1, int(data.get("max_total_nodes", 48))),
            max_concurrent_nodes=max(1, int(data.get("max_concurrent_nodes", 8))),
            max_generations=max(1, int(data.get("max_generations", 3))),
            max_splices_per_actor=max(0, int(data.get("max_splices_per_actor", 6))),
            max_fork_width=max(1, int(data.get("max_fork_width", 6))),
            global_budget_usd=(
                float(data["global_budget_usd"])
                if data.get("global_budget_usd") is not None
                else None
            ),
            protected_agent_types=(
                frozenset(str(x) for x in protected)
                if isinstance(protected, (list, tuple, set, frozenset))
                else DEFAULT_PROTECTED_AGENT_TYPES
            ),
        )

    def is_protected(self, *, agent_type: str | None = None, protected_flag: bool = False) -> bool:
        return bool(protected_flag) or (
            bool(agent_type) and str(agent_type) in self.protected_agent_types
        )

    def validate_spawn(
        self,
        *,
        current_node_count: int,
        parent_depth: int,
        generation: int,
        existing_node_ids: set[str],
        new_node_id: str,
        depends_on: list[str],
        budget_quota_usd: float | None,
        allocated_budget_usd: float,
    ) -> None:
        if not new_node_id or not new_node_id.strip():
            raise GuardrailViolationError("INVALID_NODE_ID", "节点 ID 不能为空")
        if new_node_id in existing_node_ids:
            raise GuardrailViolationError(
                "DUPLICATE_NODE_ID", f"节点 '{new_node_id}' 已存在，禁止覆盖"
            )
        if current_node_count + 1 > self.max_total_nodes:
            raise GuardrailViolationError(
                "MAX_NODES_EXCEEDED",
                f"已达到动态图最大节点上限 ({self.max_total_nodes})，拒绝继续派生 '{new_node_id}'",
            )
        next_depth = parent_depth + 1
        if next_depth > self.max_depth:
            raise GuardrailViolationError(
                "MAX_DEPTH_EXCEEDED",
                f"派生深度 {next_depth} 超过上限 ({self.max_depth})，拒绝派生 '{new_node_id}'",
            )
        if generation > self.max_generations:
            raise GuardrailViolationError(
                "MAX_GENERATIONS_EXCEEDED",
                f"进化代际 {generation} 超过上限 ({self.max_generations})",
            )
        missing_deps = [d for d in depends_on if d not in existing_node_ids]
        if missing_deps:
            raise GuardrailViolationError(
                "UNKNOWN_DEPENDENCY",
                f"依赖节点不存在：{missing_deps}",
            )
        if budget_quota_usd is not None:
            if budget_quota_usd <= 0:
                raise GuardrailViolationError(
                    "INVALID_BUDGET_QUOTA",
                    f"节点预算配额必须 > 0，收到 {budget_quota_usd}",
                )
            if (
                self.global_budget_usd is not None
                and allocated_budget_usd + budget_quota_usd > self.global_budget_usd * 1.0001
            ):
                raise GuardrailViolationError(
                    "BUDGET_QUOTA_EXCEEDED",
                    f"新增配额 ${budget_quota_usd:.4f} 与已分配 ${allocated_budget_usd:.4f} "
                    f"超过全局预算上限 ${self.global_budget_usd:.4f}",
                )

    def validate_fork(self, *, width: int, current_node_count: int) -> None:
        if width < 1:
            raise GuardrailViolationError("INVALID_FORK_WIDTH", "fork 分支数必须 >= 1")
        if width > self.max_fork_width:
            raise GuardrailViolationError(
                "MAX_FORK_WIDTH_EXCEEDED",
                f"单次 fork 分支数 {width} 超过上限 ({self.max_fork_width})",
            )
        if current_node_count + width > self.max_total_nodes:
            raise GuardrailViolationError(
                "MAX_NODES_EXCEEDED",
                f"fork {width} 个节点将超过总节点上限 ({self.max_total_nodes})",
            )

    def validate_cancel(
        self,
        *,
        node_id: str,
        agent_type: str | None,
        protected_flag: bool,
        workflow_cancelling: bool = False,
    ) -> None:
        if workflow_cancelling:
            return
        if self.is_protected(agent_type=agent_type, protected_flag=protected_flag):
            raise GuardrailViolationError(
                "PROTECTED_NODE_IMMUTABLE",
                f"节点 '{node_id}'（role={agent_type}）是受保护的合规/审批门禁节点，禁止被运行时取消或绕过",
            )

    def validate_splice_dependencies(
        self,
        *,
        actor_splice_count: int,
        target_node_id: str,
        old_depends_on: list[str],
        new_depends_on: list[str],
        nodes_by_id: dict[str, dict[str, Any]],
    ) -> None:
        if actor_splice_count >= self.max_splices_per_actor:
            raise GuardrailViolationError(
                "MAX_SPLICES_EXCEEDED",
                f"该 Actor 已达最大改图次数 ({self.max_splices_per_actor})",
            )
        # 不变量 1：禁止剥离对任何受保护门禁节点的依赖（防绕过合规/审批）
        removed_deps = set(old_depends_on) - set(new_depends_on)
        for dep in removed_deps:
            dep_node = nodes_by_id.get(dep) or {}
            if self.is_protected(
                agent_type=dep_node.get("agent_type"),
                protected_flag=bool(dep_node.get("protected")),
            ):
                raise GuardrailViolationError(
                    "PROTECTED_GATE_BYPASS",
                    f"禁止从 '{target_node_id}' 的依赖中移除受保护门禁节点 '{dep}'",
                )
        # 不变量 2：无环性检测（DFS）
        adj: dict[str, list[str]] = {
            nid: list(node.get("depends_on") or [])
            for nid, node in nodes_by_id.items()
        }
        adj[target_node_id] = list(new_depends_on)
        if has_cycle(adj):
            raise GuardrailViolationError(
                "CYCLE_DETECTED",
                f"修改 '{target_node_id}' 依赖 {new_depends_on} 会引入环路，已拒绝改图",
            )


def has_cycle(dependencies: dict[str, list[str]]) -> bool:
    """对 node_id -> [upstream_deps] 做三色 DFS 环检测。"""
    color: dict[str, int] = {}  # 0=未访问, 1=访问中, 2=已完成

    def _dfs(node: str) -> bool:
        state = color.get(node, 0)
        if state == 1:
            return True
        if state == 2:
            return False
        color[node] = 1
        for dep in dependencies.get(node, ()):
            if dep in dependencies and _dfs(dep):
                return True
        color[node] = 2
        return False

    return any(_dfs(node) for node in list(dependencies))
