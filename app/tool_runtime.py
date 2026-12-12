"""生产级工具运行时（Phase 0 Tool Runtime）。

把工具调用从“裸字典 + 无校验直接执行”升级为可控的 Harness 工具管线：
  1. ToolSpec：声明输入 Pydantic Schema、副作用等级（read_only / write_internal / external_side_effect）、
     单工具超时上限、是否强制人工审批与来源标签；
  2. 确定性策略门（PreExecuteHook）：遵循单调优先级 DENY > REQUIRE_APPROVAL > ALLOW，
     命中 external_side_effect 或 requires_approval=True 时由引擎强制挂起 HITL，不再赌 LLM 自觉；
  3. 一次性动作签名（tool_call_signature）：人工批准后仅放行完全一致的 (tool_name, args) 一次，
     防止模型批准后篡改参数（如调大预算）绕过审批；
  4. 非阻塞超时隔离与 contextvars 透传：单工具超时立即 fail-soft 返回错误文本，不拖死 worker；
  5. 向后兼容桥接：与 app.tools.TOOLS / tools 保持双向同步，确保既有单测 monkeypatch 零破坏。
"""

from __future__ import annotations

import contextvars
import fnmatch
import hashlib
import json
import logging
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)


class SideEffectLevel(str, Enum):
    """工具副作用分级，用于确定性权限管控与审计。"""

    READ_ONLY = "read_only"
    WRITE_INTERNAL = "write_internal"
    EXTERNAL_SIDE_EFFECT = "external_side_effect"


class PolicyAction(str, Enum):
    """Pre-Execute 策略决策（单调优先级：DENY > REQUIRE_APPROVAL > ALLOW）。"""

    ALLOW = "allow"
    REQUIRE_APPROVAL = "require_approval"
    DENY = "deny"


_POLICY_PRECEDENCE: dict[PolicyAction, int] = {
    PolicyAction.ALLOW: 0,
    PolicyAction.REQUIRE_APPROVAL: 1,
    PolicyAction.DENY: 2,
}


@dataclass(frozen=True)
class ToolPolicyDecision:
    action: PolicyAction
    reason: str = ""
    policy_name: str = ""


@dataclass(frozen=True)
class ToolExecutionContext:
    """工具执行上下文，供策略钩子、审计日志与审批签名核对使用。"""

    task_id: str | None = None
    workflow_id: str | None = None
    node_id: str | None = None
    agent_type: str | None = None
    iteration: int = 0
    approved_signatures: frozenset[str] = frozenset()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolExecutionResult:
    """单次工具执行的标准化结果。"""

    ok: bool
    output: str
    tool_name: str
    validated_args: dict[str, Any]
    decision: ToolPolicyDecision
    duration_ms: int = 0
    timed_out: bool = False
    error: str | None = None


PreExecuteHook = Callable[["ToolSpec", dict[str, Any], ToolExecutionContext], ToolPolicyDecision | None]
PostExecuteHook = Callable[["ToolSpec", dict[str, Any], str, ToolExecutionContext], str]


def tool_call_signature(tool_name: str, tool_args: dict[str, Any]) -> str:
    """为 (tool_name, tool_args) 生成确定性签名，用于一次性审批绑定。"""
    canonical = json.dumps(
        {"tool": tool_name, "args": tool_args},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _inline_json_schema_refs(node: Any, defs: dict[str, Any]) -> Any:
    """内联 Pydantic 生成的 $defs 引用并去掉冗余 title，保持跨厂商 Schema 精简稳定。"""
    if isinstance(node, list):
        return [_inline_json_schema_refs(item, defs) for item in node]
    if not isinstance(node, dict):
        return node

    if "$ref" in node and isinstance(node["$ref"], str):
        ref = node["$ref"]
        if ref.startswith("#/$defs/"):
            target_name = ref.split("/", 2)[-1]
            if target_name in defs:
                resolved = _inline_json_schema_refs(defs[target_name], defs)
                extras = {
                    k: _inline_json_schema_refs(v, defs)
                    for k, v in node.items()
                    if k not in ("$ref", "title")
                }
                if isinstance(resolved, dict):
                    return {**resolved, **extras}
                return resolved

    cleaned: dict[str, Any] = {}
    for key, value in node.items():
        if key in ("$defs", "title"):
            continue
        cleaned[key] = _inline_json_schema_refs(value, defs)
    return cleaned


def pydantic_model_to_parameters_schema(model: type[BaseModel]) -> dict[str, Any]:
    """把 Pydantic BaseModel 转成 OpenAI/Anthropic 通用的 parameters JSON Schema。"""
    raw = model.model_json_schema()
    defs = raw.get("$defs") or {}
    cleaned = _inline_json_schema_refs(raw, defs)
    cleaned.setdefault("type", "object")
    cleaned.setdefault("properties", {})
    return cleaned


def _format_validation_error(tool_name: str, exc: ValidationError) -> str:
    details: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err.get("loc", ())) or "<root>"
        msg = err.get("msg", "参数不合法")
        details.append(f"{loc}: {msg}")
    return f"错误：工具 '{tool_name}' 参数校验失败（{'; '.join(details)}）。请按 schema 修正参数后重试。"


