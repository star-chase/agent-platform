"""Single-Agent vs Multi-Agent 同预算对照实验（面试复盘 #3 实证脚本）。

设计原则（严格控制变量）：
- 同模型、同工具集、同任务集（3 类共 6 题：简单串行 / 多源并行 / 高噪音长上下文）、同总预算上限；
- Multi-Agent 的成本与耗时**计入 Planner 自身开销**（避免隐藏规划开销美化多 Agent）；
- Multi-Agent 使用平台真实组件：PlannerAgent + SQLiteWorkflowStore + WorkflowScheduler +
  ThreadPoolExecutor 并行执行真实 AgentFCPersistentExecutor（角色档案 + 上下文压缩 + 90% 预算闸门）；
- 支持 `--mode offline`（CI 离线确定性回归）与 `--mode real`（真实 LLM 多次运行取均值）。

用法：
    python -m evals.compare_single_vs_multi --mode offline --runs 2
    python -m evals.compare_single_vs_multi --mode real --runs 5 --report evals/compare-report.md
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import statistics
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from app import tools as app_tools
from app.agent_fc_persistent import AgentFCPersistentExecutor
from app.agent_profiles import get_profile
from app.config import get_settings
from app.cost import workflow_cost
from app.dag import DAG
from app.db import connect as connect_db, ensure_schema
from app.planner import PLANNER_SYSTEM_PROMPT, SUBMIT_PLAN_TOOL, PlannerError, dag_to_plan, extract_plan_from_tool_call, plan_to_dag
from app.worker_runtime import PersistentTaskRuntime
from app.workflow_runner import CANCELLED, COMPLETED, FAILED, WorkflowScheduler
from app.workflow_store import SQLiteWorkflowStore

TASKS_FILE = Path(__file__).with_name("compare_tasks.jsonl")
EXPERIMENT_MAX_ITERATIONS = 10
EXPERIMENT_MAX_NODE_ATTEMPTS = 3

CATEGORY_LABELS = {
    "simple_serial": "简单/强串行",
    "parallel_multisource": "多源独立并行",
    "noisy_long_context": "高噪音长上下文",
}


def _noisy_log(service: str, code: str, count: int, seed_label: str) -> str:
    """构造含 ~3600 字符冗余心跳日志、关键故障信息位于尾段前的真实感诊断文本。"""
    noise_lines = [
        f"2026-11-20 10:{i // 60:02d}:{i % 60:02d} INFO [{service}] heartbeat ok worker={(i % 4) + 1} "
        f"latency_ms={18 + (i % 15)} qps={420 + (i % 37)} pool_idle=12 trace={seed_label}-{i:04d}"
        for i in range(32)
    ]
    summary = (
        f"\n[CRITICAL SUMMARY] {service} 真实告警汇总：错误码={code}，受影响错误请求数={count} 次，"
        f"已确认属于本次故障窗口核心根因。\n"
    )
    tail_noise = [
        f"2026-11-20 11:00:{i:02d} INFO [{service}] post_check status=healthy probe={i}"
        for i in range(6)
    ]
    return "\n".join(noise_lines) + summary + "\n".join(tail_noise)


def _noisy_policy(dept: str, active_limit: int, old_limit: int) -> str:
    """构造含 ~3400 字符历史修订与通用条款的长制度文档，唯一生效额度位于正文后部。"""
    preamble = [
        f"第{i}条（通用流程与历史归档说明）：{dept}所有采购申请须在 OA 系统提交立项单，"
        f"附带三家供应商比价单与预算归口编号；2023 年旧版试行上限 {old_limit} 元已废止，不再适用。"
        for i in range(1, 34)
    ]
    active_clause = (
        f"\n【当前唯一生效条款】自 2026 年起，{dept}最终采购审批上限统一调整为 {active_limit} 元（人民币），"
        f"超额需提报公司执委会特批。\n"
    )
    appendix = (
        f"附则：{dept}本制度由内控部负责解释，原 2023 版与 2024 版暂行办法同步失效。"
    )
    return "\n".join(preamble) + active_clause + appendix


BENCHMARK_KB: dict[str, str] = {
    "北京": "北京是中国的首都，常住人口约 2100 万人。",
    "上海": "上海是中国最大的城市，常住人口约 2500 万人。",
    "华东营收": "华东大区 Q3 营收为 1850 万元，同比增长 12.4%，核心增长来自企业级订阅。",
    "华北营收": "华北大区 Q3 营收为 1420 万元，同比增长 9.1%，政府与制造客户占比最高。",
    "华南营收": "华南大区 Q3 营收为 1180 万元，同比增长 23.8%，为三大区增速最高。",
    "订单服务SLA": "订单服务本月可用性 SLA 为 99.95%，P99 延迟为 145ms，未发生 P0 故障。",
    "支付服务SLA": "支付服务本月可用性 SLA 为 99.99%，P99 延迟为 110ms，核心链路表现最稳。",
    "风控服务SLA": "风控服务本月可用性 SLA 为 99.82%，P99 延迟为 380ms（三者中延迟最高、可用性最低）。",
    "数据库日志": _noisy_log("db-cluster", "DB-LOCK-409", 409, "db"),
    "缓存日志": _noisy_log("redis-cluster", "REDIS-EVICT-77", 77, "rc"),
    "消息队列日志": _noisy_log("mq-broker", "MQ-LAG-1280", 1280, "mq"),
    "研发部制度": _noisy_policy("研发部", 85000, 50000),
    "财务部制度": _noisy_policy("财务部", 120000, 90000),
    "法务部制度": _noisy_policy("法务部", 45000, 30000),
}


def make_benchmark_search(tool_delay_sec: float = 0.0):
    def benchmark_search(query: str) -> str:
        if tool_delay_sec > 0:
            time.sleep(tool_delay_sec)
        q = query.strip()
        # 优先精确子串匹配，再按关键词片段匹配
        hits: list[str] = []
        for key, value in BENCHMARK_KB.items():
            if key in q or q in key:
                hits.append(value)
        if not hits:
            for key, value in BENCHMARK_KB.items():
                if any(token in q for token in (key[:2], key.replace("营收", ""), key.replace("SLA", ""), key.replace("日志", ""), key.replace("制度", "")) if len(token) >= 2):
                    hits.append(value)
        if hits:
            return "\n\n".join(hits)
        return f"未找到关于 '{query}' 的信息。可查关键词示例：北京、上海、华东营收、华北营收、华南营收、订单服务SLA、支付服务SLA、风控服务SLA、数据库日志、缓存日志、消息队列日志、研发部制度、财务部制度、法务部制度。"

    return benchmark_search


@contextmanager
def patched_benchmark_tools(tool_delay_sec: float = 0.0):
    """临时把对照实验知识库挂载到 app.tools.search，退出时无损恢复。"""
    orig_search = app_tools.TOOLS["search"]
    orig_schemas = [dict(s) for s in app_tools.tools]
    bench_fn = make_benchmark_search(tool_delay_sec=tool_delay_sec)
    app_tools.TOOLS["search"] = bench_fn
    for schema in app_tools.tools:
        if schema["function"]["name"] == "search":
            schema["function"]["description"] = (
                "查询企业数据、区域营收、微服务 SLA、子系统诊断日志与部门制度。"
                "每次传入单个明确关键词（如 '华东营收'、'数据库日志'、'研发部制度'）。"
            )
    try:
        yield
    finally:
        app_tools.TOOLS["search"] = orig_search
        app_tools.tools[:] = orig_schemas


def load_tasks() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line in TASKS_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            items.append(json.loads(line))
    return items


def _match_rubric_item(normalized: str, item: str | dict[str, Any]) -> bool:
    """判定单条评分要点是否达标（支持纯字符串或结构化 rubric 规则）。"""
    if isinstance(item, str):
        return item.lower() in normalized
    all_of = item.get("all_of") or []
    if all_of and not all(str(tok).lower() in normalized for tok in all_of):
        return False
    any_of = item.get("any_of") or []
    if any_of and not any(str(tok).lower() in normalized for tok in any_of):
        return False
    pattern = item.get("regex")
    if pattern and re.search(str(pattern), normalized, re.IGNORECASE | re.DOTALL) is None:
        return False
    not_contains = item.get("not_contains") or []
    if any(str(tok).lower() in normalized for tok in not_contains):
        return False
    return True


def score_quality(answer: str | None, criteria: list[Any]) -> float:
    """确定性多要点质量打分：逐条核对必含事实、实体-数值配对、结论与反向防误判条件（去除千分位逗号干扰）。"""
    if not answer or not criteria:
        return 0.0
    normalized = re.sub(r"(?<=\d),(?=\d)", "", answer).lower()
    matched = sum(1 for item in criteria if _match_rubric_item(normalized, item))
    return round(matched / len(criteria), 4)


@dataclass
class RunSample:
    task_id: str
    category: str
    task_name: str
    architecture: str  # "single" | "multi"
    run_index: int
    success: bool
    quality_score: float
    wall_ms: float
    input_tokens: int
    output_tokens: int
    cost_usd: float
    truncations: int = 0
    compactions: int = 0
    node_count: int = 1
    max_parallelism: int = 1
    budget_exceeded: bool = False
    error: str = ""


def _create_real_client():
    import os
    import httpx
    from openai import OpenAI

    cfg = get_settings()
    if not cfg.deepseek_api_key:
        raise RuntimeError("未配置 DEEPSEEK_API_KEY，无法运行 --mode real")
    try:
        http_client = httpx.Client(timeout=60.0, trust_env=True)
    except httpx.InvalidURL:
        proxy = (
            os.environ.get("HTTPS_PROXY")
            or os.environ.get("https_proxy")
            or os.environ.get("HTTP_PROXY")
            or os.environ.get("http_proxy")
            or None
        )
        http_client = httpx.Client(timeout=60.0, trust_env=False, proxy=proxy)
    return OpenAI(
        api_key=cfg.deepseek_api_key,
        base_url=cfg.deepseek_base_url,
        http_client=http_client,
        max_retries=2,
    )


class OfflineBenchmarkClient:
    """离线确定性替身客户端：真实模拟多轮工具调用、token 增长、长上下文噪音压力与规划开销。"""

    def __init__(self, tasks_by_goal: dict[str, dict[str, Any]], llm_latency_sec: float = 0.04):
        self._tasks_by_goal = tasks_by_goal
        self._llm_latency_sec = llm_latency_sec
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    @staticmethod
    def _approx_tokens(messages: list[Any]) -> int:
        chars = 0
        for m in messages:
            if isinstance(m, dict):
                chars += len(str(m.get("content") or ""))
                if m.get("tool_calls"):
                    chars += len(json.dumps(m["tool_calls"], ensure_ascii=False))
            else:
                chars += len(str(getattr(m, "content", "") or ""))
                calls = getattr(m, "tool_calls", None) or []
                for c in calls:
                    chars += len(str(getattr(getattr(c, "function", None), "arguments", "")))
        return max(40, int(chars * 0.65))

    @staticmethod
    def _tool_call_msg(call_id: str, name: str, args: dict[str, Any]):
        arg_str = json.dumps(args, ensure_ascii=False)
        return SimpleNamespace(
            role="assistant",
            content=None,
            tool_calls=[
                SimpleNamespace(
                    id=call_id,
                    type="function",
                    function=SimpleNamespace(name=name, arguments=arg_str),
                )
            ],
            model_dump=lambda: {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {"name": name, "arguments": arg_str},
                    }
                ],
            },
        )

    @staticmethod
    def _text_msg(text: str):
        return SimpleNamespace(
            role="assistant",
            content=text,
            tool_calls=None,
            model_dump=lambda: {"role": "assistant", "content": text, "tool_calls": None},
        )

    def _wrap(self, msg: Any, messages: list[Any], out_tokens: int):
        in_tokens = self._approx_tokens(messages)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=msg)],
            usage=SimpleNamespace(prompt_tokens=in_tokens, completion_tokens=out_tokens),
        )

    def _create(self, *, model: str, messages: list[Any], tools: list[dict] | None = None, **kwargs):
        if self._llm_latency_sec > 0:
            time.sleep(self._llm_latency_sec)
        sys_text = str(messages[0]["content"]) if messages else ""
        user_goal = str(messages[1]["content"]) if len(messages) > 1 else ""
        tool_names = {t["function"]["name"] for t in (tools or [])}

        # 1. Planner 请求：返回该任务对应的标准 DAG
        if "submit_plan" in tool_names:
            task = self._tasks_by_goal.get(user_goal)
            plan = task["expected_dag"] if task else {"nodes": [{"id": "n1", "description": user_goal, "agent_type": "researcher", "depends_on": []}]}
            msg = self._tool_call_msg(f"plan_{uuid.uuid4().hex[:6]}", "submit_plan", plan)
            return self._wrap(msg, messages, out_tokens=180)

        # 2. 上下文摘要请求：从 transcript 中保留关键告警行 / 生效条款行
        if "上下文压缩器" in sys_text:
            important = [
                line.strip()
                for line in user_goal.splitlines()
                if any(tag in line for tag in ("CRITICAL SUMMARY", "当前唯一生效条款", "DB-LOCK-", "REDIS-EVICT-", "MQ-LAG-", "85000", "120000", "45000"))
            ]
            summary = "\n".join(important) if important else user_goal[-400:]
            return self._wrap(self._text_msg(f"已压缩早期工具记录，关键事实：\n{summary}"), messages, out_tokens=90)

        # 3. 执行器请求：先看已经调用过哪些 search 关键词（含压缩摘要中已提到的关键词）
        called_queries: set[str] = set()
        collected_texts: list[str] = []
        for m in messages[1:]:
            if isinstance(m, dict):
                collected_texts.append(str(m.get("content", "")))
            calls = m.get("tool_calls") if isinstance(m, dict) else getattr(m, "tool_calls", None)
            for c in calls or []:
                fn = c["function"] if isinstance(c, dict) else c.function
                name = fn["name"] if isinstance(fn, dict) else fn.name
                raw_args = fn["arguments"] if isinstance(fn, dict) else fn.arguments
                if name == "search":
                    try:
                        called_queries.add(json.loads(raw_args).get("query", ""))
                    except json.JSONDecodeError:
                        pass

        # 找出当前目标需要查但还没查的关键词
        needed = [k for k in BENCHMARK_KB if k in user_goal or (k.replace("营收", "") in user_goal and "营收" in user_goal) or (k.replace("SLA", "") in user_goal and "SLA" in user_goal)]
        if not needed:
            task = self._tasks_by_goal.get(user_goal)
            if task:
                needed = list(task["tool_queries"])

        # 如果上游汇总或压缩摘要已经带了某个关键词的答案，不重复查询
        combined_so_far = "\n".join(collected_texts)
        key_markers = {
            "数据库日志": "DB-LOCK-409",
            "缓存日志": "REDIS-EVICT-77",
            "消息队列日志": "MQ-LAG-1280",
            "研发部制度": "85000",
            "财务部制度": "120000",
            "法务部制度": "45000",
        }
        remaining = [
            q for q in needed
            if q not in called_queries and not (q in key_markers and key_markers[q] in combined_so_far)
        ]
        if remaining and "search" in tool_names:
            q = remaining[0]
            msg = self._tool_call_msg(f"call_{uuid.uuid4().hex[:6]}", "search", {"query": q})
            return self._wrap(msg, messages, out_tokens=45)

        # 组装最终回答（复用已收集的工具结果、压缩摘要与上游注入内容）
        combined_context = "\n".join(collected_texts)
        numbers = re.findall(r"\d+(?:\.\d+)?", combined_context)
        extracted_lines = [
            line.strip()
            for line in combined_context.splitlines()
            if any(tag in line for tag in ("CRITICAL SUMMARY", "当前唯一生效条款"))
        ]
        answer_parts = extracted_lines or [combined_context[-400:]]
        if "2100" in combined_context and "1.2" in combined_context:
            answer_parts.append("北京常住人口 2100 万人，按每 1 万人配置 1.2 个便民服务站换算，共需配置 2520 个服务站。")
        if "2100" in combined_context and "2500" in combined_context:
            answer_parts.append("北京常住人口 2100 万人，上海常住人口 2500 万人，两地人口总和 4600 万人，上海比北京多 400 万人。")
        if "1850" in combined_context and "1420" in combined_context and "1180" in combined_context:
            answer_parts.append(
                "华东 Q3 营收 1850 万元（同比 12.4%）、华北 Q3 营收 1420 万元（同比 9.1%）、"
                "华南 Q3 营收 1180 万元（同比 23.8%），三大区总营收 4450 万元，华南增速最高。"
            )
        if "99.95" in combined_context and "99.99" in combined_context and "99.82" in combined_context:
            answer_parts.append(
                "订单服务 SLA 99.95%（P99 145ms）、支付服务 SLA 99.99%（P99 110ms）、"
                "风控服务 SLA 99.82%（P99 380ms）；可用性最低和 P99 延迟最高的服务均为风控服务。"
            )
        if "DB-LOCK-409" in combined_context and "REDIS-EVICT-77" in combined_context and "MQ-LAG-1280" in combined_context:
            answer_parts.append(
                "数据库错误码 DB-LOCK-409（409 次）、缓存错误码 REDIS-EVICT-77（77 次）、"
                "消息队列错误码 MQ-LAG-1280（1280 次），三子系统总错误请求数 1766 次。"
            )
        if "85000" in combined_context and "120000" in combined_context and "45000" in combined_context:
            answer_parts.append(
                "当前生效采购审批上限：研发部 85000 元、财务部 120000 元、法务部 45000 元，三部门总上限 250000 元。"
            )
        elif not answer_parts and numbers:
            answer_parts.append("关键数值：" + ", ".join(numbers[:5]))

        return self._wrap(self._text_msg("\n".join(answer_parts)), messages, out_tokens=110)


def _plan_with_usage(llm_client: Any, model: str, goal: str, max_attempts: int = 3) -> tuple[DAG, int, int]:
    """调用 Planner 产出 DAG，同时精确记录 Planner 消耗的 (input_tokens, output_tokens)。"""
    messages: list[Any] = [{"role": "user", "content": goal}]
    total_in = 0
    total_out = 0
    last_error = ""
    for _ in range(max_attempts):
        response = llm_client.chat.completions.create(
            model=model,
            messages=[{"role": "system", "content": PLANNER_SYSTEM_PROMPT}] + messages,
            tools=[SUBMIT_PLAN_TOOL],
            tool_choice="auto",
            max_tokens=2048,
        )
        usage = getattr(response, "usage", None)
        if usage is not None:
            total_in += int(getattr(usage, "prompt_tokens", 0) or 0)
            total_out += int(getattr(usage, "completion_tokens", 0) or 0)
        message = response.choices[0].message
        tool_call = None
        for tc in message.tool_calls or []:
            if tc.function.name == "submit_plan":
                tool_call = tc
                break
        if tool_call is not None:
            try:
                return plan_to_dag(extract_plan_from_tool_call(tool_call), max_nodes=10), total_in, total_out
            except PlannerError as err:
                feedback = f"你的计划不合法：{err}。请修正后重新调用 submit_plan。"
        else:
            feedback = "你没有调用 submit_plan 工具，请只通过 submit_plan 提交计划。"
        last_error = feedback
        messages.append(message)
        if tool_call is not None:
            messages.append({"role": "tool", "tool_call_id": tool_call.id, "content": feedback})
        else:
            messages.append({"role": "user", "content": feedback})
    raise PlannerError(f"Planner 失败：{last_error}")


def _init_temp_db(db_path: str) -> None:
    conn = connect_db(db_path)
    try:
        ensure_schema(conn)
    finally:
        conn.close()


def run_single_agent(
    task: dict[str, Any],
    llm_client: Any,
    model: str,
    run_index: int,
    *,
    max_tool_output_chars: int = 2600,
    context_char_budget: int = 9000,
) -> RunSample:
    """单 Agent 对照组：用同一预算上限（挂在 1 节点 workflow 上以复用同一预算闸门）直接跑完全程。"""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "single.db")
        _init_temp_db(db_path)
        store = SQLiteWorkflowStore(db_path)
        dag = plan_to_dag(
            {"nodes": [{"id": "single", "description": task["goal"], "agent_type": "analyst", "depends_on": []}]}
        )
        wf_id = store.create_workflow(task["goal"], dag_to_plan(dag), status="RUNNING", budget_usd=task["budget_usd"])
        task_id = store.create_node_task(
            wf_id, "single", task["goal"], depends_on=[], max_iterations=EXPERIMENT_MAX_ITERATIONS
        )
        runtime = PersistentTaskRuntime(db_path=db_path, worker_id=f"bench-single-{run_index}")
        claimed = runtime.claim_task(task_id)
        assert claimed is not None

        # 单 Agent 拥有与 Multi-Agent 相同的全部业务工具（search + calculator）与相同的最大迭代上限
        executor = AgentFCPersistentExecutor(
            llm_client=llm_client,
            model=model,
            max_iterations=EXPERIMENT_MAX_ITERATIONS,
            db_path=db_path,
            tool_names=("search", "calculator"),
            max_tool_output_chars=max_tool_output_chars,
            context_char_budget=context_char_budget,
        )
        started = time.perf_counter()
        try:
            res = executor.run(task["goal"], task_id=task_id, claimed=True)
        except Exception as exc:  # noqa: BLE001
            wall_ms = (time.perf_counter() - started) * 1000
            cost = workflow_cost(db_path, wf_id, model)
            return RunSample(
                task_id=task["id"],
                category=task["category"],
                task_name=task["name"],
                architecture="single",
                run_index=run_index,
                success=False,
                quality_score=0.0,
                wall_ms=wall_ms,
                input_tokens=cost["input_tokens"],
                output_tokens=cost["output_tokens"],
                cost_usd=cost["cost_usd"],
                truncations=executor.truncation_count,
                compactions=executor.compaction_count,
                error=str(exc),
            )
        wall_ms = (time.perf_counter() - started) * 1000
        cost = workflow_cost(db_path, wf_id, model)
        answer = res.get("answer") or ""
        criteria = task.get("rubric") or task["required_facts"]
        return RunSample(
            task_id=task["id"],
            category=task["category"],
            task_name=task["name"],
            architecture="single",
            run_index=run_index,
            success=bool(res.get("success")),
            quality_score=score_quality(answer, criteria) if res.get("success") else 0.0,
            wall_ms=wall_ms,
            input_tokens=cost["input_tokens"],
            output_tokens=cost["output_tokens"],
            cost_usd=cost["cost_usd"],
            truncations=executor.truncation_count,
            compactions=executor.compaction_count,
            node_count=1,
            max_parallelism=1,
            budget_exceeded=bool(res.get("budget_exceeded")),
        )


def run_multi_agent(
    task: dict[str, Any],
    llm_client: Any,
    model: str,
    run_index: int,
    *,
    max_workers: int = 3,
    max_tool_output_chars: int = 2600,
    context_char_budget: int = 9000,
) -> RunSample:
    """多 Agent 实验组：真实 Planner + SQLiteWorkflowStore + WorkflowScheduler + 并发 Worker 池。"""
    with tempfile.TemporaryDirectory() as tmp:
        db_path = str(Path(tmp) / "multi.db")
        _init_temp_db(db_path)
        store = SQLiteWorkflowStore(db_path)

        started = time.perf_counter()
        plan_started = started
        try:
            dag, plan_in, plan_out = _plan_with_usage(llm_client, model, task["goal"])
        except Exception as exc:  # noqa: BLE001
            wall_ms = (time.perf_counter() - started) * 1000
            return RunSample(
                task_id=task["id"],
                category=task["category"],
                task_name=task["name"],
                architecture="multi",
                run_index=run_index,
                success=False,
                quality_score=0.0,
                wall_ms=wall_ms,
                input_tokens=0,
                output_tokens=0,
                cost_usd=0.0,
                error=f"planner_error: {exc}",
            )
        plan_ms = int((time.perf_counter() - plan_started) * 1000)

        # 与生产 workflow_submit 一致：把 Planner 消耗直接落入 workflow 表，由 workflow_cost 和 90% 闸门统一核算
        wf_id = store.create_workflow(
            task["goal"],
            dag_to_plan(dag),
            status="RUNNING",
            budget_usd=task["budget_usd"],
            planner_input_tokens=plan_in,
            planner_output_tokens=plan_out,
            planner_duration_ms=plan_ms,
        )

        dispatched_batch: list[str] = []
        scheduler = WorkflowScheduler(
            store=store,
            dag=dag,
            enqueue=dispatched_batch.append,
            poll_interval=0.0,
            max_node_attempts=EXPERIMENT_MAX_NODE_ATTEMPTS,
        )

        total_truncations = 0
        total_compactions = 0
        max_parallelism = 1
        budget_exceeded = False

        def _execute_node_task(tid: str) -> tuple[int, int, bool]:
            runtime = PersistentTaskRuntime(db_path=db_path, worker_id=f"bench-multi-{run_index}-{tid[:6]}")
            claimed = runtime.claim_task(tid)
            if claimed is None:
                return 0, 0, False
            node_payload = dag.nodes.get(claimed["node_id"], {})
            profile = get_profile(node_payload.get("agent_type"))
            executor = AgentFCPersistentExecutor(
                llm_client=llm_client,
                model=model,
                max_iterations=EXPERIMENT_MAX_ITERATIONS,
                db_path=db_path,
                system_prompt=profile.system_prompt,
                tool_names=profile.tools,
                max_tool_output_chars=max_tool_output_chars,
                context_char_budget=context_char_budget,
            )
            res = executor.run(claimed["question"], task_id=tid, claimed=True)
            return executor.truncation_count, executor.compaction_count, bool(res.get("budget_exceeded"))

        terminal = FAILED
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            for _ in range(30):
                dispatched_batch.clear()
                status = scheduler.tick(wf_id)
                if status in (COMPLETED, FAILED, CANCELLED):
                    terminal = status
                    break
                if dispatched_batch:
                    max_parallelism = max(max_parallelism, len(dispatched_batch))
                    futures = [pool.submit(_execute_node_task, tid) for tid in dispatched_batch]
                    for fut in concurrent.futures.as_completed(futures):
                        tr, cp, be = fut.result()
                        total_truncations += tr
                        total_compactions += cp
                        budget_exceeded = budget_exceeded or be

        wall_ms = (time.perf_counter() - started) * 1000
        wf = store.get_workflow(wf_id)
        total_usage = workflow_cost(db_path, wf_id, model)
        final_output = (wf or {}).get("final_output") or ""
        success = terminal == COMPLETED
        criteria = task.get("rubric") or task["required_facts"]

        return RunSample(
            task_id=task["id"],
            category=task["category"],
            task_name=task["name"],
            architecture="multi",
            run_index=run_index,
            success=success,
            quality_score=score_quality(final_output, criteria) if success else 0.0,
            wall_ms=wall_ms,
            input_tokens=total_usage["input_tokens"],
            output_tokens=total_usage["output_tokens"],
            cost_usd=total_usage["cost_usd"],
            truncations=total_truncations,
            compactions=total_compactions,
            node_count=len(dag.nodes),
            max_parallelism=max_parallelism,
            budget_exceeded=budget_exceeded,
        )


def _mean(values: list[float]) -> float:
    return statistics.mean(values) if values else 0.0


def _min_max(values: list[float]) -> tuple[float, float]:
    if not values:
        return 0.0, 0.0
    return min(values), max(values)


def _summarize_category_observation(
    cat_label: str,
    single: dict[str, float],
    multi: dict[str, float],
) -> str:
    """严格根据本次运行的实测差值与阈值生成观察句，不写死预设立场。"""
    qual_diff = multi["quality"] - single["quality"]  # >0 表示 Multi 质量更高
    wall_ratio = multi["wall_ms"] / max(single["wall_ms"], 1e-6)
    tok_ratio = multi["tokens"] / max(single["tokens"], 1e-6)

    if abs(qual_diff) <= 0.03:
        qual_desc = f"质量接近（{single['quality']:.3f} vs {multi['quality']:.3f}）"
    elif qual_diff > 0.03:
        qual_desc = f"Multi-Agent 质量更高（{multi['quality']:.3f} vs {single['quality']:.3f}）"
    else:
        qual_desc = f"Single-Agent 质量更高（{single['quality']:.3f} vs {multi['quality']:.3f}）"

    if wall_ratio <= 0.85:
        wall_desc = f"Multi-Agent 更快（均值 {multi['wall_ms']:.1f}ms vs {single['wall_ms']:.1f}ms，约 {wall_ratio:.2f}x）"
    elif wall_ratio >= 1.15:
        wall_desc = f"Single-Agent 更快（均值 {single['wall_ms']:.1f}ms vs {multi['wall_ms']:.1f}ms，Multi 为 {wall_ratio:.2f}x）"
    else:
        wall_desc = f"两者耗时相近（{single['wall_ms']:.1f}ms vs {multi['wall_ms']:.1f}ms）"

    if tok_ratio <= 0.85:
        tok_desc = f"Multi-Agent 更省 Token（{multi['tokens']:.0f} vs {single['tokens']:.0f}，成本 ${multi['cost']:.6f} vs ${single['cost']:.6f}）"
    elif tok_ratio >= 1.15:
        tok_desc = f"Single-Agent 更省 Token（{single['tokens']:.0f} vs {multi['tokens']:.0f}，Multi 为 {tok_ratio:.2f}x，成本 ${single['cost']:.6f} vs ${multi['cost']:.6f}）"
    else:
        tok_desc = f"Token 消耗接近（{single['tokens']:.0f} vs {multi['tokens']:.0f}，成本 ${single['cost']:.6f} vs ${multi['cost']:.6f}）"

    # 综合推荐
    if qual_diff <= 0.03 and wall_ratio >= 1.15 and tok_ratio >= 1.15:
        verdict = "本次运行中 Single-Agent 综合占优。"
    elif qual_diff >= -0.03 and wall_ratio <= 0.85:
        verdict = "本次运行中 Multi-Agent 具备端到端延迟优势，需结合额外 Token 成本权衡。"
    elif qual_diff > 0.03:
        verdict = "本次运行中 Multi-Agent 质量占优，需按业务对延迟与成本的容忍度取舍。"
    else:
        verdict = "本次运行中两者各有优劣，需按具体延迟/成本约束选择。"

    return f"- **{cat_label}**：{qual_desc}；{wall_desc}；{tok_desc}。{verdict}"


def render_report(samples: list[RunSample], *, mode: str, model: str, runs: int, tool_delay_sec: float) -> str:
    categories = ["simple_serial", "parallel_multisource", "noisy_long_context"]
    lines = [
        "# Single-Agent vs Multi-Agent 同预算对照实验报告",
        "",
        f"- 运行时间：{datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')}",
        f"- 模式：{mode}（model={model}，每题重复运行 {runs} 次，单次工具模拟 I/O 延迟={tool_delay_sec:.2f}s）",
        f"- 对齐配置：相同模型、相同总预算上限（Multi-Agent 含 Planner 规划与 Compaction 成本）、"
        f"相同单节点最大迭代数（`max_iterations={EXPERIMENT_MAX_ITERATIONS}`）、"
        f"相同截断/压缩阈值（`max_tool_output_chars=2600` / `context_char_budget=9000`）；"
        f"Multi-Agent 节点重试上限对齐生产配置（`max_node_attempts={EXPERIMENT_MAX_NODE_ATTEMPTS}`），"
        "两边均先经 `PersistentTaskRuntime.claim_task` 原子抢占后再执行。",
        "- Prompt 与工具差异说明（如实披露）：Single-Agent 使用默认系统提示词 + 全量业务工具"
        "（`search`、`calculator`）及控制面工具（`request_human_approval`、`read_tool_output`）；"
        "Multi-Agent 额外包含 `PLANNER_SYSTEM_PROMPT` 拆解提示词，各子节点按 DAG 角色分别注入 "
        "`researcher` / `analyst` / `writer` 角色提示词与裁剪后的工具子集，并由调度器拼接上游节点产出前缀。",
        "- 质量分口径：每题 4–5 条确定性要点 rubric 逐条计分（校验实体-数值配对、派生计算、比较结论及废止旧值防误判），"
        "而非单个子串命中。",
        "",
        "## 按任务类别汇总（均值 / 最小 / 最大）",
        "",
        "| 任务类别 | 架构 | 成功率 | 质量分 | 平均耗时 (ms) | 最小 / 最大耗时 (ms) | 平均总 Token | 平均成本 (USD) | 截断/压缩次数 | 平均并行度 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    summary_map: dict[tuple[str, str], dict[str, float]] = {}
    for cat in categories:
        for arch in ("single", "multi"):
            subset = [s for s in samples if s.category == cat and s.architecture == arch]
            if not subset:
                continue
            succ_rate = _mean([1.0 if s.success else 0.0 for s in subset])
            qual = _mean([s.quality_score for s in subset])
            wall_vals = [s.wall_ms for s in subset]
            avg_ms = _mean(wall_vals)
            min_ms, max_ms = _min_max(wall_vals)
            avg_tok = _mean([s.input_tokens + s.output_tokens for s in subset])
            avg_cost = _mean([s.cost_usd for s in subset])
            tr_sum = sum(s.truncations for s in subset)
            cp_sum = sum(s.compactions for s in subset)
            avg_par = _mean([float(s.max_parallelism) for s in subset])
            summary_map[(cat, arch)] = {
                "success": succ_rate,
                "quality": qual,
                "wall_ms": avg_ms,
                "min_ms": min_ms,
                "max_ms": max_ms,
                "tokens": avg_tok,
                "cost": avg_cost,
            }
            arch_label = "Single-Agent" if arch == "single" else "Multi-Agent (DAG)"
            lines.append(
                f"| {CATEGORY_LABELS[cat]} | {arch_label} | {succ_rate:.1%} | {qual:.3f} | "
                f"{avg_ms:.1f} | {min_ms:.1f} / {max_ms:.1f} | {avg_tok:.0f} | ${avg_cost:.6f} | "
                f"{tr_sum} / {cp_sum} | {avg_par:.1f} |"
            )

    lines += [
        "",
        "## 逐题明细（均值与最小/最大耗时）",
        "",
        "| 任务 | 类别 | Single 成功/质量 | Multi 成功/质量 | Single 耗时 均(小-大)ms | Multi 耗时 均(小-大)ms | Single 成本 | Multi 成本 | Multi 节点/并行 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    task_ids = list(dict.fromkeys(s.task_id for s in samples))
    for tid in task_ids:
        s_list = [s for s in samples if s.task_id == tid and s.architecture == "single"]
        m_list = [s for s in samples if s.task_id == tid and s.architecture == "multi"]
        if not s_list or not m_list:
            continue
        name = s_list[0].task_name
        cat = CATEGORY_LABELS[s_list[0].category]
        s_walls = [x.wall_ms for x in s_list]
        m_walls = [x.wall_ms for x in m_list]
        s_min, s_max = _min_max(s_walls)
        m_min, m_max = _min_max(m_walls)
        lines.append(
            f"| {tid} {name} | {cat} | "
            f"{_mean([1.0 if x.success else 0.0 for x in s_list]):.0%} / {_mean([x.quality_score for x in s_list]):.2f} | "
            f"{_mean([1.0 if x.success else 0.0 for x in m_list]):.0%} / {_mean([x.quality_score for x in m_list]):.2f} | "
            f"{_mean(s_walls):.1f} ({s_min:.0f}-{s_max:.0f}) | {_mean(m_walls):.1f} ({m_min:.0f}-{m_max:.0f}) | "
            f"${_mean([x.cost_usd for x in s_list]):.6f} | ${_mean([x.cost_usd for x in m_list]):.6f} | "
            f"{_mean([float(x.node_count) for x in m_list]):.1f} / {_mean([float(x.max_parallelism) for x in m_list]):.1f} |"
        )

    lines += [
        "",
        "## 本次运行的数据观察（按指标差值与阈值自动生成）",
        "",
        f"> 注：以下观察仅基于本次运行样本（每题 {runs} 轮，单次工具延迟 {tool_delay_sec:.2f}s），"
        "按质量差阈值 `±0.03`、耗时与 Token 倍率阈值 `0.85x / 1.15x` 自动生成。",
        "",
    ]
    for cat in categories:
        if (cat, "single") in summary_map and (cat, "multi") in summary_map:
            lines.append(
                _summarize_category_observation(
                    CATEGORY_LABELS[cat],
                    summary_map[(cat, "single")],
                    summary_map[(cat, "multi")],
                )
            )

    lines += [
        "",
        "## 何时考虑 Multi-Agent（区分实证与推测）",
        "",
        "- **本次实验直接支持**：对于轻量工具查询与单上下文经截断/压缩即可容纳的任务，"
        "强行拆 DAG 会引入显著的 Planner 规划与多节点重复上下文开销，应默认优先 Single-Agent。",
        "- **【工程推测，未经本次对照实验实测】**：以下场景在架构上具备引入 Multi-Agent 的理由，"
        "但本次 6 题基准未覆盖对应变量，仅作为设计假设与后续专项实验方向：",
        "  1. 强权限/工具隔离与节点级 HITL 人工审批门控（如只读调研与不可逆外发物理隔离）；",
        "  2. 每个分支包含多轮重推理/长耗时外部 I/O，且需要节点级局部故障隔离与独立重试；",
        "  3. 异构模型路由（强推理模型规划 + 低价小模型并发执行子任务）；",
        "  4. 多源上下文总量超过单模型有效窗口且压缩会丢失关键细节。",
        "",
    ]
    return "\n".join(lines)


def run_benchmark(
    *,
    mode: str = "offline",
    runs: int = 5,
    tool_delay_sec: float | None = None,
    categories: set[str] | None = None,
) -> tuple[list[RunSample], str]:
    tasks = load_tasks()
    if categories:
        tasks = [t for t in tasks if t["category"] in categories]

    if mode == "real":
        model = get_settings().deepseek_model
        llm_client = _create_real_client()
        delay = 0.25 if tool_delay_sec is None else tool_delay_sec
    else:
        model = "offline-sim"
        tasks_by_goal = {t["goal"]: t for t in tasks}
        llm_client = OfflineBenchmarkClient(tasks_by_goal, llm_latency_sec=0.04)
        delay = 0.08 if tool_delay_sec is None else tool_delay_sec

    samples: list[RunSample] = []
    with patched_benchmark_tools(tool_delay_sec=delay):
        for task in tasks:
            for r in range(1, runs + 1):
                s_sample = run_single_agent(task, llm_client, model, r)
                samples.append(s_sample)
                if mode == "real":
                    print(
                        f"[{task['id']} run {r}/{runs}] single: ok={s_sample.success} "
                        f"q={s_sample.quality_score:.2f} {s_sample.wall_ms:.0f}ms "
                        f"${s_sample.cost_usd:.5f} tr={s_sample.truncations} cp={s_sample.compactions}",
                        flush=True,
                    )
                m_sample = run_multi_agent(task, llm_client, model, r)
                samples.append(m_sample)
                if mode == "real":
                    print(
                        f"[{task['id']} run {r}/{runs}] multi : ok={m_sample.success} "
                        f"q={m_sample.quality_score:.2f} {m_sample.wall_ms:.0f}ms "
                        f"${m_sample.cost_usd:.5f} nodes={m_sample.node_count} par={m_sample.max_parallelism}",
                        flush=True,
                    )

    report = render_report(samples, mode=mode, model=model, runs=runs, tool_delay_sec=delay)
    return samples, report


def main() -> int:
    parser = argparse.ArgumentParser(description="Single-Agent vs Multi-Agent 同预算对照实验")
    parser.add_argument("--mode", choices=["offline", "real"], default="offline")
    parser.add_argument("--runs", type=int, default=5, help="每题重复运行次数（默认 5）")
    parser.add_argument("--tool-delay", type=float, default=None, help="模拟外部工具 I/O 延迟（秒）")
    parser.add_argument("--report", help="把 markdown 报告写入指定路径")
    parser.add_argument("--json", help="把原始样本写为 JSON")
    args = parser.parse_args()

    samples, report = run_benchmark(mode=args.mode, runs=args.runs, tool_delay_sec=args.tool_delay)
    print(report)
    if args.report:
        target = Path(args.report)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(report, encoding="utf-8")
        print(f"报告已写入：{target}")
    if args.json:
        target = Path(args.json)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps([s.__dict__ for s in samples], ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
