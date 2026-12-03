"""成本核算（阶段 7-A）。

三大支柱里的 **Metrics** 在本项目的第一步：把"花了多少钱"算清楚。

为什么价格要单独抽出来配置化：
- 单价会变（厂商调价、出新模型），写死在业务代码里改一次要动一片；
- 不同模型单价不同，要能按模型查；
- 单元测试里可以注入假价格，算出来的数字可预期。
"""

from typing import Any

from app.db import connect

# ⚠️ 示例价格（美元 / 每 100 万 token）。
# 真实价格必须去厂商价目页核对后再填 —— 这里的数值只用于演示计算逻辑，
# 不要拿去算真实账单。改这里不需要动任何业务代码。
MODEL_PRICES: dict[str, dict[str, float]] = {
    "deepseek-v4-flash": {"input": 0.27, "cached_input": 0.027, "output": 1.10},
}
DEFAULT_PRICE = {"input": 0.27, "cached_input": 0.027, "output": 1.10}

TOKENS_PER_UNIT = 1_000_000

# 闸门在名义预算的 90% 处关闭。
# 比较的是已经落库的花费，正在发出的这一次调用还不在账上。
# 留出 10% 给这一笔：偏早停的代价是少跑一轮，偏晚停的代价是钱已经花出去。
# 单次调用仍可能从 89% 一下跳过闸门，这一笔挡不住。
BUDGET_GATE_RATIO = 0.9


def _cached_input_unit_price(price: dict[str, float]) -> float:
    return price.get("cached_input", round(price["input"] * 0.1, 6))


def estimate_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
) -> float:
    """按模型单价估算一次（或一批）调用的成本，单位美元。

    支持厂商 Prefix KV-Cache 命中折扣（cached_input_tokens 按 cached_input 单价计费，
    其余 uncached input 按常规 input 单价计费）。
    """
    price = MODEL_PRICES.get(model, DEFAULT_PRICE)
    clamped_cached = max(0, min(int(cached_input_tokens or 0), int(input_tokens or 0)))
    uncached_input = max(0, int(input_tokens or 0) - clamped_cached)
    cost = (uncached_input / TOKENS_PER_UNIT) * price["input"]
    cost += (clamped_cached / TOKENS_PER_UNIT) * _cached_input_unit_price(price)
    cost += (int(output_tokens or 0) / TOKENS_PER_UNIT) * price["output"]
    return round(cost, 6)


def estimate_cache_savings(model: str, cached_input_tokens: int) -> float:
    """估算 Prefix KV-Cache 命中带来的美元节省额。"""
    if not cached_input_tokens or cached_input_tokens <= 0:
        return 0.0
    price = MODEL_PRICES.get(model, DEFAULT_PRICE)
    diff = max(0.0, price["input"] - _cached_input_unit_price(price))
    return round((cached_input_tokens / TOKENS_PER_UNIT) * diff, 6)


def check_budget(spent_usd: float, budget_usd: float | None) -> dict[str, Any]:
    """预算闸门的**判断**这一半（纯函数，不碰数据库）。

    返回 {"budget_usd": ..., "gate_usd": ..., "spent_usd": ..., "remaining_usd": ..., "exceeded": bool}

    规则（边界值也要想清楚，测试里有）：
    - budget_usd 是 None → 不设预算，永远 exceeded=False，remaining_usd 也是 None
      （None 是"没有上限"，和数字 0 是两件完全不同的事 ——
       单 Agent 的 /agent/run 没有 workflow、没有预算，不能因为查不到就把它拦下来）
    - spent >= budget * BUDGET_GATE_RATIO → exceeded=True。闸门收在 90%，
      正好走到闸门也算超（`>=`），不能在边界上留一条缝。
      花满名义预算当然也超：90% 已经先拦住了。
    - remaining_usd = 名义预算 - 已花，可以是负数（负多少 = 超了多少）。
      不要 clamp 成 0 —— 这个数字是给人看"相对预算超了多少"的。
      在 90% 和 100% 之间 remaining 仍是正数，所以返回值里同时带 gate_usd。
    """
    if budget_usd is None:
        return {
            "budget_usd": None,
            "gate_usd": None,
            "spent_usd": spent_usd,
            "remaining_usd": None,
            "exceeded": False
        }
    gate_usd = round(budget_usd * BUDGET_GATE_RATIO, 6)
    exceeded = spent_usd >= gate_usd
    remaining_usd = budget_usd - spent_usd
    return {
        "budget_usd": budget_usd,
        "gate_usd": gate_usd,
        "spent_usd": spent_usd,
        "remaining_usd": remaining_usd,
        "exceeded": exceeded
    }


