"""DomainPack 注册中心（Phase 3）。"""

from __future__ import annotations

from typing import Any

from app.agent_profiles import AGENT_PROFILES, DEFAULT_AGENT_TYPE, AgentProfile, get_profile
from app.domains.base import DomainPack
from app.playbooks import DEFAULT_PLAYBOOK_REGISTRY, PlaybookRegistry
from app.tool_runtime import ToolRegistry
from app.tools import DEFAULT_TOOL_REGISTRY


class DomainNotFoundError(ValueError):
    """请求的 domain 未注册。"""


class DomainRegistry:
    """统一管理所有 DomainPack，并在注册时自动同步工具、Playbook 与策略钩子。"""

    def __init__(
        self,
        *,
        tool_registry: ToolRegistry | None = None,
        playbook_registry: PlaybookRegistry | None = None,
    ) -> None:
        self._packs: dict[str, DomainPack] = {}
        self._tool_registry = tool_registry or DEFAULT_TOOL_REGISTRY
        self._playbook_registry = playbook_registry or DEFAULT_PLAYBOOK_REGISTRY

    def register(self, pack: DomainPack, *, overwrite: bool = True) -> DomainPack:
        if not overwrite and pack.name in self._packs:
            raise ValueError(f"DomainPack '{pack.name}' 已注册")
        self._packs[pack.name] = pack
        for tool_spec in pack.tools:
            self._tool_registry.register(tool_spec, overwrite=True)
        for playbook in pack.playbooks:
            self._playbook_registry.register(playbook, overwrite=True)
        for hook in pack.pre_hooks:
            self._tool_registry.add_pre_hook(hook)
        for hook in pack.post_hooks:
            self._tool_registry.add_post_hook(hook)
        return pack

    def get(self, domain_name: str) -> DomainPack:
        pack = self._packs.get(domain_name)
        if pack is None:
            raise DomainNotFoundError(
                f"领域包 '{domain_name}' 未注册。可用领域：{sorted(self._packs)}"
            )
        return pack

    def get_optional(self, domain_name: str | None) -> DomainPack | None:
        if not domain_name:
            return None
        return self._packs.get(domain_name)

    def list_domains(self) -> list[dict[str, Any]]:
        return [self._packs[name].to_summary() for name in sorted(self._packs)]

    def resolve_profile(
        self,
        domain_name: str | None,
        agent_type: str | None,
    ) -> AgentProfile:
        """按 domain 优先查找角色档案，找不到则回退到领域默认或通用默认角色。"""
        pack = self.get_optional(domain_name)
        if pack is not None:
            if agent_type and agent_type in pack.profiles:
                return pack.profiles[agent_type]
            if agent_type and agent_type in AGENT_PROFILES:
                return AGENT_PROFILES[agent_type]
            if pack.default_agent_type in pack.profiles:
                return pack.profiles[pack.default_agent_type]
        return get_profile(agent_type or DEFAULT_AGENT_TYPE)


DEFAULT_DOMAIN_REGISTRY = DomainRegistry()
