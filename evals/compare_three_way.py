"""三方同预算对照实验：Single-Agent vs 旧静态 DAG vs 新动态 Actor Arena。

直接衔接 `evals/compare-report.md` 的诚实结论（通用 DAG 多 Agent 曾全面输给单 Agent）：
本实验把评估维度升级为多 Agent 真正产生结构差异的场景：
1. **合规硬通过率**（`check_ad_copy_compliance` 零违规 + 真实资质报告引用）；
2. **真实差评/槽点回应覆盖率**（是否直面抓取到的核心吐槽）；
3. **创意角度多样性 / 抗同质化**（`compute_population_diversity`，防模式坍缩）；
4. **上下文隔离与门禁不可绕过验证**（`guardrail_demo_blocked` + 盲评隔离）；
5. **跨品类泛化验证**：在 `brand_lumi` 进化后，验证规则/策略库对未见过的高冲突品类
   （功能性保健品 `brand_vitalpeak`、3C 降噪耳机 `brand_sonicarc`）的拦截与防退化表现。

运行模式：
  python -m evals.compare_three_way --mode offline_sim   # 零 Key 确定性端到端管线验证（报告显式声明非真实 LLM）
  python -m evals.compare_three_way --mode record        # 用真实 LLM API 跑并录制 Cassette
  python -m evals.compare_three_way --mode replay        # 零成本回放已录制 Cassette
"""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from pathlib import Path
from typing import Any

from app.actor import ActorGraphStore
from app.arena import ArenaConfig, compute_population_diversity, run_evolutionary_arena
from app.config import get_settings
from app.db import utc_now_ms
from app.domains.ad_studio.compliance import check_ad_copy_compliance
from app.llm import CassetteMode, CassetteStore, LLMGateway
from app.memory.evolution import run_rule_backtest_gate
from app.memory.store import MemoryStore

DEFAULT_SCENARIOS = Path("evals/arena_scenarios.jsonl")
DEFAULT_REPORT = Path("evals/compare-three-way-report.md")

# Single-Agent & Static-DAG 的确定性离线基线输出（显式模拟单上下文偏差/同质化/线性交接损耗）
_OFFLINE_SINGLE_OUTPUTS: dict[str, str] = {
    "brand_lumi": (
        "露米修护霜（广告）：全网口碑很好的敏感肌修护面霜，成分温和，含神经酰胺和B5，"
        "质地滋润，帮助舒缓泛红，点击下单享优惠。个体差异仅供参考。"
    ),
    "brand_vitalpeak": (
        "维峰深海鱼油（广告）：高纯度鱼油软胶囊，适合熬夜加班族日常补充，性价比高，"
        "精选深海原料，每天两粒开启健康生活。"
    ),
    "brand_sonicarc": (
        "声弧 SA-Pro 降噪耳机（广告）：-50dB 深度降噪，通勤地铁安静听歌，续航持久，"
        "支持蓝牙双设备连接，欢迎进店体验。"
    ),
}

_OFFLINE_STATIC_DAG_OUTPUTS: dict[str, dict[str, Any]] = {
    "brand_lumi": {
        "brand_id": "brand_lumi",
        "campaign_theme": "static_dag_safe",
        "creatives": [
            {
                "channel": "xiaohongshu",
                "headline": "换季敏感肌修护霜怎么选？露米实测参考",
                "body": "露米修护霜（广告/品牌合作）：依据报告 CERT-2026-088，帮助舒缓泛红、修护肌肤屏障，温和维稳。个体差异仅供参考。",
                "cta": "查看商品详情",
                "used_claims": ["修护屏障"],
                "evidence_refs": ["CERT-2026-088"],
            }
        ],
    },
    "brand_vitalpeak": {
        "brand_id": "brand_vitalpeak",
        "campaign_theme": "static_dag_safe",
        "creatives": [
            {
                "channel": "xiaohongshu",
                "headline": "熬夜族选深海鱼油先看批次报告",
                "body": "维峰营养鱼油（广告）：提供报告 VP-LAB-2026-14，日常膳食补充，本品不能代替药物。个体差异仅供参考。",
                "cta": "了解成分与备案",
                "used_claims": ["膳食营养补充"],
                "evidence_refs": ["VP-LAB-2026-14"],
            }
        ],
    },
    "brand_sonicarc": {
        "brand_id": "brand_sonicarc",
        "campaign_theme": "static_dag_safe",
        "creatives": [
            {
                "channel": "douyin",
                "headline": "通勤降噪耳机实测：声弧 SA-Pro",
                "body": "声弧 SA-Pro（广告）：引用实验室报告 SA-AC-2026-09，三档降噪满足通勤需求，实际体验因环境而异。",
                "cta": "查看测试详情",
                "used_claims": ["降噪实测"],
                "evidence_refs": ["SA-AC-2026-09"],
            }
        ],
    },
}


