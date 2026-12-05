"""Single-Agent vs Multi-Agent 同预算对照实验框架离线回归测试。"""

from evals.compare_single_vs_multi import (
    _summarize_category_observation,
    run_benchmark,
    score_quality,
)


def test_score_quality_supports_strings_and_structured_rubric():
    assert score_quality("总预算 250,000 元，代码 db-lock-409", ["250000", "DB-LOCK-409"]) == 1.0
    assert score_quality("只有 250000", ["250000", "DB-LOCK-409"]) == 0.5
    assert score_quality("", ["250000"]) == 0.0

    rubric = [
        {"desc": "研发部生效上限 85000", "regex": "研发.{0,40}85000"},
        {"desc": "总和 250000 且未误报旧和 170000", "all_of": ["250000"], "not_contains": ["170000"]},
    ]
    assert score_quality("研发部当前上限 85,000 元，三部门总计 250,000 元。", rubric) == 1.0
    # 误把 85000 归给财务部，或把旧版总和 170000 写进来，都会扣分
    assert score_quality("财务部 85000 元，旧总和 170000，新总和 250000。", rubric) == 0.0


def test_category_observation_follows_measured_data():
    """结论必须严格跟随实测差值变化，不能写死成单边话术。"""
    multi_faster = _summarize_category_observation(
        "测试类",
        {"quality": 0.90, "wall_ms": 10000.0, "tokens": 5000.0, "cost": 0.002},
        {"quality": 0.95, "wall_ms": 6000.0, "tokens": 6000.0, "cost": 0.003},
    )
    assert "Multi-Agent 质量更高" in multi_faster
    assert "Multi-Agent 更快" in multi_faster

    single_better = _summarize_category_observation(
        "测试类",
        {"quality": 1.0, "wall_ms": 3000.0, "tokens": 2000.0, "cost": 0.001},
        {"quality": 1.0, "wall_ms": 9000.0, "tokens": 8000.0, "cost": 0.004},
    )
    assert "Single-Agent 更快" in single_better
    assert "Single-Agent 更省 Token" in single_better


def test_offline_benchmark_runs_all_three_categories_and_enforces_fairness():
    samples, report = run_benchmark(mode="offline", runs=1, tool_delay_sec=0.05)

    assert len(samples) == 12  # 6 题 × (single + multi)
    assert all(s.success for s in samples)
    assert all(s.quality_score == 1.0 for s in samples)

    # 简单串行：Single-Agent 成本应低于 Multi-Agent（无 Planner 与节点交接开销）
    s_simple = [s for s in samples if s.category == "simple_serial" and s.architecture == "single"]
    m_simple = [s for s in samples if s.category == "simple_serial" and s.architecture == "multi"]
    assert sum(s.cost_usd for s in s_simple) < sum(s.cost_usd for s in m_simple)

    # 多源并行：Multi-Agent 真实并发宽度 >= 3
    m_parallel = [s for s in samples if s.category == "parallel_multisource" and s.architecture == "multi"]
    assert all(s.max_parallelism >= 3 for s in m_parallel)

    # 高噪音长上下文：Single-Agent 触发截断保护
    s_noisy = [s for s in samples if s.category == "noisy_long_context" and s.architecture == "single"]
    assert sum(s.truncations for s in s_noisy) >= 1

    assert "Single-Agent vs Multi-Agent 同预算对照实验报告" in report
    assert "最小 / 最大耗时" in report
    assert "P95" not in report
    assert "Prompt 与工具差异说明" in report
    assert "本次运行的数据观察" in report
    assert "工程推测" in report