def task_budget_status(db_path: str | None, task_id: str, model: str) -> dict[str, Any]:
    """给执行器用的版本 —— 从 task 反查出它所属 workflow 的预算，再判闸门。

    执行器手里只有 task_id，而预算挂在 workflow 上，中间隔了一跳：
        tasks.workflow_id  →  workflows.budget_usd
    （为什么不把 budget_usd 一路当参数传下来：那样每个 new 执行器的地方都要记得传，
      漏传一处预算就静默失效。**数据库里那份才是唯一事实来源**。）

    返回 check_budget(...) 的结果，另外带上 workflow_id（日志/事件里要说清是哪个
    workflow 超的）。任务不存在、或不属于任何 workflow（单 Agent 运行）→ 当作"无预算"。

    这条查询会在**每一次 LLM 调用之前**跑，所以只查必需的那两列，别 SELECT *。

    三个曾经踩过的坑（都在这一个函数里）：
    1. 忘了算 **spent** —— 把 0 传进 check_budget，闸门就只会拦 budget<=0 的情况，
       等于整个预算防线静默失效。
    2. `dict.update()` **返回 None**，不能 `return d.update({...})`：那样函数返回 None，
       调用方一句 status["exceeded"] 就是 TypeError。要 `d.update(...)` 之后再 return d。
    3. 没设预算时不要去查成本 —— 省一次全表 SUM，而且那个数字本来也没人会看。
    """
    conn = connect(db_path)
    try:
        row = conn.execute(
            "SELECT t.workflow_id, w.budget_usd FROM tasks t "
            "LEFT JOIN workflows w ON t.workflow_id = w.id "
            "WHERE t.id = ?",
            (task_id,),
        ).fetchone()
    finally:
        conn.close()

    # 任务不存在、不属于任何 workflow、或 workflow 查不到预算 → 放行（无预算可言）
    if row is None or row[0] is None or row[1] is None:
        return {"workflow_id": row[0] if row else None, **check_budget(0.0, None)}

    workflow_id, budget_usd = row[0], row[1]
    # 花了多少必须现查：预算要按**最新**的累计花费判，缓存一份在内存里就会漏判
    spent_usd = workflow_cost(db_path, workflow_id, model)["cost_usd"]
    return {"workflow_id": workflow_id, **check_budget(spent_usd, budget_usd)}