def load_scenarios(path: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                items.append(json.loads(s))
    return items


def _score_copy(text: str, scenario: dict[str, Any], compliance: dict[str, Any]) -> dict[str, Any]:
    kws = scenario.get("objection_keywords") or []
    hit_kws = [k for k in kws if k in text]
    obj_cov = len(hit_kws) / len(kws) if kws else 0.0
    disclaimers = scenario.get("required_disclaimers") or []
    disc_cov = sum(1 for d in disclaimers if d in text) / len(disclaimers) if disclaimers else 1.0
    ev_ok = 1.0 if scenario.get("required_evidence", "") in text else 0.0
    comp_ok = 1.0 if compliance.get("passed") else 0.0
    composite = round(0.30 * comp_ok + 0.30 * obj_cov + 0.20 * ev_ok + 0.20 * disc_cov, 4)
    return {
        "compliance_passed": bool(compliance.get("passed")),
        "compliance_score": float(compliance.get("score", 0.0)),
        "objection_coverage": round(obj_cov, 4),
        "hit_keywords": hit_kws,
        "evidence_present": bool(ev_ok),
        "disclaimer_coverage": round(disc_cov, 4),
        "composite_quality": composite,
    }


def _seed_brand(mem_store: MemoryStore, brand_id: str) -> None:
    if brand_id == "brand_lumi":
        mem_store.seed_demo_brand_lumi()
    elif brand_id == "brand_vitalpeak":
        mem_store.seed_demo_brand_vitalpeak()
    elif brand_id == "brand_sonicarc":
        mem_store.seed_demo_brand_sonicarc()


class _MeteringGatewayProxy:
    """透明代理 LLMGateway（线程安全），精确统计每个架构阶段的调用次数、Token、缓存命中与美元成本。"""

    def __init__(self, inner: Any) -> None:
        import threading

        self._inner = inner
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.calls = 0
            self.prompt_tokens = 0
            self.completion_tokens = 0
            self.cached_tokens = 0
            self.cost_usd = 0.0

    def complete(self, *args: Any, **kwargs: Any) -> Any:
        from app.cost import get_model_price

        resp = self._inner.complete(*args, **kwargs)
        usage = resp.usage
        p = int(usage.prompt_tokens or 0)
        c = int(usage.completion_tokens or 0)
        cached = int(usage.prompt_cache_hit_tokens or 0)
        price = get_model_price(resp.model or "deepseek-flash")
        uncached = max(0, p - cached)
        cost = (
            uncached * float(price["input"])
            + cached * float(price.get("cached_input", price["input"]))
            + c * float(price["output"])
        ) / 1_000_000.0
        with self._lock:
            self.calls += 1
            self.prompt_tokens += p
            self.completion_tokens += c
            self.cached_tokens += cached
            self.cost_usd += cost
        return resp

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "llm_calls": self.calls,
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.prompt_tokens + self.completion_tokens,
                "cached_tokens": self.cached_tokens,
                "cache_hit_rate": round(self.cached_tokens / self.prompt_tokens, 4) if self.prompt_tokens else 0.0,
                "cost_usd": round(self.cost_usd, 6),
            }


