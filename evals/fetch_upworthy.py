"""从官方公开 Upworthy Research Archive（OSF, CC BY 4.0）提取统计显著的真实 A/B 标题对。

数据来源引用：
Matias, J. N., Munger, K., Aubin Le Quere, M. S. A., & Ebersole, C. R. (2021).
The Upworthy Research Archive, a time series of 32,487 experiments in U.S. media.
Nature Scientific Data. https://doi.org/10.17605/OSF.IO/JD64P

用法：
  # 方式 1：从本地已下载的 exploratory CSV 提取 150 对（推荐，零依赖）
  python -m evals.fetch_upworthy --csv path/to/upworthy-archive-exploratory-packages-03.12.2020.csv --limit 150

  # 方式 2：自动从 OSF 公开 API 下载 exploratory CSV 并提取（需要联网）
  python -m evals.fetch_upworthy --download --limit 150
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
from pathlib import Path
from typing import Any

import httpx

OSF_NODE_FILES_API = "https://api.osf.io/v2/nodes/jd64p/files/osfstorage/"
EXPLORATORY_FILENAME = "upworthy-archive-exploratory-packages-03.12.2020.csv"
DEFAULT_OUTPUT = Path("evals/datasets/upworthy_ab_pairs.jsonl")


def two_proportion_z_stat(clicks_a: int, imp_a: int, clicks_b: int, imp_b: int) -> float:
    """计算两组点击率差异的双比例 z 统计量。"""
    if imp_a <= 0 or imp_b <= 0:
        return 0.0
    p_pool = (clicks_a + clicks_b) / (imp_a + imp_b)
    se = math.sqrt(max(1e-12, p_pool * (1.0 - p_pool) * (1.0 / imp_a + 1.0 / imp_b)))
    return ((clicks_a / imp_a) - (clicks_b / imp_b)) / se


def extract_significant_pairs_from_csv(
    csv_path: Path,
    *,
    limit: int = 150,
    min_impressions: int = 1000,
    min_abs_z: float = 2.576,  # p < 0.01 (two-sided)
    seed: int = 42,
) -> list[dict[str, Any]]:
    """按 clickability_test_id 分组，选出每场实验内差异最显著且文本不同的一对真实标题。"""
    groups: dict[str, list[dict[str, Any]]] = {}
    with csv_path.open("r", encoding="utf-8", errors="replace", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            test_id = (row.get("clickability_test_id") or "").strip()
            headline = (row.get("headline") or "").strip()
            if not test_id or not headline:
                continue
            try:
                impressions = int(float(row.get("impressions") or 0))
                clicks = int(float(row.get("clicks") or 0))
            except ValueError:
                continue
            if impressions < min_impressions or clicks < 0 or clicks > impressions:
                continue
            groups.setdefault(test_id, []).append({
                "headline": headline,
                "impressions": impressions,
                "clicks": clicks,
                "ctr": clicks / impressions,
            })

    candidates: list[dict[str, Any]] = []
    for test_id, arms in groups.items():
        # 按 headline 去重（取最大展示）
        dedup: dict[str, dict[str, Any]] = {}
        for arm in arms:
            prev = dedup.get(arm["headline"])
            if prev is None or arm["impressions"] > prev["impressions"]:
                dedup[arm["headline"]] = arm
        unique_arms = sorted(dedup.values(), key=lambda x: x["ctr"], reverse=True)
        if len(unique_arms) < 2:
            continue
        best, worst = unique_arms[0], unique_arms[-1]
        if best["headline"].lower() == worst["headline"].lower():
            continue
        z_val = abs(two_proportion_z_stat(best["clicks"], best["impressions"], worst["clicks"], worst["impressions"]))
        if z_val < min_abs_z:
            continue
        candidates.append({
            "pair_id": f"upw-{test_id}",
            "test_id": test_id,
            "best": best,
            "worst": worst,
            "z_stat": round(z_val, 3),
        })

    rng = random.Random(seed)
    rng.shuffle(candidates)
    selected = candidates[:limit]

    pairs: list[dict[str, Any]] = []
    for item in selected:
        # 随机指派 A/B 位置，避免真值永远在 A
        if rng.random() < 0.5:
            arm_a, arm_b, true_winner = item["best"], item["worst"], "A"
        else:
            arm_a, arm_b, true_winner = item["worst"], item["best"], "B"
        pairs.append({
            "pair_id": item["pair_id"],
            "test_id": item["test_id"],
            "provenance": "upworthy_research_archive_cc_by_4_0",
            "headline_a": arm_a["headline"],
            "clicks_a": arm_a["clicks"],
            "impressions_a": arm_a["impressions"],
            "ctr_a": round(arm_a["ctr"], 6),
            "headline_b": arm_b["headline"],
            "clicks_b": arm_b["clicks"],
            "impressions_b": arm_b["impressions"],
            "ctr_b": round(arm_b["ctr"], 6),
            "z_stat": item["z_stat"],
            "true_winner": true_winner,
        })
    return pairs


def download_exploratory_csv(dest_path: Path) -> Path:
    """通过 OSF 公开 API 查找并下载 exploratory CSV（若网络受限会明确报错）。"""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=120.0, follow_redirects=True) as client:
        resp = client.get(OSF_NODE_FILES_API)
        resp.raise_for_status()
        download_url: str | None = None
        queue = list(resp.json().get("data") or [])
        while queue and download_url is None:
            entry = queue.pop(0)
            attrs = entry.get("attributes") or {}
            if attrs.get("name") == EXPLORATORY_FILENAME:
                download_url = (entry.get("links") or {}).get("download")
                break
            if attrs.get("kind") == "folder":
                sub_url = ((entry.get("relationships") or {}).get("files") or {}).get("links", {}).get("related", {}).get("href")
                if sub_url:
                    sub_resp = client.get(sub_url)
                    sub_resp.raise_for_status()
                    queue.extend(sub_resp.json().get("data") or [])
        if not download_url:
            raise RuntimeError(f"在 OSF 节点 jd64p 中未找到 {EXPLORATORY_FILENAME}")
        with client.stream("GET", download_url) as stream:
            stream.raise_for_status()
            with dest_path.open("wb") as out:
                for chunk in stream.iter_bytes(chunk_size=1 << 16):
                    out.write(chunk)
    return dest_path


def main() -> None:
    parser = argparse.ArgumentParser(description="提取 Upworthy A/B 真实标题对")
    parser.add_argument("--csv", type=Path, help="本地 exploratory CSV 路径")
    parser.add_argument("--download", action="store_true", help="自动从 OSF 下载 exploratory CSV")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--limit", type=int, default=150)
    parser.add_argument("--min-impressions", type=int, default=1000)
    parser.add_argument("--min-z", type=float, default=2.576)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    csv_path = args.csv
    if args.download and csv_path is None:
        csv_path = Path("evals/datasets/raw") / EXPLORATORY_FILENAME
        print(f"正在从 OSF 下载 {EXPLORATORY_FILENAME} ...")
        download_exploratory_csv(csv_path)
    if csv_path is None or not csv_path.exists():
        raise SystemExit("请通过 --csv 指定本地 Upworthy CSV 或使用 --download 自动下载。")

    pairs = extract_significant_pairs_from_csv(
        csv_path,
        limit=args.limit,
        min_impressions=args.min_impressions,
        min_abs_z=args.min_z,
        seed=args.seed,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as f:
        for pair in pairs:
            f.write(json.dumps(pair, ensure_ascii=False) + "\n")
    print(f"已写入 {len(pairs)} 对显著 A/B 标题到 {args.output}")


if __name__ == "__main__":
    main()
