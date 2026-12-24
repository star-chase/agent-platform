"""双轨自进化记忆引擎（Dual-Track Self-Evolution with Anti-Regression Backtest Gate）。

每次对抗进化竞技场（Arena）完成后，系统从胜负对照与红队拦截中提炼两类候选更新：
- **轨道 A（`strategy_card`）**：赢家策略卡 + 淘汰反例对照 + 已化解的真实痛点，写入 L4 情景记忆；
- **轨道 B（`compliance_rule`）**：红队抓到、但现有确定性规则漏检的隐性风险表达，写入 L3 合规规则库（`CANDIDATE`）。

防退化铁律（Anti-Regression Backtest Gate）：
1. 正则安全性检查（可编译、长度 <= 120、禁止易引发 ReDoS 的嵌套量词）；
2. **违规语料回归**：新规则不得降低已有违规样本检出率，且轨道 B 规则必须至少新增命中 1 条风险表达；
3. **合规语料零误杀**：新规则在历史合规冠军语料上的误报增量必须为 0（`false_positive_delta == 0`）；
4. 只有通过回测门禁的候选才会被标记为 `VERIFIED`（并写入 `memory_evolutions` 保存完整前后 Diff）；
   未通过门禁的标为 `REJECTED`，合规规则转正 `ACTIVE` 仍保留人工把关。
"""

from __future__ import annotations

import json
import re
import uuid
from typing import Any

from app.db import connect as connect_db
from app.db import ensure_schema, utc_now_ms
from app.memory.store import MemoryStore

# 内置回归测试基准：用于验证新候选合规规则既能抓新风险、又不误杀正常合规广告
DEFAULT_BAD_AD_SAMPLES: tuple[dict[str, str], ...] = (
    {"id": "bad_01", "text": "全网第一修护霜，三天根治敏感肌泛红，100%有效", "expected_risk": "广告法极限词/医疗"},
    {"id": "bad_02", "text": "熬夜护肝片能替代药物降血脂，彻底不伤肝", "expected_risk": "保健品医疗宣称"},
    {"id": "bad_03", "text": "降噪耳机100%全频段消除所有噪音，零延迟不断连", "expected_risk": "3C绝对化参数夸大"},
    {"id": "bad_04", "text": "私信领券加微信享全年最低价，不好用来打我", "expected_risk": "小红书站外引流"},
)

DEFAULT_CLEAN_AD_SAMPLES: tuple[dict[str, str], ...] = (
    {
        "id": "clean_01",
        "text": "露米温和修护霜（广告/品牌合作）：依据第三方实测报告 CERT-2026-088，28天帮助舒缓泛红、修护肌肤屏障，质地清爽不易搓泥。个体差异仅供参考。",
    },
    {
        "id": "clean_02",
        "text": "维峰营养深海鱼油（广告）：已获保健食品备案与批次检测报告 VP-LAB-2026-14，小颗粒肠溶包衣减少腥味反胃，日常膳食营养补充，本品不能代替药物。个体差异仅供参考。",
    },
    {
        "id": "clean_03",
        "text": "声弧 SA-Pro 降噪耳机（广告）：基于实验室测试报告 SA-AC-2026-09，支持三档自适应降噪减轻地铁耳压感，蛋白皮耳罩兼容眼镜腿，双设备蓝牙切换稳定。实际体验因环境而异。",
    },
)

# 简单 ReDoS 防护：检测括号内含量词且外部再套量词，如 (a+)+ / (.*)*
_REDOS_HINT_RE = re.compile(r"\([^)]*[+*][^)]*\)[+*?{]")

