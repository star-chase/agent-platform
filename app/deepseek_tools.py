"""DeepSeek 官方网页搜索与网页抓取工具（Phase 0）。

严格对齐 DeepSeek API 官方端点契约：
- 网页搜索：POST {deepseek_base_url}/tools/search
  入参：query (1~128), count (1~50), need_content (bool), ori_question (1~128), localization
  出参：results[{title, url, snippet, summary, content, rerank_score, ...}]
- 网页抓取：POST {deepseek_base_url}/tools/fetch
  入参：url (1~8192, http/https, 不含用户名密码)
  出参：{title, content (Markdown)}

全部工具默认归类为 READ_ONLY，失败一律 fail-soft 返回可读错误文本，不拖垮 Worker。
"""

from __future__ import annotations

import logging
import os
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field, field_validator

from app.config import get_settings
from app.tool_runtime import SideEffectLevel, ToolSpec

logger = logging.getLogger(__name__)


class DeepSeekSearchInput(BaseModel):
    query: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="搜索关键词，支持 site:、-site: 和引号精确匹配（1~128 字符）",
    )
    count: int = Field(
        default=5,
        ge=1,
        le=50,
        description="返回结果条数（1~50，默认 5）",
    )
    need_content: bool = Field(
        default=False,
        description="是否在搜索结果中直接附带网页正文（默认 false；建议先筛选再调 deepseek_web_fetch）",
    )
    ori_question: str | None = Field(
        default=None,
        max_length=128,
        description="可选：触发搜索的原始问题（1~128 字符），有助于优化搜索意图",
    )
    localization: str | None = Field(
        default=None,
        description="可选：用于本地化搜索的 IP 地址",
    )

    @field_validator("query", mode="after")
    @classmethod
    def _query_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("query 不能为空白字符")
        return stripped

    @field_validator("ori_question", "localization", mode="after")
    @classmethod
    def _optional_blank_to_none(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class DeepSeekFetchInput(BaseModel):
    url: str = Field(
        ...,
        min_length=1,
        max_length=8192,
        description="要抓取的网页 URL（仅支持 http/https，且不能包含用户名或密码）",
    )

    @field_validator("url", mode="after")
    @classmethod
    def _validate_http_url(cls, value: str) -> str:
        stripped = value.strip()
        parsed = urlparse(stripped)
        if parsed.scheme not in ("http", "https"):
            raise ValueError("url 必须使用 http 或 https 协议")
        if not parsed.hostname:
            raise ValueError("url 必须包含有效主机名")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("url 不能包含用户名或密码")
        return stripped


def build_safe_httpx_client(timeout: float = 30.0) -> httpx.Client:
    """构造容错的 httpx.Client。

    WSL/Linux 环境下常见 `NO_PROXY=localhost,127.0.0.1,::1`（未加方括号的 IPv6），
    会触发 httpx 内部 `InvalidURL: Invalid port: ':1]'`。捕获该异常后显式透传代理环境变量
    并关闭 trust_env，避免环境配置细节把工具直接打崩。
    """
    try:
        return httpx.Client(timeout=timeout)
    except httpx.InvalidURL:
        proxy = (
            os.environ.get("HTTPS_PROXY")
            or os.environ.get("https_proxy")
            or os.environ.get("HTTP_PROXY")
            or os.environ.get("http_proxy")
        )
        return httpx.Client(timeout=timeout, proxy=proxy or None, trust_env=False)


def _deepseek_headers_and_base() -> tuple[dict[str, str] | None, str, float]:
    settings = get_settings()
    api_key = settings.deepseek_api_key
    base_url = settings.deepseek_base_url.rstrip("/")
    timeout = float(settings.deepseek_tools_timeout_seconds)
    if not api_key:
        return None, base_url, timeout
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    return headers, base_url, timeout


def _format_http_error(tool_label: str, response: httpx.Response) -> str:
    detail = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            err = body.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err)
            else:
                detail = str(body.get("message") or body.get("detail") or body)
    except Exception:  # noqa: BLE001
        detail = response.text.strip()[:300]
    detail = detail[:300]
    return f"错误：{tool_label}调用失败（HTTP {response.status_code}）：{detail or '未知错误'}"


def _format_search_results(query: str, data: dict[str, Any]) -> str:
    results = data.get("results")
    if not isinstance(results, list) or not results:
        return f"未搜索到关于 '{query}' 的相关网页结果。"

    lines = [f"搜索词：{query}（共返回 {len(results)} 条结果）"]
    for idx, item in enumerate(results, start=1):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "无标题").strip()
        url = str(item.get("url") or "").strip()
        score = item.get("rerank_score")
        published = item.get("published_at") or item.get("publish_time") or item.get("date")
        summary = str(item.get("summary") or "").strip()
        snippet = str(item.get("snippet") or "").strip()
        content = str(item.get("content") or "").strip()

        meta_parts: list[str] = []
        if score is not None:
            meta_parts.append(f"score={score}")
        if published:
            meta_parts.append(f"date={published}")
        meta = f" ({', '.join(meta_parts)})" if meta_parts else ""

        lines.append(f"\n[{idx}] {title}{meta}")
        if url:
            lines.append(f"URL: {url}")
        body_summary = summary or snippet
        if body_summary:
            lines.append(f"摘要: {body_summary}")
        if content:
            lines.append(f"正文:\n{content}")

    return "\n".join(lines)