@dataclass(frozen=True)
class ToolSpec:
    """单个工具的完整声明。"""

    name: str
    description: str
    handler: Callable[..., Any]
    input_model: type[BaseModel] | None = None
    parameters_schema: dict[str, Any] | None = None
    side_effect: SideEffectLevel = SideEffectLevel.READ_ONLY
    timeout_s: float | None = 30.0
    requires_approval: bool = False
    source: str = "builtin"
    tags: tuple[str, ...] = ()

    def resolved_parameters_schema(self) -> dict[str, Any]:
        if self.parameters_schema is not None:
            return dict(self.parameters_schema)
        if self.input_model is not None:
            return pydantic_model_to_parameters_schema(self.input_model)
        return {"type": "object", "properties": {}}

    def to_openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.resolved_parameters_schema(),
            },
        }

    def validate_args(self, raw_args: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        if not isinstance(raw_args, dict):
            return None, f"错误：工具 '{self.name}' 参数必须是 JSON 对象。"
        if self.input_model is not None:
            try:
                validated = self.input_model.model_validate(raw_args)
            except ValidationError as exc:
                return None, _format_validation_error(self.name, exc)
            return validated.model_dump(), None

        schema = self.parameters_schema or {}
        required = schema.get("required") or []
        missing = [field_name for field_name in required if field_name not in raw_args]
        if missing:
            return None, (
                f"错误：工具 '{self.name}' 缺少必填参数：{', '.join(str(m) for m in missing)}。"
                "请补齐后重试。"
            )
        return dict(raw_args), None


def default_approval_policy(
    spec: ToolSpec,
    args: dict[str, Any],
    ctx: ToolExecutionContext,
) -> ToolPolicyDecision:
    """引擎内置安全策略：凡外部副作用或声明 requires_approval 的工具，未获一次性批准一律拦截。"""
    if not spec.requires_approval and spec.side_effect != SideEffectLevel.EXTERNAL_SIDE_EFFECT:
        return ToolPolicyDecision(PolicyAction.ALLOW, policy_name="side_effect_guard")

    sig = tool_call_signature(spec.name, args)
    if sig in ctx.approved_signatures:
        return ToolPolicyDecision(
            PolicyAction.ALLOW,
            reason="已匹配人工一次性批准签名",
            policy_name="side_effect_guard",
        )

    return ToolPolicyDecision(
        PolicyAction.REQUIRE_APPROVAL,
        reason=(
            f"策略拦截：工具 '{spec.name}' 属于高风险/外部副作用动作"
            f"（side_effect={spec.side_effect.value}），必须先由人类批准"
        ),
        policy_name="side_effect_guard",
    )


def match_tool_patterns(
    patterns: Iterable[str],
    available_names: Iterable[str],
) -> list[str]:
    """按确定顺序把精确名或通配符模式（如 `mcp__rag__*`）解析为具体工具名列表。"""
    pattern_list = list(patterns)
    if not pattern_list:
        return []
    matched: list[str] = []
    seen: set[str] = set()
    for name in available_names:
        if name in seen:
            continue
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in pattern_list):
            matched.append(name)
            seen.add(name)
    return matched


