"""创意同质化与审美疲劳惩罚计算（Deterministic Fatigue Penalty）。

使用中英混合字符二元组 + 词级 Shingle Jaccard 相似度：
- 与历史赢家世代相似度越高（套路重复/看腻）→ 扣分越高；
- 与同代其他选手过于相似（模式坍缩/同质化）→ 扣分越高；
- 全确定性零 LLM 成本，可复现。
"""

from __future__ import annotations

from typing import Iterable

from app.memory.store import _tokenize_hybrid


def _creative_text(creative: dict | str) -> str:
    if isinstance(creative, str):
        return creative
    parts: list[str] = []
    if creative.get("campaign_theme"):
        parts.append(str(creative["campaign_theme"]))
    items = creative.get("creatives")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                parts.extend(str(item.get(k) or "") for k in ("headline", "body", "cta"))
    else:
        parts.extend(str(creative.get(k) or "") for k in ("headline", "body", "cta", "text"))
    return " ".join(p for p in parts if p)


def jaccard_similarity(text_a: str, text_b: str) -> float:
    ta = _tokenize_hybrid(text_a)
    tb = _tokenize_hybrid(text_b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def compute_fatigue_penalty(
    candidate: dict | str,
    *,
    historical_winners: Iterable[dict | str] = (),
    peer_candidates: Iterable[dict | str] = (),
    history_weight: float = 0.65,
    peer_weight: float = 0.35,
    max_elo_penalty: float = 120.0,
) -> dict[str, float]:
    """返回归一化疲劳度 [0, 1] 与对应的 Elo 扣分值。"""
    cand_text = _creative_text(candidate)
    hist_sims = [jaccard_similarity(cand_text, _creative_text(w)) for w in historical_winners]
    peer_sims = [jaccard_similarity(cand_text, _creative_text(p)) for p in peer_candidates]

    max_hist = max(hist_sims, default=0.0)
    max_peer = max(peer_sims, default=0.0)
    fatigue_score = min(1.0, max(0.0, history_weight * max_hist + peer_weight * max_peer))
    elo_penalty = round(fatigue_score * max_elo_penalty, 2)
    return {
        "max_history_similarity": round(max_hist, 4),
        "max_peer_similarity": round(max_peer, 4),
        "fatigue_score": round(fatigue_score, 4),
        "elo_penalty": elo_penalty,
    }


def compute_population_diversity(candidates: Iterable[dict | str]) -> float:
    """计算一组创意的成对平均差异度（1 - avg pairwise Jaccard），越接近 1 越多样。"""
    texts = [_creative_text(c) for c in candidates]
    if len(texts) <= 1:
        return 0.0
    sims: list[float] = []
    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            sims.append(jaccard_similarity(texts[i], texts[j]))
    if not sims:
        return 0.0
    return round(max(0.0, 1.0 - (sum(sims) / len(sims))), 4)
