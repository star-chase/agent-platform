"""ad_studio 标准行业 SOP Playbook 模板（Phase 3）。"""

from __future__ import annotations

import json
from typing import Any

from app.playbooks import PlaybookSpec


def _format_context_brief(context: dict[str, Any]) -> str:
    if not context:
        return ""
    parts: list[str] = []
    if context.get("brand_id"):
        parts.append(f"brand_id={context['brand_id']}")
    if context.get("budget_cny") or context.get("total_budget_cny"):
        budget = context.get("budget_cny") or context.get("total_budget_cny")
        parts.append(f"总预算=¥{budget}")
    if context.get("target_aov_cny"):
        parts.append(f"客单价=¥{context['target_aov_cny']}")
    if context.get("channels"):
        parts.append(f"目标渠道={context['channels']}")
    extra = {
        k: v
        for k, v in context.items()
        if k not in ("brand_id", "budget_cny", "total_budget_cny", "target_aov_cny", "channels")
    }
    if extra:
        parts.append(f"补充参数={json.dumps(extra, ensure_ascii=False)}")
    return "（" + "；".join(parts) + "）" if parts else ""


def _build_ad_campaign_full_plan(goal: str, context: dict[str, Any]) -> dict[str, Any]:
    brief = _format_context_brief(context)
    brand_hint = f"brand_id='{context['brand_id']}'" if context.get("brand_id") else "未指定 brand_id"
    channels_hint = context.get("channels") or ["xiaohongshu", "douyin"]
    budget_hint = context.get("budget_cny") or context.get("total_budget_cny") or 50000
    aov_hint = context.get("target_aov_cny") or 299

    return {
        "nodes": [
            {
                "id": "market_intel",
                "description": (
                    f"围绕广告目标开展竞品与社媒趋势调研：{goal}{brief}。"
                    f"请结合 {brand_hint} 优先查询品牌档案与 L4 竞品缓存，并调用 DeepSeek 网页搜索补充真实市场情报，"
                    "输出结构化 CompetitorIntelArtifact JSON。"
                ),
                "agent_type": "market_intel",
                "depends_on": [],
                "output_artifact_type": "competitor_intel",
                "use_blackboard": True,
            },
            {
                "id": "media_strategist",
                "description": (
                    f"为广告目标制定渠道媒介策略与预算分配：{goal}{brief}。"
                    f"请务必调用 ad_budget_estimator(total_budget_cny={budget_hint}, target_aov_cny={aov_hint}, "
                    f"channels={json.dumps(channels_hint, ensure_ascii=False)}) 输出确定性 MediaPlanArtifact JSON。"
                ),
                "agent_type": "media_strategist",
                "depends_on": [],
                "output_artifact_type": "media_plan",
                "use_blackboard": True,
            },
            {
                "id": "creative_director",
                "description": (
                    f"综合上游 market_intel 与 media_strategist 黑板产物，为目标「{goal}」{brief} 创作多渠道创意包"
                    f"（覆盖渠道 {json.dumps(channels_hint, ensure_ascii=False)}，每渠道包含 headline/body/cta/storyboard/used_claims/evidence_refs）。"
                    "严格遵守广告法与品牌禁忌词，输出结构化 CreativePackArtifact JSON。"
                ),
                "agent_type": "creative_director",
                "depends_on": ["market_intel", "media_strategist"],
                "output_artifact_type": "creative_pack",
                "use_blackboard": True,
            },
            {
                "id": "ad_compliance_auditor",
                "description": (
                    f"审校 creative_director 产出的最新创意包（{brand_hint}，渠道 {json.dumps(channels_hint, ensure_ascii=False)}）。"
                    "必须先调用 read_artifact 获取完整创意包，再调用确定性工具 ad_compliance_check 执行广告法与品牌红线检查，"
                    "最后严格输出 JSON 结论（verdict 为 PASS / REVISE / REJECT，含逐条 issues）。"
                ),
                "agent_type": "ad_compliance_auditor",
                "depends_on": ["creative_director"],
                "output_artifact_type": "compliance_report",
                "use_blackboard": True,
                "revise_target": "creative_director",
                "max_revisions": 2,
                "on_max_revisions": "approval",
            },
            {
                "id": "campaign_publisher",
                "description": (
                    f"在确认合规审校 verdict=PASS 后，汇总最终投放方案（{brief}）并调用 ad_publish_campaign 推送投放计划，"
                    "返回完整投放回执与交付摘要。"
                ),
                "agent_type": "campaign_publisher",
                "depends_on": ["media_strategist", "creative_director", "ad_compliance_auditor"],
                "output_artifact_type": "publish_receipt",
                "use_blackboard": True,
                "requires_approval": True,
            },
        ]
    }


def _build_ad_creative_compliance_fast_plan(goal: str, context: dict[str, Any]) -> dict[str, Any]:
    brief = _format_context_brief(context)
    brand_hint = f"brand_id='{context['brand_id']}'" if context.get("brand_id") else "未指定 brand_id"
    channels_hint = context.get("channels") or ["xiaohongshu", "douyin"]
    return {
        "nodes": [
            {
                "id": "creative_director",
                "description": (
                    f"快速为需求「{goal}」{brief} 撰写多渠道结构化创意包"
                    f"（渠道 {json.dumps(channels_hint, ensure_ascii=False)}），输出 CreativePackArtifact JSON。"
                ),
                "agent_type": "creative_director",
                "depends_on": [],
                "output_artifact_type": "creative_pack",
                "use_blackboard": True,
            },
            {
                "id": "ad_compliance_auditor",
                "description": (
                    f"对 creative_director 的最新创意包执行确定性 ad_compliance_check 核验（{brand_hint}），"
                    "严格输出 JSON 审校结论（verdict: PASS / REVISE / REJECT 与逐条 issues）。"
                ),
                "agent_type": "ad_compliance_auditor",
                "depends_on": ["creative_director"],
                "output_artifact_type": "compliance_report",
                "use_blackboard": True,
                "revise_target": "creative_director",
                "max_revisions": 2,
                "on_max_revisions": "approval",
            },
        ]
    }


AD_STUDIO_PLAYBOOKS: tuple[PlaybookSpec, ...] = (
    PlaybookSpec(
        id="ad_campaign_full",
        domain="ad_studio",
        name="完整广告投放策划与创意合规工作流",
        description=(
            "竞品洞察 ∥ 媒介预算测算 → 多渠道创意包 ⇄ 广告法确定性合规审校（自动打回修订最多 2 轮，超限转人工裁决）"
            " → HITL 人工签批后推送投放系统/沙箱"
        ),
        builder=_build_ad_campaign_full_plan,
    ),
    PlaybookSpec(
        id="ad_creative_compliance_fast",
        domain="ad_studio",
        name="快速创意撰写与广告法合规闭环",
        description="多渠道创意生成 ⇄ 广告法/平台规则/品牌红线确定性核验与自动修订闭环",
        builder=_build_ad_creative_compliance_fast_plan,
    ),
)
