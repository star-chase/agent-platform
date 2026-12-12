"""可选 API Key 鉴权与品牌级租户隔离（Phase 5）。

设计原则：
1. **默认零门槛**：当 `API_AUTH_KEYS` 未配置时鉴权关闭，本地开发与全部历史测试 100% 无侵入通过；
2. **恒定时间比对**：采用 `hmac.compare_digest` 防止计时侧信道；
3. **支持浏览器 SSE**：支持 `Authorization: Bearer <key>`、`X-API-Key: <key>` 与 `?api_key=<key>`（供原生 `EventSource` 使用）；
4. **品牌级租户隔离（Tenant / brand_id Isolation）**：
   - 每个 API Key 可绑定 `allowed_brands`（如 `["brand_lumi"]` 或 `["*"]`）；
   - 受限租户访问或提交非授权 `brand_id` 的工作流、记忆、合规扫描或素材上传时，直接返回 HTTP 403。
"""

from __future__ import annotations

import hmac
import json
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request


@dataclass(frozen=True)
class AuthPrincipal:
    tenant_id: str
    allowed_brands: frozenset[str]
    role: str = "operator"

    @property
    def is_wildcard(self) -> bool:
        return "*" in self.allowed_brands

    def allows_brand(self, brand_id: str | None) -> bool:
        if self.is_wildcard:
            return True
        if not brand_id or not str(brand_id).strip():
            return False
        return str(brand_id).strip() in self.allowed_brands

    def to_dict(self) -> dict[str, Any]:
        return {
            "tenant_id": self.tenant_id,
            "role": self.role,
            "allowed_brands": sorted(self.allowed_brands),
            "is_wildcard": self.is_wildcard,
        }


_PUBLIC_EXACT_PATHS = frozenset({
    "/",
    "/health",
    "/favicon.ico",
    "/docs",
    "/openapi.json",
    "/redoc",
    "/auth/me",
})


def is_public_path(path: str) -> bool:
    if path in _PUBLIC_EXACT_PATHS:
        return True
    if path.startswith("/assets/"):
        return True
    return False


def parse_api_auth_keys(raw: str | None) -> dict[str, AuthPrincipal]:
    """解析 `API_AUTH_KEYS` 环境变量。

    支持两种格式：
    1. JSON 对象映射：
       `{"sk-lumi": {"tenant_id": "lumi_team", "allowed_brands": ["brand_lumi"], "role": "operator"}}`
    2. 逗号分隔纯 Key 列表（默认通配符管理员）：
       `sk-admin-1,sk-admin-2`
    """
    if not raw or not raw.strip():
        return {}
    text = raw.strip()
    principals: dict[str, AuthPrincipal] = {}
    if text.startswith("{"):
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("API_AUTH_KEYS 若为 JSON 必须是对象映射 {api_key: {...}}")
        for key, cfg in parsed.items():
            k = str(key).strip()
            if not k:
                continue
            if isinstance(cfg, str):
                principals[k] = AuthPrincipal(
                    tenant_id=cfg.strip() or "tenant",
                    allowed_brands=frozenset({"*"}),
                )
            elif isinstance(cfg, dict):
                tenant_id = str(cfg.get("tenant_id") or "tenant").strip()
                role = str(cfg.get("role") or "operator").strip()
                raw_brands = cfg.get("allowed_brands")
                if raw_brands is None:
                    brands = frozenset({"*"})
                elif isinstance(raw_brands, str):
                    brands = frozenset({raw_brands.strip()}) if raw_brands.strip() else frozenset()
                else:
                    brands = frozenset(
                        str(b).strip() for b in raw_brands if str(b).strip()
                    )
                principals[k] = AuthPrincipal(
                    tenant_id=tenant_id,
                    allowed_brands=brands,
                    role=role,
                )
            else:
                raise ValueError(f"API_AUTH_KEYS 中键 '{k[:4]}...' 配置无效")
        return principals

    for idx, token in enumerate(text.split(","), start=1):
        k = token.strip()
        if not k:
            continue
        principals[k] = AuthPrincipal(
            tenant_id=f"admin_{idx}",
            allowed_brands=frozenset({"*"}),
            role="admin",
        )
    return principals


def extract_api_key(request: Request) -> str | None:
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token
    header_key = (request.headers.get("x-api-key") or "").strip()
    if header_key:
        return header_key
    query_key = (request.query_params.get("api_key") or "").strip()
    if query_key:
        return query_key
    return None


def authenticate_key(provided: str | None, raw_keys: str | None) -> AuthPrincipal | None:
    """校验 API Key；返回匹配的 AuthPrincipal，未匹配返回 None。"""
    if not provided:
        return None
    principals = parse_api_auth_keys(raw_keys)
    matched: AuthPrincipal | None = None
    for expected_key, principal in principals.items():
        if hmac.compare_digest(provided, expected_key):
            matched = principal
    return matched


def get_request_principal(request: Request) -> AuthPrincipal | None:
    return getattr(request.state, "auth_principal", None)


def enforce_brand_access(
    principal: AuthPrincipal | None,
    brand_id: str | None,
    *,
    allow_unscoped_when_wildcard: bool = True,
) -> None:
    """品牌租户越权防护：未开启鉴权或通配符角色放行；受限租户只能操作授权 brand_id。"""
    if principal is None:
        return
    if principal.is_wildcard:
        if allow_unscoped_when_wildcard:
            return
    if not brand_id or not str(brand_id).strip():
        if principal.is_wildcard:
            return
        raise HTTPException(
            status_code=403,
            detail=(
                f"当前租户（{principal.tenant_id}）仅允许操作授权品牌"
                f" {sorted(principal.allowed_brands)}，必须显式指定 brand_id。"
            ),
        )
    if not principal.allows_brand(brand_id):
        raise HTTPException(
            status_code=403,
            detail=(
                f"越权拒绝：租户 '{principal.tenant_id}' 无权访问品牌 '{brand_id}'。"
            ),
        )
