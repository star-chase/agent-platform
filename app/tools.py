"""内置工具注册表与默认 ToolRegistry（Phase 0 升级）。

向后兼容契约：
- 保留 `TOOLS`（name -> callable）、`tools`（OpenAI Function Calling schema 列表）、
  `get_tool_descriptions()`、`REQUEST_APPROVAL_TOOL`，确保所有既有调用与单测零破坏；
- `DEFAULT_TOOL_REGISTRY` 与 `TOOLS` / `tools` 双向同步，承载 Pydantic 校验、副作用分级、
  确定性策略拦截、单工具超时以及外部工具（DeepSeek Search/Fetch、MCP）统一管理；
- `calculator` 已升级为基于 AST 白名单的安全求值器（`app/safe_math.py`），彻底移除 `eval()`；
- `search` 保留 4 条离线本地词典以兼容现有 310 项测试与离线 Evals；实时上网请使用
  `deepseek_web_search` 与 `deepseek_web_fetch`。
"""

from __future__ import annotations

from typing import Any, Callable, Dict

from pydantic import BaseModel, Field

from app.deepseek_tools import (
    build_deepseek_tool_specs,
    deepseek_web_fetch,
    deepseek_web_search,
)
from app.safe_math import UnsafeExpressionError, safe_eval_math
from app.tool_runtime import SideEffectLevel, ToolRegistry, ToolSpec


class CalculatorInput(BaseModel):
    expression: str = Field(
        ...,
        min_length=1,
        max_length=500,
        description="要计算的数学表达式，如 '2 + 3 * 4' 或 'round(15000 / 320, 2)'",
    )


class LocalSearchInput(BaseModel):
    query: str = Field(
        ...,
        min_length=1,
        description="搜索关键词，比如 '北京'",
    )


def calculator(expression: str) -> str:
    """安全计算数学表达式（基于 AST 白名单，禁止代码注入）。

    Args:
        expression: 数学表达式，如 "2 + 3 * 4" 或 "round(15000 / 320, 2)"

    Returns:
        计算结果或错误信息
    """
    try:
        result = safe_eval_math(expression)
        return f"计算结果: {result}"
    except (UnsafeExpressionError, ZeroDivisionError, ArithmeticError, ValueError) as exc:
        return f"计算错误: {exc}"


def search(query: str) -> str:
    """模拟搜索引擎查询（离线本地词典，保留给离线测试与演示）。

    Args:
        query: 搜索关键词

    Returns:
        搜索结果
    """
    mock_db = {
        "北京": "北京是中国的首都，人口约2100万",
        "上海": "上海是中国最大的城市，人口约2500万",
        "Python": "Python 是一种高级编程语言，由 Guido van Rossum 于1991年创建",
        "Agent": "Agent 是一种能够感知环境并采取行动以实现目标的实体",
    }
    hits = [value for key, value in mock_db.items() if key in query]
    if hits:
        return "\n".join(hits)
    return mock_db.get(query, f"未找到关于 '{query}' 的信息")


# 阶段 6-D：控制面工具（不是业务工具）。
# 它没有 Python 实现 —— 执行器会拦截这次调用，把任务停下来等人类批准，
# 而不是像业务工具那样"执行并返回结果"。
REQUEST_APPROVAL_TOOL = {
    "type": "function",
    "function": {
        "name": "request_human_approval",
        "description": (
            "在执行不可逆或对外的动作（对外发布、发邮件/消息、花钱、删数据、写外部系统）之前，"
            "先请求人类批准。调用后本任务会暂停，等人类批准或拒绝。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "为什么这一步需要人类批准"},
                "proposed_action": {"type": "string", "description": "你打算具体做什么"},
            },
            "required": ["reason", "proposed_action"],
        },
    },
}


# 向后兼容的全局映射与 schema 列表（由 DEFAULT_TOOL_REGISTRY 统一维护）
TOOLS: Dict[str, Callable[..., Any]] = {}
tools: list[dict[str, Any]] = []

DEFAULT_TOOL_REGISTRY = ToolRegistry(legacy_tools=TOOLS, legacy_schemas=tools)


def _register_builtin_tools() -> None:
    DEFAULT_TOOL_REGISTRY.register(
        ToolSpec(
            name="calculator",
            description="安全计算数学表达式（支持四则、乘方与 round/sqrt/log/min/max 等常用函数），如 '2 + 3 * 4'",
            handler=calculator,
            input_model=CalculatorInput,
            side_effect=SideEffectLevel.READ_ONLY,
            timeout_s=5.0,
            requires_approval=False,
            source="builtin",
            tags=("math", "analysis"),
        )
    )
    DEFAULT_TOOL_REGISTRY.register(
        ToolSpec(
            name="search",
            description="搜索本地示例关键词（离线测试词典），比如 '北京'",
            handler=search,
            input_model=LocalSearchInput,
            side_effect=SideEffectLevel.READ_ONLY,
            timeout_s=5.0,
            requires_approval=False,
            source="builtin",
            tags=("mock", "offline"),
        )
    )
    for spec in build_deepseek_tool_specs():
        DEFAULT_TOOL_REGISTRY.register(spec)


_register_builtin_tools()


def get_tool_descriptions() -> str:
    """生成工具描述文本，用于 LLM 提示词。"""
    descriptions = []
    for name in DEFAULT_TOOL_REGISTRY.list_names():
        spec = DEFAULT_TOOL_REGISTRY.get_spec(name)
        if spec is not None:
            short_desc = spec.description.strip().splitlines()[0]
        else:
            func = TOOLS.get(name)
            doc = func.__doc__.strip() if func and func.__doc__ else "无描述"
            short_desc = doc.splitlines()[0]
        descriptions.append(f"- {name}: {short_desc}")
    return "\n".join(descriptions)


__all__ = [
    "DEFAULT_TOOL_REGISTRY",
    "REQUEST_APPROVAL_TOOL",
    "TOOLS",
    "calculator",
    "deepseek_web_fetch",
    "deepseek_web_search",
    "get_tool_descriptions",
    "search",
    "tools",
]
