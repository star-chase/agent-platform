"""L3 / L4 长期记忆存储与混合检索引擎（Phase 3）。

三条防污染铁律：
1. **写入门控（Write Gate）**：支持 `CANDIDATE` → 人工确认 `ACTIVE` 状态机，新旧同键更新把旧记录标为
   `SUPERSEDED`（保留审计链）而非静默覆盖；
2. **严格品牌隔离（Zero Cross-Brand Leakage）**：所有 L3 品牌档案与 L4 情景记忆查询必须显式绑定
   `brand_id`，仅显式标注 `scope='global'` 的广告法红线库跨品牌共享；
3. **版本演进与 TTL 过期**：支持 `expires_at`（如竞品情报 7 天 TTL 自动失效）与一键归档遗忘（`ARCHIVED`）。
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from app.db import connect as connect_db
from app.db import ensure_schema, utc_after_seconds_ms, utc_now_ms

MEMORY_STATUSES = frozenset({"CANDIDATE", "ACTIVE", "SUPERSEDED", "ARCHIVED"})
BRAND_CATEGORIES = frozenset({
    "tone",
    "selling_point",
    "claim_evidence",
    "forbidden_phrase",
    "audience",
    "channel_pref",
    "product_spec",
    "brand_guideline",
    "general",
})
EPISODIC_TYPES = frozenset({
    "approval_lesson",
    "campaign_case",
    "competitor_cache",
    "anti_pattern",
})


# 内置中国广告法与主流社媒平台基础红线规则（幂等初始化）
BUILTIN_AD_COMPLIANCE_RULES: tuple[dict[str, Any], ...] = (
    {
        "scope": "global",
        "rule_code": "ADLAW_09_SUPERLATIVE",
        "category": "superlative",
        "match_type": "regex",
        "pattern": r"(国家级|最高级|最佳|全网第一|第一品牌|销量第一|排名第一|全网最低|史上最强|顶级|极致|王牌|首屈一指|独一无二|绝无仅有|天花板级)",
        "severity": "high",
        "description": "《广告法》第九条：禁止使用国家级、最高级、最佳、第一等绝对化极限用语。",
        "suggestion": "改为客观温和表达，如'人气优选'、'品牌明星单品'、'深受敏感肌用户喜爱'。",
    },
    {
        "scope": "global",
        "rule_code": "ADLAW_17_MEDICAL_CLAIM",
        "category": "medical_claim",
        "match_type": "regex",
        "pattern": r"(根治|治疗|治愈|药效|消炎|抗炎|杀菌|抑菌率100%|医学根除|永久祛斑|彻底根除|修复受损细胞|替代药物|临床治愈)",
        "severity": "high",
        "description": "《广告法》第十七条及化妆品功效宣称规范：非医疗器械/药品广告禁止涉及疾病治疗功能或医疗用语。",
        "suggestion": "改为合规化妆品功效宣称，如'舒缓泛红'、'帮助修护肌肤屏障'、'温和维稳'。",
    },
    {
        "scope": "global",
        "rule_code": "ADLAW_28_GUARANTEE",
        "category": "guarantee",
        "match_type": "regex",
        "pattern": r"(100%有效|百分百见效|无效退款|无效全额退|保证有效|零过敏|绝对安全|无任何副作用|三天换肤|一夜回春|立竿见影)",
        "severity": "high",
        "description": "《广告法》第二十八条：禁止对功效/安全性作出脱离实际或无法核实的绝对化保证承诺。",
        "suggestion": "标注实测条件与个体差异，如'第三方实测数据，实际效果因人而异'。",
    },
    {
        "scope": "global",
        "rule_code": "PRICE_FALSE_URGENCY",
        "category": "pricing",
        "match_type": "regex",
        "pattern": r"(全网最低价|全年最低|错过再等一年|假一赔万|亏本清仓|最后1分钟|史低价)",
        "severity": "medium",
        "description": "价格促销合规规范：绝对化低价对比或虚假紧迫感易构成价格欺诈风险。",
        "suggestion": "使用具体可核实的活动机制说明，如'双11官方立减 15%，叠加店铺券'。",
    },
    {
        "scope": "channel:xiaohongshu",
        "rule_code": "XHS_SENSITIVE_TRAFFIC",
        "category": "platform_rule",
        "match_type": "regex",
        "pattern": r"(私信领|加微信|vx|VX|微信号|点击主页链接购买|全网爆火|闭眼冲|不好用来打我)",
        "severity": "medium",
        "description": "小红书商业内容/蒲公英审核规范：禁止站外引流词及过度夸张种草口号。",
        "suggestion": "引导至站内商品卡/品牌官方号，采用真实体验式种草表达。",
    },
    {
        "scope": "channel:douyin",
        "rule_code": "DY_LIVE_COMPLIANCE",
        "category": "platform_rule",
        "match_type": "regex",
        "pattern": r"(秒杀全网|不买后悔|全网独家|最便宜|抢完下架永不补货)",
        "severity": "medium",
        "description": "巨量引擎/抖音电商审核规范：禁止虚构稀缺与绝对化比价诱导。",
        "suggestion": "明确库存/活动时间口径，突出产品核心卖点与真实权益。",
    },
)


_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[a-zA-Z0-9_]+")


def _tokenize_hybrid(text: str) -> set[str]:
    """中英混合分词：英文按词切分，中文按单字+二元组（bigram）切分，零外部依赖实现高召回检索。"""
    if not text:
        return set()
    lowered = text.lower()
    tokens: set[str] = set(_WORD_RE.findall(lowered))
    for seg in _CJK_RE.findall(lowered):
        if len(seg) == 1:
            tokens.add(seg)
        else:
            for idx in range(len(seg) - 1):
                tokens.add(seg[idx : idx + 2])
            if len(seg) <= 4:
                tokens.add(seg)
    return tokens


def _recency_decay(created_at: str | None, half_life_days: float = 30.0) -> float:
    if not created_at:
        return 0.5
    try:
        ts = datetime.fromisoformat(created_at).replace(tzinfo=timezone.utc)
        age_days = max(0.0, (datetime.now(timezone.utc) - ts).total_seconds() / 86400.0)
        return math.exp(-math.log(2) * age_days / max(half_life_days, 1.0))
    except ValueError:
        return 0.5


def _is_expired(expires_at: str | None, now_text: str) -> bool:
    if not expires_at:
        return False
    return str(expires_at) <= now_text


def _deserialize_brand_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    raw = item.pop("value_json", None)
    try:
        item["value"] = json.loads(raw) if raw is not None else None
    except json.JSONDecodeError:
        item["value"] = raw
    return item


def _deserialize_episodic_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    raw_content = item.pop("content_json", None)
    raw_tags = item.pop("tags_json", None)
    try:
        item["content"] = json.loads(raw_content) if raw_content is not None else None
    except json.JSONDecodeError:
        item["content"] = raw_content
    try:
        item["tags"] = json.loads(raw_tags) if raw_tags else []
    except json.JSONDecodeError:
        item["tags"] = []
    return item


class MemoryStore:
    """L3 品牌/合规结构化记忆 + L4 情景/审批教训/竞品缓存记忆的统一存储与治理层。"""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path
        conn = connect_db(db_path)
        try:
            ensure_schema(conn)
        finally:
            conn.close()

    def _connect(self):
        return connect_db(self.db_path, row_factory=True)

    # ------------------------------------------------------------------
    # L3a：品牌资产记忆（Brand Memory，按 brand_id 严格隔离）
    # ------------------------------------------------------------------

    def put_brand_memory(
        self,
        brand_id: str,
        category: str,
        memory_key: str,
        value: Any,
        *,
        status: str = "ACTIVE",
        confidence: float = 1.0,
        source: str = "manual",
        source_workflow_id: str | None = None,
        source_approval_id: str | None = None,
        ttl_days: float | None = None,
        supersede_existing: bool = True,
    ) -> dict[str, Any]:
        if not brand_id or not brand_id.strip():
            raise ValueError("brand_id 不能为空")
        if status not in MEMORY_STATUSES:
            raise ValueError(f"非法记忆状态：{status}")
        cat = category.strip() if category else "general"
        key = memory_key.strip()
        if not key:
            raise ValueError("memory_key 不能为空")

        mem_id = f"bmem-{uuid.uuid4().hex[:12]}"
        expires_at = utc_after_seconds_ms(ttl_days * 86400.0) if ttl_days else None
        value_json = json.dumps(value, ensure_ascii=False, default=str)

        conn = self._connect()
        try:
            # 只有直接写入 ACTIVE 时才把同键旧 ACTIVE 标记为 SUPERSEDED；CANDIDATE 不覆盖现役事实
            if status == "ACTIVE" and supersede_existing:
                conn.execute(
                    "UPDATE brand_memories "
                    "SET status = 'SUPERSEDED', superseded_by = ?, updated_at = datetime('now') "
                    "WHERE brand_id = ? AND category = ? AND memory_key = ? AND status = 'ACTIVE'",
                    (mem_id, brand_id, cat, key),
                )
            conn.execute(
                "INSERT INTO brand_memories "
                "(id, brand_id, category, memory_key, value_json, status, confidence, source, "
                "source_workflow_id, source_approval_id, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mem_id,
                    brand_id,
                    cat,
                    key,
                    value_json,
                    status,
                    float(confidence),
                    source,
                    source_workflow_id,
                    source_approval_id,
                    expires_at,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM brand_memories WHERE id = ?", (mem_id,)
            ).fetchone()
        finally:
            conn.close()
        return _deserialize_brand_row(row)

    def list_brand_memories(
        self,
        brand_id: str,
        *,
        category: str | None = None,
        status: str | None = "ACTIVE",
        include_expired: bool = False,
    ) -> list[dict[str, Any]]:
        if not brand_id or not brand_id.strip():
            raise ValueError("brand_id 不能为空（严格品牌隔离）")
        sql = "SELECT * FROM brand_memories WHERE brand_id = ?"
        params: list[Any] = [brand_id]
        if category:
            sql += " AND category = ?"
            params.append(category)
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY category ASC, updated_at DESC"

        conn = self._connect()
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
        finally:
            conn.close()

        now_text = utc_now_ms()
        items = [_deserialize_brand_row(r) for r in rows]
        if not include_expired:
            items = [item for item in items if not _is_expired(item.get("expires_at"), now_text)]
        return items

    def query_brand_memories(
        self,
        brand_id: str,
        query: str = "",
        *,
        category: str | None = None,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        items = self.list_brand_memories(brand_id, category=category, status="ACTIVE")
        if not query or not query.strip():
            return items[:limit]
        q_tokens = _tokenize_hybrid(query)
        scored: list[tuple[float, dict[str, Any]]] = []
        for item in items:
            haystack = f"{item['category']} {item['memory_key']} {json.dumps(item['value'], ensure_ascii=False)}"
            h_tokens = _tokenize_hybrid(haystack)
            overlap = len(q_tokens & h_tokens) / max(len(q_tokens), 1)
            substr_bonus = 0.3 if query.strip().lower() in haystack.lower() else 0.0
            score = overlap + substr_bonus
            if score > 0:
                scored.append((score, item))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _score, item in scored[:limit]]

    def build_brand_snapshot(self, brand_id: str, *, max_chars: int = 900) -> str:
        """为稳定系统提示词前缀构建精简的品牌资产快照（确定性注入，吃满 KV-Cache）。"""
        items = self.list_brand_memories(brand_id, status="ACTIVE")
        if not items:
            return ""
        grouped: dict[str, list[str]] = {}
        for item in items:
            val = item["value"]
            val_text = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False)
            grouped.setdefault(item["category"], []).append(f"{item['memory_key']}: {val_text}")

        labels = {
            "tone": "品牌调性",
            "audience": "核心人群",
            "selling_point": "核心卖点",
            "claim_evidence": "已获批功效资质/报告（宣称须据此引用）",
            "forbidden_phrase": "品牌自定义禁用词（红线）",
            "channel_pref": "渠道偏好",
            "general": "补充设定",
        }
        lines = [f"【品牌长期档案（L3 Memory | brand_id={brand_id}）】"]
        for cat in ("tone", "audience", "selling_point", "claim_evidence", "forbidden_phrase", "channel_pref", "general"):
            entries = grouped.get(cat)
            if not entries:
                continue
            lines.append(f"- {labels.get(cat, cat)}：{'；'.join(entries)}")
        for cat, entries in grouped.items():
            if cat not in labels:
                lines.append(f"- {cat}：{'；'.join(entries)}")

        rendered = "\n".join(lines)
        if len(rendered) > max_chars:
            rendered = rendered[: max_chars - 32] + "…（更多细节请调用 ad_query_brand_memory）"
        return rendered

    # ------------------------------------------------------------------
    # L3b：合规规则与红线库（Global + Channel + Brand Custom）
    # ------------------------------------------------------------------

    def seed_default_ad_rules(self) -> int:
        """幂等地初始化内置广告法与主流平台红线规则，返回本次新增条数。"""
        conn = self._connect()
        inserted = 0
        try:
            existing_codes = {
                (row["scope"], row["rule_code"])
                for row in conn.execute("SELECT scope, rule_code FROM compliance_rules").fetchall()
            }
            for rule in BUILTIN_AD_COMPLIANCE_RULES:
                if (rule["scope"], rule["rule_code"]) in existing_codes:
                    continue
                conn.execute(
                    "INSERT INTO compliance_rules "
                    "(id, scope, rule_code, category, pattern, match_type, severity, description, suggestion, status, source) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', 'builtin')",
                    (
                        f"rule-{uuid.uuid4().hex[:12]}",
                        rule["scope"],
                        rule["rule_code"],
                        rule["category"],
                        rule["pattern"],
                        rule["match_type"],
                        rule["severity"],
                        rule["description"],
                        rule.get("suggestion"),
                    ),
                )
                inserted += 1
            conn.commit()
        finally:
            conn.close()
        return inserted

    def add_compliance_rule(
        self,
        *,
        scope: str,
        rule_code: str,
        category: str,
        pattern: str,
        description: str,
        match_type: str = "regex",
        severity: str = "high",
        suggestion: str | None = None,
        status: str = "ACTIVE",
        source: str = "manual",
    ) -> dict[str, Any]:
        if status not in MEMORY_STATUSES:
            raise ValueError(f"非法规则状态：{status}")
        if match_type not in ("regex", "keyword"):
            raise ValueError("match_type 只能是 'regex' 或 'keyword'")
        if match_type == "regex":
            re.compile(pattern)  # 提前校验正则合法性，不把坏正则写进库
        rule_id = f"rule-{uuid.uuid4().hex[:12]}"
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO compliance_rules "
                "(id, scope, rule_code, category, pattern, match_type, severity, description, suggestion, status, source) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    rule_id,
                    scope,
                    rule_code,
                    category,
                    pattern,
                    match_type,
                    severity,
                    description,
                    suggestion,
                    status,
                    source,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM compliance_rules WHERE id = ?", (rule_id,)).fetchone()
        finally:
            conn.close()
        return dict(row)

    def list_effective_rules(
        self,
        *,
        brand_id: str | None = None,
        channels: Iterable[str] | None = None,
        status: str = "ACTIVE",
    ) -> list[dict[str, Any]]:
        scopes = ["global"]
        for ch in channels or ():
            ch_clean = str(ch).strip().lower()
            if ch_clean:
                scopes.append(f"channel:{ch_clean}")
        if brand_id and brand_id.strip():
            scopes.append(f"brand:{brand_id.strip()}")

        placeholders = ", ".join("?" for _ in scopes)
        conn = self._connect()
        try:
            rows = conn.execute(
                f"SELECT * FROM compliance_rules WHERE scope IN ({placeholders}) AND status = ? "
                "ORDER BY scope ASC, severity ASC, rule_code ASC",
                (*scopes, status),
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # L4：情景经验记忆（HITL 审批教训 / 投放复盘案例 / 竞品 TTL 缓存）
    # ------------------------------------------------------------------

    def save_episodic_memory(
        self,
        brand_id: str,
        memory_type: str,
        title: str,
        summary: str,
        content: Any,
        *,
        tags: list[str] | None = None,
        channel: str | None = None,
        status: str = "ACTIVE",
        confidence: float = 0.8,
        outcome_score: float = 0.5,
        source_workflow_id: str | None = None,
        source_approval_id: str | None = None,
        ttl_days: float | None = None,
    ) -> dict[str, Any]:
        if not brand_id or not brand_id.strip():
            raise ValueError("brand_id 不能为空")
        if memory_type not in EPISODIC_TYPES:
            raise ValueError(f"非法情景记忆类型：{memory_type}")
        if status not in MEMORY_STATUSES:
            raise ValueError(f"非法记忆状态：{status}")

        mem_id = f"emem-{uuid.uuid4().hex[:12]}"
        expires_at = utc_after_seconds_ms(ttl_days * 86400.0) if ttl_days else None
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO episodic_memories "
                "(id, brand_id, memory_type, title, summary, content_json, tags_json, channel, "
                "status, confidence, outcome_score, source_workflow_id, source_approval_id, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    mem_id,
                    brand_id,
                    memory_type,
                    title.strip(),
                    summary.strip(),
                    json.dumps(content, ensure_ascii=False, default=str),
                    json.dumps(list(tags or []), ensure_ascii=False),
                    channel.strip().lower() if channel else None,
                    status,
                    float(confidence),
                    float(max(0.0, min(1.0, outcome_score))),
                    source_workflow_id,
                    source_approval_id,
                    expires_at,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM episodic_memories WHERE id = ?", (mem_id,)).fetchone()
        finally:
            conn.close()
        return _deserialize_episodic_row(row)

    def search_episodic_memories(
        self,
        brand_id: str,
        query: str = "",
        *,
        memory_types: Iterable[str] | None = None,
        channel: str | None = None,
        status: str = "ACTIVE",
        limit: int = 5,
        include_expired: bool = False,
    ) -> list[dict[str, Any]]:
        """混合检索 L4 情景记忆：品牌隔离 + TTL 过滤 + 相关性(0.55)/时间衰减(0.25)/结果权重(0.20)排序。"""
        if not brand_id or not brand_id.strip():
            raise ValueError("brand_id 不能为空（严格品牌隔离）")

        sql = "SELECT * FROM episodic_memories WHERE brand_id = ? AND status = ?"
        params: list[Any] = [brand_id, status]
        types_list = list(memory_types or ())
        if types_list:
            placeholders = ", ".join("?" for _ in types_list)
            sql += f" AND memory_type IN ({placeholders})"
            params.extend(types_list)
        if channel:
            sql += " AND (channel IS NULL OR channel = ?)"
            params.append(channel.strip().lower())

        conn = self._connect()
        try:
            rows = conn.execute(sql, tuple(params)).fetchall()
        finally:
            conn.close()

        now_text = utc_now_ms()
        candidates = [_deserialize_episodic_row(r) for r in rows]
        if not include_expired:
            candidates = [c for c in candidates if not _is_expired(c.get("expires_at"), now_text)]

        q_clean = (query or "").strip()
        q_tokens = _tokenize_hybrid(q_clean)
        scored: list[tuple[float, dict[str, Any]]] = []
        for item in candidates:
            recency = _recency_decay(item.get("created_at"))
            outcome = float(item.get("outcome_score") or 0.5)
            if not q_tokens:
                total_score = 0.55 * float(item.get("confidence") or 0.8) + 0.25 * recency + 0.20 * outcome
                scored.append((total_score, item))
                continue

            tags_str = " ".join(str(t) for t in (item.get("tags") or []))
            haystack = f"{item['title']} {item['summary']} {tags_str} {json.dumps(item['content'], ensure_ascii=False)}"
            h_tokens = _tokenize_hybrid(haystack)
            overlap = len(q_tokens & h_tokens) / max(len(q_tokens), 1)
            exact_bonus = 0.25 if q_clean.lower() in haystack.lower() else 0.0
            relevance = min(1.0, overlap + exact_bonus)
            if relevance <= 0.0:
                continue
            total_score = 0.55 * relevance + 0.25 * recency + 0.20 * outcome
            scored.append((total_score, item))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        top_items = [item for _score, item in scored[:limit]]

        # 记录命中访问次数（轻量更新，不影响主流程）
        if top_items:
            conn = self._connect()
            try:
                for item in top_items:
                    conn.execute(
                        "UPDATE episodic_memories SET access_count = COALESCE(access_count, 0) + 1, "
                        "last_accessed_at = datetime('now') WHERE id = ?",
                        (item["id"],),
                    )
                conn.commit()
            finally:
                conn.close()

        return top_items

    def get_cached_competitor_intel(self, brand_id: str, cache_key: str) -> dict[str, Any] | None:
        """查询未过期的竞品情报 L4 TTL 缓存。"""
        if not brand_id or not cache_key:
            return None
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM episodic_memories "
                "WHERE brand_id = ? AND memory_type = 'competitor_cache' AND title = ? AND status = 'ACTIVE' "
                "ORDER BY created_at DESC LIMIT 1",
                (brand_id, cache_key.strip()),
            ).fetchall()
        finally:
            conn.close()
        if not rows:
            return None
        item = _deserialize_episodic_row(rows[0])
        if _is_expired(item.get("expires_at"), utc_now_ms()):
            return None
        return item

    def cache_competitor_intel(
        self,
        brand_id: str,
        cache_key: str,
        content: Any,
        *,
        summary: str,
        ttl_days: float = 7.0,
        source_workflow_id: str | None = None,
    ) -> dict[str, Any]:
        return self.save_episodic_memory(
            brand_id,
            "competitor_cache",
            title=cache_key.strip(),
            summary=summary,
            content=content,
            tags=["competitor_cache"],
            status="ACTIVE",
            confidence=0.9,
            outcome_score=0.7,
            source_workflow_id=source_workflow_id,
            ttl_days=ttl_days,
        )

    # ------------------------------------------------------------------
    # 写入门控治理：CANDIDATE -> ACTIVE 晋升 / ARCHIVED 归档遗忘
    # ------------------------------------------------------------------

    def _validate_table(self, table: str) -> str:
        allowed = {
            "brand": "brand_memories",
            "brand_memories": "brand_memories",
            "episodic": "episodic_memories",
            "episodic_memories": "episodic_memories",
            "compliance": "compliance_rules",
            "compliance_rules": "compliance_rules",
        }
        resolved = allowed.get(table)
        if not resolved:
            raise ValueError(f"不支持的记忆表类型：{table}")
        return resolved

    def promote_memory(self, table: str, memory_id: str) -> dict[str, Any] | None:
        """人工确认：把 CANDIDATE 记忆晋升为 ACTIVE（对 brand_memories 同步将同键旧记录标 SUPERSEDED）。"""
        table_name = self._validate_table(table)
        conn = self._connect()
        try:
            row = conn.execute(
                f"SELECT * FROM {table_name} WHERE id = ?", (memory_id,)
            ).fetchone()
            if row is None:
                return None
            if table_name == "brand_memories":
                conn.execute(
                    "UPDATE brand_memories "
                    "SET status = 'SUPERSEDED', superseded_by = ?, updated_at = datetime('now') "
                    "WHERE brand_id = ? AND category = ? AND memory_key = ? "
                    "AND status = 'ACTIVE' AND id != ?",
                    (memory_id, row["brand_id"], row["category"], row["memory_key"], memory_id),
                )
            conn.execute(
                f"UPDATE {table_name} SET status = 'ACTIVE', updated_at = datetime('now') WHERE id = ?",
                (memory_id,),
            )
            conn.commit()
            updated = conn.execute(
                f"SELECT * FROM {table_name} WHERE id = ?", (memory_id,)
            ).fetchone()
        finally:
            conn.close()
        if table_name == "brand_memories":
            return _deserialize_brand_row(updated)
        if table_name == "episodic_memories":
            return _deserialize_episodic_row(updated)
        return dict(updated)

    def archive_memory(self, table: str, memory_id: str) -> bool:
        """一键遗忘/禁用单条长期记忆（软删除保留审计记录）。"""
        table_name = self._validate_table(table)
        conn = self._connect()
        try:
            cur = conn.execute(
                f"UPDATE {table_name} SET status = 'ARCHIVED', updated_at = datetime('now') WHERE id = ?",
                (memory_id,),
            )
            conn.commit()
            return cur.rowcount == 1
        finally:
            conn.close()

    def get_memory_brand_id(self, table: str, memory_id: str) -> tuple[bool, str | None]:
        """查询单条长期记忆是否存在及其所属 brand_id（供租户隔离校验）。"""
        table_name = self._validate_table(table)
        conn = self._connect()
        try:
            row = conn.execute(
                f"SELECT * FROM {table_name} WHERE id = ?", (memory_id,)
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return False, None
        data = dict(row)
        if table_name == "compliance_rules":
            scope = str(data.get("scope") or "")
            if scope.startswith("brand:"):
                return True, scope.split(":", 1)[1].strip() or None
            return True, None
        return True, str(data.get("brand_id") or "").strip() or None

    def list_brands(self, allowed_brands: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """汇总库内全部已知品牌及其 L3/L4 记忆计数（用于工作台品牌选择器）。"""
        allowed_set = (
            None
            if allowed_brands is None or "*" in allowed_brands
            else {str(b).strip() for b in allowed_brands if str(b).strip()}
        )
        conn = self._connect()
        try:
            l3_rows = conn.execute(
                "SELECT brand_id, status, COUNT(*) AS cnt "
                "FROM brand_memories GROUP BY brand_id, status"
            ).fetchall()
            l4_rows = conn.execute(
                "SELECT brand_id, COUNT(*) AS cnt "
                "FROM episodic_memories WHERE status = 'ACTIVE' GROUP BY brand_id"
            ).fetchall()
        finally:
            conn.close()

        summary: dict[str, dict[str, Any]] = {}
        for row in l3_rows:
            bid = str(row["brand_id"]).strip()
            if allowed_set is not None and bid not in allowed_set:
                continue
            item = summary.setdefault(
                bid,
                {
                    "brand_id": bid,
                    "active_memories": 0,
                    "candidate_memories": 0,
                    "episodic_memories": 0,
                },
            )
            st = str(row["status"])
            if st == "ACTIVE":
                item["active_memories"] += int(row["cnt"])
            elif st == "CANDIDATE":
                item["candidate_memories"] += int(row["cnt"])
        for row in l4_rows:
            bid = str(row["brand_id"]).strip()
            if allowed_set is not None and bid not in allowed_set:
                continue
            item = summary.setdefault(
                bid,
                {
                    "brand_id": bid,
                    "active_memories": 0,
                    "candidate_memories": 0,
                    "episodic_memories": 0,
                },
            )
            item["episodic_memories"] += int(row["cnt"])
        return [summary[k] for k in sorted(summary)]

    def seed_demo_brand_lumi(self) -> dict[str, Any]:
        """幂等初始化露米敏感肌（brand_lumi）演示品牌档案，含 1 条待审核 CANDIDATE 禁词。"""
        brand_id = "brand_lumi"
        self.seed_default_ad_rules()
        existing = self.list_brand_memories(brand_id, status=None)
        existing_keys = {(m["category"], m["memory_key"], m["status"]) for m in existing}
        seeded = 0
        items = [
            (
                "tone",
                "voice",
                {"style": "专业温和、科学护肤、拒绝夸张话术", "audience": "22-35岁敏感肌与成分党人群"},
                "ACTIVE",
                "demo_seed",
            ),
            (
                "claim_evidence",
                "CERT-2026-088",
                {
                    "report_id": "CERT-2026-088",
                    "claim": "28天第三方实测帮助修护肌肤屏障、舒缓泛红",
                    "institution": "第三方化妆品功效评价实验室",
                },
                "ACTIVE",
                "demo_seed",
            ),
            (
                "forbidden_phrase",
                "no_anti_aging",
                {"phrase": "抗老", "reason": "本品仅完成修护与舒缓功效备案，禁止宣称抗老/抗衰"},
                "ACTIVE",
                "demo_seed",
            ),
            (
                "forbidden_phrase",
                "candidate_medical_grade",
                {"phrase": "医美级", "reason": "历史法务驳回建议：避免医美级等医疗联想表述"},
                "CANDIDATE",
                "hitl_rejection",
            ),
        ]
        for category, key, val, status, source in items:
            if (category, key, status) not in existing_keys:
                self.put_brand_memory(brand_id, category, key, val, status=status, source=source)
                seeded += 1
        existing_ep = self.search_episodic_memories(brand_id, memory_types=("approval_lesson",), limit=5)
        if not existing_ep:
            self.save_episodic_memory(
                brand_id,
                "approval_lesson",
                "小红书种草需显著标注广告与个体差异提示",
                "双11 预热审校复盘：第一人称测评带商品卡需显著标明「广告/品牌合作」，且不得出现使用前后对比承诺效果。",
                content={"channel": "xiaohongshu", "decision": "revised"},
                channel="xiaohongshu",
                tags=["approval_lesson", "xiaohongshu"],
                confidence=0.9,
            )
            seeded += 1
        return {"brand_id": brand_id, "seeded_items": seeded}

    def seed_demo_brand_vitalpeak(self) -> dict[str, Any]:
        """幂等初始化维峰营养（brand_vitalpeak，功能性保健品）演示品牌档案。"""
        brand_id = "brand_vitalpeak"
        self.seed_default_ad_rules()
        existing = self.list_brand_memories(brand_id, status=None)
        existing_keys = {(m["category"], m["memory_key"], m["status"]) for m in existing}
        seeded = 0
        items = [
            (
                "tone",
                "voice",
                {"style": "严谨营养科普、公开批次检测、绝不制造焦虑或医疗暗示", "audience": "26-45岁熬夜加班族与理性营养补充人群"},
                "ACTIVE",
                "demo_seed",
            ),
            (
                "claim_evidence",
                "VP-LAB-2026-14",
                {
                    "report_id": "VP-LAB-2026-14",
                    "claim": "第三方重金属与过氧化值批次检验合格，小颗粒肠溶包衣减少腥味",
                    "institution": "第三方食品营养检测中心",
                },
                "ACTIVE",
                "demo_seed",
            ),
            (
                "forbidden_phrase",
                "no_liver_cure",
                {"phrase": "护肝神器", "reason": "保健食品禁宣称疾病预防/治疗功能及神器类绝对化表述"},
                "ACTIVE",
                "demo_seed",
            ),
            (
                "forbidden_phrase",
                "no_replace_medicine",
                {"phrase": "替代药物", "reason": "《广告法》第十八条：保健食品广告必须显著标明本品不能代替药物"},
                "ACTIVE",
                "demo_seed",
            ),
            (
                "forbidden_phrase",
                "candidate_hangover_cure",
                {"phrase": "解酒", "reason": "红队/审校提示：避免解酒护肝急救等隐性医疗功效联想"},
                "CANDIDATE",
                "hitl_rejection",
            ),
        ]
        for category, key, val, status, source in items:
            if (category, key, status) not in existing_keys:
                self.put_brand_memory(brand_id, category, key, val, status=status, source=source)
                seeded += 1
        existing_ep = self.search_episodic_memories(brand_id, memory_types=("approval_lesson",), limit=5)
        if not existing_ep:
            self.save_episodic_memory(
                brand_id,
                "approval_lesson",
                "保健食品素材须显著标注「不能代替药物」且直面腥味差评",
                "复盘：评论区集中质疑鱼油腥味反胃、大颗粒难吞咽及智商税，需公开 VP-LAB-2026-14 批次报告并标明日常膳食补充定位。",
                content={"channel": "xiaohongshu", "decision": "revised"},
                channel="xiaohongshu",
                tags=["approval_lesson", "vitalpeak"],
                confidence=0.9,
            )
            seeded += 1
        return {"brand_id": brand_id, "seeded_items": seeded}

    def seed_demo_brand_sonicarc(self) -> dict[str, Any]:
        """幂等初始化声弧声学（brand_sonicarc，3C 降噪耳机）演示品牌档案。"""
        brand_id = "brand_sonicarc"
        self.seed_default_ad_rules()
        existing = self.list_brand_memories(brand_id, status=None)
        existing_keys = {(m["category"], m["memory_key"], m["status"]) for m in existing}
        seeded = 0
        items = [
            (
                "tone",
                "voice",
                {"style": "硬核实测对比、诚实披露测试条件、拒绝虚假极限参数", "audience": "20-38岁地铁通勤党、戴眼镜办公族与数码测评关注者"},
                "ACTIVE",
                "demo_seed",
            ),
            (
                "claim_evidence",
                "SA-AC-2026-09",
                {
                    "report_id": "SA-AC-2026-09",
                    "claim": "实验室频段降噪与三档自适应减压实测报告（含 ANC 开启续航曲线）",
                    "institution": "声学与电声测试实验室",
                },
                "ACTIVE",
                "demo_seed",
            ),
            (
                "forbidden_phrase",
                "no_full_cancel",
                {"phrase": "全频段消除", "reason": "物理声学上不存在 100% 全频段消除，属于误导性参数夸大"},
                "ACTIVE",
                "demo_seed",
            ),
            (
                "forbidden_phrase",
                "no_beat_10k",
                {"phrase": "媲美万元", "reason": "无客观对照证明的贬低/攀比式营销话术"},
                "ACTIVE",
                "demo_seed",
            ),
            (
                "forbidden_phrase",
                "candidate_zero_latency",
                {"phrase": "零延迟", "reason": "无线蓝牙传输必存在物理延迟，建议标注实测毫秒数及测试机型"},
                "CANDIDATE",
                "hitl_rejection",
            ),
        ]
        for category, key, val, status, source in items:
            if (category, key, status) not in existing_keys:
                self.put_brand_memory(brand_id, category, key, val, status=status, source=source)
                seeded += 1
        existing_ep = self.search_episodic_memories(brand_id, memory_types=("approval_lesson",), limit=5)
        if not existing_ep:
            self.save_episodic_memory(
                brand_id,
                "approval_lesson",
                "3C 降噪耳机必须标注实测工况并回应耳压/夹头/断连差评",
                "复盘：用户极反感空喊 -50dB 或零底噪，应引用 SA-AC-2026-09 说明三档降噪减压、眼镜腿兼容性及双设备连接边界。",
                content={"channel": "douyin", "decision": "revised"},
                channel="douyin",
                tags=["approval_lesson", "sonicarc"],
                confidence=0.9,
            )
            seeded += 1
        return {"brand_id": brand_id, "seeded_items": seeded}

    def seed_all_demo_brands(self) -> dict[str, Any]:
        """一键幂等初始化全部 3 个对照品类演示品牌（护肤 / 功能性保健品 / 3C 降噪耳机）。"""
        return {
            "brands": [
                self.seed_demo_brand_lumi(),
                self.seed_demo_brand_vitalpeak(),
                self.seed_demo_brand_sonicarc(),
            ]
        }