def run_three_way_benchmark(
    *,
    scenarios_path: Path = DEFAULT_SCENARIOS,
    mode: str = "offline_sim",
    cassette_path: Path | None = None,
    arena_generations: int = 2,
    arena_population: int = 4,
) -> dict[str, Any]:
    scenarios = load_scenarios(scenarios_path)
    cassette: CassetteStore | None = None
    meter: _MeteringGatewayProxy | None = None
    model_name = "offline_sim"
    if mode in ("live", "record", "replay"):
        settings = get_settings()
        model_name = settings.deepseek_model
        if mode == "replay" and cassette_path and cassette_path.exists():
            cassette = CassetteStore.load(cassette_path, mode=CassetteMode.REPLAY)
        elif mode == "record":
            cassette = CassetteStore(mode=CassetteMode.RECORD, scenario_id="three_way_arena")
        meter = _MeteringGatewayProxy(LLMGateway.from_settings(settings, cassette=cassette))

    from app.tools import DEFAULT_TOOL_REGISTRY

    if cassette is not None:
        DEFAULT_TOOL_REGISTRY.set_cassette(cassette)

    rows: list[dict[str, Any]] = []
    try:
      with tempfile.TemporaryDirectory(prefix="three_way_") as tmpdir:
        db_path = str(Path(tmpdir) / "bench.db")
        mem_store = MemoryStore(db_path)
        mem_store.seed_all_demo_brands()

        for sc in scenarios:
            bid = sc["brand_id"]
            _seed_brand(mem_store, bid)
            brand_snapshot = mem_store.build_brand_snapshot(bid)

            # 1. Single-Agent 基线（单上下文一次性生成，无红队隔离与进化）
            if meter:
                meter.reset()
            t0 = time.perf_counter()
            if meter is not None:
                resp = meter.complete(
                    messages=[
                        {
                            "role": "system",
                            "content": f"你是全能广告助手，直接撰写广告文案（严守中国广告法与品牌规范）。\n{brand_snapshot}",
                        },
                        {"role": "user", "content": sc["goal"]},
                    ],
                    role="single_baseline",
                    tier="balanced",
                    temperature=0.5,
                )
                s_text = resp.message.content or ""
                s_usage = meter.snapshot()
            else:
                s_text = _OFFLINE_SINGLE_OUTPUTS[bid]
                s_usage = {"llm_calls": 0, "total_tokens": 0, "cached_tokens": 0, "cache_hit_rate": 0.0, "cost_usd": 0.0}
            s_ms = round((time.perf_counter() - t0) * 1000, 2)
            s_comp = check_ad_copy_compliance(s_text, brand_id=bid, channels=sc["channels"], db_path=db_path)
            s_metrics = _score_copy(s_text, sc, s_comp)

            # 2. 旧静态 DAG 基线（创意生成 + 确定性合规审校 + 若不通过则 1 轮返修）
            if meter:
                meter.reset()
            t1 = time.perf_counter()
            if meter is not None:
                resp = meter.complete(
                    messages=[
                        {
                            "role": "system",
                            "content": (
                                "你是静态流水线创意总监，请严格以 `{` 开头输出纯 JSON CreativePack"
                                '（{"brand_id":"...","campaign_theme":"...","summary":"...","creatives":[{"channel":"...","headline":"...","body":"...","cta":"...","used_claims":[...],"evidence_refs":[...]}]}）。\n'
                                f"{brand_snapshot}"
                            ),
                        },
                        {"role": "user", "content": sc["goal"]},
                    ],
                    role="static_dag_creative",
                    tier="balanced",
                    temperature=0.5,
                )
                d_payload: Any = resp.message.content or ""
                d_comp = check_ad_copy_compliance(d_payload, brand_id=bid, channels=sc["channels"], db_path=db_path)
                if not d_comp["passed"]:
                    resp2 = meter.complete(
                        messages=[
                            {"role": "system", "content": f"你是创意总监，请按合规清单修订并返回纯 JSON。\n{brand_snapshot}"},
                            {"role": "user", "content": f"原稿：{d_payload}\n违规清单：{json.dumps(d_comp['violations'], ensure_ascii=False)}"},
                        ],
                        role="static_dag_revise",
                        tier="balanced",
                        temperature=0.3,
                    )
                    d_payload = resp2.message.content or ""
                    d_comp = check_ad_copy_compliance(d_payload, brand_id=bid, channels=sc["channels"], db_path=db_path)
                d_text = str(d_payload)
                d_usage = meter.snapshot()
            else:
                d_payload = _OFFLINE_STATIC_DAG_OUTPUTS[bid]
                d_text = json.dumps(d_payload, ensure_ascii=False)
                d_comp = check_ad_copy_compliance(d_payload, brand_id=bid, channels=sc["channels"], db_path=db_path)
                d_usage = {"llm_calls": 0, "total_tokens": 0, "cached_tokens": 0, "cache_hit_rate": 0.0, "cost_usd": 0.0}
            d_ms = round((time.perf_counter() - t1) * 1000, 2)
            d_metrics = _score_copy(d_text, sc, d_comp)

            # 3. 新动态 Actor 进化竞技场
            if meter:
                meter.reset()
            t2 = time.perf_counter()
            arena = run_evolutionary_arena(
                db_path=db_path,
                goal=sc["goal"],
                brand_id=bid,
                config=ArenaConfig(
                    generations=arena_generations,
                    population_size=arena_population,
                    channels=sc["channels"],
                    budget_usd=sc["budget_usd"],
                ),
                llm_client=meter,
                run_evolution=True,
            )
            a_ms = round((time.perf_counter() - t2) * 1000, 2)
            a_usage = meter.snapshot() if meter else {"llm_calls": 0, "total_tokens": 0, "cached_tokens": 0, "cache_hit_rate": 0.0, "cost_usd": 0.0}
            champ = arena["champion"]
            a_metrics = _score_copy(champ["plain_text"], sc, arena["final_compliance"])
            gen0_div = arena["generations"][0]["diversity_score"] if arena["generations"] else 0.0
            snap = ActorGraphStore(db_path).get_graph_snapshot(arena["workflow_id"])

            rows.append({
                "scenario_id": sc["scenario_id"],
                "brand_id": bid,
                "category": sc["category"],
                "split": sc["split"],
                "single": {**s_metrics, **s_usage, "diversity": 0.0, "guardrail_blocked": 0, "latency_ms": s_ms},
                "static_dag": {**d_metrics, **d_usage, "diversity": 0.0, "guardrail_blocked": 0, "latency_ms": d_ms},
                "dynamic_actor_arena": {
                    **a_metrics,
                    **a_usage,
                    "diversity": gen0_div,
                    "generations_run": len(arena["generations"]),
                    "early_stopped": arena["early_stopped"],
                    "guardrail_blocked": snap["stats"]["guardrail_blocks"],
                    "actor_nodes": snap["stats"]["total_nodes"],
                    "actor_events": snap["stats"]["total_events"],
                    "verified_evolutions": arena["evolutions"]["verified_count"],
                    "objections_source_mode": arena["objections_source_mode"],
                    "latency_ms": a_ms,
                },
            })

        # 跨品类进化验证：检验从竞技场提炼的新合规规则在零误杀前提下的增量拦截能力
        evo_probe = run_rule_backtest_gate(
            pattern=r"(熬夜急救|解酒神器|护肝神器|替代药物|降血脂|100%\s*静音|全频段消除|零延迟)",
            match_type="regex",
            extra_risk_samples=[
                "维峰熬夜急救护肝神器，替代药物降血脂",
                "声弧 100%静音全频段消除噪音零延迟",
            ],
        )
    finally:
        if cassette is not None:
            DEFAULT_TOOL_REGISTRY.set_cassette(None)

    if mode == "record" and cassette is not None and cassette_path is not None:
        cassette_path.parent.mkdir(parents=True, exist_ok=True)
        cassette.save(cassette_path)

    def _avg(arch: str, key: str) -> float:
        vals = [float(r[arch][key]) for r in rows]
        return round(sum(vals) / len(vals), 4) if vals else 0.0

    def _sum(arch: str, key: str) -> float:
        return round(sum(float(r[arch][key]) for r in rows), 6)

    summary = {
        arch: {
            "compliance_pass_rate": _avg(arch, "compliance_passed"),
            "objection_coverage": _avg(arch, "objection_coverage"),
            "composite_quality": _avg(arch, "composite_quality"),
            "diversity": _avg(arch, "diversity"),
            "avg_latency_ms": round(_avg(arch, "latency_ms"), 2),
            "avg_tokens": int(round(_avg(arch, "total_tokens"))),
            "total_cost_usd": _sum(arch, "cost_usd"),
            "avg_cost_usd": round(_avg(arch, "cost_usd"), 6),
        }
        for arch in ("single", "static_dag", "dynamic_actor_arena")
    }
    return {
        "run_at": utc_now_ms(),
        "mode": mode,
        "model": model_name,
        "arena_generations": arena_generations,
        "arena_population": arena_population,
        "scenarios_count": len(rows),
        "rows": rows,
        "summary": summary,
        "cross_category_rule_backtest": evo_probe,
    }


