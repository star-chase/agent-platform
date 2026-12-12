"""默认通用领域包（general）：向后兼容既有 3 角色与全部历史单测。"""

from app.agent_profiles import AGENT_PROFILES, DEFAULT_AGENT_TYPE
from app.domains.base import DomainPack
from app.playbooks import DEFAULT_PLAYBOOK_REGISTRY

GENERAL_DOMAIN_PACK = DomainPack(
    name="general",
    title="通用多 Agent 编排",
    description="默认通用调研/分析/撰写三角色工作流，完全兼容平台历史行为与离线 Evals。",
    profiles=dict(AGENT_PROFILES),
    default_agent_type=DEFAULT_AGENT_TYPE,
    tools=(),
    playbooks=(DEFAULT_PLAYBOOK_REGISTRY.get("general_research_review"),),
    default_playbook_id="general_research_review",
)
