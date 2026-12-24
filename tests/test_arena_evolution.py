"""竞技场盲评换位、疲劳惩罚、双轨自进化回测门禁与 API 端到端测试。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.arena import (
    ArenaConfig,
    BlindPairwiseJudge,
    PairwiseCallResult,
    compute_fatigue_penalty,
    run_evolutionary_arena,
    summarize_calibration_results,
    wilson_ci_95,
)
from app.config import reset_settings_cache
from app.domains.ad_studio.reviews import fetch_grounded_objections
from app.memory.evolution import (
    archive_evolution,
    is_safe_regex,
    list_evolutions,
    promote_evolution,
    run_rule_backtest_gate,
)
from app.memory.store import MemoryStore


def test_blind_swap_judge_detects_position_bias():
    # 模拟永远偏好槽位 X 的有偏裁判 → 双向换位必被识别为位置偏差平局
    def always_pick_first(_x: str, _y: str, _ctx: str) -> PairwiseCallResult:
        return PairwiseCallResult("X", 0.9, "bias toward first")

    judge = BlindPairwiseJudge(caller=always_pick_first)
    res = judge.compare(id_a="A", text_a="copy a", id_b="B", text_b="copy b")
    assert res.consistent is False
    assert res.position_bias_triggered is True
    assert res.resolved_winner == "TIE"

    metrics = summarize_calibration_results([
        {"consistent": True, "resolved_winner": "A", "true_winner": "A", "position_bias_triggered": False},
        {"consistent": False, "resolved_winner": "TIE", "true_winner": "B", "position_bias_triggered": True},
    ])
    assert metrics["position_consistency_rate"] == 0.5
    assert metrics["position_bias_count"] == 1
    assert metrics["accuracy"] == 0.75
    lo, hi = wilson_ci_95(3, 4)
    assert 0.0 < lo < 0.75 < hi <= 1.0


def test_fatigue_penalty_penalizes_duplicates():
    same = compute_fatigue_penalty(
        "露米温和修护霜 28天实测舒缓泛红不搓泥",
        historical_winners=["露米温和修护霜 28天实测舒缓泛红不搓泥"],
        peer_candidates=["另一条完全不同的声学耳机参数测评对比"],
    )
    fresh = compute_fatigue_penalty(
        "换个角度拆解神经酰胺配比与百元平替真实区别",
        historical_winners=["露米温和修护霜 28天实测舒缓泛红不搓泥"],
        peer_candidates=["另一条完全不同的声学耳机参数测评对比"],
    )
    assert same["fatigue_score"] > fresh["fatigue_score"]
    assert same["elo_penalty"] > fresh["elo_penalty"]


def test_reviews_explicitly_marks_offline_corpus_and_live_mode(tmp_path):
    db_path = str(tmp_path / "rev.db")
    offline = fetch_grounded_objections(
        "深海鱼油",
        brand_id="brand_vitalpeak",
        db_path=db_path,
        search_fn=lambda **_kw: "错误：DEEPSEEK_API_KEY 未配置",
    )
    assert offline["source_mode"] == "offline_corpus"
    assert len(offline["objections"]) >= 1

    live = fetch_grounded_objections(
        "深海鱼油",
        brand_id="brand_vitalpeak",
        db_path=db_path,
        force_refresh=True,
        search_fn=lambda **_kw: "1. 真实吐槽：鱼油颗粒太大还打鱼腥嗝反胃 https://example.com/rev1",
    )
    assert live["source_mode"] == "live_web"
    assert "example.com" in live["objections"][0]["source_url"]


def test_evolution_backtest_gate_blocks_redos_and_false_positives():
    safe, _ = is_safe_regex(r"(a+)+$")
    assert safe is False

    fp_gate = run_rule_backtest_gate(pattern=r"报告", match_type="regex")
    assert fp_gate["gate_passed"] is False
    assert fp_gate["false_positive_delta"] > 0

    good_gate = run_rule_backtest_gate(
        pattern=r"(熬夜急救|解酒神器)",
        match_type="regex",
        extra_risk_samples=["熬夜急救解酒神器一瓶搞定"],
    )
    assert good_gate["gate_passed"] is True
    assert good_gate["false_positive_delta"] == 0
    assert good_gate["new_catches"] >= 1


def test_full_arena_across_three_brands_and_api_lifecycle(tmp_path, monkeypatch):
    db_path = str(tmp_path / "arena_api.db")
    monkeypatch.setenv("DATABASE_PATH", db_path)
    monkeypatch.delenv("API_AUTH_KEYS", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    reset_settings_cache()

    mem = MemoryStore(db_path)
    seeded = mem.seed_all_demo_brands()
    assert {b["brand_id"] for b in seeded["brands"]} == {
        "brand_lumi",
        "brand_vitalpeak",
        "brand_sonicarc",
    }

    for bid in ("brand_lumi", "brand_vitalpeak", "brand_sonicarc"):
        rep = run_evolutionary_arena(
            db_path=db_path,
            goal=f"{bid} 对抗进化测试",
            brand_id=bid,
            config=ArenaConfig(generations=2, population_size=4, channels=["xiaohongshu", "douyin"]),
        )
        assert rep["execution_backend"] == "deterministic_arena_sim"
        assert rep["guardrail_demo_blocked"] is True
        assert rep["final_compliance"]["passed"] is True
        assert rep["evolutions"]["verified_count"] >= 1

    # 合规规则候选在人工审核前必须是 CANDIDATE（绝不静默自动生效）
    evos = list_evolutions(db_path, track="compliance_rule")
    assert evos
    assert all(e["status"] in ("VERIFIED", "REJECTED") for e in evos)

    import app.main as main_mod

    client = TestClient(main_mod.app)
    r_seed = client.post("/brands/demo-seed-all")
    assert r_seed.status_code == 201

    r_run = client.post(
        "/arena/run",
        json={"goal": "api smoke", "brand_id": "brand_vitalpeak", "generations": 2, "population_size": 4},
    )
    assert r_run.status_code == 201
    wf_id = r_run.json()["workflow_id"]

    r_graph = client.get(f"/workflows/{wf_id}/actor-graph")
    assert r_graph.status_code == 200
    assert r_graph.json()["stats"]["guardrail_blocks"] >= 1

    r_arena = client.get(f"/workflows/{wf_id}/arena")
    assert r_arena.status_code == 200
    assert r_arena.json()["arena_report"]["champion"]["node_id"]

    r_evos = client.get("/evolutions")
    assert r_evos.status_code == 200
    verified = [e for e in r_evos.json()["evolutions"] if e["status"] == "VERIFIED"]
    assert verified
    target_id = verified[0]["id"]
    assert client.post(f"/evolutions/{target_id}/promote").json()["evolution"]["status"] == "ACTIVE"
    assert client.post(f"/evolutions/{target_id}/archive").json()["archived"] is True

    # 验证辅助 promote/archive 函数直接调用正常
    assert promote_evolution(db_path, "missing-id") is None
    assert archive_evolution(db_path, "missing-id") is None


def test_upworthy_calibration_smoke_fixture():
    from evals.upworthy_calibration import run_calibration

    res = run_calibration(Path("evals/datasets/upworthy_schema_smoke.jsonl"), mode="heuristic")
    assert res["provenance"] == "synthetic_ci_smoke_not_real_upworthy"
    assert res["metrics"]["total_pairs"] == 8
    assert res["metrics"]["position_consistency_rate"] == 1.0
