"""Phase 3 综合测试：DomainPack 插件、ad_studio 广告工作台全链路与 L3/L4 长期记忆治理。"""

from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent_fc_persistent import AgentFCPersistentExecutor
from app.approval_submit import decide_and_enqueue
from app.approvals import create_approval_request, decide_approval, list_pending_approvals
from app.config import reset_settings_cache
from app.db import connect
from app.domains import DEFAULT_DOMAIN_REGISTRY
from app.domains.ad_studio import (
    ad_budget_estimator,
    ad_publish_campaign,
    ad_query_brand_memory,
    ad_search_competitor_intel,
    check_ad_copy_compliance,
)
from app.memory import (
    MemoryStore,
    consolidate_approval_feedback,
    consolidate_completed_workflow,
)
from app.orchestrator import WorkflowOrchestrator
from app.planner import plan_to_dag
from app.workflow_runner import COMPLETED
from app.workflow_store import SQLiteWorkflowStore
from app.workflow_submit import create_workflow_from_goal
from app.worker_runtime import PersistentTaskRuntime
from tests.test_parallel_tool_calls import (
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
# 1. L3 / L4 长期记忆防污染治理：跨品牌零串号、版本演进、Write Gate、TTL 缓存
# ---------------------------------------------------------------------------

def test_l3_brand_memory_isolation_versioning_and_write_gate(tmp_path):
    db_path = make_db(tmp_path)
    store = MemoryStore(db_path)

    # 品牌 A 与品牌 B 分别写入资产
    m_a1 = store.put_brand_memory("brand_alpha", "tone", "voice", "专业温和、重成分实测")
    m_a2 = store.put_brand_memory("brand_alpha", "tone", "voice", "极简科学、强调皮肤学背书")
    store.put_brand_memory("brand_alpha", "claim_evidence", "CERT-A-001", {"report_id": "CERT-A-001", "claim": "28天舒缓泛红"})
    store.put_brand_memory("brand_beta", "tone", "voice", "潮酷二次元风格")

    # 同键更新自动把旧记录标为 SUPERSEDED（保留审计链）
    conn = connect(db_path, row_factory=True)
    try:
        old_row = dict(conn.execute("SELECT status, superseded_by FROM brand_memories WHERE id = ?", (m_a1["id"],)).fetchone())
    finally:
        conn.close()
    assert old_row["status"] == "SUPERSEDED"
    assert old_row["superseded_by"] == m_a2["id"]

    # 严格跨品牌隔离（Zero Cross-Brand Leakage）
    snap_a = store.build_brand_snapshot("brand_alpha")
    snap_b = store.build_brand_snapshot("brand_beta")
    assert "CERT-A-001" in snap_a and "潮酷二次元" not in snap_a
    assert "潮酷二次元" in snap_b and "CERT-A-001" not in snap_b

    # 写入门控：CANDIDATE 禁用词未确认前不生效，晋升 ACTIVE 后立即拦截，归档后失效
    cand = store.put_brand_memory(
        "brand_alpha",
        "forbidden_phrase",
        "no_anti_aging",
        {"phrase": "抗老"},
        status="CANDIDATE",
        source="human_approval",
    )
    before_promote = check_ad_copy_compliance("主打温和抗老修护", brand_id="brand_alpha", db_path=db_path)
    assert before_promote["passed"] is True

    promoted = store.promote_memory("brand", cand["id"])
    assert promoted["status"] == "ACTIVE"
    after_promote = check_ad_copy_compliance("主打温和抗老修护", brand_id="brand_alpha", db_path=db_path)
    assert after_promote["passed"] is False
    assert any(v["matched_text"] == "抗老" for v in after_promote["violations"])
    # 品牌 B 不受品牌 A 自定义禁词影响
    beta_check = check_ad_copy_compliance("主打温和抗老修护", brand_id="brand_beta", db_path=db_path)
    assert beta_check["passed"] is True

    # 一键归档遗忘
    assert store.archive_memory("brand", cand["id"]) is True
    after_archive = check_ad_copy_compliance("主打温和抗老修护", brand_id="brand_alpha", db_path=db_path)
    assert after_archive["passed"] is True


def test_l4_competitor_ttl_cache_and_hybrid_search(tmp_path):
    db_path = make_db(tmp_path)
    search_calls: list[str] = []

    def fake_ds_search(query: str, count: int = 5, need_content: bool = False) -> str:
        search_calls.append(query)
        return f"搜索词：{query}\n[1] 竞品X精华 https://example.com/x 主打神经酰胺"

    # 第 1 次未命中缓存 -> 调 DeepSeek Search 并回写 L4
    out1 = ad_search_competitor_intel("敏感肌精华 竞品", brand_id="brand_lumi", db_path=db_path, search_fn=fake_ds_search)
    assert len(search_calls) == 1
    assert "神经酰胺" in out1

    # 第 2 次命中 7 天 TTL 缓存 -> 零外部检索调用
    out2 = ad_search_competitor_intel("敏感肌精华 竞品", brand_id="brand_lumi", db_path=db_path, search_fn=fake_ds_search)
    assert len(search_calls) == 1
    assert "命中 L4 竞品情报缓存" in out2

    # 强制刷新或另一品牌 -> 不串号，重新检索
    out3 = ad_search_competitor_intel("敏感肌精华 竞品", brand_id="brand_other", db_path=db_path, search_fn=fake_ds_search)
    assert len(search_calls) == 2
    assert "命中 L4" not in out3

    # 模拟 TTL 过期后自动失效重抓
    conn = connect(db_path)
    try:
        conn.execute(
            "UPDATE episodic_memories SET expires_at = '2020-01-01 00:00:00.000' WHERE brand_id = 'brand_lumi'"
        )
        conn.commit()
    finally:
        conn.close()
    out4 = ad_search_competitor_intel("敏感肌精华 竞品", brand_id="brand_lumi", db_path=db_path, search_fn=fake_ds_search)
    assert len(search_calls) == 3
    assert "命中 L4" not in out4


def test_hitl_approval_feedback_consolidation_and_workflow_write_gate(tmp_path):
    db_path = make_db(tmp_path)
    wf_store = SQLiteWorkflowStore(db_path)
    wf_id = wf_store.create_workflow(
        "小红书敏感肌精华投放",
        {"nodes": []},
        status="RUNNING",
        domain="ad_studio",
        metadata={"brand_id": "brand_lumi", "channels": ["xiaohongshu"]},
    )
    task_id = wf_store.create_node_task(wf_id, "creative_director", "撰写文案", [], status="WAITING_APPROVAL")
    approval_id = create_approval_request(db_path, task_id, wf_id, "creative_director", "人工终审")

    # 人类驳回并指出禁词 -> 自动提取 L4 anti_pattern + L3 CANDIDATE 禁用词
    decide_and_enqueue(
        approval_id,
        approved=False,
        comment="小红书敏感肌标题不要用“抗老”，统一改为温和维稳修护",
        decided_by="legal_lead",
        db_path=db_path,
        enqueue=lambda _tid: None,
    )

    mem_store = MemoryStore(db_path)
    lessons = mem_store.search_episodic_memories("brand_lumi", query="小红书 抗老", memory_types=("anti_pattern",))
    assert len(lessons) == 1
    assert lessons[0]["source_approval_id"] == approval_id

    candidates = mem_store.list_brand_memories("brand_lumi", category="forbidden_phrase", status="CANDIDATE")
    assert len(candidates) == 1
    assert candidates[0]["value"]["phrase"] == "抗老"

    # Write Gate：FAILED 状态的 workflow 严禁写入正面 campaign_case
    res_failed = consolidate_completed_workflow(db_path, wf_id)
    assert res_failed["recorded"] is False
    assert res_failed["reason"] == "workflow_not_completed"


# ---------------------------------------------------------------------------
# 2. 确定性广告法合规引擎 + 幽灵资质拦截 + 预算模型 + 外部发布策略门
# ---------------------------------------------------------------------------

def test_deterministic_ad_compliance_engine_catches_adlaw_platform_and_ghost_evidence(tmp_path):
    db_path = make_db(tmp_path)
    mem_store = MemoryStore(db_path)
    mem_store.put_brand_memory("brand_lumi", "claim_evidence", "CERT-2026-088", {"report_id": "CERT-2026-088"})

    bad_pack = {
        "brand_id": "brand_lumi",
        "campaign_theme": "全网第一修护精华",
        "summary": "bad draft",
        "creatives": [
            {
                "channel": "xiaohongshu",
                "headline": "三天换肤！根治敏感泛红",
                "body": "闭眼冲，加微信领取小样，100%有效！",
                "cta": "立刻抢购",
                "used_claims": ["28天修护屏障"],
                "evidence_refs": ["FAKE-REPORT-999"],  # 幽灵资质编号
            }
        ],
    }
    report = check_ad_copy_compliance(bad_pack, brand_id="brand_lumi", db_path=db_path)
    assert report["passed"] is False
    assert report["recommended_verdict"] == "REVISE"
    rules_hit = {v["rule"] for v in report["violations"]}
    assert "ADLAW_09_SUPERLATIVE" in rules_hit
    assert "ADLAW_17_MEDICAL_CLAIM" in rules_hit
    assert "ADLAW_28_GUARANTEE" in rules_hit
    assert "XHS_SENSITIVE_TRAFFIC" in rules_hit
    assert "BRAND_CLAIM_UNKNOWN_EVIDENCE" in rules_hit

    clean_pack = {
        "brand_id": "brand_lumi",
        "campaign_theme": "秋冬敏感肌温和修护计划",
        "summary": "clean draft",
        "creatives": [
            {
                "channel": "xiaohongshu",
                "headline": "换季泛红稳住！神经酰胺修护精华实测分享",
                "body": "温和无香精配方，帮助修护肌肤屏障，实际感受因人而异。",
                "cta": "点击品牌官方商品卡了解详情",
                "used_claims": ["帮助修护肌肤屏障"],
                "evidence_refs": ["CERT-2026-088"],
            }
        ],
    }
    ok_report = check_ad_copy_compliance(clean_pack, brand_id="brand_lumi", db_path=db_path)
    assert ok_report["passed"] is True
    assert ok_report["score"] == 100
    assert ok_report["violations"] == []


def test_ad_budget_estimator_and_publish_engine_policy_gate(tmp_path):
    db_path = make_db(tmp_path)
    est = json.loads(ad_budget_estimator(50000, target_aov_cny=299, channels=["xiaohongshu", "douyin"]))
    assert est["total_budget_cny"] == 50000.0
    assert len(est["allocations"]) == 2
    assert round(sum(a["budget_cny"] for a in est["allocations"]), 2) == 50000.0
    assert est["blended_cpa_cny"] > 0 and est["blended_roas"] > 0

    # ad_publish_campaign 属于 EXTERNAL_SIDE_EFFECT，哪怕 LLM 未调 request_human_approval 也必须被引擎拦住
    publish_call = FakeMessage(
        tool_calls=[
            FakeToolCall(
                "c-pub",
                "ad_publish_campaign",
                json.dumps({
                    "campaign_name": "双11敏感肌投放",
                    "brand_id": "brand_lumi",
                    "channels": ["xiaohongshu", "douyin"],
                    "total_budget_cny": 50000,
                    "creative_summary": "v2 已合规创意包",
                    "compliance_verdict": "PASS",
                }),
            )
        ]
    )
    req_approval = lambda tid, reason: create_approval_request(db_path, tid, "wf-ad", "campaign_publisher", reason)
    ex1 = AgentFCPersistentExecutor(
        llm_client=FakeClient([publish_call]),
        model="fake-model",
        db_path=db_path,
        tool_names=("ad_publish_campaign",),
        request_approval=req_approval,
    )
    paused = ex1.run("推送投放")
    assert paused["status"] == "WAITING_APPROVAL"
    assert paused["policy_triggered"] is True
    assert paused["blocked_tools"] == ["ad_publish_campaign"]

    # 人类批准后续跑一次放行，产出确定性沙箱回执
    decide_approval(db_path, paused["approval_id"], approved=True, comment="预算与合规已核对")
    ex2 = AgentFCPersistentExecutor(
        llm_client=FakeClient([publish_call, FakeMessage(content="投放已成功推送至沙箱。")]),
        model="fake-model",
        db_path=db_path,
        tool_names=("ad_publish_campaign",),
        request_approval=req_approval,
    )
    res2 = ex2.resume(paused["task_id"])
    assert res2["success"] is True
    receipt = json.loads(res2["trajectory"][-2]["observation"])
    assert receipt["status"] == "PUBLISHED_SANDBOX"
    assert receipt["sandbox_mode"] is True


# ---------------------------------------------------------------------------
# 3. ad_campaign_full 完整多 Agent 端到端链路（并行 + Critic 修订 + HITL + 记忆沉淀）
# ---------------------------------------------------------------------------

def test_ad_studio_full_playbook_end_to_end_with_critic_loop_hitl_and_memory(tmp_path):
    db_path = make_db(tmp_path)
    mem_store = MemoryStore(db_path)
    mem_store.put_brand_memory("brand_lumi", "tone", "voice", "温和科学护肤")
    mem_store.put_brand_memory("brand_lumi", "claim_evidence", "CERT-2026-088", {"report_id": "CERT-2026-088"})
    mem_store.put_brand_memory("brand_lumi", "forbidden_phrase", "taboo_1", {"phrase": "抗老"})

    wf_store = SQLiteWorkflowStore(db_path)
    created = create_workflow_from_goal(
        "为敏感肌修护精华策划双11小红书+抖音投放方案",
        planner=None,
        store=wf_store,
        budget_usd=0.5,
        domain="ad_studio",
        playbook_id="ad_campaign_full",
        context={"brand_id": "brand_lumi", "budget_cny": 50000, "channels": ["xiaohongshu", "douyin"]},
    )
    wf_id = created["workflow_id"]
    assert created["domain"] == "ad_studio"
    assert created["playbook_id"] == "ad_campaign_full"

    queue: list[str] = []
    orchestrator = WorkflowOrchestrator(
        wf_store,
        enqueue=queue.append,
        request_approval=lambda wid, nid, tid, reason: create_approval_request(db_path, tid, wid, nid, reason),
    )

    # Tick 1：并行派发 market_intel & media_strategist
    orchestrator.run_once()
    assert len(queue) == 2

    def _run_node(task_id: str, fake_messages: list[Any]):
        client = FakeClient(fake_messages)
        rt = PersistentTaskRuntime(db_path=db_path, redis_client=_FakeRedis(), llm_client=client)
        rt.run_task(rt.claim_task(task_id))
        return client

    # 1a. market_intel：检查系统前缀是否注入了 L3 品牌档案快照
    t_intel = queue.pop(0)
    t_media = queue.pop(0)
    # 按 node_id 区分顺序
    tasks_map = {t["id"]: t["node_id"] for t in wf_store.list_node_tasks(wf_id)}
    if tasks_map[t_intel] != "market_intel":
        t_intel, t_media = t_media, t_intel

    intel_client = _run_node(
        t_intel,
        [FakeMessage(content=json.dumps({"summary": "竞品主打神经酰胺", "competitors": [{"name": "竞品A"}], "citations": ["https://example.com/a"]}, ensure_ascii=False))],
    )
    assert "brand_lumi" in intel_client.completions.calls[0]["messages"][0]["content"]
    assert "CERT-2026-088" in intel_client.completions.calls[0]["messages"][0]["content"]

    # 1b. media_strategist：调用确定性 ad_budget_estimator
    _run_node(
        t_media,
        [
            FakeMessage(tool_calls=[FakeToolCall("m1", "ad_budget_estimator", json.dumps({"total_budget_cny": 50000, "channels": ["xiaohongshu", "douyin"]}))]),
            FakeMessage(content=json.dumps({"summary": "小红书 56% + 抖音 44% 投放测算完成", "total_budget_cny": 50000}, ensure_ascii=False)),
        ],
    )

    # Tick 2：派发 creative_director v1（故意含违规词“全网第一”与品牌禁词“抗老”）
    orchestrator.run_once()
    t_creative_v1 = queue.pop(0)
    bad_creative = {
        "brand_id": "brand_lumi",
        "campaign_theme": "全网第一抗老修护精华",
        "summary": "v1 创意包",
        "creatives": [
            {"channel": "xiaohongshu", "headline": "全网第一抗老精华", "body": "敏感肌必入", "cta": "点击了解", "used_claims": ["修护"], "evidence_refs": ["CERT-2026-088"]}
        ],
    }
    _run_node(t_creative_v1, [FakeMessage(content=json.dumps(bad_creative, ensure_ascii=False))])

    # Tick 3：派发 ad_compliance_auditor v1 -> 真实调用确定性 ad_compliance_check -> 返回 REVISE
    orchestrator.run_once()
    t_audit_v1 = queue.pop(0)
    audit_client_v1 = _run_node(
        t_audit_v1,
        [
            FakeMessage(tool_calls=[FakeToolCall("a1", "ad_compliance_check", json.dumps({"content": bad_creative, "brand_id": "brand_lumi", "channels": ["xiaohongshu"]}))]),
            FakeMessage(content=json.dumps({"verdict": "REVISE", "score": 50, "summary": "命中全网第一与抗老禁词", "issues": [{"severity": "high", "location": "xiaohongshu.headline", "rule": "ADLAW_09_SUPERLATIVE", "detail": "含全网第一与抗老", "suggestion": "改为温和舒缓修护"}]}, ensure_ascii=False)),
        ],
    )
    # 确认确定性工具确实返回了违规明细给审校 Agent
    tool_obs_v1 = audit_client_v1.completions.calls[1]["messages"][-1]["content"]
    assert "ADLAW_09_SUPERLATIVE" in tool_obs_v1
    assert "抗老" in tool_obs_v1

    # Tick 4：Critic 闭环打回 creative_director v2 -> 输出合规创意包
    orchestrator.run_once()
    t_creative_v2 = queue.pop(0)
    clean_creative = {
        "brand_id": "brand_lumi",
        "campaign_theme": "双11敏感肌温和修护计划",
        "summary": "v2 合规创意包",
        "creatives": [
            {"channel": "xiaohongshu", "headline": "秋冬换季温和舒缓修护精华", "body": "无香精配方帮助修护屏障", "cta": "点击官方商品卡了解", "used_claims": ["修护屏障"], "evidence_refs": ["CERT-2026-088"]}
        ],
    }
    _run_node(t_creative_v2, [FakeMessage(content=json.dumps(clean_creative, ensure_ascii=False))])

    # Tick 5：重跑 ad_compliance_auditor v2 -> ad_compliance_check 通过 -> PASS
    orchestrator.run_once()
    t_audit_v2 = queue.pop(0)
    audit_client_v2 = _run_node(
        t_audit_v2,
        [
            FakeMessage(tool_calls=[FakeToolCall("a2", "ad_compliance_check", json.dumps({"content": clean_creative, "brand_id": "brand_lumi", "channels": ["xiaohongshu"]}))]),
            FakeMessage(content=json.dumps({"verdict": "PASS", "score": 100, "summary": "全部合规", "issues": []}, ensure_ascii=False)),
        ],
    )
    assert '"passed": true' in audit_client_v2.completions.calls[1]["messages"][-1]["content"]

    # Tick 6：campaign_publisher 因静态 requires_approval=True 挂起等人类批准
    orchestrator.run_once()
    assert queue == []
    pending = list_pending_approvals(db_path)
    assert len(pending) == 1 and pending[0]["node_id"] == "campaign_publisher"

    # 人类批准并附意见 -> 任务入队 + 意见沉淀为 L4 approval_lesson
    decide_and_enqueue(
        pending[0]["id"],
        approved=True,
        comment="同意投放，请优先保障小红书前期种草节奏",
        decided_by="marketing_vp",
        db_path=db_path,
        enqueue=queue.append,
    )
    t_pub = queue.pop(0)

    # Worker 跑 campaign_publisher：触发引擎工具级审批门 -> 批准后执行投放沙箱 -> COMPLETED
    pub_call = FakeMessage(
        tool_calls=[
            FakeToolCall(
                "p1",
                "ad_publish_campaign",
                json.dumps({
                    "campaign_name": "双11敏感肌修护投放",
                    "brand_id": "brand_lumi",
                    "channels": ["xiaohongshu", "douyin"],
                    "total_budget_cny": 50000,
                    "creative_summary": "v2 合规创意包",
                    "compliance_verdict": "PASS",
                }),
            )
        ]
    )
    _run_node(t_pub, [pub_call])
    pending_tool_gate = list_pending_approvals(db_path)
    assert len(pending_tool_gate) == 1
    decide_and_enqueue(
        pending_tool_gate[0]["id"],
        approved=True,
        comment="确认 50000 元预算执行",
        decided_by="finance_lead",
        db_path=db_path,
        enqueue=queue.append,
    )
    t_pub_resume = queue.pop(0)
    _run_node(t_pub_resume, [pub_call, FakeMessage(content="投放已成功推送至沙箱。")])

    # Tick 7：workflow 到达 COMPLETED，Orchestrator 自动把成功案例沉淀进 L4 长期记忆
    res = orchestrator.run_once()
    assert res == [(wf_id, COMPLETED)]
    assert wf_store.get_workflow(wf_id)["status"] == COMPLETED

    cases = mem_store.search_episodic_memories("brand_lumi", query="敏感肌 双11", memory_types=("campaign_case",))
    assert len(cases) == 1
    assert cases[0]["source_workflow_id"] == wf_id

    lessons = mem_store.search_episodic_memories("brand_lumi", query="小红书", memory_types=("approval_lesson",))
    assert len(lessons) >= 1


# ---------------------------------------------------------------------------
# 4. FastAPI 领域与长期记忆治理端点
# ---------------------------------------------------------------------------

def test_http_endpoints_for_domains_memory_and_compliance(tmp_path, monkeypatch):
    db_path = make_db(tmp_path)
    monkeypatch.setenv("DATABASE_PATH", db_path)
    reset_settings_cache()

    from app import main as app_main

    monkeypatch.setattr(app_main, "notify_orchestrator_wake", lambda reason="": None)
    try:
        client = TestClient(app_main.app)

        dom_resp = client.get("/domains")
        assert dom_resp.status_code == 200
        domain_names = [d["name"] for d in dom_resp.json()["domains"]]
        assert {"general", "ad_studio"} <= set(domain_names)

        # 写入 CANDIDATE 品牌禁忌词 -> 晋升 ACTIVE -> 直接调用 /compliance/check 拦截
        create_mem = client.post(
            "/brands/brand_http/memories",
            json={
                "category": "forbidden_phrase",
                "memory_key": "no_miracle",
                "value": {"phrase": "奇迹换脸"},
                "status": "CANDIDATE",
            },
        )
        assert create_mem.status_code == 201
        mem_id = create_mem.json()["memory"]["id"]

        prom = client.post(f"/memories/brand/{mem_id}/promote")
        assert prom.status_code == 200
        assert prom.json()["memory"]["status"] == "ACTIVE"

        chk = client.post(
            "/compliance/check",
            json={"content": "这款精华让你奇迹换脸，全网第一！", "brand_id": "brand_http"},
        )
        assert chk.status_code == 200
        chk_data = chk.json()
        assert chk_data["passed"] is False
        matched = {v["matched_text"] for v in chk_data["violations"]}
        assert {"奇迹换脸", "全网第一"} <= matched

        # 提交 ad_studio 快速合规 Playbook
        sub = client.post(
            "/workflows",
            json={
                "goal": "写小红书防晒霜种草文案",
                "domain": "ad_studio",
                "playbook_id": "ad_creative_compliance_fast",
                "context": {"brand_id": "brand_http", "channels": ["xiaohongshu"]},
            },
        )
        assert sub.status_code == 202
        assert sub.json()["domain"] == "ad_studio"
        assert sub.json()["nodes"] == ["ad_compliance_auditor", "creative_director"]

        # 归档遗忘
        arch = client.post(f"/memories/brand/{mem_id}/archive")
        assert arch.status_code == 200
        assert arch.json()["archived"] is True
    finally:
        reset_settings_cache()
