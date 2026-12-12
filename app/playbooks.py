"""Hybrid 编排 Playbook 注册中心（Phase 2）。

为什么生产级 Harness 不能只靠自由 Planner：
- 动态 Planner 适合开放式探索目标，但同一核心业务 SOP（如广告投放策划→创意撰写→广告法审校→审批发布）
  每次让模型临时发明 DAG 既浪费规划 Token/延迟，又可能漏掉合规审校或审批节点；
- Playbook 提供**确定性行业骨架**（固定节点依赖、产物类型、Critic–Revise 回环、强制审批门），
  与动态 Planner 共存，提交时传 `playbook_id` 即零规划开销直出合法 DAG。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PlaybookSpec:
    id: str
    domain: str
    name: str
    description: str
    builder: Callable[[str, dict[str, Any]], dict[str, Any]]

    def build_plan(self, goal: str, context: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.builder(goal, dict(context or {}))

    def to_summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "domain": self.domain,
            "name": self.name,
            "description": self.description,
        }


class PlaybookNotFoundError(ValueError):
    """请求的 playbook_id 未注册。"""


class PlaybookRegistry:
    """可插拔的 Playbook 模板注册中心（供 Phase 3 Domain Pack 挂载行业 SOP）。"""

    def __init__(self) -> None:
        self._playbooks: dict[str, PlaybookSpec] = {}

    def register(self, spec: PlaybookSpec, *, overwrite: bool = True) -> PlaybookSpec:
        if not overwrite and spec.id in self._playbooks:
            raise ValueError(f"Playbook '{spec.id}' 已注册")
        self._playbooks[spec.id] = spec
        return spec

    def get(self, playbook_id: str) -> PlaybookSpec:
        spec = self._playbooks.get(playbook_id)
        if spec is None:
            raise PlaybookNotFoundError(
                f"Playbook '{playbook_id}' 不存在。可用模板：{sorted(self._playbooks)}"
            )
        return spec

    def list(self, *, domain: str | None = None) -> list[PlaybookSpec]:
        specs = list(self._playbooks.values())
        if domain:
            specs = [s for s in specs if s.domain == domain]
        return sorted(specs, key=lambda s: (s.domain, s.id))


def _build_general_research_review_plan(goal: str, context: dict[str, Any]) -> dict[str, Any]:
    ctx_note = (
        f"\n附加上下文：{json.dumps(context, ensure_ascii=False)}"
        if context
        else ""
    )
    return {
        "nodes": [
            {
                "id": "research",
                "description": f"围绕目标搜集并核实关键事实与数据：{goal}{ctx_note}",
                "agent_type": "researcher",
                "depends_on": [],
                "output_artifact_type": "research_notes",
                "use_blackboard": True,
            },
            {
                "id": "draft",
                "description": f"基于调研结果撰写结构化交付稿：{goal}",
                "agent_type": "writer",
                "depends_on": ["research"],
                "output_artifact_type": "draft_report",
                "use_blackboard": True,
            },
            {
                "id": "review",
                "description": (
                    f"核对草稿是否完整准确地回应目标「{goal}」，检查事实依据与逻辑漏洞。"
                    "请严格输出 JSON 审校结论："
                    '{"verdict": "PASS" 或 "REVISE" 或 "REJECT", "summary": "结论摘要", '
                    '"issues": [{"severity": "high", "location": "...", "detail": "...", "suggestion": "..."}]}'
                ),
                "agent_type": "analyst",
                "depends_on": ["draft"],
                "output_artifact_type": "review_verdict",
                "use_blackboard": True,
                "revise_target": "draft",
                "max_revisions": 2,
                "on_max_revisions": "approval",
            },
        ]
    }


DEFAULT_PLAYBOOK_REGISTRY = PlaybookRegistry()
DEFAULT_PLAYBOOK_REGISTRY.register(
    PlaybookSpec(
        id="general_research_review",
        domain="general",
        name="通用调研-撰写-审校闭环",
        description="标准三段式 SOP（调研 → 撰写 ⇄ 审校打回重写，最多 2 轮自动修订，超限转人工裁决）",
        builder=_build_general_research_review_plan,
    )
)
