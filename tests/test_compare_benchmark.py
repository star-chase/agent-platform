"""Single-Agent vs Multi-Agent 同预算对照实验框架离线回归测试。"""

from evals.compare_single_vs_multi import run_benchmark, score_quality


def test_score_quality_ignores_commas_and_case():
    assert score_quality("总预算 250,000 元，代码 db-lock-409", ["250000", "DB-LOCK-409"]) == 1.0
    assert score_quality("只有 250000", ["250000", "DB-LOCK-409"]) == 0.5
    assert score_quality("", ["250000"]) == 0.0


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
    assert "工程结论" in report