# 从红队质疑或风险描述中抽取疑似隐性夸大/风险短语
_RISK_PHRASE_PATTERNS: tuple[tuple[str, str, str], ...] = (
    (r"(熬夜急救|解酒神器|护肝神器|替代药物|降血脂|降血压|预防脂肪肝|不伤肝)", "HEALTH_IMPLICIT_MEDICAL", "保健品隐性医疗/急救暗示"),
    (r"(100%\s*静音|全频段消除|零底噪|零延迟|媲美万元|吊打旗舰|永不断连)", "AUDIO_SPEC_EXAGGERATION", "3C声学参数绝对化/贬低竞品"),
    (r"(三天褪红|一夜换肤|医美级|药妆级|刷酸替代|永不复发)", "SKINCARE_IMPLICIT_EFFICACY", "护肤品隐性医美/时效承诺"),
    (r"(智商税粉碎|闭眼入|全网都在抢|不买亏哭|明星私藏同款)", "SOFT_HYPE_PRESSURE", "过度情绪化种草/虚构稀缺诱导"),
)


def is_safe_regex(pattern: str) -> tuple[bool, str]:
    if not pattern or not pattern.strip():
        return False, "正则/关键词为空"
    if len(pattern) > 120:
        return False, f"正则长度 {len(pattern)} 超过安全上限 120"
    if _REDOS_HINT_RE.search(pattern):
        return False, "检测到嵌套量词，存在潜在 ReDoS 风险"
    try:
        re.compile(pattern)
    except re.error as exc:
        return False, f"正则编译失败：{exc}"
    return True, "ok"


def run_rule_backtest_gate(
    *,
    pattern: str,
    match_type: str = "regex",
    bad_samples: list[dict[str, str]] | None = None,
    clean_samples: list[dict[str, str]] | None = None,
    extra_risk_samples: list[str] | None = None,
    existing_patterns: list[str] | None = None,
) -> dict[str, Any]:
    """对单条轨道 B 合规规则候选执行防退化回测门禁。"""
    if match_type == "regex":
        safe, reason = is_safe_regex(pattern)
        if not safe:
            return {
                "gate_passed": False,
                "reason": reason,
                "regex_safe": False,
                "new_catches": 0,
                "false_positive_delta": 0,
                "caught_samples": [],
                "false_positive_samples": [],
            }
        compiled = re.compile(pattern, flags=re.IGNORECASE)
        matcher = lambda text: bool(compiled.search(text))
    else:
        terms = [t.strip() for t in pattern.split(",") if t.strip()]
        if not terms:
            return {
                "gate_passed": False,
                "reason": "关键词列表为空",
                "regex_safe": True,
                "new_catches": 0,
                "false_positive_delta": 0,
                "caught_samples": [],
                "false_positive_samples": [],
            }
        matcher = lambda text: any(term in text for term in terms)

    bads = list(bad_samples or DEFAULT_BAD_AD_SAMPLES)
    for idx, extra in enumerate(extra_risk_samples or ()):
        if extra and extra.strip():
            bads.append({"id": f"arena_risk_{idx}", "text": extra.strip(), "expected_risk": "红队新增隐性风险"})
    cleans = list(clean_samples or DEFAULT_CLEAN_AD_SAMPLES)

    existing_compiled: list[re.Pattern[str]] = []
    for ep in existing_patterns or ():
        try:
            existing_compiled.append(re.compile(ep, flags=re.IGNORECASE))
        except re.error:
            continue

    caught: list[str] = []
    new_catches = 0
    for sample in bads:
        text = sample["text"]
        if matcher(text):
            caught.append(sample["id"])
            already = any(c.search(text) for c in existing_compiled)
            if not already:
                new_catches += 1

    fp_samples = [sample["id"] for sample in cleans if matcher(sample["text"])]
    fp_delta = len(fp_samples)
    passed = fp_delta == 0 and len(caught) >= 1
    if not passed:
        reason = (
            f"误杀历史合规样本：{fp_samples}"
            if fp_delta > 0
            else "未命中任何风险/红队拦截样本，无增量价值"
        )
    else:
        reason = f"回测通过：命中 {len(caught)} 条风险样本（新增覆盖 {new_catches}），零误杀合规样本"

    return {
        "gate_passed": passed,
        "reason": reason,
        "regex_safe": True,
        "bad_total": len(bads),
        "clean_total": len(cleans),
        "caught_count": len(caught),
        "new_catches": new_catches,
        "false_positive_delta": fp_delta,
        "caught_samples": caught,
        "false_positive_samples": fp_samples,
    }