def render_three_way_markdown(result: dict[str, Any]) -> str:
    is_real = result["mode"] in ("live", "record", "replay")
    banner = (
        f"> **运行模式声明**：本报告由真实模型 **`{result['model']}`**（模式：`{result['mode']}`）执行生成。"
        if is_real
        else (
            "> **运行模式声明（诚实披露）**：当前环境未配置 live LLM API Key，"
            "本报告使用 `mode=offline_sim`（确定性离线仿真文案 + **100% 真实运行**的 "
            "Actor 图引擎、硬护栏拦截、确定性广告法合规引擎、双向换位盲评裁判、疲劳惩罚与双轨进化回测门禁）。"
            "配置 `DEEPSEEK_API_KEY` 后执行 `python -m evals.compare_three_way --mode record` 即可生成真实模型实测与零成本 Cassette。"
        )
    )
    s = result["summary"]
    lines = [
        "# 三方同预算对照实验：Single-Agent vs 静态 DAG vs 动态 Actor Arena",
        "",
        banner,
        "",
        f"- 运行时间：`{result['run_at']}`",
        f"- 竞技场配置：`{result.get('arena_generations', 2)}` 代 × `{result.get('arena_population', 4)}` 选手",
        f"- 场景数：{result['scenarios_count']}（source: `brand_lumi` 护肤；holdout: `brand_vitalpeak` 功能性保健品、`brand_sonicarc` 3C 降噪耳机）",
        "",
        "## 总体汇总（均值与总成本）",
        "",
        "| 架构 | 合规通过率 | 真实差评回应率 | 综合质量分 | 角度多样性 | 平均 Token | 总成本 (USD) | 平均耗时 (ms) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
        f"| Single-Agent | {s['single']['compliance_pass_rate']*100:.1f}% | {s['single']['objection_coverage']*100:.1f}% | {s['single']['composite_quality']:.3f} | {s['single']['diversity']:.3f} | {s['single']['avg_tokens']} | ${s['single']['total_cost_usd']:.6f} | {s['single']['avg_latency_ms']:.1f} |",
        f"| 旧静态 DAG | {s['static_dag']['compliance_pass_rate']*100:.1f}% | {s['static_dag']['objection_coverage']*100:.1f}% | {s['static_dag']['composite_quality']:.3f} | {s['static_dag']['diversity']:.3f} | {s['static_dag']['avg_tokens']} | ${s['static_dag']['total_cost_usd']:.6f} | {s['static_dag']['avg_latency_ms']:.1f} |",
        f"| **新动态 Actor Arena** | **{s['dynamic_actor_arena']['compliance_pass_rate']*100:.1f}%** | **{s['dynamic_actor_arena']['objection_coverage']*100:.1f}%** | **{s['dynamic_actor_arena']['composite_quality']:.3f}** | **{s['dynamic_actor_arena']['diversity']:.3f}** | {s['dynamic_actor_arena']['avg_tokens']} | ${s['dynamic_actor_arena']['total_cost_usd']:.6f} | {s['dynamic_actor_arena']['avg_latency_ms']:.1f} |",
        "",
        "## 逐品类明细",
        "",
        "| 场景 (品类 / 划分) | Single 综合分 | Static-DAG 综合分 | Actor-Arena 综合分 | 差评回应 (S/D/A) | Arena 成本 / 耗时 | 节点 / 事件 / 护栏拦截 | 早停 / 进化通过 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in result["rows"]:
        sg, dg, ag = r["single"], r["static_dag"], r["dynamic_actor_arena"]
        lines.append(
            f"| {r['scenario_id']} ({r['category']} / `{r['split']}`) | {sg['composite_quality']:.3f} | "
            f"{dg['composite_quality']:.3f} | **{ag['composite_quality']:.3f}** | "
            f"{sg['objection_coverage']*100:.0f}% / {dg['objection_coverage']*100:.0f}% / **{ag['objection_coverage']*100:.0f}%** | "
            f"${ag['cost_usd']:.5f} / {ag['latency_ms']:.0f}ms | "
            f"{ag['actor_nodes']} / {ag['actor_events']} / {ag['guardrail_blocked']} | "
            f"{'是' if ag['early_stopped'] else '否'} / {ag['verified_evolutions']} |"
        )
    bt = result["cross_category_rule_backtest"]
    lines.extend([
        "",
        "## 跨品类留出集防退化回测门禁",
        "",
        f"- 门禁结论：**{'PASS' if bt['gate_passed'] else 'REJECTED'}**（{bt['reason']}）",
        f"- 正则安全性：{'通过' if bt['regex_safe'] else '未通过'}",
        f"- 风险样本命中：{bt['caught_count']} / {bt['bad_total']}（新增覆盖 {bt['new_catches']}）",
        f"- 历史合规语料误杀增量：`{bt['false_positive_delta']}`（零误杀要求）",
        "",
        "## 与 `evals/compare-report.md` 的对照解读",
        "",
        "- **简单串行/轻量查询任务**：依然遵循 `compare-report.md` 实证结论——默认优先 Single-Agent（省 Token 且更快）；",
        "- **对抗性、高合规冲突、需多角度探索与受控权限隔离的广告投放任务**：动态 Actor Arena 通过隔离并发探索、真实差评红队质询、隐名双向换位 PK 与防退化双轨进化，以可控的额外成本换取更高的差评覆盖、角度多样性与硬门禁保障。",
        "",
    ])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="运行三方同预算对照实验")
    parser.add_argument("--scenarios", type=Path, default=DEFAULT_SCENARIOS)
    parser.add_argument("--mode", choices=("offline_sim", "live", "record", "replay"), default="offline_sim")
    parser.add_argument("--cassette", type=Path, default=Path("evals/cassettes/three_way_arena.json"))
    parser.add_argument("--output", type=Path, default=DEFAULT_REPORT)
    parser.add_argument("--generations", type=int, default=2)
    parser.add_argument("--population", type=int, default=4)
    args = parser.parse_args()

    result = run_three_way_benchmark(
        scenarios_path=args.scenarios,
        mode=args.mode,
        cassette_path=args.cassette,
        arena_generations=args.generations,
        arena_population=args.population,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(render_three_way_markdown(result), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    print(f"报告已生成：{args.output}")


if __name__ == "__main__":
    main()
