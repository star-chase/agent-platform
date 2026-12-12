"""ad_studio DomainPack 装配入口（Phase 3 + Phase 4 引擎级合规硬门禁）。"""

from __future__ import annotations

from typing import Any

from app.domains.ad_studio.compliance import check_ad_copy_compliance
from app.domains.ad_studio.playbooks import AD_STUDIO_PLAYBOOKS
from app.domains.ad_studio.profiles import AD_STUDIO_PROFILES
from app.domains.ad_studio.tools import build_ad_studio_tool_specs
from app.domains.base import DomainPack

AD_STUDIO_PLANNER_INSTRUCTIONS = (
    "你正在为【广告投放策划与创意合规工作台 (ad_studio)】拆解任务：\n"
    "1. 竞品调研（market_intel）与媒介预算测算（media_strategist）无先后依赖时应并行执行；\n"
    "2. 凡涉及广告文案/创意输出，必须安排 ad_compliance_auditor 节点进行广告法与品牌红线审校，"
    "并设置 revise_target='creative_director'、max_revisions=2、on_max_revisions='approval'；\n"
    "3. 凡涉及真实/沙箱对外投放发布（campaign_publisher），必须将 requires_approval 设为 true；\n"
    "4. 为关键节点标注 output_artifact_type（如 competitor_intel / media_plan / creative_pack / compliance_report）。"
)


def verify_ad_studio_review_verdict(
    *,
    node_id: str,
    revise_target: str,
    verdict: Any,
    target_artifact: dict[str, Any] | None,
    target_output: str | None,
    workflow_meta: dict[str, Any],
    db_path: str | None,
) -> Any:
    """引擎级确定性合规底线（单调严格：绝不允许 LLM 审校官对违规文案误放 PASS）。

    当审校节点（如 ad_compliance_auditor）审查创意包（creative_director）完毕时，
    引擎使用确定性 `check_ad_copy_compliance` 对目标产物的真实 L2 内容做二次硬校验：
    - 若 LLM 已判 REJECT，维持最严格的 REJECT；
    - 若确定性硬规则未通过（存在广告法极限词/医疗暗示/平台禁词/品牌红线/幽灵资质），
      即使 LLM 误判 PASS 或输出截断，引擎仍强制降级为 REVISE 并注入精确违规清单打回修订。
    """
    is_compliance_gate = (
        node_id == "ad_compliance_auditor"
        or revise_target == "creative_director"
        or (isinstance(target_artifact, dict) and target_artifact.get("artifact_type") == "creative_pack")
    )
    if not is_compliance_gate:
        return verdict
    if verdict is not None and getattr(verdict, "verdict", None) == "REJECT":
        return verdict

    target_content: Any = (
        target_artifact.get("content")
        if isinstance(target_artifact, dict) and target_artifact.get("content") is not None
        else target_output
    )
    if target_content is None or (isinstance(target_content, str) and not target_content.strip()):
        return verdict

    meta = workflow_meta if isinstance(workflow_meta, dict) else {}
    brand_id = str(meta.get("brand_id") or "").strip() or None
    raw_channels = meta.get("channels")
    channels = raw_channels if isinstance(raw_channels, list) else None

    det = check_ad_copy_compliance(
        target_content,
        brand_id=brand_id,
        channels=channels,
        db_path=db_path,
    )
    if det["passed"]:
        return verdict

    from app.workflow_runner import ReviewVerdict

    existing_issues = list(getattr(verdict, "issues", []) or []) if verdict is not None else []
    merged_issues = list(existing_issues)
    seen_keys = {
        (str(i.get("rule") or ""), str(i.get("location") or ""), str(i.get("matched_text") or ""))
        for i in existing_issues
        if isinstance(i, dict)
    }
    for v in det["violations"]:
        key = (str(v.get("rule") or ""), str(v.get("location") or ""), str(v.get("matched_text") or ""))
        if key not in seen_keys:
            merged_issues.append(v)
            seen_keys.add(key)

    llm_verdict = getattr(verdict, "verdict", None) if verdict is not None else None
    prefix = (
        "引擎确定性合规硬门禁拦截（覆盖 LLM PASS 误放）"
        if llm_verdict == "PASS"
        else "引擎确定性合规硬门禁发现违规"
    )
    existing_summary = str(getattr(verdict, "summary", "") or "").strip() if verdict is not None else ""
    summary = (
        f"{prefix}：{det['summary']}"
        + (f"；审校说明：{existing_summary}" if existing_summary and llm_verdict != "PASS" else "")
    )
    return ReviewVerdict(
        verdict="REVISE",
        summary=summary,
        issues=merged_issues,
        score=float(det["score"]),
    )


AD_STUDIO_DOMAIN_PACK = DomainPack(
    name="ad_studio",
    title="广告投放策划与创意合规工作台",
    description=(
        "面向数字营销与投放团队的多 Agent Harness：覆盖竞品实网检索（DeepSeek Search/Fetch + L4 TTL 缓存）、"
        "渠道预算/ROAS 确定性测算、多渠道创意生成、广告法/平台/品牌红线硬校验与 Critic 修订闭环、"
        "以及引擎强制 HITL 签批投放。"
    ),
    profiles=dict(AD_STUDIO_PROFILES),
    default_agent_type="market_intel",
    tools=build_ad_studio_tool_specs(),
    playbooks=AD_STUDIO_PLAYBOOKS,
    planner_instructions=AD_STUDIO_PLANNER_INSTRUCTIONS,
    default_playbook_id="ad_campaign_full",
    verify_review_verdict=verify_ad_studio_review_verdict,
)
