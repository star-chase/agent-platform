"""Phase 4 综合测试：Cassette Record & Replay 磁带机制、局部真实回放与 ad_studio 评测集。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.artifacts import ArtifactStore, extract_json_payload
from app.db import connect as connect_db, ensure_schema
from app.llm import (
    CassetteMissError,
    CassetteMode,
    CassetteStore,
    LLMGateway,
    ModelRoute,
    ModelRouter,
    ProtocolType,
)
from app.memory import MemoryStore
from app.planner import plan_to_dag
from app.tool_runtime import SideEffectLevel, ToolRegistry, ToolSpec
from app.workflow_runner import DISPATCHED, WorkflowScheduler, parse_review_verdict
from app.workflow_store import SQLiteWorkflowStore
from app.workflow_submit import create_workflow_from_goal
from evals.run_ad_studio_evals import (
    CASSETTES_DIR,
    render_ad_studio_report,
    run_ad_studio_evals,
)


def test_cassette_record_and_replay_llm_roundtrip_without_leaking_secrets(tmp_path):
    http_calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        http_calls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "model": "deepseek-v4-flash",
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_rec_1",
                                    "type": "function",
                                    "function": {"name": "ad_compliance_check", "arguments": '{"content": "测试文案"}'},
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 300, "completion_tokens": 45, "prompt_cache_hit_tokens": 100},
            },
        )

    route = ModelRoute(
        provider="deepseek",
        protocol=ProtocolType.OPENAI,
        model="deepseek-v4-flash",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-super-secret-do-not-save",
    )
    router = ModelRouter(default_route=route)
    cassette_file = tmp_path / "sample.json"

    # 1. RECORD 模式：真实走 HTTP，并落盘磁带
    rec_cassette = CassetteStore(mode=CassetteMode.RECORD, scenario_id="sample")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        gw_rec = LLMGateway(router, http_client=client, cassette=rec_cassette)
        resp_rec = gw_rec.complete(
            [{"role": "user", "content": "审一下"}],
            role="ad_compliance_auditor",
        )
    rec_cassette.save(cassette_file)

    assert len(http_calls) == 1
    assert resp_rec.choices[0].message.tool_calls[0].function.name == "ad_compliance_check"

    raw_text = cassette_file.read_text(encoding="utf-8")
    assert "sk-super-secret-do-not-save" not in raw_text  # 绝不落盘密钥

    # 2. REPLAY 模式：不发任何 HTTP 请求，精准还原工具调用与用量
    rep_cassette = CassetteStore.load(cassette_file, mode=CassetteMode.REPLAY)
    gw_rep = LLMGateway(router, cassette=rep_cassette)  # 未注 MockTransport，若发网必失败
    resp_rep = gw_rep.complete(
        [{"role": "user", "content": "审一下（即便时间戳略有变化也能按 role 匹配）"}],
        role="ad_compliance_auditor",
    )
    assert len(http_calls) == 1
    assert resp_rep.choices[0].message.tool_calls[0].function.name == "ad_compliance_check"
    assert resp_rep.usage.prompt_tokens == 300
    assert resp_rep.usage.prompt_cache_hit_tokens == 100

    # 3. 磁带耗尽后显式抛 CassetteMissError，绝不静默返回空值
    with pytest.raises(CassetteMissError):
        gw_rep.complete([{"role": "user", "content": "多出一次调用"}], role="ad_compliance_auditor")


def test_cassette_hybrid_tool_replay_replays_external_but_runs_local_live(tmp_path):
    """外部联网工具走磁带回放，本地确定性工具在回放模式下仍 100% 真实运行。"""
    ext_calls: list[str] = []
    local_calls: list[str] = []

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="deepseek_web_search",
            description="外部搜索",
            handler=lambda query: ext_calls.append(query) or f"实时结果:{query}",
            side_effect=SideEffectLevel.READ_ONLY,
        )
    )
    registry.register(
        ToolSpec(
            name="ad_compliance_check",
            description="本地确定性合规",
            handler=lambda content: local_calls.append(content) or f"本地检查:{content}",
            side_effect=SideEffectLevel.READ_ONLY,
        )
    )

    cassette_file = tmp_path / "tools.json"
    rec = CassetteStore(mode=CassetteMode.RECORD, scenario_id="tools")
    registry.set_cassette(rec)
    assert registry.execute("deepseek_web_search", {"query": "敏感肌趋势"}).output == "实时结果:敏感肌趋势"
    assert registry.execute("ad_compliance_check", {"content": "文案A"}).output == "本地检查:文案A"
    rec.save(cassette_file)
    assert len(ext_calls) == 1 and len(local_calls) == 1

    # 回放模式：外部搜索不再真调 handler，本地合规工具依然真跑
    rep = CassetteStore.load(cassette_file, mode=CassetteMode.REPLAY)
    registry.set_cassette(rep)
    assert registry.execute("deepseek_web_search", {"query": "敏感肌趋势"}).output == "实时结果:敏感肌趋势"
    assert registry.execute("ad_compliance_check", {"content": "文案B"}).output == "本地检查:文案B"
    assert len(ext_calls) == 1  # 未新增外部调用
    assert local_calls == ["文案A", "文案B"]  # 本地工具真实执行


def test_ad_studio_deterministic_eval_categories_all_pass():
    for cat in ("compliance", "memory", "critic_loop", "governance"):
        results = run_ad_studio_evals(mode="replay", category=cat)
        assert results, f"分类 {cat} 不应为空"
        assert all(r.passed for r in results), [(r.scenario_id, r.observed) for r in results if not r.passed]


def test_ad_studio_full_replay_suite_passes_when_cassettes_present():
    """完整 12 场景（含端到端真实录制磁带）离线回放全通过并可渲染 Markdown 评分卡。"""
    results = run_ad_studio_evals(mode="replay")
    assert len(results) == 12
    assert all(r.passed for r in results), [(r.scenario_id, r.observed, r.note) for r in results if not r.passed]
    md = render_ad_studio_report(results, mode="replay")
    assert "**12/12**" in md
    assert "ad-e2e-full-campaign" in md


def test_extract_json_payload_handles_prose_prefix_without_false_positive_citations():
    wrapped = '已读取上游产物，创意包如下：\n\n{"brand_id":"brand_lumi","creatives":[{"channel":"xiaohongshu"}]}'
    parsed = extract_json_payload(wrapped)
    assert isinstance(parsed, dict)
    assert parsed["brand_id"] == "brand_lumi"
    assert len(parsed["creatives"]) == 1

    plain_citations = "[1] 行业报告摘要\n[2] 竞品数据说明"
    assert extract_json_payload(plain_citations) is None


def test_parse_review_verdict_recovers_truncated_revise_json():
    truncated = '{"verdict":"REVISE","score":50,"summary":"存在极限词","issues":[{"severity":"high","detail":"超长被截断...'
    verdict = parse_review_verdict(truncated)
    assert verdict is not None
    assert verdict.verdict == "REVISE"


def test_ad_studio_engine_compliance_floor_blocks_llm_rubber_stamp_pass(tmp_path):
    """引擎级确定性合规底线：即便 LLM 审校官误判 PASS，只要文案含广告法/品牌禁词，调度器仍强制降级 REVISE。"""
    db_path = str(tmp_path / "floor.db")
    conn = connect_db(db_path)
    ensure_schema(conn)
    conn.close()

    mem = MemoryStore(db_path)
    mem.seed_default_ad_rules()
    mem.put_brand_memory("brand_guard", "forbidden_phrase", "no_anti_aging", {"phrase": "抗老"})

    store = SQLiteWorkflowStore(db_path)
    created = create_workflow_from_goal(
        "生成投放创意",
        planner=None,
        store=store,
        domain="ad_studio",
        playbook_id="ad_creative_compliance_fast",
        context={"brand_id": "brand_guard", "channels": ["xiaohongshu"]},
    )
    wf_id = created["workflow_id"]
    wf = store.get_workflow(wf_id)
    dag = plan_to_dag(wf["dag"])

    # 模拟 creative_director 产出含品牌禁词「抗老」和广告法「全网第一」的违规创意
    t1 = store.create_node_task(wf_id, "creative_director", "q1", [])
    bad_pack = {
        "brand_id": "brand_guard",
        "campaign_theme": "新品发布",
        "creatives": [
            {
                "channel": "xiaohongshu",
                "headline": "全网第一抗老神瓶",
                "body": "28天抗老紧致",
                "cta": "点击了解",
                "storyboard": ["镜头1"],
                "used_claims": [],
                "evidence_refs": [],
            }
        ],
    }
    ArtifactStore(db_path).save_artifact(wf_id, "creative_director", bad_pack, task_id=t1, artifact_type="creative_pack")
    conn = connect_db(db_path)
    conn.execute("UPDATE tasks SET status = 'COMPLETED', answer = ? WHERE id = ?", (json.dumps(bad_pack, ensure_ascii=False), t1))
    conn.commit()
    conn.close()

    # 模拟 LLM 审校官严重失职：直接返回 PASS（100 分）！
    t2 = store.create_node_task(wf_id, "ad_compliance_auditor", "q2", ["creative_director"])
    fake_pass = json.dumps({"verdict": "PASS", "score": 100, "summary": "我觉得没问题", "issues": []}, ensure_ascii=False)
    conn = connect_db(db_path)
    conn.execute("UPDATE tasks SET status = 'COMPLETED', answer = ? WHERE id = ?", (fake_pass, t2))
    conn.commit()
    conn.close()

    queued: list[str] = []
    scheduler = WorkflowScheduler(store, dag, enqueue=queued.append, poll_interval=0)
    tick_res = scheduler.tick(wf_id)

    assert tick_res == DISPATCHED
    assert scheduler.last_dispatched == ["creative_director"]
    assert len(scheduler.last_revisions) == 1
    assert scheduler.last_revisions[0]["revision_round"] == 1
    assert "引擎确定性合规硬门禁拦截" in scheduler.last_revisions[0]["summary"]
    assert scheduler.last_revisions[0]["issues_count"] >= 2
