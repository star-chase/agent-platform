"""Workflow 提交服务：支持动态 Planner 与确定性 Playbook 的 Hybrid 提交（Phase 2）。"""

from __future__ import annotations

import inspect
from typing import Any

from app.planner import PlannerError, dag_to_plan, plan_to_dag
from app.playbooks import DEFAULT_PLAYBOOK_REGISTRY, PlaybookNotFoundError, PlaybookRegistry


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


def create_workflow_from_goal(
    goal: str,
    planner: Any,
    store: Any,
    budget_usd: float | None = None,
    *,
    domain: str = "general",
    playbook_id: str | None = None,
    context: dict[str, Any] | None = None,
    playbook_registry: PlaybookRegistry | None = None,
) -> dict[str, Any]:
    """根据目标（或指定 Playbook 模板）生成并校验 DAG 后落库，返回提交结果。

    Hybrid 模式：
    - 传 `playbook_id`：零 LLM 规划开销，直接按行业 SOP 模板构造并校验确定性 DAG；
    - 不传 `playbook_id`：调用 `planner.plan(goal)` 动态拆解。
    """
    if not goal or not goal.strip():
        raise ValueError("goal 不能为空")

    planner_in = planner_out = planner_ms = 0
    planner_model = planner_provider = None
    resolved_domain = domain or "general"

    if playbook_id:
        registry = playbook_registry or DEFAULT_PLAYBOOK_REGISTRY
        try:
            playbook = registry.get(playbook_id)
            raw_plan = playbook.build_plan(goal, context)
            dag = plan_to_dag(raw_plan)
            resolved_domain = playbook.domain
        except (PlaybookNotFoundError, PlannerError) as error:
            raise ValueError(str(error)) from error
    else:
        try:
            dag = planner.plan(goal)
        except PlannerError as error:
            raise ValueError(str(error)) from error

        planner_usage = getattr(planner, "last_usage", None) or {}
        planner_in = int(planner_usage.get("input_tokens", 0) or 0)
        planner_out = int(planner_usage.get("output_tokens", 0) or 0)
        planner_ms = int(planner_usage.get("duration_ms", 0) or 0)
        planner_model = planner_usage.get("model")
        planner_provider = planner_usage.get("provider")

    create_kwargs: dict[str, Any] = {"status": "RUNNING", "budget_usd": budget_usd}
    if planner_in or planner_out or planner_ms:
        create_kwargs.update(
            planner_input_tokens=planner_in,
            planner_output_tokens=planner_out,
            planner_duration_ms=planner_ms,
        )
    if planner_model and _accepts_kwarg(store.create_workflow, "planner_model"):
        create_kwargs["planner_model"] = planner_model
    if planner_provider and _accepts_kwarg(store.create_workflow, "planner_provider"):
        create_kwargs["planner_provider"] = planner_provider
    if resolved_domain and _accepts_kwarg(store.create_workflow, "domain"):
        create_kwargs["domain"] = resolved_domain
    if playbook_id and _accepts_kwarg(store.create_workflow, "playbook_id"):
        create_kwargs["playbook_id"] = playbook_id
    if context is not None and _accepts_kwarg(store.create_workflow, "metadata"):
        create_kwargs["metadata"] = context

    workflow_id = store.create_workflow(goal, dag_to_plan(dag), **create_kwargs)
    result: dict[str, Any] = {
        "workflow_id": workflow_id,
        "goal": goal,
        "status": "RUNNING",
        "budget_usd": budget_usd,
        "nodes": sorted(dag.nodes),
    }
    if resolved_domain != "general" or playbook_id:
        result["domain"] = resolved_domain
    if playbook_id:
        result["playbook_id"] = playbook_id
    return result
