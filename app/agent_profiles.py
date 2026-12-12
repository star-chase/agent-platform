"""Agent 角色档案（阶段 5-E + Phase 0 通配权限升级）：按 `agent_type` 给执行者不同的 system prompt 和工具集。

为什么不让所有 Agent 都用全部工具？（阶段 5 思考题 23，面试高频）
1. 工具越多，LLM 选错工具的概率越高（选择过载）；
2. 角色专注度：writer 若拿到 search，就可能忍不住去搜新资料，偏离
   "基于上游结果写作"的职责；
3. 权限最小化，和安全原则一致；
4. 工具 schema 本身占 token，白花钱。

Phase 0 升级：
- `AgentProfile.tools` 支持精确工具名与 glob 通配符（如 `mcp__rag__*`、`deepseek_*`），
  这样动态注册的外部 MCP 工具和领域工具无需逐一硬编码就能按最小权限分配给指定角色。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from app.tool_runtime import match_tool_patterns
from app.tools import DEFAULT_TOOL_REGISTRY, TOOLS

DEFAULT_AGENT_TYPE = "researcher"


@dataclass(frozen=True)
class AgentProfile:
    """一个角色的完整设定。"""

    name: str
    system_prompt: str
    tools: tuple[str, ...]  # 工具名或通配符模式（如 "mcp__rag__*"）；空元组表示不给业务工具
    model_tier: str = "balanced"  # Phase 1：模型能力档位（reasoning / balanced / fast）


AGENT_PROFILES: dict[str, AgentProfile] = {
    # 调研员——默认只给离线 search（保持既有测试与离线 Evals 行为稳定）
    "researcher": AgentProfile(
        name="researcher",
        system_prompt=(
            "你是一名调研员，擅长搜集和核实信息。"
            "请使用 search 工具查找事实性信息，并在回答中说明信息来源与不确定性。"
            "不要编造数据；查不到就明确说查不到。"
        ),
        tools=("search",),
        model_tier="fast",
    ),
    "analyst": AgentProfile(
        name="analyst",
        system_prompt=(
            "你是一名分析师，擅长基于已有数据做量化对比、推算和趋势判断。"
            "优先使用上游提供的材料；需要精确计算时调用 calculator。"
            "结论要给出依据，不确定的地方要标注。"
        ),
        tools=("calculator", "search"),
        model_tier="reasoning",
    ),
    "writer": AgentProfile(
        name="writer",
        system_prompt=(
            "你是一名报告撰写者。请把上游给出的结论组织成结构清晰、语言专业的报告，"
            "只使用上游提供的事实和数字，不要自行引入新数据，也不要调用任何工具。"
        ),
        tools=(),
        model_tier="balanced",
    ),
}


def resolve_profile_tools(
    profile: AgentProfile,
    available_tools: Iterable[str] | None = None,
) -> tuple[str, ...]:
    """把角色的工具声明（精确名 + 通配符模式）解析为当前实际可用的工具名元组。"""
    if not profile.tools:
        return ()
    available = (
        list(available_tools)
        if available_tools is not None
        else DEFAULT_TOOL_REGISTRY.list_names() or list(TOOLS.keys())
    )
    return tuple(match_tool_patterns(profile.tools, available))


def get_profile(agent_type: str | None) -> AgentProfile:
    """按 agent_type 取角色档案；未知或缺失时回退到默认角色（不能让调度因此崩掉）。"""
    if agent_type and agent_type in AGENT_PROFILES:
        return AGENT_PROFILES[agent_type]
    return AGENT_PROFILES[DEFAULT_AGENT_TYPE]
