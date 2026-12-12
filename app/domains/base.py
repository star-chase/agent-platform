"""可插拔 DomainPack 抽象（Phase 3）。

让多 Agent Harness 内核与具体垂直业务完全解耦：
- 每个领域包只需声明自己的角色档案（profiles）、领域工具（tools）、标准 SOP Playbooks、
  规划规则（planner_instructions）以及可选策略钩子，即可即插即用地接入完整编排与治理体系。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from app.agent_profiles import AgentProfile
from app.playbooks import PlaybookSpec
from app.tool_runtime import PostExecuteHook, PreExecuteHook, ToolSpec


@dataclass(frozen=True)
class DomainPack:
    name: str
    title: str
    description: str
    profiles: dict[str, AgentProfile]
    default_agent_type: str
    tools: tuple[ToolSpec, ...] = ()
    playbooks: tuple[PlaybookSpec, ...] = ()
    planner_instructions: str = ""
    pre_hooks: tuple[PreExecuteHook, ...] = ()
    post_hooks: tuple[PostExecuteHook, ...] = ()
    default_playbook_id: str | None = None
    # 可选引擎级审校兜底钩子：在 Critic–Revise 判定时对 LLM 审校结论做确定性硬复核（如广告法硬门禁）
    verify_review_verdict: Callable[..., Any] | None = None

    def to_summary(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "default_agent_type": self.default_agent_type,
            "default_playbook_id": self.default_playbook_id,
            "roles": sorted(self.profiles.keys()),
            "tools": [spec.name for spec in self.tools],
            "playbooks": [pb.to_summary() for pb in self.playbooks],
        }