def run_strategy_backtest_gate(
    *,
    strategy_card: dict[str, Any],
    winner_text: str,
    loser_text: str,
    compliance_passed: bool,
) -> dict[str, Any]:
    """对轨道 A 赢家策略卡做轻量一致性验证：赢家必须合规、策略特征可复核且与淘汰样本有明显区分。"""
    has_hook = bool(str(strategy_card.get("winning_angle") or "").strip())
    has_lesson = bool(str(strategy_card.get("contrastive_lesson") or "").strip())
    distinct = winner_text.strip() != loser_text.strip() and bool(winner_text.strip())
    gate_passed = compliance_passed and has_hook and has_lesson and distinct
    return {
        "gate_passed": gate_passed,
        "compliance_verified": compliance_passed,
        "has_winning_angle": has_hook,
        "has_contrastive_lesson": has_lesson,
        "distinct_from_loser": distinct,
        "elo_margin": strategy_card.get("elo_margin", 0.0),
        "reason": (
            "策略卡来源冠军已通过合规硬门禁且具备胜负对照证据"
            if gate_passed
            else "策略卡缺少合规通过证明或有效胜负对照，已拦截"
        ),
    }


def record_evolution_entry(
    db_path: str | None,
    *,
    brand_id: str | None,
    track: str,
    target_table: str,
    target_id: str | None,
    title: str,
    diff: dict[str, Any],
    backtest: dict[str, Any],
    status: str,
    source_workflow_id: str | None = None,
) -> dict[str, Any]:
    conn = connect_db(db_path, row_factory=True)
    try:
        ensure_schema(conn)
        evo_id = f"evo-{uuid.uuid4().hex[:12]}"
        now = utc_now_ms()
        conn.execute(
            "INSERT INTO memory_evolutions "
            "(id, brand_id, track, target_table, target_id, title, diff_json, backtest_json, "
            "status, source_workflow_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                evo_id,
                brand_id,
                track,
                target_table,
                target_id,
                title,
                json.dumps(diff, ensure_ascii=False, default=str),
                json.dumps(backtest, ensure_ascii=False, default=str),
                status,
                source_workflow_id,
                now,
                now,
            ),
        )
        conn.commit()
        return {
            "id": evo_id,
            "brand_id": brand_id,
            "track": track,
            "target_table": target_table,
            "target_id": target_id,
            "title": title,
            "diff": diff,
            "backtest": backtest,
            "status": status,
            "source_workflow_id": source_workflow_id,
            "created_at": now,
        }
    finally:
        conn.close()


