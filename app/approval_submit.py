"""审批决策服务（阶段 6-C）：把"人类点了批准/拒绝"变成"系统继续/终止"。

和 task_submit / workflow_submit 同一个模式：HTTP 层只做参数校验和错误码映射，
真正的逻辑放这里，用临时库 + 假的入队函数就能离线测透。

为什么"决策"和"入队"是两步：
    decide_approval 负责 **数据库事实**（审批记录 + 任务状态 + workflow 状态）；
    enqueue 负责 **消息投递**（可能失败、可能重复）。
    先落库、后投递，是 at-least-once 的基本要求：投递失败至少状态是对的，
    可以靠对账/重投补齐；反过来（先投递再落库）一旦事务回滚，
    任务就会"凭空跑起来而没有任何记录"。
"""

import logging
from typing import Any, Callable

from app.approvals import decide_approval
from app.memory import consolidate_approval_feedback

logger = logging.getLogger(__name__)


def decide_and_enqueue(
    approval_id: str,
    approved: bool,
    comment: str | None = None,
    decided_by: str | None = None,
    db_path: str | None = None,
    enqueue: Callable[[str], Any] | None = None,
) -> dict:
    """处理一次人类决策；批准时把任务重新入队，并将非空人工批注沉淀进长期记忆（Phase 3）。"""
    result = decide_approval(db_path, approval_id, approved, comment, decided_by)
    if comment and comment.strip():
        approval_info = result.get("approval") or {}
        try:
            consolidate_approval_feedback(
                db_path,
                approval_id=approval_id,
                workflow_id=approval_info.get("workflow_id"),
                node_id=approval_info.get("node_id"),
                approved=approved,
                comment=comment,
                decided_by=decided_by,
                reason=approval_info.get("reason"),
            )
        except Exception as exc:  # noqa: BLE001 —— 记忆沉淀失败绝不阻塞审批主流程
            logger.warning(
                "approval_memory_consolidate_failed",
                extra={"approval_id": approval_id, "error": str(exc)},
            )
    if result["should_enqueue"]:
        if enqueue is None:
            raise RuntimeError(
                f"审批 {approval_id} 已批准，但 enqueue 是 None，部署配置漏了"
            )
        enqueue(result["task_id"])
    return result
