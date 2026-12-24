"""动态图 / Actor 运行时工具原语（ToolRuntime 强类型封装）。

任何 Actor 都可以通过这些工具在运行中：
- `actor_spawn`：动态拉起子节点；
- `actor_fork`：并行扇出变体分支；
- `actor_send`：向另一节点信箱发送定向消息 / 红队质询（objection）；
- `actor_read_inbox`：读取自己的未读消息；
- `actor_splice`：动态改图（受保护合规/审批门禁不可绕过、无环性硬检测）；
- `actor_cancel`：早停淘汰非受保护分支。
"""

from __future__ import annotations

import contextvars
import json
from contextlib import contextmanager
from typing import Any

from pydantic import BaseModel, Field

from app.actor.guardrails import ActorGuardrails, GuardrailViolationError
from app.actor.store import ActorGraphStore
from app.db import get_db_path
from app.tool_runtime import SideEffectLevel, ToolSpec

_ACTOR_CTX: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "actor_runtime_context", default=None
)


@contextmanager
def scoped_actor_context(
    *,
    workflow_id: str | None,
    node_id: str | None,
    guardrails: ActorGuardrails | None = None,
):
    if not workflow_id or not node_id:
        yield
        return
    token = _ACTOR_CTX.set({
        "workflow_id": workflow_id,
        "node_id": node_id,
        "guardrails": guardrails or ActorGuardrails(),
    })
    try:
        yield
    finally:
        _ACTOR_CTX.reset(token)


def _require_ctx() -> tuple[str, str, ActorGuardrails]:
    ctx = _ACTOR_CTX.get()
    if not ctx or not ctx.get("workflow_id") or not ctx.get("node_id"):
        raise GuardrailViolationError("NO_ACTOR_CONTEXT", "当前不在动态 Actor 执行上下文中")
    return str(ctx["workflow_id"]), str(ctx["node_id"]), ctx.get("guardrails") or ActorGuardrails()


class ActorSpawnInput(BaseModel):
    node_id: str = Field(..., min_length=1, max_length=64)
    description: str = Field(..., min_length=1, max_length=2000)
    agent_type: str | None = Field(default=None)
    depends_on: list[str] = Field(default_factory=list)
    generation: int = Field(default=0, ge=0)
    budget_quota_usd: float | None = Field(default=None, gt=0)


class ActorForkInput(BaseModel):
    branches: list[dict[str, Any]] = Field(..., min_length=1, max_length=6)
    generation: int = Field(default=0, ge=0)


class ActorSendInput(BaseModel):
    to_node_id: str = Field(..., min_length=1)
    msg_type: str = Field(default="mail", description="mail | feedback | objection | verdict | telemetry")
    payload: dict[str, Any] | str


class ActorSpliceInput(BaseModel):
    target_node_id: str = Field(..., min_length=1)
    new_node_id: str | None = Field(default=None)
    new_node_description: str | None = Field(default=None)
    new_node_agent_type: str | None = Field(default=None)
    add_depends_on: list[str] = Field(default_factory=list)
    remove_depends_on: list[str] = Field(default_factory=list)


class ActorCancelInput(BaseModel):
    target_node_id: str = Field(..., min_length=1)
    reason: str = Field(default="")


class ActorReadInboxInput(BaseModel):
    mark_read: bool = Field(default=True)


def _handle_spawn(
    node_id: str,
    description: str,
    agent_type: str | None = None,
    depends_on: list[str] | None = None,
    generation: int = 0,
    budget_quota_usd: float | None = None,
) -> str:
    try:
        wf_id, actor_id, rules = _require_ctx()
        created = ActorGraphStore(get_db_path()).spawn_node(
            wf_id,
            node_id=node_id,
            description=description,
            agent_type=agent_type,
            parent_node_id=actor_id,
            depends_on=depends_on or [actor_id],
            generation=generation,
            budget_quota_usd=budget_quota_usd,
            created_by_actor=actor_id,
            guardrails=rules,
        )
        return json.dumps({"ok": True, "node": created}, ensure_ascii=False)
    except GuardrailViolationError as exc:
        return json.dumps({"ok": False, "error_code": exc.code, "error": exc.message}, ensure_ascii=False)


def _handle_fork(branches: list[dict[str, Any]], generation: int = 0) -> str:
    try:
        wf_id, actor_id, rules = _require_ctx()
        created = ActorGraphStore(get_db_path()).fork_nodes(
            wf_id,
            parent_node_id=actor_id,
            branches=branches,
            generation=generation,
            guardrails=rules,
        )
        return json.dumps(
            {"ok": True, "forked_count": len(created), "nodes": [n["node_id"] for n in created]},
            ensure_ascii=False,
        )
    except GuardrailViolationError as exc:
        return json.dumps({"ok": False, "error_code": exc.code, "error": exc.message}, ensure_ascii=False)