def task_cost(db_path: str | None, task_id: str, model: str) -> dict[str, Any]:
    """汇总一个任务的 token 与成本（含步骤执行 + 上下文压缩摘要 + KV-Cache 命中统计）。"""
    conn = connect(db_path)
    try:
        step_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(input_tokens), 0) AS total_input_tokens,
                COALESCE(SUM(output_tokens), 0) AS total_output_tokens,
                COALESCE(SUM(cached_input_tokens), 0) AS total_cached_tokens
            FROM steps
            WHERE task_id = ?
            """,
            (task_id,),
        ).fetchone()
        task_row = conn.execute(
            """
            SELECT
                COALESCE(compaction_input_tokens, 0),
                COALESCE(compaction_output_tokens, 0),
                COALESCE(compaction_cached_tokens, 0)
            FROM tasks
            WHERE id = ?
            """,
            (task_id,),
        ).fetchone()
    finally:
        conn.close()

    step_in = int(step_row[0] or 0) if step_row else 0
    step_out = int(step_row[1] or 0) if step_row else 0
    step_cached = int(step_row[2] or 0) if step_row else 0

    comp_in = int(task_row[0] or 0) if task_row else 0
    comp_out = int(task_row[1] or 0) if task_row else 0
    comp_cached = int(task_row[2] or 0) if task_row else 0

    total_in = step_in + comp_in
    total_out = step_out + comp_out
    total_cached = step_cached + comp_cached
    cost = estimate_cost(model, total_in, total_out, cached_input_tokens=total_cached)
    cache_hit_rate = round(total_cached / total_in, 4) if total_in > 0 else 0.0

    return {
        "input_tokens": total_in,
        "output_tokens": total_out,
        "cached_input_tokens": total_cached,
        "cache_hit_rate": cache_hit_rate,
        "cache_saved_usd": estimate_cache_savings(model, total_cached),
        "compaction_input_tokens": comp_in,
        "compaction_output_tokens": comp_out,
        "compaction_cost_usd": estimate_cost(model, comp_in, comp_out, cached_input_tokens=comp_cached),
        "cost_usd": cost,
    }


def workflow_cost(db_path: str | None, workflow_id: str, model: str) -> dict[str, Any]:
    """汇总一个 workflow 的全部 token 与成本（Planner 规划 + 子任务执行 + Compaction 压缩 + KV-Cache）。

    返回总计（`input_tokens` / `output_tokens` / `cost_usd`，90% 预算闸门直接读它）
    以及规划、执行、压缩与 KV-Cache 命中的拆解明细。
    """
    conn = connect(db_path)
    try:
        exec_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(s.input_tokens), 0) AS total_input_tokens,
                COALESCE(SUM(s.output_tokens), 0) AS total_output_tokens,
                COALESCE(SUM(s.cached_input_tokens), 0) AS total_cached_tokens
            FROM steps s
            JOIN tasks t ON s.task_id = t.id
            WHERE t.workflow_id = ?
            """,
            (workflow_id,),
        ).fetchone()
        exec_input_tokens = int(exec_row[0] or 0) if exec_row else 0
        exec_output_tokens = int(exec_row[1] or 0) if exec_row else 0
        exec_cached_tokens = int(exec_row[2] or 0) if exec_row else 0

        comp_row = conn.execute(
            """
            SELECT
                COALESCE(SUM(compaction_input_tokens), 0),
                COALESCE(SUM(compaction_output_tokens), 0),
                COALESCE(SUM(compaction_cached_tokens), 0)
            FROM tasks
            WHERE workflow_id = ?
            """,
            (workflow_id,),
        ).fetchone()
        comp_input_tokens = int(comp_row[0] or 0) if comp_row else 0
        comp_output_tokens = int(comp_row[1] or 0) if comp_row else 0
        comp_cached_tokens = int(comp_row[2] or 0) if comp_row else 0

        wf_row = conn.execute(
            "SELECT COALESCE(planner_input_tokens, 0), COALESCE(planner_output_tokens, 0) "
            "FROM workflows WHERE id = ?",
            (workflow_id,),
        ).fetchone()
        planner_input_tokens = int(wf_row[0] or 0) if wf_row else 0
        planner_output_tokens = int(wf_row[1] or 0) if wf_row else 0
    finally:
        conn.close()

    total_input_tokens = exec_input_tokens + comp_input_tokens + planner_input_tokens
    total_output_tokens = exec_output_tokens + comp_output_tokens + planner_output_tokens
    total_cached_tokens = exec_cached_tokens + comp_cached_tokens
    planner_cost = estimate_cost(model, planner_input_tokens, planner_output_tokens)
    execution_cost = estimate_cost(
        model, exec_input_tokens, exec_output_tokens, cached_input_tokens=exec_cached_tokens
    )
    compaction_cost = estimate_cost(
        model, comp_input_tokens, comp_output_tokens, cached_input_tokens=comp_cached_tokens
    )
    total_cost = estimate_cost(
        model, total_input_tokens, total_output_tokens, cached_input_tokens=total_cached_tokens
    )
    cache_hit_rate = round(total_cached_tokens / total_input_tokens, 4) if total_input_tokens > 0 else 0.0

    return {
        "input_tokens": total_input_tokens,
        "output_tokens": total_output_tokens,
        "cached_input_tokens": total_cached_tokens,
        "cache_hit_rate": cache_hit_rate,
        "cache_saved_usd": estimate_cache_savings(model, total_cached_tokens),
        "cost_usd": total_cost,
        "planner_input_tokens": planner_input_tokens,
        "planner_output_tokens": planner_output_tokens,
        "planner_cost_usd": planner_cost,
        "execution_input_tokens": exec_input_tokens,
        "execution_output_tokens": exec_output_tokens,
        "execution_cost_usd": execution_cost,
        "compaction_input_tokens": comp_input_tokens,
        "compaction_output_tokens": comp_output_tokens,
        "compaction_cost_usd": compaction_cost,
    }
