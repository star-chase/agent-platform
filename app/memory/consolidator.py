"""长期记忆写入门控整合器（Phase 3 MemoryConsolidator）。

职责：
1. **HITL 人工审批经验提炼**：人类批准附批注或拒绝写理由时，自动沉淀为带溯源 `approval_id` 的
   L4 `approval_lesson` / `anti_pattern`；若批注中识别出明确禁用词（如“不要用‘抗老’”），
   按写入门控落盘为 `CANDIDATE` 品牌禁忌词，等待人工一键确认后晋升 `ACTIVE`；
2. **终态案例收口（Write Gate）**：仅在 workflow 进入 `COMPLETED` 终态时提炼正面 `campaign_case`，
   严禁把中途失败或未审过的草稿当作正面经验污染长期记忆。
"""

from __future__ import annotations

import logging
import re
from typing import Any

from app.artifacts import ArtifactStore
from app.memory.store import MemoryStore
from app.workflow_store import SQLiteWorkflowStore

logger = logging.getLogger(__name__)

# 识别审批批注中明确指出的禁词表达，例如：不要用“抗老” / 禁用'第一' / 不能出现「根治」
_FORBIDDEN_HINT_RE = re.compile(
    r"(?:不要用|不要提|禁用|不能用|禁止使用|别写|删掉|去掉)\s*[“\"'「『]([^”\"'」』]{1,24})[”\"'」』]"
)


def extract_forbidden_candidates(comment: str) -> list[str]:
    if not comment:
        return []
    found: list[str] = []
    for match in _FORBIDDEN_HINT_RE.finditer(comment):
        phrase = match.group(1).strip()
        if phrase and phrase not in found:
            found.append(phrase)
    return found


def consolidate_approval_feedback(
    db_path: str | None,
    *,
    approval_id: str,
    workflow_id: str | None,
    node_id: str | None,
    approved: bool,
    comment: str | None,
    decided_by: str | None = None,
    reason: str | None = None,
    brand_id: str | None = None,
) -> dict[str, Any]:
    """把人工审批决定与意见沉淀进长期记忆（严格遵守品牌隔离与 CANDIDATE 写入门控）。"""
    clean_comment = (comment or "").strip()
    if not clean_comment:
        return {"recorded": False, "reason": "empty_comment"}

    resolved_brand = (brand_id or "").strip()
    channel: str | None = None
    if not resolved_brand and workflow_id:
        wf = SQLiteWorkflowStore(db_path).get_workflow(workflow_id)
        if wf:
            meta = wf.get("metadata") or {}
            resolved_brand = str(meta.get("brand_id") or "").strip()
            channels = meta.get("channels")
            if isinstance(channels, list) and len(channels) == 1:
                channel = str(channels[0]).strip().lower()

    if not resolved_brand:
        return {"recorded": False, "reason": "no_brand_id"}

    store = MemoryStore(db_path)
    memory_type = "approval_lesson" if approved else "anti_pattern"
    action_label = "批准并附指导" if approved else "审批驳回教训"
    title = f"[{action_label}] 节点 {node_id or 'unknown'} 人工反馈"

    episodic = store.save_episodic_memory(
        resolved_brand,
        memory_type,
        title=title,
        summary=clean_comment[:240],
        content={
            "approved": approved,
            "comment": clean_comment,
            "decided_by": decided_by,
            "approval_reason": reason,
            "node_id": node_id,
        },
        tags=["hitl", "approved" if approved else "rejected", node_id or "node"],
        channel=channel,
        status="ACTIVE",  # 来源是人类明确审批决策，直接带高置信度生效
        confidence=0.95,
        outcome_score=0.9 if approved else 0.85,
        source_workflow_id=workflow_id,
        source_approval_id=approval_id,
    )

    candidate_rules: list[dict[str, Any]] = []
    for phrase in extract_forbidden_candidates(clean_comment):
        candidate = store.put_brand_memory(
            resolved_brand,
            "forbidden_phrase",
            memory_key=f"hitl_forbidden_{phrase}",
            value={"phrase": phrase, "comment": clean_comment},
            status="CANDIDATE",  # 写入门控：品牌红线必须经人类确认后才晋升 ACTIVE
            confidence=0.9,
            source="human_approval",
            source_workflow_id=workflow_id,
            source_approval_id=approval_id,
            supersede_existing=False,
        )
        candidate_rules.append(candidate)

    logger.info(
        "memory_approval_consolidated",
        extra={
            "brand_id": resolved_brand,
            "episodic_id": episodic["id"],
            "candidate_forbidden_count": len(candidate_rules),
        },
    )
    return {
        "recorded": True,
        "episodic_memory": episodic,
        "candidate_brand_memories": candidate_rules,
    }


def consolidate_completed_workflow(
    db_path: str | None,
    workflow_id: str,
) -> dict[str, Any]:
    """写入门控：仅对 COMPLETED 终态且绑定 brand_id 的工作流提取 L4 投放复盘案例。"""
    wf_store = SQLiteWorkflowStore(db_path)
    wf = wf_store.get_workflow(workflow_id)
    if wf is None or wf.get("status") != "COMPLETED":
        return {"recorded": False, "reason": "workflow_not_completed"}

    meta = wf.get("metadata") or {}
    brand_id = str(meta.get("brand_id") or "").strip()
    if not brand_id:
        return {"recorded": False, "reason": "no_brand_id"}

    art_store = ArtifactStore(db_path)
    latest_by_node = art_store.get_latest_by_node(workflow_id)
    artifact_summaries = {
        node_id: {
            "artifact_id": art["id"],
            "type": art["artifact_type"],
            "version": art["version"],
            "summary": art["summary"],
        }
        for node_id, art in latest_by_node.items()
    }

    channels = meta.get("channels") if isinstance(meta.get("channels"), list) else []
    channel = str(channels[0]).strip().lower() if len(channels) == 1 else None
    summary_parts = [f"目标：{wf['goal'][:120]}"]
    for node_id, info in list(artifact_summaries.items())[:4]:
        summary_parts.append(f"{node_id}: {info['summary'][:80]}")

    mem_store = MemoryStore(db_path)
    case = mem_store.save_episodic_memory(
        brand_id,
        "campaign_case",
        title=f"成功投放案例：{wf['goal'][:60]}",
        summary=" | ".join(summary_parts)[:360],
        content={
            "goal": wf["goal"],
            "domain": wf.get("domain"),
            "playbook_id": wf.get("playbook_id"),
            "metadata": meta,
            "artifacts": artifact_summaries,
            "final_output_excerpt": (wf.get("final_output") or "")[:600],
        },
        tags=[str(wf.get("domain") or "general"), *(str(c) for c in channels)],
        channel=channel,
        status="ACTIVE",
        confidence=0.85,
        outcome_score=0.8,
        source_workflow_id=workflow_id,
    )
    logger.info(
        "memory_workflow_consolidated",
        extra={"brand_id": brand_id, "workflow_id": workflow_id, "episodic_id": case["id"]},
    )
    return {"recorded": True, "episodic_memory": case}
