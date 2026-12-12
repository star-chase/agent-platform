"""Phase 2 综合测试：L2 共享黑板（Artifacts）、Critic–Revise 审校修订闭环、Hybrid Playbook 与动态角色 Planner。"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent_profiles import AgentProfile
from app.approvals import create_approval_request, decide_approval, list_pending_approvals
from app.artifacts import ArtifactStore
from app.config import reset_settings_cache
from app.dag import DAG
from app.db import connect, ensure_schema
from app.orchestrator import WorkflowOrchestrator
from app.planner import PlannerAgent, PlannerError, plan_to_dag
from app.playbooks import DEFAULT_PLAYBOOK_REGISTRY
from app.workflow_runner import (
    COMPLETED,
    DISPATCHED,
    FAILED,
    WorkflowScheduler,
    parse_review_verdict,
)
from app.workflow_store import SQLiteWorkflowStore
from app.workflow_submit import create_workflow_from_goal
from app.worker_runtime import PersistentTaskRuntime
from tests.test_parallel_tool_calls import (
    FINAL_MESSAGE,
    FakeClient,
    FakeMessage,
    FakeToolCall,
    make_db,
)


class _FakeRedis:
    def __init__(self) -> None:
        self.published: list[tuple[str, Any]] = []

    def publish(self, channel: str, payload: Any) -> None:
        self.published.append((channel, payload))

    def rpush(self, key: str, value: Any) -> None:
        self.published.append((key, value))


# ---------------------------------------------------------------------------
# 1. L2 工作流共享黑板：版本递增、按路径精读、跨工作流隔离、Worker 端到端协作
# ---------------------------------------------------------------------------

def test_artifact_store_versioning_section_drilldown_and_isolation(tmp_path):
    db_path = make_db(tmp_path)
    wf_store = SQLiteWorkflowStore(db_path)
    wf1 = wf_store.create_workflow("目标1", {"nodes": []}, status="RUNNING")
    wf2 = wf_store.create_workflow("目标2", {"nodes": []}, status="RUNNING")

    art_store = ArtifactStore(db_path)
    v1 = art_store.save_artifact(
        wf1,
        "creative",
        {
            "summary": "第一版小红书文案",
            "channels": {
                "xiaohongshu": {"title": "全网第一修护精华", "body": "敏感肌必入"},
            },
            "issues": [{"loc": "title", "detail": "含极限词"}],
        },
        artifact_type="creative_pack",
        citations=["https://example.com/comp-a"],
    )
    v2 = art_store.save_artifact(
        wf1,
        "creative",
        {
            "summary": "第二版合规文案",
            "channels": {
                "xiaohongshu": {"title": "温和舒缓修护精华", "body": "敏感肌日常维稳"},
            },
        },
        artifact_type="creative_pack",
    )

    assert v1["version"] == 1
    assert v2["version"] == 2
    assert len(art_store.list_artifacts(wf1, node_id="creative")) == 2
    assert len(art_store.list_artifacts(wf1, latest_only=True)) == 1
    assert art_store.get_latest_by_node(wf1)["creative"]["id"] == v2["id"]

    # 点路径钻取与数组下标
    sec_text = art_store.read_artifact_text(v1["id"], workflow_id=wf1, section="channels.xiaohongshu.title")
    assert "全网第一修护精华" in sec_text
    idx_text = art_store.read_artifact_text(v1["id"], workflow_id=wf1, section="issues.0.detail")
    assert "含极限词" in idx_text

    # 跨工作流隔离保护
    denied = art_store.read_artifact_text(v1["id"], workflow_id=wf2)
    assert "不属于当前 workflow" in denied


def test_worker_blackboard_auto_persists_and_downstream_reads_via_tool(tmp_path):
    """上游节点自动落盘 L2 Artifact，下游节点拿到黑板清单并通过 read_artifact 精读后写回新版。"""
    db_path = make_db(tmp_path)
    wf_store = SQLiteWorkflowStore(db_path)
    dag_dict = {
        "nodes": [
            {
                "id": "intel",
                "description": "收集竞品卖点",
                "agent_type": "researcher",
                "depends_on": [],
                "output_artifact_type": "competitor_intel",
                "use_blackboard": True,
            },
            {
                "id": "draft",
                "description": "根据竞品报告撰写文案",
                "agent_type": "writer",
                "depends_on": ["intel"],
                "output_artifact_type": "creative_pack",
                "use_blackboard": True,
            },
        ]
    }
    wf_id = wf_store.create_workflow("新品投放", dag_dict, status="RUNNING")
    dag = plan_to_dag(dag_dict)
    queue: list[str] = []
    scheduler = WorkflowScheduler(wf_store, dag, enqueue=queue.append, poll_interval=0)

    # 1. 派发 intel 并由 Worker 执行，输出结构化 JSON
    assert scheduler.tick(wf_id) == DISPATCHED
    intel_task_id = queue.pop(0)
    intel_json = json.dumps(
        {
            "summary": "竞品主打神经酰胺与 28 天修护",
            "selling_points": ["神经酰胺", "积雪草", "无香精"],
        },
        ensure_ascii=False,
    )
    runtime1 = PersistentTaskRuntime(
        db_path=db_path,
        redis_client=_FakeRedis(),
        llm_client=FakeClient([FakeMessage(content=intel_json)]),
    )
    runtime1.run_task(runtime1.claim_task(intel_task_id))

    art_store = ArtifactStore(db_path)
    intel_art = art_store.get_latest_by_node(wf_id)["intel"]
    assert intel_art["artifact_type"] == "competitor_intel"
    assert intel_art["content"]["selling_points"] == ["神经酰胺", "积雪草", "无香精"]

    # 2. 派发 draft：question 应包含黑板清单与 artifact_id 指针
    assert scheduler.tick(wf_id) == DISPATCHED
    draft_task_id = queue.pop(0)
    draft_task = wf_store.list_node_tasks(wf_id)[-1]
    assert intel_art["id"] in draft_task["question"]
    assert "read_artifact" in draft_task["question"]

    # 3. writer 节点无业务工具，但开启 L2 黑板后应静态拿到 read_artifact / write_artifact 并可成功调用
    read_call = FakeMessage(
        tool_calls=[
            FakeToolCall(
                "c-read",
                "read_artifact",
                json.dumps({"artifact_id": intel_art["id"], "section": "selling_points"}),
            )
        ]
    )
    write_call = FakeMessage(
        tool_calls=[
            FakeToolCall(
                "c-write",
                "write_artifact",
                json.dumps({
                    "artifact_type": "creative_pack",
                    "summary": "敏感肌修护文案 v1",
                    "content": {"headline": "神经酰胺温和修护屏障"},
                    "citations": [intel_art["id"]],
                }),
            )
        ]
    )
    client2 = FakeClient([read_call, write_call, FakeMessage(content="已写入创意文案 v1")])
    runtime2 = PersistentTaskRuntime(db_path=db_path, redis_client=_FakeRedis(), llm_client=client2)
    res2 = runtime2.run_task(runtime2.claim_task(draft_task_id))

    assert res2["success"] is True
    sent_tool_names = [t["function"]["name"] for t in client2.completions.calls[0]["tools"]]
    assert "read_artifact" in sent_tool_names
    assert "write_artifact" in sent_tool_names
    assert "积雪草" in res2["trajectory"][0]["observation"]
    draft_art = art_store.get_latest_by_node(wf_id)["draft"]
    assert draft_art["content"]["headline"] == "神经酰胺温和修护屏障"
    assert draft_art["citations"] == [intel_art["id"]]


# ---------------------------------------------------------------------------
# 2. Critic–Revise 审校打回修订闭环（PASS / REVISE->重跑 / 超限失败 / 超限转 HITL / REJECT）
# ---------------------------------------------------------------------------

def _seed_ad_review_workflow(tmp_path, *, max_revisions=2, on_max_revisions="fail"):
    db_path = make_db(tmp_path)
    store = SQLiteWorkflowStore(db_path)
    plan = {
        "nodes": [
            {"id": "draft", "description": "撰写广告文案", "agent_type": "writer", "depends_on": []},
            {
                "id": "audit",
                "description": "广告法合规审校",
                "agent_type": "analyst",
                "depends_on": ["draft"],
                "revise_target": "draft",
                "max_revisions": max_revisions,
                "on_max_revisions": on_max_revisions,
            },
            {"id": "publish", "description": "输出最终投放包", "agent_type": "writer", "depends_on": ["audit"]},
        ]
    }
    wf_id = store.create_workflow("敏感肌精华双11投放", plan, status="RUNNING")
    dag = plan_to_dag(plan)
    return db_path, store, wf_id, dag


def _complete_latest_task(db_path: str, workflow_id: str, node_id: str, answer: str, status: str = "COMPLETED"):
    conn = connect(db_path, row_factory=True)
    try:
        row = conn.execute(
            "SELECT id FROM tasks WHERE workflow_id = ? AND node_id = ? ORDER BY rowid DESC LIMIT 1",
            (workflow_id, node_id),
        ).fetchone()
        assert row is not None
        conn.execute(
            "UPDATE tasks SET status = ?, answer = ?, updated_at = datetime('now') WHERE id = ?",
            (status, answer, row["id"]),
        )
        conn.commit()
        return row["id"]
    finally:
        conn.close()


def test_critic_revise_bounces_draft_reruns_audit_and_completes(tmp_path):
    db_path, store, wf_id, dag = _seed_ad_review_workflow(tmp_path, max_revisions=2)
    queue: list[str] = []
    published_events: list[tuple[str, dict[str, Any]]] = []
    orchestrator = WorkflowOrchestrator(
        store,
        enqueue=queue.append,
        publish=lambda wid, ev: published_events.append((wid, ev)),
    )

    # Tick 1：派发 draft v1
    orchestrator.run_once()
    assert len(queue) == 1
    _complete_latest_task(db_path, wf_id, "draft", "全网第一敏感肌根治精华！")

    # Tick 2：派发 audit v1
    orchestrator.run_once()
    assert len(queue) == 2
    revise_payload = json.dumps(
        {
            "verdict": "REVISE",
            "summary": "发现 2 处违反广告法的极限词与医疗宣称",
            "issues": [
                {"severity": "high", "location": "标题", "rule": "广告法第九条", "detail": "禁止使用'第一'", "suggestion": "改为'口碑优选'"},
                {"severity": "high", "location": "正文", "rule": "化妆品功效宣称规范", "detail": "禁止使用'根治'", "suggestion": "改为'舒缓修护'"},
            ],
        },
        ensure_ascii=False,
    )
    _complete_latest_task(db_path, wf_id, "audit", revise_payload)

    # Tick 3：审校打回 -> 重派 draft（revision_round=1），且发出 node_revision_requested 事件
    orchestrator.run_once()
    rev_events = [ev for _wid, ev in published_events if ev.get("type") == "node_revision_requested"]
    assert len(rev_events) == 1
    assert rev_events[0]["from_node"] == "audit"
    assert rev_events[0]["target_node"] == "draft"
    assert rev_events[0]["revision_round"] == 1
    assert rev_events[0]["issues_count"] == 2

    draft_v2_task = [t for t in store.list_node_tasks(wf_id) if t["node_id"] == "draft"][-1]
    assert draft_v2_task["revision_round"] == 1
    assert "第 1 轮审校打回修订指令" in draft_v2_task["question"]
    assert "禁止使用'第一'" in draft_v2_task["question"]
    assert "口碑优选" in draft_v2_task["question"]

    # 完成 draft v2
    _complete_latest_task(db_path, wf_id, "draft", "口碑优选敏感肌舒缓修护精华")

    # Tick 4：audit v1 自动判 stale，重派 audit v2（publish 此时不能提前派发！）
    orchestrator.run_once()
    tasks_after_t4 = store.list_node_tasks(wf_id)
    assert [t["node_id"] for t in tasks_after_t4] == ["draft", "audit", "draft", "audit"]
    assert tasks_after_t4[-1]["revision_round"] == 1

    # audit v2 通过
    _complete_latest_task(
        db_path,
        wf_id,
        "audit",
        json.dumps({"verdict": "PASS", "summary": "全部符合广告法要求", "issues": []}, ensure_ascii=False),
    )

    # Tick 5：audit 通过，派发下游 publish
    orchestrator.run_once()
    assert [t["node_id"] for t in store.list_node_tasks(wf_id)][-1] == "publish"
    _complete_latest_task(db_path, wf_id, "publish", "投放包已就绪：口碑优选敏感肌舒缓修护精华")

    # Tick 6：整条 workflow COMPLETED
    res = orchestrator.run_once()
    assert res == [(wf_id, COMPLETED)]
    assert store.get_workflow(wf_id)["status"] == COMPLETED


def test_critic_revise_max_revisions_fails_deterministically(tmp_path):
    db_path, store, wf_id, dag = _seed_ad_review_workflow(tmp_path, max_revisions=1, on_max_revisions="fail")
    queue: list[str] = []
    scheduler = WorkflowScheduler(store, dag, enqueue=queue.append, poll_interval=0)

    revise_json = json.dumps({"verdict": "REVISE", "summary": "仍含违禁词", "issues": ["违禁词"]}, ensure_ascii=False)

    # Round 0
    assert scheduler.tick(wf_id) == DISPATCHED
    _complete_latest_task(db_path, wf_id, "draft", "v1")
    assert scheduler.tick(wf_id) == DISPATCHED
    _complete_latest_task(db_path, wf_id, "audit", revise_json)

    # Round 1（允许 1 次修订）
    assert scheduler.tick(wf_id) == DISPATCHED
    _complete_latest_task(db_path, wf_id, "draft", "v2")
    assert scheduler.tick(wf_id) == DISPATCHED
    _complete_latest_task(db_path, wf_id, "audit", revise_json)

    # 超限 -> 确定性 FAILED，不再死循环
    assert scheduler.tick(wf_id) == FAILED
    assert store.get_workflow(wf_id)["status"] == FAILED


def test_critic_revise_max_revisions_escalates_to_hitl_approval(tmp_path):
    db_path, store, wf_id, dag = _seed_ad_review_workflow(
        tmp_path, max_revisions=1, on_max_revisions="approval"
    )
    queue: list[str] = []
    scheduler = WorkflowScheduler(
        store,
        dag,
        enqueue=queue.append,
        poll_interval=0,
        request_approval=lambda wid, nid, tid, reason: create_approval_request(db_path, tid, wid, nid, reason),
    )
    revise_json = json.dumps({"verdict": "REVISE", "summary": "功效措辞存争议", "issues": ["需法务确认"]}, ensure_ascii=False)

    # Round 0 -> Round 1
    scheduler.tick(wf_id)
    _complete_latest_task(db_path, wf_id, "draft", "v1")
    scheduler.tick(wf_id)
    _complete_latest_task(db_path, wf_id, "audit", revise_json)
    scheduler.tick(wf_id)
    _complete_latest_task(db_path, wf_id, "draft", "v2")
    scheduler.tick(wf_id)
    _complete_latest_task(db_path, wf_id, "audit", revise_json)

    # 超出 max_revisions=1 -> 升格 HITL 审批
    assert scheduler.tick(wf_id) == DISPATCHED
    assert scheduler.last_waiting_approval == ["draft"]
    assert scheduler.last_revisions[0]["escalated_to_approval"] is True

    pending = list_pending_approvals(db_path)
    assert len(pending) == 1
    assert "功效措辞存争议" in pending[0]["reason"]

    # 人类批准并给指导 -> 跑完后通过审校完成
    decide_approval(db_path, pending[0]["id"], approved=True, comment="删掉争议词即可")
    _complete_latest_task(db_path, wf_id, "draft", "v3-人类指导版")
    assert scheduler.tick(wf_id) == DISPATCHED  # 重跑 audit
    _complete_latest_task(db_path, wf_id, "audit", json.dumps({"verdict": "PASS", "summary": "通过"}))
    assert scheduler.tick(wf_id) == DISPATCHED  # 派发 publish
    _complete_latest_task(db_path, wf_id, "publish", "最终发布包")
    assert scheduler.tick(wf_id) == COMPLETED


def test_critic_reject_immediately_fails_workflow_without_revision(tmp_path):
    db_path, store, wf_id, dag = _seed_ad_review_workflow(tmp_path, max_revisions=2)
    queue: list[str] = []
    scheduler = WorkflowScheduler(store, dag, enqueue=queue.append, poll_interval=0)

    scheduler.tick(wf_id)
    _complete_latest_task(db_path, wf_id, "draft", "违规内容")
    scheduler.tick(wf_id)
    _complete_latest_task(
        db_path,
        wf_id,
        "audit",
        json.dumps({"verdict": "REJECT", "summary": "严重违法，禁止投放"}, ensure_ascii=False),
    )

    assert scheduler.tick(wf_id) == FAILED
    assert store.get_workflow(wf_id)["status"] == FAILED
    assert len([t for t in store.list_node_tasks(wf_id) if t["node_id"] == "draft"]) == 1


def test_failure_retries_are_counted_per_revision_round(tmp_path):
    """第 0 轮失败重试 2 次后成功；进入第 1 轮审校修订后，如再遇偶发故障仍享有独立重试额度。"""
    db_path, store, wf_id, dag = _seed_ad_review_workflow(tmp_path, max_revisions=2)
    queue: list[str] = []
    scheduler = WorkflowScheduler(store, dag, enqueue=queue.append, poll_interval=0, max_node_attempts=2)

    # Round 0: draft 失败 1 次后第 2 次成功
    scheduler.tick(wf_id)
    _complete_latest_task(db_path, wf_id, "draft", "网络超时", status="FAILED")
    assert scheduler.tick(wf_id) == DISPATCHED
    _complete_latest_task(db_path, wf_id, "draft", "v1")

    # Audit 打回 -> Round 1
    scheduler.tick(wf_id)
    _complete_latest_task(db_path, wf_id, "audit", json.dumps({"verdict": "REVISE", "summary": "需修改"}))
    assert scheduler.tick(wf_id) == DISPATCHED  # draft rev=1 attempt 1

    # Round 1: draft 偶发失败 1 次 -> 仍可重试 1 次（不会因 total attempts == 3 被误判耗尽）
    _complete_latest_task(db_path, wf_id, "draft", "临时错误", status="FAILED")
    assert scheduler.tick(wf_id) == DISPATCHED  # draft rev=1 attempt 2
    _complete_latest_task(db_path, wf_id, "draft", "v2")
    assert scheduler.tick(wf_id) == DISPATCHED  # audit rev=1


# ---------------------------------------------------------------------------
# 3. Planner 校验 + 动态领域角色注入 + Hybrid Playbook 提交 + API 端点
# ---------------------------------------------------------------------------

def test_plan_to_dag_validates_revise_target_constraints():
    # 自指向拒绝
    with pytest.raises(PlannerError, match="不能指向自身"):
        plan_to_dag({
            "nodes": [
                {"id": "a", "description": "x", "agent_type": "analyst", "depends_on": [], "revise_target": "a"}
            ]
        })

    # 非祖先拒绝
    with pytest.raises(PlannerError, match="祖先节点"):
        plan_to_dag({
            "nodes": [
                {"id": "a", "description": "x", "agent_type": "writer", "depends_on": []},
                {"id": "b", "description": "y", "agent_type": "analyst", "depends_on": [], "revise_target": "a"},
            ]
        })

    # 超出修订轮数上限拒绝
    with pytest.raises(PlannerError, match="max_revisions"):
        plan_to_dag({
            "nodes": [
                {"id": "a", "description": "x", "agent_type": "writer", "depends_on": []},
                {"id": "b", "description": "y", "agent_type": "analyst", "depends_on": ["a"], "revise_target": "a", "max_revisions": 9},
            ]
        })


def test_dynamic_planner_injects_domain_profiles_into_schema_and_prompt():
    ad_profiles = {
        "market_intel": AgentProfile(name="market_intel", system_prompt="负责竞品与社媒趋势洞察", tools=("deepseek_*",)),
        "ad_compliance_auditor": AgentProfile(name="ad_compliance_auditor", system_prompt="负责广告法合规审校", tools=()),
    }
    plan_call = FakeMessage(
        tool_calls=[
            FakeToolCall(
                "c1",
                "submit_plan",
                json.dumps({
                    "nodes": [
                        {"id": "m", "description": "调研", "agent_type": "market_intel", "depends_on": []},
                        {"id": "c", "description": "审校", "agent_type": "ad_compliance_auditor", "depends_on": ["m"], "revise_target": "m"},
                    ]
                }),
            )
        ]
    )
    client = FakeClient([plan_call])
    planner = PlannerAgent(client, profiles=ad_profiles, domain_instructions="所有广告文案必须经合规审校。")
    dag = planner.plan("策划新品广告")

    assert set(dag.nodes) == {"m", "c"}
    sent_call = client.completions.calls[0]
    role_enum = sent_call["tools"][0]["function"]["parameters"]["properties"]["nodes"]["items"]["properties"]["agent_type"]["enum"]
    assert role_enum == ["market_intel", "ad_compliance_auditor"]
    assert "所有广告文案必须经合规审校" in sent_call["messages"][0]["content"]
    assert "deepseek_*" in sent_call["messages"][0]["content"]


def test_hybrid_playbook_submission_skips_planner_llm(tmp_path):
    db_path = make_db(tmp_path)
    store = SQLiteWorkflowStore(db_path)

    class ExplodingPlanner:
        def plan(self, goal: str):
            raise AssertionError("使用 playbook_id 时不应调用 Planner LLM")

    created = create_workflow_from_goal(
        "调研某品牌竞品并输出合规方案",
        ExplodingPlanner(),
        store,
        budget_usd=0.2,
        playbook_id="general_research_review",
        context={"brand_id": "brand-glow", "channel": "xiaohongshu"},
    )
    assert created["playbook_id"] == "general_research_review"
    assert created["nodes"] == ["draft", "research", "review"]

    wf = store.get_workflow(created["workflow_id"])
    assert wf["playbook_id"] == "general_research_review"
    assert wf["metadata"] == {"brand_id": "brand-glow", "channel": "xiaohongshu"}
    assert wf["planner_input_tokens"] == 0


def test_http_endpoints_for_playbooks_and_artifacts(tmp_path, monkeypatch):
    db_path = make_db(tmp_path)
    monkeypatch.setenv("DATABASE_PATH", db_path)
    reset_settings_cache()

    from app import main as app_main

    monkeypatch.setattr(app_main, "notify_orchestrator_wake", lambda reason="": None)
    try:
        client = TestClient(app_main.app)

        pb_resp = client.get("/playbooks")
        assert pb_resp.status_code == 200
        ids = [item["id"] for item in pb_resp.json()["playbooks"]]
        assert "general_research_review" in ids

        sub_resp = client.post(
            "/workflows",
            json={
                "goal": "测试 Playbook 提交",
                "playbook_id": "general_research_review",
                "context": {"brand_id": "b1"},
            },
        )
        assert sub_resp.status_code == 202
        wf_id = sub_resp.json()["workflow_id"]

        art = ArtifactStore(db_path).save_artifact(
            wf_id,
            "draft",
            {"title": "测试创意", "body": "内容"},
            artifact_type="creative_pack",
        )
        list_resp = client.get(f"/workflows/{wf_id}/artifacts")
        assert list_resp.status_code == 200
        assert len(list_resp.json()["artifacts"]) == 1
        assert list_resp.json()["artifacts"][0]["id"] == art["id"]

        detail_resp = client.get(f"/artifacts/{art['id']}")
        assert detail_resp.status_code == 200
        assert detail_resp.json()["artifact"]["content"]["title"] == "测试创意"

        assert client.get("/artifacts/not-exist").status_code == 404
    finally:
        reset_settings_cache()


def test_parse_review_verdict_handles_fenced_json_and_aliases():
    fenced = '审查意见如下：\n```json\n{"verdict": "needs_revision", "summary": "有风险词", "issues": ["第一"]}\n```'
    verdict = parse_review_verdict(fenced)
    assert verdict is not None
    assert verdict.verdict == "REVISE"
    assert verdict.issues == ["第一"]
    assert parse_review_verdict("普通纯文本无结论") is None
