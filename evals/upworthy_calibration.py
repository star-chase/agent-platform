"""Upworthy 英文真实 A/B 点击测试裁判校准脚本。

运行方式：
  python -m evals.upworthy_calibration --mode heuristic
  python -m evals.upworthy_calibration --mode replay --cassette evals/cassettes/upworthy_judge.json
  python -m evals.upworthy_calibration --mode record --cassette evals/cassettes/upworthy_judge.json
  python -m evals.upworthy_calibration --mode live

方法论透明度声明：
- Upworthy Research Archive 是英文新闻/内容标题的真实随机 A/B 点击测试（CC BY 4.0）；
- 本校准脚本用于检验【隐名双向换位 PK 裁判】预测人类真实偏好的能力与抗位置偏差水平；
- 报告中会显式披露“英文新闻标题 → 中文广告文案”的跨语言/跨品类迁移前提，绝不夸大等价性。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from app.arena.judge import (
    BlindPairwiseJudge,
    heuristic_headline_judge,
    make_llm_pairwise_caller,
    summarize_calibration_results,
)
from app.config import get_settings
from app.db import utc_now_ms
from app.llm import CassetteMode, CassetteStore, LLMGateway

DEFAULT_REAL_DATASET = Path("evals/datasets/upworthy_ab_pairs.jsonl")
DEFAULT_SMOKE_DATASET = Path("evals/datasets/upworthy_schema_smoke.jsonl")
DEFAULT_REPORT = Path("evals/upworthy-calibration-report.md")


def load_pairs(dataset_path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with dataset_path.open("r", encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if not stripped:
                continue
            rows.append(json.loads(stripped))
    return rows


def run_calibration(
    dataset_path: Path,
    *,
    mode: str = "heuristic",
    cassette_path: Path | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    pairs = load_pairs(dataset_path)
    if limit is not None:
        pairs = pairs[:limit]

    provenance = str(pairs[0].get("provenance") or "unknown") if pairs else "empty"
    cassette: CassetteStore | None = None
    if mode == "heuristic":
        judge = BlindPairwiseJudge(caller=heuristic_headline_judge)
    else:
        settings = get_settings()
        if mode == "replay":
            if cassette_path is None or not cassette_path.exists():
                raise FileNotFoundError(f"回放 Cassette 不存在：{cassette_path}")
            cassette = CassetteStore.load(cassette_path, mode=CassetteMode.REPLAY)
        elif mode == "record":
            cassette = CassetteStore(mode=CassetteMode.RECORD, scenario_id="upworthy_calibration")
        gateway = LLMGateway.from_settings(settings, cassette=cassette)
        judge = BlindPairwiseJudge(caller=make_llm_pairwise_caller(gateway))

    records: list[dict[str, Any]] = []
    for pair in pairs:
        match = judge.compare(
            id_a="A",
            text_a=pair["headline_a"],
            id_b="B",
            text_b=pair["headline_b"],
            context="",
        )
        records.append({
            "pair_id": pair["pair_id"],
            "true_winner": pair["true_winner"],
            **match.to_dict(),
        })

    if mode == "record" and cassette is not None and cassette_path is not None:
        cassette_path.parent.mkdir(parents=True, exist_ok=True)
        cassette.save(cassette_path)

    metrics = summarize_calibration_results(records)
    return {
        "run_at": utc_now_ms(),
        "mode": mode,
        "dataset_path": str(dataset_path),
        "provenance": provenance,
        "metrics": metrics,
        "sample_records": records[:10],
    }


def render_markdown_report(result: dict[str, Any]) -> str:
    m = result["metrics"]
    is_real = result["provenance"] == "upworthy_research_archive_cc_by_4_0"
    banner = (
        "> **数据真实性标识**：本报告使用官方 Upworthy Research Archive（CC BY 4.0）真实随机 A/B 点击样本。"
        if is_real
        else (
            "> **数据真实性标识（重要）**：当前环境尚未下载官方 Upworthy 全量 CSV，"
            "本报告仅跑通 `upworthy_schema_smoke.jsonl` 离线合成校验集用于验证校准管线与偏差统计代码，"
            "**绝不代表真实人类点击预测准确率**。获取真实数据请执行 `python -m evals.fetch_upworthy --download`。"
        )
    )
    return (
        "# Upworthy A/B 盲评裁判校准报告\n\n"
        f"{banner}\n\n"
        f"- 运行时间：`{result['run_at']}`\n"
        f"- 裁判模式：`{result['mode']}`\n"
        f"- 数据文件：`{result['dataset_path']}`\n"
        f"- 数据来源：`{result['provenance']}`\n\n"
        "## 校准指标汇总\n\n"
        "| 指标 | 数值 | 说明 |\n"
        "| --- | --- | --- |\n"
        f"| 样本对数 | {m['total_pairs']} | 显著差异 A/B 对（双比例 z 检验 p<0.01） |\n"
        f"| 随机基线 | 50.0% | 硬币猜测期望 |\n"
        f"| 双向换位校准准确率 | {m['accuracy'] * 100:.2f}% | 位置不一致平局按 0.5 期望计分 |\n"
        f"| Wilson 95% 置信区间 | [{m['wilson_ci_95'][0] * 100:.2f}%, {m['wilson_ci_95'][1] * 100:.2f}%] | 精确二项小样本置信区间 |\n"
        f"| 双向位置一致率 | {m['position_consistency_rate'] * 100:.2f}% | AB 与 BA 两次指向同一条标题的比例 |\n"
        f"| 位置偏差触发次数 | {m['position_bias_count']} | AB/BA 结论直接反转的次数 |\n"
        f"| 一致子集准确率 | {m['consistent_only_accuracy'] * 100:.2f}% ({m['consistent_only_count']} 对) | 仅看两次结论一致样本 |\n\n"
        "## 跨语言与跨品类假设披露（诚实声明）\n\n"
        "1. Upworthy Research Archive 来自 2013–2015 年英文社媒新闻标题点击测试，与中文小红书/抖音商业投放存在语言、平台和受众动机差异；\n"
        "2. 因此本基准仅校准裁判的**相对偏好排序能力**与**抗位置偏差稳定性**，中文广告合规性与真实槽点覆盖由确定性合规引擎与真实差评红队单独校验。\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="运行 Upworthy A/B 盲评裁判校准")
    parser.add_argument("--dataset", type=Path, default=None)
    parser.add_argument("--mode", choices=("heuristic", "live", "record", "replay"), default="heuristic")
    parser.add_argument("--cassette", type=Path, default=Path("evals/cassettes/upworthy_judge.json"))
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT)
    args = parser.parse_args()

    dataset = args.dataset
    if dataset is None:
        dataset = DEFAULT_REAL_DATASET if DEFAULT_REAL_DATASET.exists() else DEFAULT_SMOKE_DATASET
    res = run_calibration(dataset, mode=args.mode, cassette_path=args.cassette, limit=args.limit)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render_markdown_report(res), encoding="utf-8")
    print(json.dumps(res["metrics"], ensure_ascii=False, indent=2))
    print(f"报告已生成：{args.output}")


if __name__ == "__main__":
    main()