def _invoke_with_timeout(
    handler: Callable[..., Any],
    kwargs: dict[str, Any],
    timeout_s: float | None,
) -> tuple[bool, Any, bool]:
    """执行工具函数并施加可选超时。

    返回 (succeeded, value_or_exception, timed_out)。
    超时时不等待 daemon 线程退出，避免卡死外部 IO 拖死整个 worker。
    """
    if timeout_s is None or timeout_s <= 0:
        try:
            return True, handler(**kwargs), False
        except Exception as exc:  # noqa: BLE001
            return False, exc, False

    outcome: dict[str, Any] = {}
    done = threading.Event()
    ctx = contextvars.copy_context()

    def _runner() -> None:
        try:
            outcome["value"] = ctx.run(handler, **kwargs)
            outcome["ok"] = True
        except Exception as exc:  # noqa: BLE001
            outcome["error"] = exc
            outcome["ok"] = False
        finally:
            done.set()

    thread = threading.Thread(target=_runner, name="tool-exec", daemon=True)
    thread.start()
    if not done.wait(timeout=timeout_s):
        return False, TimeoutError(f"工具执行超时（超过 {timeout_s}s）"), True
    if outcome.get("ok"):
        return True, outcome.get("value"), False
    return False, outcome.get("error"), False


class ToolRegistry:
    """工具注册、Schema 投影、策略评估与受控执行中心。"""

    def __init__(
        self,
        *,
        pre_hooks: list[PreExecuteHook] | None = None,
        post_hooks: list[PostExecuteHook] | None = None,
        legacy_tools: dict[str, Callable[..., Any]] | None = None,
        legacy_schemas: list[dict[str, Any]] | None = None,
        cassette: Any = None,
    ) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._pre_hooks: list[PreExecuteHook] = (
            list(pre_hooks) if pre_hooks is not None else [default_approval_policy]
        )
        self._post_hooks: list[PostExecuteHook] = list(post_hooks or [])
        self._legacy_tools = legacy_tools
        self._legacy_schemas = legacy_schemas
        self._cassette = cassette

    def set_cassette(self, cassette: Any) -> None:
        """挂载或解除 Phase 4 外部工具录制/回放磁带。"""
        self._cassette = cassette

    def add_pre_hook(self, hook: PreExecuteHook) -> None:
        self._pre_hooks.append(hook)

    def add_post_hook(self, hook: PostExecuteHook) -> None:
        self._post_hooks.append(hook)

    def register(self, spec: ToolSpec, *, overwrite: bool = True) -> ToolSpec:
        if not overwrite and spec.name in self._specs:
            raise ValueError(f"工具 '{spec.name}' 已注册")
        self._specs[spec.name] = spec
        if self._legacy_tools is not None:
            self._legacy_tools[spec.name] = spec.handler
        if self._legacy_schemas is not None:
            schema = spec.to_openai_schema()
            for idx, existing in enumerate(self._legacy_schemas):
                if existing.get("function", {}).get("name") == spec.name:
                    self._legacy_schemas[idx] = schema
                    break
            else:
                self._legacy_schemas.append(schema)
        return spec

    def unregister(self, name: str) -> bool:
        existed = name in self._specs
        self._specs.pop(name, None)
        if self._legacy_tools is not None:
            existed = self._legacy_tools.pop(name, None) is not None or existed
        if self._legacy_schemas is not None:
            self._legacy_schemas[:] = [
                item for item in self._legacy_schemas
                if item.get("function", {}).get("name") != name
            ]
        return existed

    def unregister_by_source(self, source_prefix: str) -> list[str]:
        removed = [
            name for name, spec in list(self._specs.items())
            if spec.source == source_prefix or spec.source.startswith(f"{source_prefix}:")
        ]
        for name in removed:
            self.unregister(name)
        return removed

    def get_spec(self, name: str) -> ToolSpec | None:
        spec = self._specs.get(name)
        if spec is not None:
            if self._legacy_tools is not None and name not in self._legacy_tools:
                # 兼容旧测试 fixture 直接清空/还原 app.tools.TOOLS 的场景
                return None
            return spec
        if self._legacy_tools is not None and name in self._legacy_tools:
            handler = self._legacy_tools[name]
            schema_params = None
            description = (handler.__doc__ or "").strip().splitlines()[0] if handler.__doc__ else name
            if self._legacy_schemas is not None:
                for item in self._legacy_schemas:
                    fn = item.get("function") or {}
                    if fn.get("name") == name:
                        description = fn.get("description") or description
                        schema_params = fn.get("parameters")
                        break
            return ToolSpec(
                name=name,
                description=description,
                handler=handler,
                parameters_schema=schema_params,
                source="legacy",
            )
        return None

    def list_names(self) -> list[str]:
        names: list[str] = []
        seen: set[str] = set()
        if self._legacy_schemas is not None:
            for item in self._legacy_schemas:
                name = (item.get("function") or {}).get("name")
                if name and name not in seen:
                    if self._legacy_tools is None or name in self._legacy_tools:
                        names.append(name)
                        seen.add(name)
        for name in self._specs:
            if name not in seen and (self._legacy_tools is None or name in self._legacy_tools):
                names.append(name)
                seen.add(name)
        if self._legacy_tools is not None:
            for name in self._legacy_tools:
                if name not in seen:
                    names.append(name)
                    seen.add(name)
        return names

    def list_schemas(self, tool_patterns: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """返回 OpenAI Function Calling 兼容的 tools schema 列表，支持精确名与 glob 通配符。"""
        available_names = self.list_names()
        if tool_patterns is None:
            selected_names = available_names
        else:
            selected_names = match_tool_patterns(tool_patterns, available_names)

        legacy_by_name: dict[str, dict[str, Any]] = {}
        if self._legacy_schemas is not None:
            for item in self._legacy_schemas:
                name = (item.get("function") or {}).get("name")
                if name:
                    legacy_by_name[name] = item

        schemas: list[dict[str, Any]] = []
        for name in selected_names:
            if name in legacy_by_name:
                schemas.append(legacy_by_name[name])
                continue
            spec = self.get_spec(name)
            if spec is not None:
                schemas.append(spec.to_openai_schema())
        return schemas

    def _resolve_handler(self, spec: ToolSpec) -> Callable[..., Any]:
        # 默认注册表下尊重测试对 app.tools.TOOLS 的 monkeypatch.setitem
        if self._legacy_tools is not None and spec.name in self._legacy_tools:
            return self._legacy_tools[spec.name]
        return spec.handler

    def evaluate_policy(
        self,
        tool_name: str,
        raw_args: dict[str, Any],
        ctx: ToolExecutionContext | None = None,
    ) -> tuple[ToolSpec | None, dict[str, Any] | None, ToolPolicyDecision, str | None]:
        """校验参数并评估全部 PreExecuteHook（单调优先级：DENY > REQUIRE_APPROVAL > ALLOW）。"""
        spec = self.get_spec(tool_name)
        if spec is None:
            available = self.list_names()
            return (
                None,
                None,
                ToolPolicyDecision(PolicyAction.ALLOW),
                f"错误：工具 '{tool_name}' 不存在。可用工具：{available}",
            )

        validated_args, validation_err = spec.validate_args(raw_args)
        if validation_err is not None or validated_args is None:
            return spec, None, ToolPolicyDecision(PolicyAction.ALLOW), validation_err

        context = ctx or ToolExecutionContext()
        final_decision = ToolPolicyDecision(PolicyAction.ALLOW)
        for hook in self._pre_hooks:
            try:
                decision = hook(spec, validated_args, context)
            except Exception as exc:  # noqa: BLE001 —— 策略钩子抛错按 fail-closed 拒绝
                logger.error(
                    "tool_policy_hook_failed",
                    extra={"tool_name": spec.name, "error": str(exc)},
                    exc_info=True,
                )
                return (
                    spec,
                    validated_args,
                    ToolPolicyDecision(
                        PolicyAction.DENY,
                        reason=f"策略钩子执行异常（fail-closed）：{exc}",
                        policy_name=getattr(hook, "__name__", "pre_hook"),
                    ),
                    None,
                )
            if decision is None:
                continue
            if _POLICY_PRECEDENCE[decision.action] > _POLICY_PRECEDENCE[final_decision.action]:
                final_decision = decision

        return spec, validated_args, final_decision, None

    def execute(
        self,
        tool_name: str,
        raw_args: dict[str, Any],
        ctx: ToolExecutionContext | None = None,
        *,
        enforce_policy: bool = True,
    ) -> ToolExecutionResult:
        """走完整工具管线执行工具，始终 fail-soft 返回 ToolExecutionResult（不抛未捕获业务异常）。"""
        context = ctx or ToolExecutionContext()
        started = time.perf_counter()

        spec, validated_args, decision, validation_err = self.evaluate_policy(
            tool_name, raw_args, context
        )
        if validation_err is not None or spec is None or validated_args is None:
            return ToolExecutionResult(
                ok=False,
                output=validation_err or f"错误：工具 '{tool_name}' 不可用",
                tool_name=tool_name,
                validated_args={},
                decision=decision,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=validation_err,
            )

        if enforce_policy and decision.action == PolicyAction.DENY:
            msg = f"策略拒绝执行工具 '{spec.name}'：{decision.reason or '不符合安全策略'}"
            logger.warning(
                "tool_policy_denied",
                extra={"tool_name": spec.name, "policy": decision.policy_name, "reason": decision.reason},
            )
            return ToolExecutionResult(
                ok=False,
                output=msg,
                tool_name=spec.name,
                validated_args=validated_args,
                decision=decision,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=msg,
            )

        if enforce_policy and decision.action == PolicyAction.REQUIRE_APPROVAL:
            msg = f"需要人工审批：{decision.reason or spec.name}"
            return ToolExecutionResult(
                ok=False,
                output=msg,
                tool_name=spec.name,
                validated_args=validated_args,
                decision=decision,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=msg,
            )

        # Phase 4：外部非确定性工具磁带回放（本地确定性工具始终真实执行）
        if self._cassette is not None and self._cassette.should_replay_tool(spec.name):
            replayed_out, replayed_ok = self._cassette.replay_tool(spec.name, validated_args)
            return ToolExecutionResult(
                ok=replayed_ok,
                output=replayed_out,
                tool_name=spec.name,
                validated_args=validated_args,
                decision=decision,
                duration_ms=int((time.perf_counter() - started) * 1000),
                error=None if replayed_ok else replayed_out,
            )

        handler = self._resolve_handler(spec)
        succeeded, payload, timed_out = _invoke_with_timeout(handler, validated_args, spec.timeout_s)
        duration_ms = int((time.perf_counter() - started) * 1000)

        if not succeeded:
            if timed_out:
                err_text = f"工具 '{spec.name}' 执行超时（超过 {spec.timeout_s}s）"
            else:
                err_text = f"工具执行出错: {payload}"
            if self._cassette is not None and self._cassette.should_record_tool(spec.name):
                self._cassette.record_tool(spec.name, validated_args, err_text, ok=False)
            logger.warning(
                "tool_execution_failed",
                extra={
                    "tool_name": spec.name,
                    "source": spec.source,
                    "side_effect": spec.side_effect.value,
                    "duration_ms": duration_ms,
                    "timed_out": timed_out,
                    "error": str(payload),
                },
            )
            return ToolExecutionResult(
                ok=False,
                output=err_text,
                tool_name=spec.name,
                validated_args=validated_args,
                decision=decision,
                duration_ms=duration_ms,
                timed_out=timed_out,
                error=err_text,
            )

        output = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, default=str)
        if self._cassette is not None and self._cassette.should_record_tool(spec.name):
            self._cassette.record_tool(spec.name, validated_args, output, ok=True)
        for post_hook in self._post_hooks:
            try:
                output = post_hook(spec, validated_args, output, context)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "tool_post_hook_failed",
                    extra={"tool_name": spec.name, "error": str(exc)},
                )

        logger.info(
            "tool_executed",
            extra={
                "tool_name": spec.name,
                "source": spec.source,
                "side_effect": spec.side_effect.value,
                "duration_ms": duration_ms,
                "output_chars": len(output),
            },
        )
        return ToolExecutionResult(
            ok=True,
            output=output,
            tool_name=spec.name,
            validated_args=validated_args,
            decision=decision,
            duration_ms=duration_ms,
        )
