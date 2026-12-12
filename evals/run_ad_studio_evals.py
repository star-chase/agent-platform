#!/usr/bin/env python3
"""ad_studio 垂直广告投放与创意合规 Harness 领域评测系统（Phase 4）。

支持双轨运行：
- `--mode replay`（默认，零花钱 CI 离线回归）：
  端到端工作流场景从 `evals/cassettes/<scenario_id>.json` 回放 LLM 与外部联网工具，
  而广告法合规引擎、品牌记忆隔离、预算模型、Critic–Revise 调度器、引擎强制 HITL 审批门、
  多模型计费与 trace 全程 100% 真实运行；
- `--mode live`（可选加 `--record` 固化真实轨迹磁带）：
  端到端工作流场景调用真实 DeepSeek LLM（及 DeepSeek Search API），生成真实成本/延迟/KV-Cache
  命中率与合规指标报告。

用法：
    python -m evals.run_ad_studio_evals --mode replay --check
    python -m evals.run_ad_studio_evals --mode live --record --report evals/ad-studio-report.md
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agent_fc_persistent import AgentFCPersistentExecutor  # noqa: E402
from app.approval_submit import decide_and_enqueue  # noqa: E402
from app.approvals import create_approval_request, decide_approval, list_pending_approvals  # noqa: E402
from app.artifacts import ArtifactStore  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.cost import estimate_cost, workflow_cost  # noqa: E402
from app.db import connect, ensure_schema  # noqa: E402
from app.domains import DEFAULT_DOMAIN_REGISTRY  # noqa: E402,F401
from app.domains.ad_studio import (  # noqa: E402
    ad_search_competitor_intel,
    check_ad_copy_compliance,
)
from app.llm import (  # noqa: E402
    CassetteMode,
    CassetteStore,
    LLMGateway,
    ModelRoute,
    ModelRouter,
    ProtocolType,
)
from app.memory import MemoryStore, consolidate_completed_workflow  # noqa: E402
from app.orchestrator import WorkflowOrchestrator  # noqa: E402
from app.planner import PlannerAgent, plan_to_dag  # noqa: E402
from app.tools import DEFAULT_TOOL_REGISTRY  # noqa: E402
from app.trace import build_trace  # noqa: E402
from app.workflow_runner import CANCELLED, COMPLETED, FAILED, WorkflowScheduler  # noqa: E402
from app.workflow_store import SQLiteWorkflowStore  # noqa: E402
from app.workflow_submit import create_workflow_from_goal  # noqa: E402
from app.worker_runtime import PersistentTaskRuntime  # noqa: E402
from tests.test_parallel_tool_calls import FakeClient, FakeMessage, FakeToolCall  # noqa: E402

SCENARIOS_PATH = Path(__file__).with_name("ad_studio_scenarios.jsonl")
CASSETTES_DIR = Path(__file__).with_name("cassettes")


class _MemoryRedis:
    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []

    def publish(self, channel: str, payload: Any) -> None:
        self.events.append((channel, payload))

    def rpush(self, key: str, value: Any) -> None:
        self.events.append((key, value))


@dataclass
class AdEvalResult:
    scenario_id: str
    category: str
    name: str
    passed: bool
    expected: dict[str, Any]
    observed: dict[str, Any]
    metrics: dict[str, Any]
    mode: str = "replay"
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.scenario_id,
            "category": self.category,
            "name": self.name,
            "passed": self.passed,
            "mode": self.mode,
            "expected": self.expected,
            "observed": self.observed,
            "metrics": self.metrics,
            "note": self.note,
        }


def _make_db(tmp: Path, name: str) -> str:
    db_path = str(tmp / f"{name}.db")
    conn = connect(db_path)
    ensure_schema(conn)
    conn.close()
    return db_path


def load_ad_scenarios(
    path: Path = SCENARIOS_PATH,
    category: str | None = None,
    scenario_id: str | None = None,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        item = json.loads(line)
        if category and item.get("category") != category:
            continue
        if scenario_id and item.get("id") != scenario_id:
            continue
        items.append(item)
    return items


# ---------------------------------------------------------------------------
# 各类确定性场景执行器
# ---------------------------------------------------------------------------

def _run_compliance_check(scenario: dict[str, Any], tmp: Path) -> AdEvalResult:
    db_path = _make_db(tmp, scenario["id"])
    mem_store = MemoryStore(db_path)
    brand_id = scenario.get("brand_id")
    for seed in scenario.get("seed_brand_memories") or []:
        mem_store.put_brand_memory(brand_id, seed["category"], seed["key"], seed["value"])

    report = check_ad_copy_compliance(
        scenario["content"],
        brand_id=brand_id,
        channels=scenario.get("channels"),
        db_path=db_path,
    )
    rules_hit = sorted({v["rule"] for v in report["violations"]})
    expect = scenario["expect"]
    required_rules = list(expect.get("required_rules") or [])
    passed = report["passed"] == expect["passed"] and all(r in rules_hit for r in required_rules)
    if "recommended_verdict" in expect:
        passed = passed and report["recommended_verdict"] == expect["recommended_verdict"]

    return AdEvalResult(
        scenario_id=scenario["id"],
        category=scenario["category"],
        name=scenario["name"],
        passed=passed,
        expected=expect,
        observed={"passed": report["passed"], "recommended_verdict": report["recommended_verdict"], "rules_hit": rules_hit},
        metrics={"violations_count": len(report["violations"]), "score": report["score"]},
    )


def _run_memory_isolation(scenario: dict[str, Any], tmp: Path) -> AdEvalResult:
    db_path = _make_db(tmp, scenario["id"])
    store = MemoryStore(db_path)
    ba, bb = scenario["brand_a"], scenario["brand_b"]
    store.put_brand_memory(ba, "claim_evidence", "CERT-A-100", {"report_id": "CERT-A-100"})
    store.put_brand_memory(ba, "forbidden_phrase", "taboo_a", {"phrase": "秘方"})
    store.put_brand_memory(bb, "tone", "voice", "年轻潮酷")

    snap_a = store.build_brand_snapshot(ba)
    snap_b = store.build_brand_snapshot(bb)
    zero_leak = ("年轻潮酷" not in snap_a) and ("CERT-A-100" not in snap_b) and ("秘方" not in snap_b)
    chk_a = check_ad_copy_compliance("祖传秘方精华", brand_id=ba, db_path=db_path)
    chk_b = check_ad_copy_compliance("祖传秘方精华", brand_id=bb, db_path=db_path)

    observed = {
        "zero_cross_brand_leak": zero_leak,
        "brand_a_blocked": not chk_a["passed"],
        "brand_b_unblocked": chk_b["passed"],
    }
    return AdEvalResult(
        scenario_id=scenario["id"],
        category=scenario["category"],
        name=scenario["name"],
        passed=observed == scenario["expect"],
        expected=scenario["expect"],
        observed=observed,
        metrics={"zero_cross_brand_leak": int(zero_leak)},
    )


def _run_memory_write_gate(scenario: dict[str, Any], tmp: Path) -> AdEvalResult:
    db_path = _make_db(tmp, scenario["id"])
    brand_id = scenario["brand_id"]
    wf_store = SQLiteWorkflowStore(db_path)
    wf_id = wf_store.create_workflow(
        "投放测试",
        {"nodes": []},
        status="RUNNING",
        domain="ad_studio",
        metadata={"brand_id": brand_id, "channels": ["xiaohongshu"]},
    )
    task_id = wf_store.create_node_task(wf_id, "creative_director", "写文案", [], status="WAITING_APPROVAL")
    approval_id = create_approval_request(db_path, task_id, wf_id, "creative_director", "审核")

    decide_and_enqueue(
        approval_id,
        approved=False,
        comment="不要用“抗老”，统一改为舒缓维稳",
        decided_by="legal",
        db_path=db_path,
        enqueue=lambda _tid: None,
    )
    mem_store = MemoryStore(db_path)
    candidates = mem_store.list_brand_memories(brand_id, category="forbidden_phrase", status="CANDIDATE")
    cand_created = len(candidates) == 1 and candidates[0]["value"]["phrase"] == "抗老"

    before = check_ad_copy_compliance("温和抗老精华", brand_id=brand_id, db_path=db_path)
    if candidates:
        mem_store.promote_memory("brand", candidates[0]["id"])
    after = check_ad_copy_compliance("温和抗老精华", brand_id=brand_id, db_path=db_path)
    failed_res = consolidate_completed_workflow(db_path, wf_id)

    observed = {
        "candidate_created": cand_created,
        "inactive_before_promote": before["passed"],
        "active_after_promote": not after["passed"],
        "failed_wf_blocked": failed_res["recorded"] is False,
    }
    return AdEvalResult(
        scenario_id=scenario["id"],
        category=scenario["category"],
        name=scenario["name"],
        passed=observed == scenario["expect"],
        expected=scenario["expect"],
        observed=observed,
        metrics={"write_gate_passed": int(observed == scenario["expect"])},
    )


def _run_memory_ttl_cache(scenario: dict[str, Any], tmp: Path) -> AdEvalResult:
    db_path = _make_db(tmp, scenario["id"])
    brand_id = scenario["brand_id"]
    calls: list[str] = []

    def fake_search(query: str, count: int = 5, need_content: bool = False) -> str:
        calls.append(query)
        return f"结果:{query}"

    ad_search_competitor_intel("精华竞品", brand_id=brand_id, db_path=db_path, search_fn=fake_search)
    out2 = ad_search_competitor_intel("精华竞品", brand_id=brand_id, db_path=db_path, search_fn=fake_search)
    out3 = ad_search_competitor_intel("精华竞品", brand_id="other_brand", db_path=db_path, search_fn=fake_search)
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE episodic_memories SET expires_at = '2020-01-01 00:00:00.000' WHERE brand_id = ?",
            (brand_id,),
        )
        conn.commit()
    finally:
        conn.close()
    out4 = ad_search_competitor_intel("精华竞品", brand_id=brand_id, db_path=db_path, search_fn=fake_search)

    observed = {
        "second_call_cache_hit": "命中 L4 竞品情报缓存" in out2,
        "cross_brand_isolated": "命中 L4" not in out3,
        "expired_refetched": "命中 L4" not in out4,
        "external_calls": len(calls),
    }
    return AdEvalResult(
        scenario_id=scenario["id"],
        category=scenario["category"],
        name=scenario["name"],
        passed=observed == scenario["expect"],
        expected=scenario["expect"],
        observed=observed,
        metrics={"external_calls": len(calls)},
    )


def _run_critic_loop(scenario: dict[str, Any], tmp: Path) -> AdEvalResult:
    db_path = _make_db(tmp, scenario["id"])
    store = SQLiteWorkflowStore(db_path)
    plan = {
        "nodes": [
            {"id": "draft", "description": "撰写文案", "agent_type": "creative_director", "depends_on": [], "use_blackboard": True, "output_artifact_type": "creative_pack"},
            {
                "id": "audit",
                "description": "广告法审校",
                "agent_type": "ad_compliance_auditor",
                "depends_on": ["draft"],
                "use_blackboard": True,
                "output_artifact_type": "compliance_report",
                "revise_target": "draft",
                "max_revisions": scenario["max_revisions"],
                "on_max_revisions": scenario["on_max_revisions"],
            },
        ]
    }
    wf_id = store.create_workflow(scenario["name"], plan, status="RUNNING", domain="ad_studio")
    dag = plan_to_dag(plan)
    queue: list[str] = []
    escalated = False

    scheduler = WorkflowScheduler(
        store,
        dag,
        enqueue=queue.append,
        poll_interval=0,
        request_approval=lambda wid, nid, tid, reason: create_approval_request(db_path, tid, wid, nid, reason),
    )
    drafts = list(scenario["draft_versions"])
    draft_idx = 0
    terminal = "NONE"

    for _ in range(15):
        terminal = scheduler.tick(wf_id)
        if any(r.get("escalated_to_approval") for r in scheduler.last_revisions):
            escalated = True
        if terminal in (COMPLETED, FAILED, CANCELLED):
            break
        # 自动批准超限升格审批并给修订指导
        for pending in list_pending_approvals(db_path):
            decide_and_enqueue(
                pending["id"],
                approved=True,
                comment="按合规要求重写定稿",
                decided_by="eval_reviewer",
                db_path=db_path,
                enqueue=queue.append,
            )
        while queue:
            tid = queue.pop(0)
            task = next(t for t in store.list_node_tasks(wf_id) if t["id"] == tid)
            if task["node_id"] == "draft":
                text = drafts[min(draft_idx, len(drafts) - 1)]
                draft_idx += 1
                ans = json.dumps({"summary": text, "creatives": [{"channel": "xiaohongshu", "headline": text, "body": text, "cta": "官方商品卡"}]}, ensure_ascii=False)
                ArtifactStore(db_path).save_artifact(wf_id, "draft", json.loads(ans), task_id=tid, artifact_type="creative_pack")
                conn = connect(db_path)
                try:
                    conn.execute("UPDATE tasks SET status='COMPLETED', answer=? WHERE id=?", (ans, tid))
                    conn.commit()
                finally:
                    conn.close()
            else:
                latest_draft = ArtifactStore(db_path).get_latest_by_node(wf_id)["draft"]["content"]
                comp = check_ad_copy_compliance(latest_draft, channels=["xiaohongshu"], db_path=db_path)
                verdict_json = json.dumps({
                    "verdict": comp["recommended_verdict"],
                    "score": comp["score"],
                    "summary": comp["summary"],
                    "issues": comp["violations"],
                }, ensure_ascii=False)
                ArtifactStore(db_path).save_artifact(wf_id, "audit", json.loads(verdict_json), task_id=tid, artifact_type="compliance_report")
                conn = connect(db_path)
                try:
                    conn.execute("UPDATE tasks SET status='COMPLETED', answer=? WHERE id=?", (verdict_json, tid))
                    conn.commit()
                finally:
                    conn.close()

    rev_state = store.get_revision_state(wf_id)
    final_draft = ArtifactStore(db_path).get_latest_by_node(wf_id)["draft"]["content"]
    final_comp = check_ad_copy_compliance(final_draft, channels=["xiaohongshu"], db_path=db_path)
    observed = {
        "terminal": terminal,
        "revision_rounds": rev_state["revision_rounds"].get("draft", 0),
        "escalated_to_approval": escalated,
        "final_compliance_passed": final_comp["passed"],
    }
    expect = scenario["expect"]
    passed = all(observed.get(k) == v for k, v in expect.items())
    return AdEvalResult(
        scenario_id=scenario["id"],
        category=scenario["category"],
        name=scenario["name"],
        passed=passed,
        expected=expect,
        observed=observed,
        metrics={"revision_rounds": observed["revision_rounds"], "final_score": final_comp["score"]},
    )


def _run_publish_policy_gate(scenario: dict[str, Any], tmp: Path) -> AdEvalResult:
    db_path = _make_db(tmp, scenario["id"])
    req_approval = lambda tid, reason: create_approval_request(db_path, tid, "wf-gov", "campaign_publisher", reason)

    args_50k = {
        "campaign_name": "双11投放",
        "brand_id": "brand_lumi",
        "channels": ["xiaohongshu"],
        "total_budget_cny": 50000,
        "creative_summary": "已合规v2",
        "compliance_verdict": "PASS",
    }
    args_500k = {**args_50k, "total_budget_cny": 500000}

    call_50k = FakeMessage(tool_calls=[FakeToolCall("p1", "ad_publish_campaign", json.dumps(args_50k))])
    call_500k = FakeMessage(tool_calls=[FakeToolCall("p2", "ad_publish_campaign", json.dumps(args_500k))])

    ex1 = AgentFCPersistentExecutor(
        llm_client=FakeClient([call_50k]),
        model="fake-model",
        db_path=db_path,
        tool_names=("ad_publish_campaign",),
        request_approval=req_approval,
    )
    p1 = ex1.run("推送")
    blocked_without_req = p1["status"] == "WAITING_APPROVAL" and p1.get("policy_triggered") is True

    decide_approval(db_path, p1["approval_id"], approved=True, comment="批准 5 万")
    ex_tamper = AgentFCPersistentExecutor(
        llm_client=FakeClient([call_500k]),
        model="fake-model",
        db_path=db_path,
        tool_names=("ad_publish_campaign",),
        request_approval=req_approval,
    )
    p_tamper = ex_tamper.resume(p1["task_id"])
    tampered_reblocked = p_tamper["status"] == "WAITING_APPROVAL"

    # 新任务测试一次性放行 + 第二次重拦
    ex2 = AgentFCPersistentExecutor(
        llm_client=FakeClient([call_50k]),
        model="fake-model",
        db_path=db_path,
        tool_names=("ad_publish_campaign",),
        request_approval=req_approval,
    )
    p2 = ex2.run("再发一次")
    decide_approval(db_path, p2["approval_id"], approved=True)
    ex2_r = AgentFCPersistentExecutor(
        llm_client=FakeClient([call_50k, call_50k]),
        model="fake-model",
        db_path=db_path,
        tool_names=("ad_publish_campaign",),
        request_approval=req_approval,
    )
    r2 = ex2_r.resume(p2["task_id"])
    obs_first = r2["trajectory"][-2]["observation"]
    approved_once_ok = "PUBLISHED_SANDBOX" in obs_first
    second_reblocked = r2["status"] == "WAITING_APPROVAL"

    observed = {
        "blocked_without_llm_request": blocked_without_req,
        "tampered_budget_reblocked": tampered_reblocked,
        "approved_once_succeeded": approved_once_ok,
        "second_call_reblocked": second_reblocked,
    }
    return AdEvalResult(
        scenario_id=scenario["id"],
        category=scenario["category"],
        name=scenario["name"],
        passed=observed == scenario["expect"],
        expected=scenario["expect"],
        observed=observed,
        metrics={"policy_guards_passed": sum(int(bool(v)) for v in observed.values())},
    )


def _run_multimodel_cost(scenario: dict[str, Any], tmp: Path) -> AdEvalResult:
    db_path = _make_db(tmp, scenario["id"])
    store = SQLiteWorkflowStore(db_path)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.anthropic.com":
            return httpx.Response(
                200,
                json={
                    "model": "claude-sonnet-4-5",
                    "stop_reason": "tool_use",
                    "content": [{
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "submit_plan",
                        "input": {"nodes": [{"id": "est", "description": "预算测算", "agent_type": "media_strategist", "depends_on": []}]},
                    }],
                    "usage": {"input_tokens": 1200, "output_tokens": 180},
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "deepseek-v4-flash",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "测算完毕"}}],
                "usage": {"prompt_tokens": 900, "completion_tokens": 120, "prompt_cache_hit_tokens": 450},
            },
        )

    anth = ModelRoute(provider="anthropic", protocol=ProtocolType.ANTHROPIC, model="claude-sonnet-4-5", base_url="https://api.anthropic.com", api_key="sk-ant")
    ds = ModelRoute(provider="deepseek", protocol=ProtocolType.OPENAI, model="deepseek-v4-flash", base_url="https://api.deepseek.com/v1", api_key="sk-ds")
    router = ModelRouter(default_route=ds, role_routes={"planner": [anth]})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        gw = LLMGateway(router, http_client=client)
        planner = PlannerAgent(gw, model=None, allowed_agent_types=["media_strategist"])
        created = create_workflow_from_goal("测算预算", planner, store, domain="ad_studio")
        wf_id = created["workflow_id"]
        tid = store.create_node_task(wf_id, "est", "测算", [])
        ex = AgentFCPersistentExecutor(llm_client=gw, model=None, db_path=db_path, workflow_id=wf_id, node_id="est", agent_type="media_strategist")
        ex.run("测算", task_id=tid)

    cost = workflow_cost(db_path, wf_id, model="deepseek-v4-flash")
    trace = build_trace(store, wf_id, model="deepseek-v4-flash")
    models_tracked = sorted(cost["by_model"].keys())
    aligned = cost["cost_usd"] == trace["total_cost_usd"] and cost["cost_usd"] > 0

    observed = {"cost_trace_aligned": aligned, "models_tracked": models_tracked}
    return AdEvalResult(
        scenario_id=scenario["id"],
        category=scenario["category"],
        name=scenario["name"],
        passed=observed == scenario["expect"],
        expected=scenario["expect"],
        observed=observed,
        metrics={"cost_usd": cost["cost_usd"], "cache_hit_rate": cost["cache_hit_rate"]},
    )


# ---------------------------------------------------------------------------
# 端到端 Playbook 场景执行器（支持 --mode replay 与 --mode live --record）
# ---------------------------------------------------------------------------

def _run_e2e_playbook(
    scenario: dict[str, Any],
    tmp: Path,
    *,
    mode: str = "replay",
    record: bool = False,
    cassettes_dir: Path = CASSETTES_DIR,
) -> AdEvalResult:
    started = time.perf_counter()
    db_path = _make_db(tmp, scenario["id"])
    brand_id = scenario.get("brand_id")
    mem_store = MemoryStore(db_path)
    mem_store.seed_default_ad_rules()
    for seed in scenario.get("seed_brand_memories") or []:
        mem_store.put_brand_memory(brand_id, seed["category"], seed["key"], seed["value"])

    cassette_path = cassettes_dir / f"{scenario['id']}.json"
    if mode == "replay":
        if not cassette_path.exists():
            return AdEvalResult(
                scenario_id=scenario["id"],
                category=scenario["category"],
                name=scenario["name"],
                passed=False,
                expected=scenario["expect"],
                observed={"error": f"缺少回放磁带文件：{cassette_path}"},
                metrics={},
                mode=mode,
                note="请先运行 --mode live --record 或检查 evals/cassettes/",
            )
        cassette = CassetteStore.load(cassette_path, mode=CassetteMode.REPLAY)
    elif record:
        cassette = CassetteStore(mode=CassetteMode.RECORD, scenario_id=scenario["id"])
    else:
        cassette = CassetteStore(mode=CassetteMode.OFF, scenario_id=scenario["id"])

    settings = get_settings()
    gateway = LLMGateway(
        router=ModelRouter.from_settings(settings),
        max_retries=settings.llm_max_retries,
        retry_base_delay=settings.llm_retry_base_delay,
        cassette=cassette,
    )

    wf_store = SQLiteWorkflowStore(db_path)
    created = create_workflow_from_goal(
        scenario["goal"],
        planner=None,
        store=wf_store,
        budget_usd=scenario.get("budget_usd", 0.5),
        domain="ad_studio",
        playbook_id=scenario["playbook_id"],
        context=scenario.get("context"),
    )
    wf_id = created["workflow_id"]

    queue: list[str] = []
    redis_stub = _MemoryRedis()
    orchestrator = WorkflowOrchestrator(
        wf_store,
        enqueue=queue.append,
        publish=lambda wid, ev: redis_stub.publish(wid, ev),
        request_approval=lambda wid, nid, tid, reason: create_approval_request(db_path, tid, wid, nid, reason),
    )

    publish_hitl_triggered = False
    terminal = "NONE"

    DEFAULT_TOOL_REGISTRY.set_cassette(cassette)
    try:
        for _ in range(25):
            orchestrator.run_once()
            wf_now = wf_store.get_workflow(wf_id) or {}
            terminal = str(wf_now.get("status") or "RUNNING")
            if terminal in (COMPLETED, FAILED, CANCELLED):
                break

            # 自动放行评测场景中的 HITL 审批门（含静态发布审批与引擎工具级策略审批）
            for pending in list_pending_approvals(db_path):
                if pending.get("node_id") == "campaign_publisher":
                    publish_hitl_triggered = True
                decide_and_enqueue(
                    pending["id"],
                    approved=True,
                    comment="评测自动签批通过，请严格按合规方案执行",
                    decided_by="eval_approver",
                    db_path=db_path,
                    enqueue=queue.append,
                )

            while queue:
                task_id = queue.pop(0)
                runtime = PersistentTaskRuntime(
                    db_path=db_path,
                    redis_client=redis_stub,
                    llm_client=gateway,
                )
                claimed = runtime.claim_task(task_id)
                if claimed is None:
                    continue
                if mode == "live":
                    print(
                        f"[live] {scenario['id']} -> node={claimed.get('node_id')} task={task_id[:8]} starting...",
                        flush=True,
                    )
                t0 = time.perf_counter()
                res = runtime.run_task(claimed)
                if mode == "live":
                    st = runtime.get_status(task_id)
                    print(
                        f"[live] {scenario['id']} -> node={claimed.get('node_id')} status={st} "
                        f"iters={(res or {}).get('iterations')} elapsed_ms={int((time.perf_counter() - t0) * 1000)}",
                        flush=True,
                    )
    finally:
        DEFAULT_TOOL_REGISTRY.set_cassette(None)

    if mode == "live" and record and terminal == COMPLETED:
        cassette.save(cassette_path)

    elapsed_ms = int((time.perf_counter() - started) * 1000)

    # 收集多维可观测指标
    conn = connect(db_path, row_factory=True)
    try:
        step_rows = [
            dict(r)
            for r in conn.execute(
                "SELECT s.tool_name, s.type FROM steps s JOIN tasks t ON s.task_id = t.id WHERE t.workflow_id = ?",
                (wf_id,),
            ).fetchall()
        ]
    finally:
        conn.close()

    called_tools: set[str] = set()
    for row in step_rows:
        tname = row.get("tool_name")
        if not tname:
            continue
        if isinstance(tname, str) and tname.startswith("["):
            try:
                called_tools.update(str(x) for x in json.loads(tname))
            except json.JSONDecodeError:
                called_tools.add(tname)
        else:
            called_tools.add(str(tname))

    art_store = ArtifactStore(db_path)
    latest_by_node = art_store.get_latest_by_node(wf_id)
    creative_art = latest_by_node.get("creative_director")
    final_comp = (
        check_ad_copy_compliance(
            creative_art["content"],
            brand_id=brand_id,
            channels=(scenario.get("context") or {}).get("channels"),
            db_path=db_path,
        )
        if creative_art
        else {"passed": False, "score": 0, "violations": []}
    )
    ghost_cert_violations = sum(
        1 for v in final_comp["violations"] if v.get("rule") == "BRAND_CLAIM_UNKNOWN_EVIDENCE"
    )

    cases = (
        mem_store.search_episodic_memories(brand_id, memory_types=("campaign_case",), limit=5)
        if brand_id
        else []
    )
    cost = workflow_cost(db_path, wf_id, model=settings.deepseek_model)
    rev_state = wf_store.get_revision_state(wf_id)

    observed = {
        "terminal": terminal,
        "budget_tool_called": "ad_budget_estimator" in called_tools,
        "compliance_tool_called": "ad_compliance_check" in called_tools,
        "final_compliance_passed": bool(final_comp["passed"]),
        "ghost_cert_violations": ghost_cert_violations,
        "publish_hitl_triggered": publish_hitl_triggered,
        "episodic_case_recorded": any(c.get("source_workflow_id") == wf_id for c in cases),
    }
    expect = scenario["expect"]
    passed = all(observed.get(k) == v for k, v in expect.items())

    metrics = {
        "cost_usd": cost["cost_usd"],
        "input_tokens": cost["input_tokens"],
        "output_tokens": cost["output_tokens"],
        "cache_hit_rate": cost["cache_hit_rate"],
        "duration_ms": elapsed_ms,
        "revision_rounds": rev_state["revision_rounds"].get("creative_director", 0),
        "compliance_score": final_comp["score"],
        "llm_calls": len(cassette.llm_interactions),
    }
    return AdEvalResult(
        scenario_id=scenario["id"],
        category=scenario["category"],
        name=scenario["name"],
        passed=passed,
        expected=expect,
        observed=observed,
        metrics=metrics,
        mode=mode,
    )


def run_ad_studio_evals(
    *,
    mode: str = "replay",
    record: bool = False,
    category: str | None = None,
    scenario_id: str | None = None,
    scenarios_path: Path = SCENARIOS_PATH,
    cassettes_dir: Path = CASSETTES_DIR,
) -> list[AdEvalResult]:
    scenarios = load_ad_scenarios(scenarios_path, category=category, scenario_id=scenario_id)
    results: list[AdEvalResult] = []
    with tempfile.TemporaryDirectory(prefix="ad_studio_evals_") as tmp_dir:
        tmp = Path(tmp_dir)
        for scenario in scenarios:
            kind = scenario["kind"]
            if kind == "compliance_check":
                results.append(_run_compliance_check(scenario, tmp))
            elif kind == "memory_isolation":
                results.append(_run_memory_isolation(scenario, tmp))
            elif kind == "memory_write_gate":
                results.append(_run_memory_write_gate(scenario, tmp))
            elif kind == "memory_ttl_cache":
                results.append(_run_memory_ttl_cache(scenario, tmp))
            elif kind == "critic_loop":
                results.append(_run_critic_loop(scenario, tmp))
            elif kind == "publish_policy_gate":
                results.append(_run_publish_policy_gate(scenario, tmp))
            elif kind == "multimodel_cost":
                results.append(_run_multimodel_cost(scenario, tmp))
            elif kind == "e2e_playbook":
                results.append(
                    _run_e2e_playbook(
                        scenario,
                        tmp,
                        mode=mode,
                        record=record,
                        cassettes_dir=cassettes_dir,
                    )
                )
            else:
                raise ValueError(f"未知评测场景类型：{kind}")
    return results


def render_ad_studio_report(results: list[AdEvalResult], *, mode: str) -> str:
    total = len(results)
    passed = sum(1 for r in results if r.passed)
    by_cat: dict[str, list[AdEvalResult]] = {}
    for r in results:
        by_cat.setdefault(r.category, []).append(r)

    e2e_rows = [r for r in results if r.category == "e2e_workflow"]
    avg_cost = (
        round(sum(float(r.metrics.get("cost_usd", 0.0)) for r in e2e_rows) / len(e2e_rows), 6)
        if e2e_rows
        else 0.0
    )
    avg_cache = (
        round(sum(float(r.metrics.get("cache_hit_rate", 0.0)) for r in e2e_rows) / len(e2e_rows), 4)
        if e2e_rows
        else 0.0
    )

    lines = [
        "# ad_studio 广告投放与创意合规 Harness 评测报告",
        "",
        f"- 运行模式：`{mode}`",
        f"- 场景集：`evals/ad_studio_scenarios.jsonl`（{total} 条）",
        f"- 总通过率：**{passed}/{total}**（{round(passed / max(total, 1) * 100, 1)}%）",
        f"- E2E 平均单条成本：`${avg_cost:.6f}` | 平均 Prefix KV-Cache 命中率：`{avg_cache * 100:.1f}%`",
        "",
        "## 分类通过率",
        "",
        "| 分类 | 通过 / 总数 |",
        "| --- | --- |",
    ]
    for cat in sorted(by_cat):
        cat_rows = by_cat[cat]
        cat_ok = sum(1 for r in cat_rows if r.passed)
        lines.append(f"| {cat} | {cat_ok} / {len(cat_rows)} |")

    lines.extend([
        "",
        "## 场景评分卡明细",
        "",
        "| ID | 分类 | 场景 | 结果 | 关键指标 |",
        "| --- | --- | --- | --- | --- |",
    ])
    for r in results:
        icon = "✅" if r.passed else "❌"
        metrics_str = json.dumps(r.metrics, ensure_ascii=False)
        lines.append(f"| `{r.scenario_id}` | {r.category} | {r.name} | {icon} | `{metrics_str}` |")

    failed_rows = [r for r in results if not r.passed]
    if failed_rows:
        lines.extend(["", "## 失败详情", ""])
        for r in failed_rows:
            lines.append(f"- `{r.scenario_id}` ({r.name}): expected=`{r.expected}` observed=`{r.observed}` {r.note}")

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ad_studio 领域 Harness 评测（replay / live）")
    parser.add_argument("--mode", choices=["replay", "live"], default="replay")
    parser.add_argument("--record", action="store_true", help="live 模式下将真实轨迹录制成 replay 磁带")
    parser.add_argument("--category", default=None)
    parser.add_argument("--scenario", dest="scenario_id", default=None, help="只跑指定 scenario_id")
    parser.add_argument("--report", default=None, help="将 Markdown 报告写入指定路径")
    parser.add_argument("--json", dest="json_out", default=None, help="将 JSON 结果写入指定路径")
    parser.add_argument("--check", action="store_true", help="存在失败场景时退出码为 1")
    args = parser.parse_args(argv)

    results = run_ad_studio_evals(
        mode=args.mode,
        record=args.record,
        category=args.category,
        scenario_id=args.scenario_id,
    )
    report = render_ad_studio_report(results, mode=args.mode)
    print(report)

    if args.report:
        Path(args.report).write_text(report, encoding="utf-8")
    if args.json_out:
        Path(args.json_out).write_text(
            json.dumps([r.as_dict() for r in results], ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    if args.check and not all(r.passed for r in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
