"""动态 Actor 图引擎、硬护栏拦截与 Orchestrator 双轨调度测试。"""

from __future__ import annotations

import pytest

from app.actor import (
    ActorGraphEngine,
    ActorGraphStore,
    ActorGuardrails,
    GuardrailViolationError,
)
from app.orchestrator import WorkflowOrchestrator
from app.workflow_store import SQLiteWorkflowStore


def _make_actor_wf(tmp_path):
    db_path = str(tmp_path / "actor_test.db")
    wf_store = SQLiteWorkflowStore(db_path)
    wf_id = wf_store.create_workflow(
        goal="动态 Actor 调度验证",
        dag={"nodes": []},
        status="RUNNING",
        budget_usd=1.0,
        domain="ad_studio",
        metadata={"brand_id": "brand_lumi"},
        execution_mode="actor",
    )
    return db_path, wf_store, ActorGraphStore(db_path), wf_id


def test_guardrails_block_depth_nodes_budget_and_log_events(tmp_path):
    _db, _wf, astore, wf_id = _make_actor_wf(tmp_path)
    rules = ActorGuardrails(max_depth=2, max_total_nodes=3, global_budget_usd=0.50)

    astore.spawn_node(wf_id, node_id="root", description="r", budget_quota_usd=0.30, guardrails=rules)
    astore.spawn_node(
        wf_id, node_id="c1", description="c1", parent_node_id="root", depends_on=["root"], budget_quota_usd=0.15, guardrails=rules
    )

    with pytest.raises(GuardrailViolationError) as exc_budget:
        astore.spawn_node(
            wf_id, node_id="c_over", description="over", parent_node_id="c1", depends_on=["c1"], budget_quota_usd=0.20, guardrails=rules
        )
    assert exc_budget.value.code == "BUDGET_QUOTA_EXCEEDED"

    astore.spawn_node(
        wf_id, node_id="c2", description="c2", parent_node_id="c1", depends_on=["c1"], budget_quota_usd=0.05, guardrails=rules
    )
    with pytest.raises(GuardrailViolationError) as exc_nodes:
        astore.spawn_node(
            wf_id, node_id="c3", description="c3", parent_node_id="c2", depends_on=["c2"], guardrails=rules
        )
    assert exc_nodes.value.code == "MAX_NODES_EXCEEDED"

    snap = astore.get_graph_snapshot(wf_id)
    assert snap["stats"]["guardrail_blocks"] == 2


def test_protected_gates_cannot_be_cancelled_bypassed_or_cycled(tmp_path):
    _db, _wf, astore, wf_id = _make_actor_wf(tmp_path)
    rules = ActorGuardrails()

    astore.spawn_node(wf_id, node_id="writer", description="w", guardrails=rules)
    astore.spawn_node(
        wf_id,
        node_id="compliance",
        description="gate",
        agent_type="ad_compliance_auditor",
        depends_on=["writer"],
        protected=True,
        guardrails=rules,
    )
    astore.spawn_node(
        wf_id,
        node_id="publish",
        description="pub",
        agent_type="campaign_publisher",
        depends_on=["compliance"],
        protected=True,
        requires_approval=True,
        guardrails=rules,
    )

    with pytest.raises(GuardrailViolationError) as exc_cancel:
        astore.cancel_node(wf_id, "compliance", actor_node_id="writer", guardrails=rules)
    assert exc_cancel.value.code == "PROTECTED_NODE_IMMUTABLE"

    with pytest.raises(GuardrailViolationError) as exc_bypass:
        astore.splice_node(
            wf_id,
            actor_node_id="writer",
            target_node_id="publish",
            remove_depends_on=["compliance"],
            guardrails=rules,
        )
    assert exc_bypass.value.code == "PROTECTED_GATE_BYPASS"

    with pytest.raises(GuardrailViolationError) as exc_cycle:
        astore.splice_node(
            wf_id,
            actor_node_id="writer",
            target_node_id="writer",
            add_depends_on=["publish"],
            guardrails=rules,
        )
    assert exc_cycle.value.code == "CYCLE_DETECTED"


def test_actor_engine_mailbox_concurrency_and_orchestrator_routing(tmp_path):
    db_path, wf_store, astore, wf_id = _make_actor_wf(tmp_path)
    rules = ActorGuardrails(max_concurrent_nodes=1)
    astore.spawn_node(wf_id, node_id="n1", description="step1", guardrails=rules)
    astore.spawn_node(wf_id, node_id="n2", description="step2", depends_on=["n1"], guardrails=rules)
    astore.spawn_node(wf_id, node_id="n3", description="step3", guardrails=rules)
    astore.send_message(wf_id, from_node_id="redteam", to_node_id="n1", msg_type="objection", payload={"note": "回应搓泥"})

    enqueued: list[str] = []
    engine = ActorGraphEngine(wf_store, astore, enqueue=enqueued.append, guardrails=rules)
    status = engine.tick(wf_id)
    assert status == "DISPATCHED"
    assert len(enqueued) == 1  # max_concurrent_nodes=1

    tasks = wf_store.list_node_tasks(wf_id)
    assert "回应搓泥" in tasks[0]["question"]

    # 完成 n1 后通过 Orchestrator 验证 execution_mode='actor' 路由
    from app.db import connect

    conn = connect(db_path)
    try:
        conn.execute("UPDATE tasks SET status = 'COMPLETED', answer = 'n1 done' WHERE id = ?", (tasks[0]["id"],))
        conn.commit()
    finally:
        conn.close()

    orch = WorkflowOrchestrator(wf_store, enqueue=enqueued.append, poll_interval=0)
    orch.run_once()
    assert len(enqueued) >= 2
