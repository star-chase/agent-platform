"""成本核算（阶段 7-A + Phase 1 多模型分组计费）。

三大支柱里的 **Metrics**：把每一步、每个节点、每个模型、整条流水线花了多少钱算清楚。

Phase 1 升级：
- 支持 DeepSeek / OpenAI / Anthropic 多模型单价表，并支持通过 `LLM_MODEL_PRICES_JSON` 动态覆盖；
- `task_cost()` 与 `workflow_cost()` 按实际落库的 `steps.model` / `tasks.model` / `workflows.planner_model`
  分组核算，输出 `by_model` 明细；
- 单模型场景下与旧版本保持 6 位小数完全一致（消除 `/cost` 与 `/trace` 尾差）。
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.config import get_settings
from app.db import connect

logger = logging.getLogger(__name__)

# 示例参考单价（美元 / 每 100 万 token）；生产部署可通过环境变量 LLM_MODEL_PRICES_JSON 覆盖。
MODEL_PRICES: dict[str, dict[str, float]] = {
    # DeepSeek
    "deepseek-v4-flash": {"input": 0.27, "cached_input": 0.027, "output": 1.10},
    "deepseek-flash": {"input": 0.27, "cached_input": 0.027, "output": 1.10},
    "deepseek-chat": {"input": 0.27, "cached_input": 0.027, "output": 1.10},
    "deepseek-reasoner": {"input": 0.55, "cached_input": 0.14, "output": 2.19},
    # OpenAI
    "gpt-4.1": {"input": 2.00, "cached_input": 0.50, "output": 8.00},
    "gpt-4.1-mini": {"input": 0.40, "cached_input": 0.10, "output": 1.60},
    "gpt-4.1-nano": {"input": 0.10, "cached_input": 0.025, "output": 0.40},
    "gpt-4o": {"input": 2.50, "cached_input": 1.25, "output": 10.00},
    "gpt-4o-mini": {"input": 0.15, "cached_input": 0.075, "output": 0.60},
    "o3-mini": {"input": 1.10, "cached_input": 0.55, "output": 4.40},
    # Anthropic
    "claude-sonnet-4-5": {"input": 3.00, "cached_input": 0.30, "output": 15.00},
    "claude-sonnet-4-20250514": {"input": 3.00, "cached_input": 0.30, "output": 15.00},
    "claude-opus-4-1": {"input": 15.00, "cached_input": 1.50, "output": 75.00},
    "claude-haiku-4-5": {"input": 0.80, "cached_input": 0.08, "output": 4.00},
    "claude-3-5-sonnet-latest": {"input": 3.00, "cached_input": 0.30, "output": 15.00},
    "claude-3-5-haiku-latest": {"input": 0.80, "cached_input": 0.08, "output": 4.00},
}
DEFAULT_PRICE = {"input": 0.27, "cached_input": 0.027, "output": 1.10}

TOKENS_PER_UNIT = 1_000_000
BUDGET_GATE_RATIO = 0.9


def _load_price_overrides() -> dict[str, dict[str, float]]:
    raw = get_settings().llm_model_prices_json
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.warning("llm_model_prices_json_invalid", extra={"error": str(exc)})
        return {}
    if not isinstance(parsed, dict):
        return {}
    result: dict[str, dict[str, float]] = {}
    for model_name, entry in parsed.items():
        if isinstance(entry, dict) and "input" in entry and "output" in entry:
            item = {
                "input": float(entry["input"]),
                "output": float(entry["output"]),
            }
            if "cached_input" in entry:
                item["cached_input"] = float(entry["cached_input"])
            result[str(model_name)] = item
    return result


def get_model_price(model: str) -> dict[str, float]:
    """查询模型单价：优先环境变量覆盖，其次内置价格表（精确匹配 → 前缀匹配），最后回退默认价。"""
    overrides = _load_price_overrides()
    if model in overrides:
        return overrides[model]
    if model in MODEL_PRICES:
        return MODEL_PRICES[model]
    # 兼容带日期后缀的模型名（如 claude-sonnet-4-5-20250929）
    merged = {**MODEL_PRICES, **overrides}
    for known_name in sorted(merged, key=len, reverse=True):
        if model.startswith(f"{known_name}-"):
            return merged[known_name]
    return DEFAULT_PRICE


def _cached_input_unit_price(price: dict[str, float]) -> float:
    return price.get("cached_input", round(price["input"] * 0.1, 6))


def estimate_cost(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int = 0,
) -> float:
    """按模型单价估算一次（或一批）调用的成本，单位美元。"""
    price = get_model_price(model)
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
    price = get_model_price(model)
    diff = max(0.0, price["input"] - _cached_input_unit_price(price))
    return round((cached_input_tokens / TOKENS_PER_UNIT) * diff, 6)


def _add_bucket(
    buckets: dict[str, list[int]],
    model_name: str,
    in_tok: int,
    out_tok: int,
    cached_tok: int = 0,
) -> None:
    if in_tok == 0 and out_tok == 0 and cached_tok == 0:
        return
    slot = buckets.setdefault(model_name, [0, 0, 0])
    slot[0] += int(in_tok or 0)
    slot[1] += int(out_tok or 0)
    slot[2] += int(cached_tok or 0)


def _summarize_model_buckets(
    buckets: dict[str, list[int]], fallback_model: str
) -> tuple[float, float, dict[str, dict[str, Any]]]:
    """根据按模型聚合的 token 桶计算总花费、总缓存节省与 by_model 明细。"""
    if not buckets:
        return 0.0, 0.0, {}

    by_model: dict[str, dict[str, Any]] = {}
    total_cost = 0.0
    total_saved = 0.0
    for model_name, (in_tok, out_tok, cached_tok) in sorted(buckets.items()):
        c = estimate_cost(model_name, in_tok, out_tok, cached_input_tokens=cached_tok)
        s = estimate_cache_savings(model_name, cached_tok)
        total_cost += c
        total_saved += s
        by_model[model_name] = {
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cached_input_tokens": cached_tok,
            "cache_hit_rate": round(cached_tok / in_tok, 4) if in_tok > 0 else 0.0,
            "cache_saved_usd": s,
            "cost_usd": c,
        }
    return round(total_cost, 6), round(total_saved, 6), by_model


def check_budget(spent_usd: float, budget_usd: float | None) -> dict[str, Any]:
    """预算闸门的判断逻辑（纯函数，不碰数据库）。"""
    if budget_usd is None:
        return {
            "budget_usd": None,
            "gate_usd": None,
            "spent_usd": spent_usd,
            "remaining_usd": None,
            "exceeded": False,
        }
    gate_usd = round(budget_usd * BUDGET_GATE_RATIO, 6)
    exceeded = spent_usd >= gate_usd
    remaining_usd = budget_usd - spent_usd
    return {
        "budget_usd": budget_usd,
        "gate_usd": gate_usd,
        "spent_usd": spent_usd,
        "remaining_usd": remaining_usd,
        "exceeded": exceeded,
    }


def task_budget_status(db_path: str | None, task_id: str, model: str) -> dict[str, Any]:
    """从 task 反查所属 workflow 的预算并判闸门。"""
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

    if row is None or row[0] is None or row[1] is None:
        return {"workflow_id": row[0] if row else None, **check_budget(0.0, None)}

    workflow_id, budget_usd = row[0], row[1]
    spent_usd = workflow_cost(db_path, workflow_id, model)["cost_usd"]
    return {"workflow_id": workflow_id, **check_budget(spent_usd, budget_usd)}


def task_cost(db_path: str | None, task_id: str, model: str) -> dict[str, Any]:
    """汇总一个任务的 token 与成本（支持同任务切换模型/Fallback 后的精确分组计费）。"""
    conn = connect(db_path)
    try:
        step_rows = conn.execute(
            """
            SELECT
                COALESCE(NULLIF(model, ''), '') AS eff_model,
                COALESCE(SUM(input_tokens), 0) AS total_input_tokens,
                COALESCE(SUM(output_tokens), 0) AS total_output_tokens,
                COALESCE(SUM(cached_input_tokens), 0) AS total_cached_tokens
            FROM steps
            WHERE task_id = ?
            GROUP BY 1
            """,
            (task_id,),
        ).fetchall()
        task_row = conn.execute(
            """
            SELECT
                COALESCE(NULLIF(model, ''), ?) AS eff_model,
                COALESCE(compaction_input_tokens, 0),
                COALESCE(compaction_output_tokens, 0),
                COALESCE(compaction_cached_tokens, 0)
            FROM tasks
            WHERE id = ?
            """,
            (model, task_id),
        ).fetchone()
    finally:
        conn.close()

    buckets: dict[str, list[int]] = {}
    step_in = step_out = step_cached = 0
    for row in step_rows:
        eff_model = str(row[0] or model)
        r_in, r_out, r_cached = int(row[1] or 0), int(row[2] or 0), int(row[3] or 0)
        step_in += r_in
        step_out += r_out
        step_cached += r_cached
        _add_bucket(buckets, eff_model, r_in, r_out, r_cached)

    comp_model = str(task_row[0] or model) if task_row else model
    comp_in = int(task_row[1] or 0) if task_row else 0
    comp_out = int(task_row[2] or 0) if task_row else 0
    comp_cached = int(task_row[3] or 0) if task_row else 0
    _add_bucket(buckets, comp_model, comp_in, comp_out, comp_cached)

    total_in = step_in + comp_in
    total_out = step_out + comp_out
    total_cached = step_cached + comp_cached
    total_cost, total_saved, by_model = _summarize_model_buckets(buckets, model)
    cache_hit_rate = round(total_cached / total_in, 4) if total_in > 0 else 0.0

    return {
        "input_tokens": total_in,
        "output_tokens": total_out,
        "cached_input_tokens": total_cached,
        "cache_hit_rate": cache_hit_rate,
        "cache_saved_usd": total_saved,
        "compaction_input_tokens": comp_in,
        "compaction_output_tokens": comp_out,
        "compaction_cost_usd": estimate_cost(comp_model, comp_in, comp_out, cached_input_tokens=comp_cached),
        "cost_usd": total_cost,
        "by_model": by_model,
    }


def workflow_cost(db_path: str | None, workflow_id: str, model: str) -> dict[str, Any]:
    """汇总一个 workflow 的全部 token 与成本（Planner + 多模型执行 + Compaction + KV-Cache）。"""
    conn = connect(db_path)
    try:
        exec_rows = conn.execute(
            """
            SELECT
                COALESCE(NULLIF(s.model, ''), NULLIF(t.model, ''), '') AS eff_model,
                COALESCE(SUM(s.input_tokens), 0) AS total_input_tokens,
                COALESCE(SUM(s.output_tokens), 0) AS total_output_tokens,
                COALESCE(SUM(s.cached_input_tokens), 0) AS total_cached_tokens
            FROM steps s
            JOIN tasks t ON s.task_id = t.id
            WHERE t.workflow_id = ?
            GROUP BY 1
            """,
            (workflow_id,),
        ).fetchall()

        comp_rows = conn.execute(
            """
            SELECT
                COALESCE(NULLIF(model, ''), '') AS eff_model,
                COALESCE(SUM(compaction_input_tokens), 0),
                COALESCE(SUM(compaction_output_tokens), 0),
                COALESCE(SUM(compaction_cached_tokens), 0)
            FROM tasks
            WHERE workflow_id = ?
            GROUP BY 1
            """,
            (workflow_id,),
        ).fetchall()

        wf_row = conn.execute(
            "SELECT COALESCE(planner_input_tokens, 0), COALESCE(planner_output_tokens, 0), "
            "COALESCE(NULLIF(planner_model, ''), ?) "
            "FROM workflows WHERE id = ?",
            (model, workflow_id),
        ).fetchone()
    finally:
        conn.close()

    total_buckets: dict[str, list[int]] = {}
    exec_buckets: dict[str, list[int]] = {}
    comp_buckets: dict[str, list[int]] = {}

    exec_input_tokens = exec_output_tokens = exec_cached_tokens = 0
    for row in exec_rows:
        eff_model = str(row[0] or model)
        r_in, r_out, r_cached = int(row[1] or 0), int(row[2] or 0), int(row[3] or 0)
        exec_input_tokens += r_in
        exec_output_tokens += r_out
        exec_cached_tokens += r_cached
        _add_bucket(exec_buckets, eff_model, r_in, r_out, r_cached)
        _add_bucket(total_buckets, eff_model, r_in, r_out, r_cached)

    comp_input_tokens = comp_output_tokens = comp_cached_tokens = 0
    for row in comp_rows:
        eff_model = str(row[0] or model)
        r_in, r_out, r_cached = int(row[1] or 0), int(row[2] or 0), int(row[3] or 0)
        comp_input_tokens += r_in
        comp_output_tokens += r_out
        comp_cached_tokens += r_cached
        _add_bucket(comp_buckets, eff_model, r_in, r_out, r_cached)
        _add_bucket(total_buckets, eff_model, r_in, r_out, r_cached)

    planner_input_tokens = int(wf_row[0] or 0) if wf_row else 0
    planner_output_tokens = int(wf_row[1] or 0) if wf_row else 0
    planner_model = str(wf_row[2] or model) if wf_row else model
    _add_bucket(total_buckets, planner_model, planner_input_tokens, planner_output_tokens, 0)

    total_input_tokens = exec_input_tokens + comp_input_tokens + planner_input_tokens
    total_output_tokens = exec_output_tokens + comp_output_tokens + planner_output_tokens
    total_cached_tokens = exec_cached_tokens + comp_cached_tokens

    planner_cost = estimate_cost(planner_model, planner_input_tokens, planner_output_tokens)
    execution_cost, _, _ = _summarize_model_buckets(exec_buckets, model)
    compaction_cost, _, _ = _summarize_model_buckets(comp_buckets, model)
    total_cost, total_saved, by_model = _summarize_model_buckets(total_buckets, model)
    cache_hit_rate = round(total_cached_tokens / total_input_tokens, 4) if total_input_tokens > 0 else 0.0

    return {
        "input_tokens": total_input_tokens,
        "output_tokens": total_output_tokens,
        "cached_input_tokens": total_cached_tokens,
        "cache_hit_rate": cache_hit_rate,
        "cache_saved_usd": total_saved,
        "cost_usd": total_cost,
        "planner_model": planner_model,
        "planner_input_tokens": planner_input_tokens,
        "planner_output_tokens": planner_output_tokens,
        "planner_cost_usd": planner_cost,
        "execution_input_tokens": exec_input_tokens,
        "execution_output_tokens": exec_output_tokens,
        "execution_cost_usd": execution_cost,
        "compaction_input_tokens": comp_input_tokens,
        "compaction_output_tokens": comp_output_tokens,
        "compaction_cost_usd": compaction_cost,
        "by_model": by_model,
    }