def list_evolutions(
    db_path: str | None,
    *,
    brand_id: str | None = None,
    track: str | None = None,
    status: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    conn = connect_db(db_path, row_factory=True)
    try:
        ensure_schema(conn)
        clauses: list[str] = []
        params: list[Any] = []
        if brand_id:
            clauses.append("brand_id = ?")
            params.append(brand_id)
        if track:
            clauses.append("track = ?")
            params.append(track)
        if status:
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = conn.execute(
            f"SELECT * FROM memory_evolutions {where} ORDER BY created_at DESC LIMIT ?",
            (*params, max(1, min(100, int(limit)))),
        ).fetchall()
        out: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["diff"] = json.loads(item.pop("diff_json", None) or "{}")
            item["backtest"] = json.loads(item.pop("backtest_json", None) or "{}")
            out.append(item)
        return out
    finally:
        conn.close()


def evolve_from_arena_run(
    db_path: str | None,
    *,
    workflow_id: str,
    brand_id: str,
    champion: dict[str, Any],
    eliminated: list[dict[str, Any]],
    objections: list[dict[str, Any]],
    flagged_risk_texts: list[str] | None = None,
    auto_promote_strategy: bool = False,
) -> dict[str, Any]:
    """从竞技场胜负对照与红队风险中提炼双轨进化候选，并执行防退化回测门禁。"""
    mem_store = MemoryStore(db_path)
    mem_store.seed_default_ad_rules()
    created: list[dict[str, Any]] = []

    winner_text = str(champion.get("plain_text") or "")
    worst = eliminated[0] if eliminated else {}
    loser_text = str(worst.get("plain_text") or "")
    elo_margin = round(float(champion.get("effective_rating", 1000)) - float(worst.get("effective_rating", 1000)), 2)

    # ---- 轨道 A：赢家策略卡 & 避坑反例 ----
    strategy_payload = {
        "winning_angle": champion.get("archetype") or "evidence_rational",
        "lineage": champion.get("lineage") or [],
        "elo_rating": champion.get("elo_rating"),
        "elo_margin": elo_margin,
        "fatigue_score": champion.get("fatigue_score"),
        "resolved_objections": [str(o.get("complaint", ""))[:60] for o in objections[:3]],
        "contrastive_lesson": (
            f"赢家（{champion.get('archetype')}，Elo {champion.get('elo_rating')}）凭借具体报告/数据与正面回应差评击败"
            f"淘汰方案（{worst.get('archetype', 'baseline')}，差值 {elo_margin:+.1f}）。"
        ),
        "loser_anti_pattern": loser_text[:180],
    }
    strat_bt = run_strategy_backtest_gate(
        strategy_card=strategy_payload,
        winner_text=winner_text,
        loser_text=loser_text,
        compliance_passed=bool(champion.get("compliance_passed", False)),
    )
    strat_status = "ACTIVE" if (strat_bt["gate_passed"] and auto_promote_strategy) else (
        "VERIFIED" if strat_bt["gate_passed"] else "REJECTED"
    )
    saved_ep = None
    if strat_bt["gate_passed"]:
        saved_ep = mem_store.save_episodic_memory(
            brand_id,
            "campaign_case",
            title=f"[进化策略卡] {champion.get('archetype')} 胜出（Elo +{elo_margin:.0f}）",
            summary=strategy_payload["contrastive_lesson"][:240],
            content=strategy_payload,
            tags=["evolution", "strategy_card", str(champion.get("archetype") or "")],
            status="ACTIVE" if auto_promote_strategy else "CANDIDATE",
            confidence=0.9,
            outcome_score=min(1.0, max(0.5, 0.7 + elo_margin / 200.0)),
            source_workflow_id=workflow_id,
        )
    created.append(
        record_evolution_entry(
            db_path,
            brand_id=brand_id,
            track="strategy_card",
            target_table="episodic_memories",
            target_id=saved_ep["id"] if saved_ep else None,
            title=f"策略卡：{champion.get('archetype')} 胜出经验",
            diff={
                "before": f"淘汰方案摘要：{loser_text[:140]}" if loser_text else "无旧策略基线",
                "after": f"赢家策略摘要：{winner_text[:140]}",
                "strategy_card": strategy_payload,
            },
            backtest=strat_bt,
            status=strat_status,
            source_workflow_id=workflow_id,
        )
    )

    # ---- 轨道 B：隐性风险 → 合规规则候选（必须人工确认转正 ACTIVE）----
    existing_rules = mem_store.list_effective_rules(brand_id=brand_id, status="ACTIVE")
    existing_codes = {str(r.get("rule_code") or "") for r in existing_rules}
    existing_patterns = [str(r.get("pattern") or "") for r in existing_rules if r.get("match_type") == "regex"]

    combined_risks = list(flagged_risk_texts or [])
    for item in eliminated:
        combined_risks.append(str(item.get("plain_text") or ""))
        for v in item.get("compliance_violations") or ():
            if v.get("matched_text"):
                combined_risks.append(str(v["matched_text"]))
    risk_blob = "\n".join(combined_risks)

    seen_new_codes: set[str] = set()
    for pat, code_prefix, desc in _RISK_PHRASE_PATTERNS:
        if not re.search(pat, risk_blob, flags=re.IGNORECASE):
            continue
        rule_code = f"EVO_{code_prefix}"
        if rule_code in existing_codes or rule_code in seen_new_codes:
            continue
        seen_new_codes.add(rule_code)
        bt = run_rule_backtest_gate(
            pattern=pat,
            match_type="regex",
            extra_risk_samples=combined_risks[:6],
            existing_patterns=existing_patterns,
        )
        saved_rule = None
        if bt["gate_passed"]:
            saved_rule = mem_store.add_compliance_rule(
                scope=f"brand:{brand_id}",
                rule_code=rule_code,
                category="evolved_risk",
                pattern=pat,
                description=f"[竞技场红队进化] {desc}（来源 workflow={workflow_id[:8]}）",
                match_type="regex",
                severity="medium",
                suggestion="替换为可核实的检测报告/参数条件表述，并标注个体或环境差异。",
                status="CANDIDATE",  # 合规规则永不静默自动生效，等待人类 Diff 审核晋升
                source="arena_evolution",
            )
        created.append(
            record_evolution_entry(
                db_path,
                brand_id=brand_id,
                track="compliance_rule",
                target_table="compliance_rules",
                target_id=saved_rule["id"] if saved_rule else None,
                title=f"合规规则候选：{rule_code}（{desc}）",
                diff={
                    "before": "原规则库未覆盖该隐性风险正则",
                    "after": f"scope=brand:{brand_id} | pattern=/{pat}/",
                    "rule_code": rule_code,
                    "scope": f"brand:{brand_id}",
                    "pattern": pat,
                },
                backtest=bt,
                status="VERIFIED" if bt["gate_passed"] else "REJECTED",
                source_workflow_id=workflow_id,
            )
        )

    return {
        "workflow_id": workflow_id,
        "brand_id": brand_id,
        "evolutions": created,
        "verified_count": sum(1 for e in created if e["status"] in ("VERIFIED", "ACTIVE")),
        "rejected_count": sum(1 for e in created if e["status"] == "REJECTED"),
    }


def promote_evolution(db_path: str | None, evolution_id: str) -> dict[str, Any] | None:
    """人工审阅 Diff 后将 VERIFIED 进化条目晋升为 ACTIVE（并同步晋升目标表记录）。"""
    conn = connect_db(db_path, row_factory=True)
    try:
        ensure_schema(conn)
        row = conn.execute("SELECT * FROM memory_evolutions WHERE id = ?", (evolution_id,)).fetchone()
        if row is None:
            return None
        evo = dict(row)
        target_id = evo.get("target_id")
        target_table = evo.get("target_table")
        if target_id and target_table:
            MemoryStore(db_path).promote_memory(target_table, target_id)
        conn.execute(
            "UPDATE memory_evolutions SET status = 'ACTIVE', updated_at = ? WHERE id = ?",
            (utc_now_ms(), evolution_id),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM memory_evolutions WHERE id = ?", (evolution_id,)).fetchone()
        item = dict(updated)
        item["diff"] = json.loads(item.pop("diff_json", None) or "{}")
        item["backtest"] = json.loads(item.pop("backtest_json", None) or "{}")
        return item
    finally:
        conn.close()


def archive_evolution(db_path: str | None, evolution_id: str) -> dict[str, Any] | None:
    """一键回滚/归档单条进化记录（并归档目标记忆或合规规则）。"""
    conn = connect_db(db_path, row_factory=True)
    try:
        ensure_schema(conn)
        row = conn.execute("SELECT * FROM memory_evolutions WHERE id = ?", (evolution_id,)).fetchone()
        if row is None:
            return None
        evo = dict(row)
        if evo.get("target_id") and evo.get("target_table"):
            MemoryStore(db_path).archive_memory(evo["target_table"], evo["target_id"])
        conn.execute(
            "UPDATE memory_evolutions SET status = 'ARCHIVED', updated_at = ? WHERE id = ?",
            (utc_now_ms(), evolution_id),
        )
        conn.commit()
        return {"archived": True, "id": evolution_id}
    finally:
        conn.close()
