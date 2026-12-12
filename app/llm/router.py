"""按角色 / 能力档位解析模型路由与降级链（Phase 1 ModelRouter）。"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.config import Settings, get_settings
from app.llm.types import ModelRoute, ProtocolType

logger = logging.getLogger(__name__)


def _provider_defaults(provider: str, settings: Settings) -> tuple[ProtocolType, str, str | None, str]:
    """根据 provider 名称推导默认 (protocol, base_url, api_key, model)。"""
    key = provider.strip().lower()
    if key == "anthropic":
        return (
            ProtocolType.ANTHROPIC,
            settings.anthropic_base_url,
            settings.anthropic_api_key,
            settings.anthropic_model,
        )
    if key == "deepseek_anthropic":
        return (
            ProtocolType.ANTHROPIC,
            settings.deepseek_anthropic_base_url,
            settings.deepseek_api_key,
            settings.deepseek_model,
        )
    if key == "openai":
        return (
            ProtocolType.OPENAI,
            settings.openai_base_url,
            settings.openai_api_key,
            settings.openai_model,
        )
    # 默认归入 deepseek（OpenAI 兼容 O/）
    return (
        ProtocolType.OPENAI,
        settings.deepseek_base_url,
        settings.deepseek_api_key,
        settings.deepseek_model,
    )


def route_from_dict(raw: dict[str, Any], settings: Settings) -> ModelRoute:
    provider = str(raw.get("provider") or settings.llm_default_provider or "deepseek").strip()
    default_proto, default_base, default_key, default_model = _provider_defaults(provider, settings)

    raw_proto = raw.get("protocol")
    if raw_proto:
        protocol = ProtocolType(str(raw_proto).strip().lower())
    else:
        protocol = default_proto

    return ModelRoute(
        provider=provider,
        protocol=protocol,
        model=str(raw.get("model") or default_model),
        base_url=str(raw.get("base_url") or default_base),
        api_key=raw.get("api_key") if raw.get("api_key") is not None else default_key,
        max_tokens=int(raw.get("max_tokens") or settings.llm_default_max_tokens),
        temperature=raw.get("temperature"),
        timeout_seconds=float(raw.get("timeout_seconds") or settings.llm_timeout_seconds),
        anthropic_version=str(raw.get("anthropic_version") or settings.anthropic_version),
        enable_prompt_cache=bool(raw.get("enable_prompt_cache", True)),
        extra_headers={str(k): str(v) for k, v in (raw.get("extra_headers") or {}).items()},
    )


def _parse_route_entries(entry: Any, settings: Settings) -> list[ModelRoute]:
    if isinstance(entry, dict):
        return [route_from_dict(entry, settings)]
    if isinstance(entry, list):
        routes: list[ModelRoute] = []
        for item in entry:
            if isinstance(item, dict):
                try:
                    routes.append(route_from_dict(item, settings))
                except (ValueError, TypeError) as exc:
                    logger.warning("invalid_llm_route_entry", extra={"error": str(exc)})
        return routes
    return []


class ModelRouter:
    """按 `role`（精确角色）> `tier`（能力档位）> 默认路由 解析主路由与降级链。"""

    def __init__(
        self,
        *,
        default_route: ModelRoute,
        role_routes: dict[str, list[ModelRoute]] | None = None,
        global_fallbacks: list[ModelRoute] | None = None,
    ) -> None:
        self.default_route = default_route
        self.role_routes = dict(role_routes or {})
        self.global_fallbacks = list(global_fallbacks or [])

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> ModelRouter:
        cfg = settings or get_settings()
        default_provider = (cfg.llm_default_provider or "deepseek").strip()
        default_route = route_from_dict({"provider": default_provider}, cfg)

        role_routes: dict[str, list[ModelRoute]] = {}
        if cfg.llm_role_routes:
            try:
                parsed = json.loads(cfg.llm_role_routes)
                if isinstance(parsed, dict):
                    for key, value in parsed.items():
                        routes = _parse_route_entries(value, cfg)
                        if routes:
                            role_routes[str(key)] = routes
            except json.JSONDecodeError as exc:
                logger.error("llm_role_routes_invalid_json", extra={"error": str(exc)})

        global_fallbacks: list[ModelRoute] = []
        if cfg.llm_fallback_routes:
            try:
                parsed_fb = json.loads(cfg.llm_fallback_routes)
                global_fallbacks = _parse_route_entries(parsed_fb, cfg)
            except json.JSONDecodeError as exc:
                logger.error("llm_fallback_routes_invalid_json", extra={"error": str(exc)})

        return cls(
            default_route=default_route,
            role_routes=role_routes,
            global_fallbacks=global_fallbacks,
        )

    def resolve(
        self,
        *,
        role: str | None = None,
        tier: str | None = None,
        override_model: str | None = None,
    ) -> list[ModelRoute]:
        """返回去重后的有序候选路由链 [primary, fallback1, ...]。"""
        primary_chain: list[ModelRoute] = []
        if role and role in self.role_routes:
            primary_chain.extend(self.role_routes[role])
        elif tier and tier in self.role_routes:
            primary_chain.extend(self.role_routes[tier])
        else:
            primary_chain.append(self.default_route)

        if override_model and primary_chain:
            first = primary_chain[0]
            if first.model != override_model:
                primary_chain[0] = ModelRoute(
                    provider=first.provider,
                    protocol=first.protocol,
                    model=override_model,
                    base_url=first.base_url,
                    api_key=first.api_key,
                    max_tokens=first.max_tokens,
                    temperature=first.temperature,
                    timeout_seconds=first.timeout_seconds,
                    anthropic_version=first.anthropic_version,
                    enable_prompt_cache=first.enable_prompt_cache,
                    extra_headers=dict(first.extra_headers),
                )

        deduped: list[ModelRoute] = []
        seen: set[tuple[str, str, str]] = set()
        for candidate in [*primary_chain, *self.global_fallbacks]:
            if candidate.route_key in seen:
                continue
            seen.add(candidate.route_key)
            deduped.append(candidate)
        return deduped
