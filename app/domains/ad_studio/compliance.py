"""确定性广告法、平台规范与品牌红线合规核验引擎（Phase 3）。

设计目标：
- 不靠 LLM“凭感觉”审查广告法极限词/医疗宣称/品牌禁忌词；
- 从 L3 `compliance_rules`（全局广告法 + 渠道规则 + 品牌规则）与 `brand_memories(category='forbidden_phrase')`
  拉取生效规则，做 100% 可复现、带精确定位（渠道/字段/命中原文/条款编号/修改建议）的硬校验；
- 同时核验功效宣称（`used_claims`）是否引用了品牌已获批检测报告/资质（`claim_evidence`）。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

from app.artifacts import extract_json_payload
from app.db import get_db_path
from app.memory.store import MemoryStore


def _collect_text_segments(payload: Any) -> tuple[list[tuple[str, str]], list[str], list[dict[str, Any]]]:
    """把纯文本或结构化创意包 JSON 展平为 `(location, text)` 列表，同时提取渠道与宣称项。"""
    segments: list[tuple[str, str]] = []
    channels: list[str] = []
    claim_checks: list[dict[str, Any]] = []

    data: Any = payload
    if isinstance(payload, str):
        parsed = extract_json_payload(payload)
        if parsed is not None:
            data = parsed
        else:
            segments.append(("copy", payload))
            return segments, channels, claim_checks
    elif (
        isinstance(payload, dict)
        and set(payload.keys()) == {"text"}
        and isinstance(payload.get("text"), str)
    ):
        parsed = extract_json_payload(payload["text"])
        if parsed is not None:
            data = parsed

    if isinstance(data, dict):
        if isinstance(data.get("campaign_theme"), str) and data["campaign_theme"].strip():
            segments.append(("campaign_theme", data["campaign_theme"]))
        creatives = data.get("creatives")
        if isinstance(creatives, list):
            for idx, item in enumerate(creatives):
                if not isinstance(item, dict):
                    segments.append((f"creatives[{idx}]", str(item)))
                    continue
                ch = str(item.get("channel") or f"channel_{idx}").strip().lower()
                if ch and ch not in channels:
                    channels.append(ch)
                for field in ("headline", "body", "cta"):
                    val = item.get(field)
                    if isinstance(val, str) and val.strip():
                        segments.append((f"{ch}.{field}", val))
                storyboard = item.get("storyboard")
                if isinstance(storyboard, list):
                    for s_idx, frame in enumerate(storyboard):
                        if str(frame).strip():
                            segments.append((f"{ch}.storyboard[{s_idx}]", str(frame)))
                used_claims = item.get("used_claims")
                evidence_refs = item.get("evidence_refs")
                if isinstance(used_claims, list) and used_claims:
                    claim_checks.append({
                        "location": f"{ch}.used_claims",
                        "used_claims": [str(c).strip() for c in used_claims if str(c).strip()],
                        "evidence_refs": [str(e).strip() for e in (evidence_refs or []) if str(e).strip()],
                    })
        else:
            # 任意字典：扫描全部字符串字段
            for key, val in data.items():
                if isinstance(val, str) and val.strip():
                    segments.append((str(key), val))
                elif isinstance(val, (list, dict)):
                    segments.append((str(key), json.dumps(val, ensure_ascii=False)))
    elif isinstance(data, list):
        for idx, item in enumerate(data):
            segments.append((f"item[{idx}]", item if isinstance(item, str) else json.dumps(item, ensure_ascii=False)))
    else:
        segments.append(("copy", str(data)))

    return segments, channels, claim_checks


def _match_rule(rule: dict[str, Any], text: str) -> list[str]:
    pattern = str(rule.get("pattern") or "")
    if not pattern:
        return []
    match_type = str(rule.get("match_type") or "regex").lower()
    hits: list[str] = []
    if match_type == "keyword":
        try:
            keywords = json.loads(pattern)
            if not isinstance(keywords, list):
                keywords = [str(pattern)]
        except json.JSONDecodeError:
            keywords = [k.strip() for k in pattern.split(",") if k.strip()]
        for kw in keywords:
            if kw and kw in text and kw not in hits:
                hits.append(kw)
        return hits

    try:
        for match in re.finditer(pattern, text, flags=re.IGNORECASE):
            token = match.group(0)
            if token and token not in hits:
                hits.append(token)
    except re.error:
        if pattern in text:
            hits.append(pattern)
    return hits


def check_ad_copy_compliance(
    content: Any,
    *,
    brand_id: str | None = None,
    channels: Iterable[str] | None = None,
    db_path: str | None = None,
) -> dict[str, Any]:
    """执行确定性广告法 + 平台规范 + 品牌禁用词 + 功效资质核验。"""
    resolved_db = db_path if db_path is not None else get_db_path()
    mem_store = MemoryStore(resolved_db)
    mem_store.seed_default_ad_rules()

    segments, detected_channels, claim_checks = _collect_text_segments(content)
    all_channels = list(dict.fromkeys([
        *(str(c).strip().lower() for c in (channels or ()) if str(c).strip()),
        *detected_channels,
    ]))

    rules = mem_store.list_effective_rules(brand_id=brand_id, channels=all_channels, status="ACTIVE")
    violations: list[dict[str, Any]] = []

    # 1. 执行 L3 合规规则库（全局广告法 + 渠道规则 + 品牌自定义规则）
    for loc, text in segments:
        loc_channel = loc.split(".", 1)[0].lower() if "." in loc else None
        for rule in rules:
            scope = str(rule.get("scope") or "global")
            if scope.startswith("channel:") and loc_channel:
                rule_ch = scope.split(":", 1)[1].lower()
                if rule_ch != loc_channel and loc_channel in all_channels:
                    continue
            matched_tokens = _match_rule(rule, text)
            for token in matched_tokens:
                violations.append({
                    "severity": rule.get("severity") or "high",
                    "location": loc,
                    "rule": rule.get("rule_code") or "COMPLIANCE_RULE",
                    "category": rule.get("category") or "general",
                    "matched_text": token,
                    "detail": f"命中禁限表达 '{token}'：{rule.get('description')}",
                    "suggestion": rule.get("suggestion") or "请删除或替换为客观可核实表述。",
                })

    # 2. 执行 L3 品牌资产禁用词（ACTIVE 状态）与功效资质引用核验
    approved_evidence_tokens: set[str] = set()
    if brand_id and brand_id.strip():
        forbidden_items = mem_store.list_brand_memories(
            brand_id.strip(), category="forbidden_phrase", status="ACTIVE"
        )
        for f_item in forbidden_items:
            val = f_item.get("value")
            phrase = (
                str(val.get("phrase") or "").strip()
                if isinstance(val, dict)
                else str(val or "").strip()
            )
            if not phrase:
                continue
            for loc, text in segments:
                if phrase in text:
                    violations.append({
                        "severity": "high",
                        "location": loc,
                        "rule": f"BRAND_FORBIDDEN:{f_item['memory_key']}",
                        "category": "brand_forbidden",
                        "matched_text": phrase,
                        "detail": f"命中品牌自定义禁用词 '{phrase}'（来源：{f_item.get('source')}）",
                        "suggestion": "请按品牌法务规范删除或替换该表述。",
                    })

        evidence_items = mem_store.list_brand_memories(
            brand_id.strip(), category="claim_evidence", status="ACTIVE"
        )
        for ev in evidence_items:
            approved_evidence_tokens.add(str(ev["memory_key"]).strip())
            ev_val = ev.get("value")
            if isinstance(ev_val, dict):
                for key in ("report_id", "cert_id", "code", "claim"):
                    if ev_val.get(key):
                        approved_evidence_tokens.add(str(ev_val[key]).strip())
            elif isinstance(ev_val, str) and ev_val.strip():
                approved_evidence_tokens.add(ev_val.strip())

        for check in claim_checks:
            if not check["evidence_refs"]:
                violations.append({
                    "severity": "medium",
                    "location": check["location"],
                    "rule": "BRAND_CLAIM_UNSUBSTANTIATED",
                    "category": "claim_evidence",
                    "matched_text": ", ".join(check["used_claims"]),
                    "detail": "创意声明了功效卖点，但未标注对应的品牌检测报告/资质编号（evidence_refs 为空）。",
                    "suggestion": "请补充已获批的检测报告编号，或弱化为一般感官描述。",
                })
            elif approved_evidence_tokens:
                unknown_refs = [
                    ref for ref in check["evidence_refs"]
                    if not any(ref in tok or tok in ref for tok in approved_evidence_tokens)
                ]
                if unknown_refs:
                    violations.append({
                        "severity": "high",
                        "location": check["location"],
                        "rule": "BRAND_CLAIM_UNKNOWN_EVIDENCE",
                        "category": "claim_evidence",
                        "matched_text": ", ".join(unknown_refs),
                        "detail": f"引用的资质编号 {unknown_refs} 未在品牌已获批 L3 档案中登记，存在虚假/幽灵资质风险。",
                        "suggestion": "请仅引用 ad_query_brand_memory 返回的已登记资质编号。",
                    })

    high_count = sum(1 for v in violations if v["severity"] == "high")
    medium_count = sum(1 for v in violations if v["severity"] == "medium")
    low_count = sum(1 for v in violations if v["severity"] == "low")
    passed = high_count == 0 and medium_count == 0
    score = max(0, 100 - high_count * 25 - medium_count * 10 - low_count * 3)
    recommended_verdict = "PASS" if passed else "REVISE"

    summary = (
        f"确定性合规校验通过（共扫描 {len(segments)} 个片段、{len(rules)} 条规则，零违规）。"
        if passed
        else (
            f"确定性合规校验发现 {len(violations)} 处问题"
            f"（高危 {high_count} / 中危 {medium_count} / 低危 {low_count}），建议打回修订。"
        )
    )
    return {
        "passed": passed,
        "recommended_verdict": recommended_verdict,
        "score": score,
        "summary": summary,
        "checked_channels": all_channels,
        "rules_checked": len(rules),
        "high_count": high_count,
        "medium_count": medium_count,
        "low_count": low_count,
        "violations": violations,
    }
