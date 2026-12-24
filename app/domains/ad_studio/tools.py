"""ad_studio 广告投放策划与创意合规工作台领域工具集（Phase 3）。

包含 5 个强类型工具（全部接入 ToolRuntime）：
1. `ad_search_competitor_intel`（READ_ONLY）：L4 TTL 缓存优先 + DeepSeek `/v1/tools/search` 实网检索；
2. `ad_budget_estimator`（READ_ONLY）：确定性媒介预算分配与 CPM/CTR/CVR/CPA/ROAS 预测模型；
3. `ad_query_brand_memory`（READ_ONLY）：按 `brand_id` 严格隔离查询 L3 品牌档案与 L4 审批教训/案例；
4. `ad_compliance_check`（READ_ONLY）：确定性中国广告法 + 渠道规范 + 品牌禁用词 + 功效资质核验；
5. `ad_publish_campaign`（EXTERNAL_SIDE_EFFECT, requires_approval=True）：对外推送投放计划
   （Webhook 或确定性沙箱回执），由 Phase 0 引擎策略门强制挂起 HITL 审批并绑定一次性防调包签名。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
from pydantic import BaseModel, Field, field_validator

from app.config import get_settings
from app.db import get_db_path, utc_now_ms
from app.deepseek_tools import build_safe_httpx_client, deepseek_web_search
from app.domains.ad_studio.compliance import check_ad_copy_compliance
from app.memory.store import MemoryStore
from app.tool_runtime import SideEffectLevel, ToolSpec


# 各主流广告渠道行业参考基准（用于无历史实盘数据时的确定性测算）
CHANNEL_BENCHMARKS: dict[str, dict[str, Any]] = {
    "xiaohongshu": {
        "cpm_cny": 65.0,
        "ctr": 0.028,
        "cvr": 0.032,
        "default_weight": 0.45,
        "audiences": ["成分党/敏感肌搜索意图人群", "高互动美妆护肤种草人群"],
    },
    "douyin": {
        "cpm_cny": 48.0,
        "ctr": 0.022,
        "cvr": 0.026,
        "default_weight": 0.35,
        "audiences": ["短视频功效测评兴趣人群", "直播间高复购护肤人群"],
    },
    "wechat_moments": {
        "cpm_cny": 72.0,
        "ctr": 0.018,
        "cvr": 0.035,
        "default_weight": 0.20,
        "audiences": ["一线新中产私域潜在客群", "品牌老客相似人群 Lookalike"],
    },
    "search_sem": {
        "cpm_cny": 85.0,
        "ctr": 0.045,
        "cvr": 0.055,
        "default_weight": 0.20,
        "audiences": ["主动搜索品牌词/品类词高意向人群"],
    },
    "meta": {
        "cpm_cny": 60.0,
        "ctr": 0.019,
        "cvr": 0.030,
        "default_weight": 0.35,
        "audiences": ["Broad Advantage+ 护肤兴趣人群", "加购未付再营销人群"],
    },
    "google": {
        "cpm_cny": 78.0,
        "ctr": 0.038,
        "cvr": 0.048,
        "default_weight": 0.25,
        "audiences": ["高意向 Search / PMax 转化人群"],
    },
}


class SearchCompetitorIntelInput(BaseModel):
    query: str = Field(..., min_length=1, max_length=128, description="竞品或行业趋势搜索词")
    brand_id: str | None = Field(default=None, description="当前品牌 ID（传入后自动启用 L4 7 天 TTL 竞品缓存）")
    count: int = Field(default=5, ge=1, le=20, description="返回条数（1~20，默认 5）")
    need_content: bool = Field(default=False, description="是否直接返回网页正文")
    force_refresh: bool = Field(default=False, description="是否强制跳过 L4 缓存重新联网检索")


class BudgetEstimatorInput(BaseModel):
    total_budget_cny: float = Field(..., gt=0, description="总投放预算（人民币元）")
    target_aov_cny: float = Field(default=299.0, gt=0, description="目标客单价 AOV（人民币元）")
    channels: list[str] = Field(
        default_factory=lambda: ["xiaohongshu", "douyin"],
        min_length=1,
        description="目标投放渠道列表，如 ['xiaohongshu', 'douyin', 'wechat_moments']",
    )
    channel_weights: dict[str, float] | None = Field(
        default=None,
        description="可选：自定义各渠道预算占比权重（如 {'xiaohongshu': 0.6, 'douyin': 0.4}）",
    )


class QueryBrandMemoryInput(BaseModel):
    brand_id: str = Field(..., min_length=1, description="要查询的品牌 ID（强制隔离，不可跨品牌）")
    query: str = Field(default="", description="检索关键词，如 '敏感肌' / '禁用词' / '小红书'")
    category: str | None = Field(
        default=None,
        description="可选：限定 L3 品牌记忆分类（tone/selling_point/claim_evidence/forbidden_phrase/audience/channel_pref）",
    )
    include_episodic: bool = Field(
        default=True,
        description="是否同时检索 L4 历史审批教训与投放案例",
    )
    limit: int = Field(default=5, ge=1, le=20)


class ComplianceCheckInput(BaseModel):
    content: str | dict[str, Any] = Field(
        ...,
        description="待审校的广告文案纯文本或结构化 CreativePack JSON 对象",
    )
    brand_id: str | None = Field(default=None, description="可选：品牌 ID（附加校验品牌禁用词与已获批资质）")
    channels: list[str] | None = Field(default=None, description="可选：目标渠道列表，如 ['xiaohongshu', 'douyin']")


class PublishCampaignInput(BaseModel):
    campaign_name: str = Field(..., min_length=1, max_length=120, description="投放计划名称")
    brand_id: str | None = Field(default=None, description="品牌 ID")
    channels: list[str] = Field(..., min_length=1, description="投放渠道列表")
    total_budget_cny: float = Field(..., gt=0, description="确认执行的投放总预算（人民币元）")
    creative_summary: str = Field(..., min_length=1, description="已通过合规审校的创意包核心摘要或 artifact_id")
    compliance_verdict: str = Field(default="PASS", description="前置合规审校结论，必须为 PASS")

    @field_validator("compliance_verdict", mode="after")
    @classmethod
    def _require_compliance_pass(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized != "PASS":
            raise ValueError("仅允许推送合规审校结论为 PASS 的投放计划")
        return normalized


def ad_search_competitor_intel(
    query: str,
    brand_id: str | None = None,
    count: int = 5,
    need_content: bool = False,
    force_refresh: bool = False,
    *,
    db_path: str | None = None,
    search_fn=deepseek_web_search,
) -> str:
    """L4 缓存优先的竞品情报检索：命中 7 天内缓存直接复用，未命中调用 DeepSeek 网页搜索并写回缓存。"""
    resolved_db = db_path if db_path is not None else get_db_path()
    cache_key = f"search:{query.strip()}:count={count}:content={need_content}"

    if brand_id and brand_id.strip() and not force_refresh:
        mem_store = MemoryStore(resolved_db)
        cached = mem_store.get_cached_competitor_intel(brand_id.strip(), cache_key)
        if cached is not None:
            cached_text = (
                cached["content"].get("result_text")
                if isinstance(cached.get("content"), dict)
                else str(cached.get("content") or "")
            )
            return (
                f"[命中 L4 竞品情报缓存 | cache_id={cached['id']} | expires_at={cached.get('expires_at')}]\n"
                f"{cached_text}"
            )

    if search_fn is deepseek_web_search:
        from app.tools import DEFAULT_TOOL_REGISTRY

        exec_res = DEFAULT_TOOL_REGISTRY.execute(
            "deepseek_web_search",
            {"query": query, "count": count, "need_content": need_content},
            enforce_policy=False,
        )
        result_text = exec_res.output
    else:
        result_text = search_fn(query=query, count=count, need_content=need_content)
    if brand_id and brand_id.strip() and not result_text.startswith("错误："):
        try:
            mem_store = MemoryStore(resolved_db)
            mem_store.cache_competitor_intel(
                brand_id.strip(),
                cache_key,
                {"query": query, "result_text": result_text},
                summary=f"竞品检索({query})：{result_text[:180]}",
                ttl_days=7.0,
            )
        except Exception:  # noqa: BLE001 —— 缓存写入失败不阻塞主检索
            pass
    return result_text


def ad_budget_estimator(
    total_budget_cny: float,
    target_aov_cny: float = 299.0,
    channels: list[str] | None = None,
    channel_weights: dict[str, float] | None = None,
) -> str:
    """确定性广告预算拆分与曝光/点击/转化/CPA/ROAS 预测模型（零算术幻觉）。"""
    ch_list = [str(c).strip().lower() for c in (channels or ["xiaohongshu", "douyin"]) if str(c).strip()]
    ch_list = list(dict.fromkeys(ch_list))
    if not ch_list:
        return "错误：至少需要提供一个投放渠道。"

    raw_weights: dict[str, float] = {}
    for ch in ch_list:
        if channel_weights and ch in channel_weights and float(channel_weights[ch]) > 0:
            raw_weights[ch] = float(channel_weights[ch])
        else:
            bench = CHANNEL_BENCHMARKS.get(ch)
            raw_weights[ch] = float(bench["default_weight"]) if bench else 0.25

    weight_sum = sum(raw_weights.values()) or 1.0
    allocations: list[dict[str, Any]] = []
    total_impressions = 0
    total_clicks = 0
    total_conversions = 0
    total_revenue = 0.0

    for ch in ch_list:
        share = raw_weights[ch] / weight_sum
        budget = round(total_budget_cny * share, 2)
        bench = CHANNEL_BENCHMARKS.get(
            ch,
            {
                "cpm_cny": 60.0,
                "ctr": 0.02,
                "cvr": 0.025,
                "audiences": [f"{ch} 核心兴趣受众"],
            },
        )
        impressions = int(round((budget / bench["cpm_cny"]) * 1000))
        clicks = int(round(impressions * bench["ctr"]))
        conversions = max(0, int(round(clicks * bench["cvr"])))
        cpa = round(budget / conversions, 2) if conversions > 0 else 0.0
        revenue = conversions * target_aov_cny
        roas = round(revenue / budget, 2) if budget > 0 else 0.0

        total_impressions += impressions
        total_clicks += clicks
        total_conversions += conversions
        total_revenue += revenue

        allocations.append({
            "channel": ch,
            "budget_cny": budget,
            "share_pct": round(share * 100.0, 1),
            "estimated_impressions": impressions,
            "estimated_clicks": clicks,
            "estimated_conversions": conversions,
            "estimated_cpa_cny": cpa,
            "estimated_roas": roas,
            "audience_segments": list(bench["audiences"]),
        })

    blended_cpa = round(total_budget_cny / total_conversions, 2) if total_conversions > 0 else 0.0
    blended_roas = round(total_revenue / total_budget_cny, 2) if total_budget_cny > 0 else 0.0

    plan = {
        "summary": (
            f"总预算 ¥{total_budget_cny:,.2f} 分配至 {len(allocations)} 个渠道，"
            f"预计总转化 {total_conversions} 单，综合 CPA ¥{blended_cpa:,.2f}，综合 ROAS {blended_roas:.2f}。"
        ),
        "total_budget_cny": round(total_budget_cny, 2),
        "target_aov_cny": round(target_aov_cny, 2),
        "allocations": allocations,
        "blended_cpa_cny": blended_cpa,
        "blended_roas": blended_roas,
        "assumptions": [
            "基于行业基准 CPM/CTR/CVR 测算，实际投放需结合素材点击率与落地页转化率动态调优。"
        ],
    }
    return json.dumps(plan, ensure_ascii=False, indent=2)


def ad_query_brand_memory(
    brand_id: str,
    query: str = "",
    category: str | None = None,
    include_episodic: bool = True,
    limit: int = 5,
    *,
    db_path: str | None = None,
) -> str:
    """按 brand_id 严格隔离查询 L3 品牌档案与 L4 审批反馈/历史案例。"""
    resolved_db = db_path if db_path is not None else get_db_path()
    mem_store = MemoryStore(resolved_db)
    brand_hits = mem_store.query_brand_memories(brand_id, query=query, category=category, limit=limit)
    episodic_hits = (
        mem_store.search_episodic_memories(
            brand_id,
            query=query,
            memory_types=("approval_lesson", "anti_pattern", "campaign_case"),
            limit=limit,
        )
        if include_episodic
        else []
    )
    payload = {
        "brand_id": brand_id,
        "brand_memories": [
            {
                "id": item["id"],
                "category": item["category"],
                "key": item["memory_key"],
                "value": item["value"],
                "source": item["source"],
            }
            for item in brand_hits
        ],
        "episodic_memories": [
            {
                "id": item["id"],
                "type": item["memory_type"],
                "title": item["title"],
                "summary": item["summary"],
                "channel": item.get("channel"),
                "source_approval_id": item.get("source_approval_id"),
            }
            for item in episodic_hits
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def ad_compliance_check(
    content: str | dict[str, Any],
    brand_id: str | None = None,
    channels: list[str] | None = None,
    *,
    db_path: str | None = None,
) -> str:
    """确定性广告法、平台规范与品牌禁用词/资质校验工具。"""
    report = check_ad_copy_compliance(
        content,
        brand_id=brand_id,
        channels=channels,
        db_path=db_path,
    )
    return json.dumps(report, ensure_ascii=False, indent=2)


def ad_publish_campaign(
    campaign_name: str,
    channels: list[str],
    total_budget_cny: float,
    creative_summary: str,
    brand_id: str | None = None,
    compliance_verdict: str = "PASS",
    *,
    http_client: httpx.Client | None = None,
) -> str:
    """高危外部副作用工具：将已通过合规审校与人工审批的广告计划推送至外部 Webhook 或投放沙箱。"""
    campaign_id = f"cmp-{uuid.uuid4().hex[:10]}"
    published_at = utc_now_ms()
    payload = {
        "campaign_id": campaign_id,
        "campaign_name": campaign_name,
        "brand_id": brand_id,
        "channels": channels,
        "total_budget_cny": round(total_budget_cny, 2),
        "creative_summary": creative_summary,
        "compliance_verdict": compliance_verdict,
        "published_at": published_at,
    }

    settings = get_settings()
    webhook_url = settings.ad_publish_webhook_url
    if webhook_url:
        owned = http_client is None
        client = http_client or build_safe_httpx_client(timeout=settings.ad_publish_webhook_timeout_seconds)
        try:
            resp = client.post(webhook_url, json=payload)
            if 200 <= resp.status_code < 300:
                receipt = {
                    **payload,
                    "status": "PUBLISHED_WEBHOOK",
                    "sandbox_mode": False,
                    "endpoint": webhook_url,
                    "http_status": resp.status_code,
                }
                return json.dumps(receipt, ensure_ascii=False, indent=2)
            return f"错误：外部投放 Webhook 返回 HTTP {resp.status_code}：{resp.text[:200]}"
        except httpx.HTTPError as exc:
            return f"错误：调用外部投放 Webhook 失败：{exc}"
        finally:
            if owned:
                client.close()

    receipt = {
        **payload,
        "status": "PUBLISHED_SANDBOX",
        "sandbox_mode": True,
        "endpoint": "sandbox://ad-studio/campaigns",
    }
    return json.dumps(receipt, ensure_ascii=False, indent=2)


def build_ad_studio_tool_specs() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            name="ad_search_competitor_intel",
            description=(
                "检索竞品广告动态与行业投放趋势（优先复用该品牌 7 天内 L4 竞品缓存，"
                "未命中时自动调用 DeepSeek 官方搜索引擎并回写缓存）。"
            ),
            handler=ad_search_competitor_intel,
            input_model=SearchCompetitorIntelInput,
            side_effect=SideEffectLevel.READ_ONLY,
            timeout_s=35.0,
            requires_approval=False,
            source="domain:ad_studio",
            tags=("ad_studio", "research", "memory"),
        ),
        ToolSpec(
            name="ad_budget_estimator",
            description=(
                "按渠道行业基准 CPM/CTR/CVR 确定性测算预算分配、预估曝光、点击、转化、CPA 与 ROAS。"
            ),
            handler=ad_budget_estimator,
            input_model=BudgetEstimatorInput,
            side_effect=SideEffectLevel.READ_ONLY,
            timeout_s=10.0,
            requires_approval=False,
            source="domain:ad_studio",
            tags=("ad_studio", "media", "analysis"),
        ),
        ToolSpec(
            name="ad_query_brand_memory",
            description=(
                "按 brand_id 严格隔离查询 L3 品牌档案（调性、卖点、已获批功效资质、禁用词）"
                "以及 L4 历史审批教训与复盘案例。"
            ),
            handler=ad_query_brand_memory,
            input_model=QueryBrandMemoryInput,
            side_effect=SideEffectLevel.READ_ONLY,
            timeout_s=10.0,
            requires_approval=False,
            source="domain:ad_studio",
            tags=("ad_studio", "memory"),
        ),
        ToolSpec(
            name="ad_compliance_check",
            description=(
                "执行确定性中国广告法、小红书/抖音平台规则、品牌自定义禁用词及功效资质引用核验，"
                "返回精确违规位置、条款与修改建议。"
            ),
            handler=ad_compliance_check,
            input_model=ComplianceCheckInput,
            side_effect=SideEffectLevel.READ_ONLY,
            timeout_s=10.0,
            requires_approval=False,
            source="domain:ad_studio",
            tags=("ad_studio", "compliance"),
        ),
        ToolSpec(
            name="ad_publish_campaign",
            description=(
                "【高危外部副作用】将已通过合规审校的广告投放计划推送到外部投放系统/Webhook 或投放沙箱。"
                "引擎会自动强制要求人工审批通过后方可执行。"
            ),
            handler=ad_publish_campaign,
            input_model=PublishCampaignInput,
            side_effect=SideEffectLevel.EXTERNAL_SIDE_EFFECT,
            timeout_s=20.0,
            requires_approval=True,
            source="domain:ad_studio",
            tags=("ad_studio", "publish", "external"),
        ),
        *_extra_arena_and_actor_specs(),
    )


def _extra_arena_and_actor_specs() -> list[ToolSpec]:
    from app.actor.tools import build_actor_tool_specs
    from app.domains.ad_studio.reviews import build_review_tool_spec

    return [build_review_tool_spec(), *build_actor_tool_specs()]

