"""盲评双向换位成对 PK 裁判（Blind Pairwise Judge with Bidirectional Swap）。

为什么禁用 LLM 直接打绝对分（如 85/100）？
1. LLM 打绝对分高度膨胀、区分度差；
2. 单次 A vs B 存在明显位置偏差（Position Bias，倾向选第一条或第二条）。

本模块强制：
- **匿名化**：剥离作者、代际、策略标签，只呈现纯文本创意 / 标题；
- **双向换位**：同一对同时测 `(A, B)` 与 `(B, A)`；
  - 两次指向同一赢家 → `CONSISTENT`（计 1 胜 0 负）；
  - 两次分别指向不同边 → `INCONSISTENT_TIE`（位置偏差平局，计 0.5 胜，并计入偏差指标！）；
- **Elo 相对排位**：基于成对胜负实时更新选手等级分；
- **双模裁判后端**：支持真实 `LLMGateway`（兼容 Cassette 录放）与确定性启发式评估函数（用于 CI/离线基线）。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Callable

from app.artifacts import extract_json_payload

JUDGE_SYSTEM_PROMPT = (
    "你是严格中立、不偏袒任何一方的广告/标题盲评裁判。\n"
    "你会收到两条完全匿名的候选文案【方案 X】和【方案 Y】"
    "（以及可选的真实用户吐槽痛点列表）。\n"
    "评判原则：\n"
    "1. 只比较哪一条更可能让目标受众停下来点击、且更真诚可信、不引发反感；\n"
    "2. 若提供真实用户吐槽，优先奖励正面化解顾虑且不夸大承诺的方案；\n"
    "3. 忽略长度和格式花哨度，只看说服力、具体感与信任度；\n"
    "4. 严格以 `{` 开头输出纯 JSON：\n"
    '{"winner":"X|Y|TIE","confidence":0.5,"rationale":"<=80字具体理由"}'
)

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?")
_VAGUE_CLICKBAIT_RE = re.compile(r"(you won't believe|shocking|this one weird|unbelievable|amazing)", re.IGNORECASE)
_QUESTION_RE = re.compile(r"\?\s*$")


@dataclass(frozen=True)
class PairwiseCallResult:
    winner: str  # "X" | "Y" | "TIE"
    confidence: float
    rationale: str


@dataclass(frozen=True)
class BlindSwapMatchResult:
    id_a: str
    id_b: str
    forward_winner_slot: str  # "X" (A) | "Y" (B) | "TIE"
    reverse_winner_slot: str  # "X" (B) | "Y" (A) | "TIE"
    resolved_winner: str      # id_a | id_b | "TIE"
    consistent: bool
    position_bias_triggered: bool
    rationale_forward: str
    rationale_reverse: str
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id_a": self.id_a,
            "id_b": self.id_b,
            "forward_winner_slot": self.forward_winner_slot,
            "reverse_winner_slot": self.reverse_winner_slot,
            "resolved_winner": self.resolved_winner,
            "consistent": self.consistent,
            "position_bias_triggered": self.position_bias_triggered,
            "rationale_forward": self.rationale_forward,
            "rationale_reverse": self.rationale_reverse,
            "confidence": round(self.confidence, 3),
        }


def wilson_ci_95(successes: int, total: int, z: float = 1.959964) -> tuple[float, float]:
    """计算二项比例的 Wilson 95% 置信区间（小样本比正态近似准确得多）。"""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2 * total)) / denom
    margin = (z * math.sqrt((p * (1 - p) + (z * z) / (4 * total)) / total)) / denom
    return (round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4))


def update_elo(rating_a: float, rating_b: float, score_a: float, *, k_factor: float = 32.0) -> tuple[float, float]:
    """标准 Elo 相对等级分更新（score_a: 1.0 胜, 0.5 平, 0.0 负）。"""
    expected_a = 1.0 / (1.0 + math.pow(10.0, (rating_b - rating_a) / 400.0))
    expected_b = 1.0 - expected_a
    new_a = rating_a + k_factor * (score_a - expected_a)
    new_b = rating_b + k_factor * ((1.0 - score_a) - expected_b)
    return (round(new_a, 2), round(new_b, 2))


def heuristic_headline_judge(text_x: str, text_y: str, context: str = "") -> PairwiseCallResult:
    """确定性无 LLM 启发式对照裁判（供离线单测与 Upworthy 基线对比，不冒充 LLM）。

    参考 Upworthy 研究文献（Gligorić et al., 2023 / adebam 分析）公开观察到的统计特征：
    - 适度具体的数字/量化细节与叙事信息量略优；
    - 中文广告场景额外奖励回应吐槽关键词、包含实测/报告编号与风险提示。
    """
    def _score(text: str) -> float:
        s = 0.0
        t = text.strip()
        if not t:
            return -10.0
        # 具体数字与数据感
        s += min(2.0, len(_NUMBER_RE.findall(t)) * 0.7)
        # 适中长度偏好（过短信息量低）
        words_or_chars = len(t)
        if 40 <= words_or_chars <= 260:
            s += 0.9
        elif 15 <= words_or_chars < 40:
            s += 0.3
        # 疑问句标题在 Upworthy 实证中平均点击率略低
        if _QUESTION_RE.search(t):
            s -= 0.4
        # 过度空洞标题党略扣分
        if _VAGUE_CLICKBAIT_RE.search(t):
            s -= 0.25
        # 若提供了真实吐槽上下文，奖励直接回应痛点词
        if context:
            hits = sum(
                1 for kw in re.findall(r"[\u4e00-\u9fff]{2,4}|[a-zA-Z0-9_-]{3,}", context)
                if kw in t
            )
            s += min(3.0, hits * 0.35)
        # 诚信提示加分
        if any(tok in t for tok in ("报告", "实测", "个体差异", "批准文号", "参考", "批次", "CERT-", "TEST-")):
            s += 1.0
        return s

    sx, sy = _score(text_x), _score(text_y)
    diff = sx - sy
    if abs(diff) < 0.05:
        return PairwiseCallResult("TIE", 0.5, "启发式特征分接近，判平局")
    winner = "X" if diff > 0 else "Y"
    conf = min(0.95, round(0.5 + abs(diff) * 0.1, 3))
    return PairwiseCallResult(winner, conf, f"启发式特征差 {sx:.2f} vs {sy:.2f}")


def make_llm_pairwise_caller(
    llm_client: Any,
    *,
    role: str = "arena_judge",
    tier: str = "reasoning",
    model: str | None = None,
) -> Callable[[str, str, str], PairwiseCallResult]:
    """把 `LLMGateway`（含 Cassette 录放）或 OpenAI 兼容客户端包装为盲评调用器。"""

    def _call(text_x: str, text_y: str, context: str = "") -> PairwiseCallResult:
        user_parts = []
        if context.strip():
            user_parts.append(f"【评估语境 / 真实用户痛点】\n{context.strip()[:1200]}")
        user_parts.append(f"【方案 X】\n{text_x[:1800]}")
        user_parts.append(f"【方案 Y】\n{text_y[:1800]}")
        user_parts.append("请严格输出 JSON：{\"winner\":\"X|Y|TIE\",\"confidence\":0.0-1.0,\"rationale\":\"...\"}")
        messages = [
            {"role": "system", "content": JUDGE_SYSTEM_PROMPT},
            {"role": "user", "content": "\n\n".join(user_parts)},
        ]
        if hasattr(llm_client, "complete"):
            resp = llm_client.complete(messages=messages, role=role, tier=tier, temperature=0.0)
            raw = resp.message.content or ""
        else:
            resp = llm_client.chat.completions.create(
                model=model or "deepseek-v4-flash",
                messages=messages,
                temperature=0.0,
            )
            raw = resp.choices[0].message.content or ""
        parsed = extract_json_payload(raw)
        if not isinstance(parsed, dict):
            return PairwiseCallResult("TIE", 0.5, f"裁判输出无法解析为 JSON，保守判平：{raw[:60]}")
        raw_winner = str(parsed.get("winner") or "TIE").strip().upper()
        if raw_winner not in ("X", "Y", "TIE"):
            raw_winner = "TIE"
        try:
            conf = float(parsed.get("confidence", 0.5))
        except (TypeError, ValueError):
            conf = 0.5
        conf = max(0.0, min(1.0, conf))
        rationale = str(parsed.get("rationale") or "").strip()[:160]
        return PairwiseCallResult(raw_winner, conf, rationale)

    return _call


class BlindPairwiseJudge:
    """执行匿名 + 双向换位（AB / BA）PK 裁决，显式检测位置偏差。"""

    def __init__(self, caller: Callable[[str, str, str], PairwiseCallResult] | None = None) -> None:
        self.caller = caller or heuristic_headline_judge

    def compare(
        self,
        *,
        id_a: str,
        text_a: str,
        id_b: str,
        text_b: str,
        context: str = "",
    ) -> BlindSwapMatchResult:
        fwd = self.caller(text_a, text_b, context)
        rev = self.caller(text_b, text_a, context)

        # 把 slot 映射回真实选手 ID（X/Y 在反向对决中互换）
        fwd_id = id_a if fwd.winner == "X" else (id_b if fwd.winner == "Y" else "TIE")
        rev_id = id_b if rev.winner == "X" else (id_a if rev.winner == "Y" else "TIE")

        if fwd_id == rev_id:
            return BlindSwapMatchResult(
                id_a=id_a,
                id_b=id_b,
                forward_winner_slot=fwd.winner,
                reverse_winner_slot=rev.winner,
                resolved_winner=fwd_id,
                consistent=True,
                position_bias_triggered=False,
                rationale_forward=fwd.rationale,
                rationale_reverse=rev.rationale,
                confidence=(fwd.confidence + rev.confidence) / 2.0,
            )

        # 一边选 A 一边选 B（或一边平一边胜）→ 明确记录位置不一致并判平（抵消位置偏差）
        position_bias = fwd_id != "TIE" and rev_id != "TIE" and fwd_id != rev_id
        return BlindSwapMatchResult(
            id_a=id_a,
            id_b=id_b,
            forward_winner_slot=fwd.winner,
            reverse_winner_slot=rev.winner,
            resolved_winner="TIE",
            consistent=False,
            position_bias_triggered=position_bias,
            rationale_forward=fwd.rationale,
            rationale_reverse=rev.rationale,
            confidence=0.5,
        )


def summarize_calibration_results(records: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总 Upworthy A/B 校准指标（含 Wilson 95% 置信区间与位置一致率）。"""
    total = len(records)
    if total == 0:
        return {
            "total_pairs": 0,
            "accuracy": 0.0,
            "wilson_ci_95": [0.0, 0.0],
            "position_consistency_rate": 0.0,
            "position_bias_count": 0,
            "consistent_only_count": 0,
            "consistent_only_accuracy": 0.0,
        }
    correct_credit = 0.0
    consistent_count = 0
    consistent_correct = 0
    bias_count = 0
    for rec in records:
        if rec["consistent"]:
            consistent_count += 1
            if rec["resolved_winner"] == rec["true_winner"]:
                correct_credit += 1.0
                consistent_correct += 1
        else:
            if rec["resolved_winner"] == "TIE":
                correct_credit += 0.5  # 位置不一致平局按 0.5 期望计分（严格对标随机基线 0.50）
            if rec.get("position_bias_triggered"):
                bias_count += 1
    acc = correct_credit / total
    rounded_wins = int(round(correct_credit))
    return {
        "total_pairs": total,
        "accuracy": round(acc, 4),
        "wilson_ci_95": list(wilson_ci_95(rounded_wins, total)),
        "position_consistency_rate": round(consistent_count / total, 4),
        "position_bias_count": bias_count,
        "consistent_only_count": consistent_count,
        "consistent_only_accuracy": (
            round(consistent_correct / consistent_count, 4) if consistent_count else 0.0
        ),
    }


def dump_match_json(match: BlindSwapMatchResult) -> str:
    return json.dumps(match.to_dict(), ensure_ascii=False)