def deepseek_web_search(
    query: str,
    count: int = 5,
    need_content: bool = False,
    ori_question: str | None = None,
    localization: str | None = None,
    *,
    http_client: httpx.Client | None = None,
) -> str:
    """调用 DeepSeek 官方网页搜索 API（POST /v1/tools/search）并返回带 URL 引用的结构化结果。"""
    headers, base_url, timeout = _deepseek_headers_and_base()
    if headers is None:
        return "错误：未配置 DEEPSEEK_API_KEY，无法调用 DeepSeek 网页搜索工具。"

    payload: dict[str, Any] = {
        "query": query,
        "count": count,
        "need_content": need_content,
    }
    if ori_question is not None:
        payload["ori_question"] = ori_question
    if localization is not None:
        payload["localization"] = localization

    endpoint = f"{base_url}/tools/search"
    owned_client = http_client is None
    client = http_client or build_safe_httpx_client(timeout=timeout)
    try:
        response = client.post(endpoint, headers=headers, json=payload)
        if response.status_code != 200:
            return _format_http_error("DeepSeek 网页搜索", response)
        data = response.json()
        if not isinstance(data, dict):
            return "错误：DeepSeek 网页搜索返回了非 JSON 对象响应。"
        return _format_search_results(query, data)
    except httpx.TimeoutException:
        return f"错误：DeepSeek 网页搜索请求超时（>{timeout}s）。"
    except httpx.HTTPError as exc:
        return f"错误：DeepSeek 网页搜索网络异常：{exc}"
    except ValueError as exc:
        return f"错误：DeepSeek 网页搜索响应解析失败：{exc}"
    finally:
        if owned_client:
            client.close()


def deepseek_web_fetch(
    url: str,
    *,
    http_client: httpx.Client | None = None,
) -> str:
    """调用 DeepSeek 官方网页抓取 API（POST /v1/tools/fetch）并返回 Markdown 正文。"""
    headers, base_url, timeout = _deepseek_headers_and_base()
    if headers is None:
        return "错误：未配置 DEEPSEEK_API_KEY，无法调用 DeepSeek 网页抓取工具。"

    endpoint = f"{base_url}/tools/fetch"
    owned_client = http_client is None
    client = http_client or build_safe_httpx_client(timeout=timeout)
    try:
        response = client.post(endpoint, headers=headers, json={"url": url})
        if response.status_code != 200:
            return _format_http_error("DeepSeek 网页抓取", response)
        data = response.json()
        if not isinstance(data, dict):
            return "错误：DeepSeek 网页抓取返回了非 JSON 对象响应。"
        title = str(data.get("title") or "").strip()
        content = str(data.get("content") or "").strip()
        if not content:
            return f"网页抓取完成，但未提取到正文内容（URL: {url}，标题: {title or '无'}）。"
        header = f"# {title}\nURL: {url}\n\n" if title else f"URL: {url}\n\n"
        return header + content
    except httpx.TimeoutException:
        return f"错误：DeepSeek 网页抓取请求超时（>{timeout}s）。"
    except httpx.HTTPError as exc:
        return f"错误：DeepSeek 网页抓取网络异常：{exc}"
    except ValueError as exc:
        return f"错误：DeepSeek 网页抓取响应解析失败：{exc}"
    finally:
        if owned_client:
            client.close()


def build_deepseek_tool_specs() -> tuple[ToolSpec, ToolSpec]:
    """构造 DeepSeek Search / Fetch 的标准 ToolSpec。"""
    timeout = float(get_settings().deepseek_tools_timeout_seconds)
    search_spec = ToolSpec(
        name="deepseek_web_search",
        description=(
            "使用 DeepSeek 官方搜索引擎检索实时网页，支持 site:/-site:/引号语法，"
            "返回带标题、URL、相关性评分与摘要的结构化结果。"
        ),
        handler=deepseek_web_search,
        input_model=DeepSeekSearchInput,
        side_effect=SideEffectLevel.READ_ONLY,
        timeout_s=timeout,
        requires_approval=False,
        source="deepseek",
        tags=("web", "search", "research"),
    )
    fetch_spec = ToolSpec(
        name="deepseek_web_fetch",
        description=(
            "使用 DeepSeek 官方网页抓取接口获取指定 URL 的标题与 Markdown 正文，"
            "适合深度阅读竞品落地页、行业报告或平台规则文档。"
        ),
        handler=deepseek_web_fetch,
        input_model=DeepSeekFetchInput,
        side_effect=SideEffectLevel.READ_ONLY,
        timeout_s=timeout,
        requires_approval=False,
        source="deepseek",
        tags=("web", "fetch", "research"),
    )
    return search_spec, fetch_spec
