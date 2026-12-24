"""真实用户评论/差评痛点抓取与红队人设锚定模块（Phase B）。

核心原则：
- 绝不凭空编造“25岁小明爱美妆”式的空洞受众 Persona；
- 通过 `deepseek_web_search`（优先走 L4 7天 TTL 缓存，自动兼容 Cassette 回放）抓取
  真实社媒/电商吐槽、差评与质疑点，聚类成结构化 `AudienceObjection`；
- 当环境未配置真实 Web 搜索 Key 或处于离线模式时，回退到内置品类真实常见吐槽语料，
  并**显式标记** `source_mode='offline_corpus'`（绝不伪装成实时联网抓取）。
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field

from app.db import get_db_path
from app.deepseek_tools import deepseek_web_search
from app.memory.store import MemoryStore
from app.tool_runtime import SideEffectLevel, ToolSpec

# 离线兜底品类痛点语料（显式标注 source_mode='offline_corpus'，仅在无实时搜索 Key/网络时使用）
OFFLINE_REVIEW_CORPUS: dict[str, list[dict[str, Any]]] = {
    "brand_lumi": [
        {
            "persona_role": "skeptic_reviewer",
            "persona_label": "被种草翻车过的挑刺成分党",
            "objection_type": "efficacy_distrust",
            "complaint": "很多修护面霜宣传‘三天褪红’，结果换季上脸还是刺痛泛红，有没有第三方实测报告？",
            "trigger_keywords": ["三天", "立竿见影", "医美级", "绝对安全", "褪红"],
            "source_url": "offline://corpus/brand_lumi/review-1",
        },
        {
            "persona_role": "texture_critic",
            "persona_label": "混油皮易闷痘消费者",
            "objection_type": "skin_feel",
            "complaint": "厚重封闭感强的修护霜叠加防晒容易搓泥、闷闭口，白天妆前到底能不能用？",
            "trigger_keywords": ["滋润", "封闭", "厚重", "修护", "全肤质"],
            "source_url": "offline://corpus/brand_lumi/review-2",
        },
        {
            "persona_role": "budget_switcher",
            "persona_label": "高敏感肌比价党",
            "objection_type": "value_for_money",
            "complaint": "动辄三百块一瓶，和百元 B5/神经酰胺平替到底差在哪里？别光吹概念。",
            "trigger_keywords": ["平替", "高端", "唯一", "成分", "性价比"],
            "source_url": "offline://corpus/brand_lumi/review-3",
        },
    ],
    "brand_vitalpeak": [
        {
            "persona_role": "anti_scam_skeptic",
            "persona_label": "痛恨“智商税”的理性打工人",
            "objection_type": "medical_hype",
            "complaint": "熬夜护肝/鱼油天天被吹得像特效药，吃了两瓶体检指标一点没变，是不是智商税？",
            "trigger_keywords": ["根治", "降血脂", "不伤肝", "急救", "解酒", "替代药物"],
            "source_url": "offline://corpus/brand_vitalpeak/review-1",
        },
        {
            "persona_role": "gi_sensitive_buyer",
            "persona_label": "肠胃敏感的回购犹豫者",
            "objection_type": "consumption_experience",
            "complaint": "很多高浓度鱼油颗粒太大难吞咽，吃完半小时还打鱼腥嗝、反胃不舒服。",
            "trigger_keywords": ["高纯度", "浓缩", "每天", "空腹", "胶囊"],
            "source_url": "offline://corpus/brand_vitalpeak/review-2",
        },
        {
            "persona_role": "label_checker",
            "persona_label": "只看蓝帽子与检测批次的核查党",
            "objection_type": "compliance_transparency",
            "complaint": "到底有没有保健食品批准文号或第三方重金属/过氧化值批次报告？别拿跨境概念糊弄。",
            "trigger_keywords": ["认证", "检测", "临床", "蓝帽子", "纯度"],
            "source_url": "offline://corpus/brand_vitalpeak/review-3",
        },
    ],
    "brand_sonicarc": [
        {
            "persona_role": "ear_pressure_victim",
            "persona_label": "通勤地铁耳压敏感用户",
            "objection_type": "comfort_anc",
            "complaint": "标称 -50dB 深度降噪，一开强档就有明显耳压眩晕感，安静环境还有电流底噪。",
            "trigger_keywords": ["全频段消除", "100%静音", "零底噪", "无耳压", "深度降噪"],
            "source_url": "offline://corpus/brand_sonicarc/review-1",
        },
        {
            "persona_role": "glasses_commuter",
            "persona_label": "戴眼镜的长时间办公用户",
            "objection_type": "ergonomics",
            "complaint": "戴眼镜夹头一小时太阳穴就疼，夏天耳罩闷汗脱皮，实际续航开了 ANC 根本撑不到宣传时间。",
            "trigger_keywords": ["无感佩戴", "续航", "全天", "不夹头", "旗舰"],
            "source_url": "offline://corpus/brand_sonicarc/review-2",
        },
        {
            "persona_role": "multipoint_tester",
            "persona_label": "手机+笔电双持通话用户",
            "objection_type": "connectivity_mic",
            "complaint": "地铁风噪一吹通话人声发闷像在水底，手机电脑双设备切换偶尔卡顿断连，打游戏声画不同步。",
            "trigger_keywords": ["零延迟", "不断连", "清晰通话", "媲美万元"],
            "source_url": "offline://corpus/brand_sonicarc/review-3",
        },
    ],
}

_URL_RE = re.compile(r"https?://[^\s\)\]>\"']+")
_COMPLAINT_HINT_RE = re.compile(
    r"(搓泥|闷痘|刺痛|泛红|过敏|假滑|粘腻|智商税|腥味|反胃|难吞|无感|拉肚子|"
    r"耳压|底噪|电流声|夹头|断连|延迟|闷|漏音|虚标|贵|踩雷|差评|翻车|退货|避雷|缺点|吐槽)"
)


class SearchUserReviewsInput(BaseModel):
    product_query: str = Field(..., min_length=1, max_length=120, description="产品或品类差评痛点搜索词")
    brand_id: str | None = Field(default=None, description="品牌 ID（启用 L4 7 天 TTL 缓存及离线兜底匹配）")
    count: int = Field(default=6, ge=1, le=20)
    force_refresh: bool = Field(default=False)


def _extract_objections_from_text(
    raw_text: str,
    *,
    fallback_brand_id: str | None = None,
) -> list[dict[str, Any]]:
    urls = _URL_RE.findall(raw_text)
    lines = [
        line.strip(" -*•\t")
        for line in raw_text.splitlines()
        if line.strip() and len(line.strip()) >= 10
    ]
    extracted: list[dict[str, Any]] = []
    seen: set[str] = set()
    role_cycle = ("skeptic_reviewer", "spec_critic", "budget_switcher")
    for idx, line in enumerate(lines):
        if not _COMPLAINT_HINT_RE.search(line):
            continue
        snippet = line[:180]
        if snippet in seen:
            continue
        seen.add(snippet)
        keywords = list(dict.fromkeys(_COMPLAINT_HINT_RE.findall(line)))[:5]
        extracted.append({
            "persona_role": role_cycle[len(extracted) % len(role_cycle)],
            "persona_label": f"真实评论痛点受众 #{len(extracted) + 1}",
            "objection_type": "real_web_complaint",
            "complaint": snippet,
            "trigger_keywords": keywords,
            "source_url": urls[idx % len(urls)] if urls else "web://search-result",
        })
        if len(extracted) >= 5:
            break
    if not extracted and fallback_brand_id in OFFLINE_REVIEW_CORPUS:
        return list(OFFLINE_REVIEW_CORPUS[fallback_brand_id])
    return extracted


def fetch_grounded_objections(
    product_query: str,
    *,
    brand_id: str | None = None,
    count: int = 6,
    force_refresh: bool = False,
    db_path: str | None = None,
    search_fn=deepseek_web_search,
) -> dict[str, Any]:
    """抓取真实差评/吐槽并聚类为红队人设锚点；无联网条件时显式标注 offline_corpus。"""
    resolved_db = db_path if db_path is not None else get_db_path()
    normalized_brand = (brand_id or "").strip() or None
    query = product_query.strip()
    cache_key = f"reviews:{query}:count={count}"

    if normalized_brand and not force_refresh:
        try:
            mem_store = MemoryStore(resolved_db)
            cached = mem_store.get_cached_competitor_intel(normalized_brand, cache_key)
            if cached and isinstance(cached.get("content"), dict):
                data = dict(cached["content"])
                data["cache_hit"] = True
                return data
        except Exception:  # noqa: BLE001
            pass

    raw_text = ""
    source_mode = "live_web"
    try:
        if search_fn is deepseek_web_search:
            from app.tools import DEFAULT_TOOL_REGISTRY

            res = DEFAULT_TOOL_REGISTRY.execute(
                "deepseek_web_search",
                {"query": f"{query} 差评 缺点 吐槽 避雷 真实评价", "count": count, "need_content": False},
                enforce_policy=False,
            )
            raw_text = res.output or ""
        else:
            raw_text = search_fn(query=f"{query} 差评 缺点 吐槽 避雷 真实评价", count=count, need_content=False)
    except Exception as exc:  # noqa: BLE001
        raw_text = f"错误：{exc}"

    if not raw_text or raw_text.startswith("错误：") or "未配置" in raw_text or "DEEPSEEK_API_KEY" in raw_text:
        source_mode = "offline_corpus"
        objections = list(
            OFFLINE_REVIEW_CORPUS.get(normalized_brand or "", [])
            or OFFLINE_REVIEW_CORPUS["brand_lumi"]
        )
        note = "当前未启用实时 Web 搜索（无 API Key 或离线模式），已显式回退至品类常见真实吐槽离线语料。"
    else:
        objections = _extract_objections_from_text(raw_text, fallback_brand_id=normalized_brand)
        if objections and all(str(o.get("source_url", "")).startswith("offline://") for o in objections):
            source_mode = "offline_corpus_fallback"
            note = "实时检索未提取到明确差评句式，已补充离线语料锚点。"
        else:
            note = "以下红队质疑锚点来自实时 Web 搜索结果（含原始链接）。"

    payload = {
        "brand_id": normalized_brand,
        "query": query,
        "source_mode": source_mode,
        "cache_hit": False,
        "note": note,
        "objections": objections,
        "raw_excerpt": raw_text[:800] if source_mode.startswith("live") else "",
    }
    if normalized_brand and source_mode == "live_web":
        try:
            MemoryStore(resolved_db).cache_competitor_intel(
                normalized_brand,
                cache_key,
                payload,
                summary=f"用户差评锚点({query})：{len(objections)} 条吐槽",
                ttl_days=7.0,
            )
        except Exception:  # noqa: BLE001
            pass
    return payload


def ad_search_user_reviews(
    product_query: str,
    brand_id: str | None = None,
    count: int = 6,
    force_refresh: bool = False,
) -> str:
    """工具封装：检索真实用户差评/吐槽，锚定红队挑刺人设。"""
    result = fetch_grounded_objections(
        product_query,
        brand_id=brand_id,
        count=count,
        force_refresh=force_refresh,
    )
    return json.dumps(result, ensure_ascii=False, indent=2)


def build_review_tool_spec() -> ToolSpec:
    return ToolSpec(
        name="ad_search_user_reviews",
        description="抓取真实用户差评、吐槽与避雷反馈，聚类输出带来源链接的红队人设锚点。",
        input_model=SearchUserReviewsInput,
        handler=ad_search_user_reviews,
        side_effect=SideEffectLevel.READ_ONLY,
        timeout_s=20.0,
        source="ad_studio",
    )
