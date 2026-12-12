"""Workflow 调度器：按 DAG 依赖把子任务派发给 worker（Phase 2 升级 L2 黑板指针与 Critic 修订提示）。

设计原则：把"纯决策"和"IO（查库/建行/入队）"分开。
"""

from __future__ import annotations

import json
from typing import Any

from app.artifacts import format_blackboard_manifest
from app.dag import DAG

# 单个上游纯文本输出注入 prompt 时的最大字符数（无 L2 Artifact 时的降级保护）。
MAX_UPSTREAM_CHARS = 2000


def dispatch_ready(
    dag: DAG,
    completed: set[str],
    dispatched: set[str],
    retryable: set[str] | None = None,
) -> list[str]:
    """返回本轮应该派发的节点 id 列表。

    条件：依赖已全部完成、自身未完成、且（还没派发过 或 属于可重试/需重跑节点）。
    """
    retryable = retryable or set()
    ready = dag.ready_nodes(completed)
    return [node_id for node_id in ready if node_id not in dispatched or node_id in retryable]


def _format_revision_block(feedback: dict[str, Any], max_prev_chars: int = 1500) -> str:
    rev_round = feedback.get("revision_round", 1)
    reviewer = feedback.get("from_node", "reviewer")
    summary = feedback.get("summary") or "审校节点要求修订"
    issues = feedback.get("issues") or []
    prev_artifact = feedback.get("previous_artifact")
    prev_output = feedback.get("previous_output")

    lines = [
        f"【第 {rev_round} 轮审校打回修订指令（来自节点 {reviewer}）】",
        f"审校结论摘要：{summary}",
    ]
    if issues:
        lines.append("必须逐条修复以下问题：")
        for idx, issue in enumerate(issues, start=1):
            if isinstance(issue, dict):
                sev = issue.get("severity")
                loc = issue.get("location")
                rule = issue.get("rule")
                detail = issue.get("detail") or issue.get("message") or json.dumps(issue, ensure_ascii=False)
                suggestion = issue.get("suggestion")
                prefix_parts = [p for p in (sev, loc, rule) if p]
                prefix = f"[{' | '.join(str(p) for p in prefix_parts)}] " if prefix_parts else ""
                line = f"{idx}. {prefix}{detail}"
                if suggestion:
                    line += f"（修改建议：{suggestion}）"
                lines.append(line)
            else:
                lines.append(f"{idx}. {issue}")

    if prev_artifact:
        lines.append(
            f"上一版草稿已保存在共享黑板：artifact_id={prev_artifact['id']}（v{prev_artifact['version']}），"
            "可调用 read_artifact 查看原文；请保留原有合规部分，仅针对上述问题精确修订并输出完整新版。"
        )
    elif prev_output:
        excerpt = (
            prev_output
            if len(prev_output) <= max_prev_chars
            else prev_output[:max_prev_chars] + "…（已截断）"
        )
        lines.append(f"上一版输出：\n{excerpt}\n请保留原有合规部分，针对上述问题精确修订并输出完整新版。")

    reviewer_artifact = feedback.get("reviewer_artifact")
    if reviewer_artifact:
        lines.append(
            f"完整审校报告：artifact_id={reviewer_artifact['id']}（v{reviewer_artifact['version']}），"
            "可调用 read_artifact 读取全部细节。"
        )
    return "\n".join(lines)


def build_node_question(
    dag: DAG,
    node_id: str,
    upstream_outputs: dict[str, str],
    max_chars: int = MAX_UPSTREAM_CHARS,
    *,
    upstream_artifacts: dict[str, dict[str, Any]] | None = None,
    revision_feedback: dict[str, Any] | None = None,
) -> str:
    """把节点 description + 上游 L2 黑板指针（或纯文本摘要）+ 可选审校修订指令拼成子任务 question。"""
    description = dag.nodes[node_id].get("description", "")
    question = f"任务：{description}"

    direct_deps = sorted(dag.dependencies[node_id])
    artifacts_map = upstream_artifacts or {}
    deps_with_artifact = [dep for dep in direct_deps if dep in artifacts_map]
    deps_text_only = [dep for dep in direct_deps if dep not in artifacts_map]

    if deps_with_artifact:
        manifest = format_blackboard_manifest(artifacts_map, deps_with_artifact)
        if manifest:
            question += f"\n\n{manifest}"

    sections = []
    for dependency in deps_text_only:
        output = upstream_outputs.get(dependency)
        if not output:
            continue
        if len(output) > max_chars:
            output = output[:max_chars] + "…（已截断）"
        sections.append(f"【{dependency}】\n{output}")
    if sections:
        question += "\n\n上游任务结果：\n" + "\n".join(sections)

    if revision_feedback:
        question += "\n\n" + _format_revision_block(revision_feedback)

    return question
