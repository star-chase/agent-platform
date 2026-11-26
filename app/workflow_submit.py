"""Workflow 提交服务：把一句用户目标变成一条 RUNNING 的 workflow。

和 `task_submit.py` 同一个模式：HTTP 层只做参数校验和错误码映射，
真正的逻辑放在这个**可离线单测**的服务函数里。
"""

from typing import Any

from app.planner import PlannerError, dag_to_plan


def create_workflow_from_goal(
    goal: str, planner: Any, store: Any, budget_usd: float | None = None
) -> dict[str, Any]:
    """调 Planner 规划 DAG 并落库，返回提交结果。

    budget_usd（阶段 7-A-2）：整条 workflow 的成本上限，None = 不限量。
    必须在建行的同一刻写进去：预算防线靠"每次调用前查库"生效，
    事后补写就会出现一段"以为有预算其实没有"的窗口。

    Returns:
        {"workflow_id": ..., "goal": ..., "status": "RUNNING", "budget_usd": ..., "nodes": [...]}

    Raises:
        ValueError: goal 为空，或 Planner 规划失败（PlannerError 统一转成 ValueError，
            HTTP 层再把它映射成 422）。
    """
    if not goal or not goal.strip():
        raise ValueError("goal 不能为空")
    try:
        dag = planner.plan(goal)
    except PlannerError as error:
        raise ValueError(str(error)) from error

    planner_usage = getattr(planner, "last_usage", None) or {}
    planner_in = int(planner_usage.get("input_tokens", 0) or 0)
    planner_out = int(planner_usage.get("output_tokens", 0) or 0)
    planner_ms = int(planner_usage.get("duration_ms", 0) or 0)

    create_kwargs: dict[str, Any] = {"status": "RUNNING", "budget_usd": budget_usd}
    if planner_in or planner_out or planner_ms:
        create_kwargs.update(
            planner_input_tokens=planner_in,
            planner_output_tokens=planner_out,
            planner_duration_ms=planner_ms,
        )
    workflow_id = store.create_workflow(goal, dag_to_plan(dag), **create_kwargs)
    return {
        "workflow_id": workflow_id,
        "goal": goal,
        "status": "RUNNING",
        "budget_usd": budget_usd,
        "nodes": sorted(dag.nodes),
    }