def _handle_send(to_node_id: str, payload: dict[str, Any] | str, msg_type: str = "mail") -> str:
    try:
        wf_id, actor_id, _rules = _require_ctx()
        msg = ActorGraphStore(get_db_path()).send_message(
            wf_id,
            from_node_id=actor_id,
            to_node_id=to_node_id,
            msg_type=msg_type,
            payload=payload,
        )
        return json.dumps({"ok": True, "message_id": msg["id"]}, ensure_ascii=False)
    except GuardrailViolationError as exc:
        return json.dumps({"ok": False, "error_code": exc.code, "error": exc.message}, ensure_ascii=False)


def _handle_splice(
    target_node_id: str,
    new_node_id: str | None = None,
    new_node_description: str | None = None,
    new_node_agent_type: str | None = None,
    add_depends_on: list[str] | None = None,
    remove_depends_on: list[str] | None = None,
) -> str:
    try:
        wf_id, actor_id, rules = _require_ctx()
        updated = ActorGraphStore(get_db_path()).splice_node(
            wf_id,
            actor_node_id=actor_id,
            target_node_id=target_node_id,
            new_node_id=new_node_id,
            new_node_description=new_node_description,
            new_node_agent_type=new_node_agent_type,
            add_depends_on=add_depends_on,
            remove_depends_on=remove_depends_on,
            guardrails=rules,
        )
        return json.dumps({"ok": True, "updated_node": updated}, ensure_ascii=False)
    except GuardrailViolationError as exc:
        return json.dumps({"ok": False, "error_code": exc.code, "error": exc.message}, ensure_ascii=False)


def _handle_cancel(target_node_id: str, reason: str = "") -> str:
    try:
        wf_id, actor_id, rules = _require_ctx()
        cancelled = ActorGraphStore(get_db_path()).cancel_node(
            wf_id,
            target_node_id,
            actor_node_id=actor_id,
            reason=reason,
            guardrails=rules,
        )
        return json.dumps({"ok": True, "node": cancelled["node_id"], "status": cancelled["status"]}, ensure_ascii=False)
    except GuardrailViolationError as exc:
        return json.dumps({"ok": False, "error_code": exc.code, "error": exc.message}, ensure_ascii=False)


def _handle_read_inbox(mark_read: bool = True) -> str:
    try:
        wf_id, actor_id, _rules = _require_ctx()
        msgs = ActorGraphStore(get_db_path()).pop_unread_messages(wf_id, actor_id, mark_read=mark_read)
        return json.dumps({"ok": True, "count": len(msgs), "messages": msgs}, ensure_ascii=False)
    except GuardrailViolationError as exc:
        return json.dumps({"ok": False, "error_code": exc.code, "error": exc.message}, ensure_ascii=False)


def build_actor_tool_specs() -> list[ToolSpec]:
    return [
        ToolSpec(
            name="actor_spawn",
            description="在当前动态图中派生一个受护栏约束的子节点（校验最大深度/节点数/预算配额）。",
            input_model=ActorSpawnInput,
            handler=_handle_spawn,
            side_effect=SideEffectLevel.WRITE_INTERNAL,
            timeout_s=10.0,
            source="actor",
        ),
        ToolSpec(
            name="actor_fork",
            description="从当前 Actor 并行扇出多个变体分支节点（受单次宽度与总节点上限约束）。",
            input_model=ActorForkInput,
            handler=_handle_fork,
            side_effect=SideEffectLevel.WRITE_INTERNAL,
            timeout_s=10.0,
            source="actor",
        ),
        ToolSpec(
            name="actor_send",
            description="向动态图中另一个 Actor 节点发送结构化信箱消息（支持 mail/feedback/objection）。",
            input_model=ActorSendInput,
            handler=_handle_send,
            side_effect=SideEffectLevel.WRITE_INTERNAL,
            timeout_s=10.0,
            source="actor",
        ),
        ToolSpec(
            name="actor_splice",
            description="安全地修改目标节点依赖或插入前置节点（引擎禁止绕过合规/审批门禁及成环）。",
            input_model=ActorSpliceInput,
            handler=_handle_splice,
            side_effect=SideEffectLevel.WRITE_INTERNAL,
            timeout_s=10.0,
            source="actor",
        ),
        ToolSpec(
            name="actor_cancel",
            description="早停取消一个非受保护节点（合规审校与对外发布门禁不可取消）。",
            input_model=ActorCancelInput,
            handler=_handle_cancel,
            side_effect=SideEffectLevel.WRITE_INTERNAL,
            timeout_s=10.0,
            source="actor",
        ),
        ToolSpec(
            name="actor_read_inbox",
            description="读取并消费发给当前 Actor 的未读信箱消息/红队质询。",
            input_model=ActorReadInboxInput,
            handler=_handle_read_inbox,
            side_effect=SideEffectLevel.READ_ONLY,
            timeout_s=10.0,
            source="actor",
        ),
    ]
