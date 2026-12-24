import atexit
import json
import logging
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from dotenv import load_dotenv
from app.agent import AgentExecutor
from app.artifacts import ArtifactStore, extract_json_payload
from app.auth import (
    authenticate_key,
    enforce_brand_access,
    extract_api_key,
    get_request_principal,
    is_public_path,
)
from app.config import get_settings
from app.db import connect, get_db_path
from app.domains import DEFAULT_DOMAIN_REGISTRY, DomainNotFoundError
from app.domains.ad_studio import check_ad_copy_compliance
from app.llm import LLMGateway
from app.memory import MemoryStore
from app.playbooks import DEFAULT_PLAYBOOK_REGISTRY
from app.sse import event_stream
import os
from sse_starlette.sse import EventSourceResponse
from app.events import (
    get_async_redis_client,
    get_redis_client,
    notify_orchestrator_wake,
    publish_workflow_event,
    workflow_channel,
)
from app.workflow_events import build_snapshot, is_terminal_workflow
from app.cancellation import cancel_task, TaskNotFoundError, TaskNotCancellableError, TERMINAL_STATUSES
from app.task_submit import create_and_enqueue_task
from app.planner import PlannerAgent
from app.workflow_store import SQLiteWorkflowStore
from app.trace import build_trace
from app.workflow_submit import create_workflow_from_goal
from app.approvals import (
    ApprovalAlreadyDecidedError,
    ApprovalNotFoundError,
    list_pending_approvals,
)
from app.approval_submit import decide_and_enqueue
from app.logging_setup import setup_logging
from app.queue import enqueue_task

load_dotenv()
# 进程入口配置一次日志（三个入口都要：API / orchestrator / worker）。
# 默认不落盘：容器里的最佳实践是"进程只写 stdout，由外部收集"；
# 本地排查时设 LOG_PATH=agent_uv.log 就能直接 grep。
setup_logging(log_path=get_settings().log_path)
logger = logging.getLogger(__name__)

# MCP 外部工具：进程启动时注册一次。fail-open —— 某个 server 起不来只是少一个工具，
# 平台照常启动；真正的调用失败由 bridge 的 handler 返回错误文本。
from app.mcp.bridge import register_mcp_tools, shutdown_mcp_clients  # noqa: E402

_mcp_tools = register_mcp_tools(get_settings().mcp_servers)
if _mcp_tools:
    logger.info("mcp_tools_registered", extra={"tools": _mcp_tools})
atexit.register(shutdown_mcp_clients)

app = FastAPI(title="Agent Platform")


@app.middleware("http")
async def api_key_auth_middleware(request: Request, call_next):
    """可选 API Key 鉴权与租户上下文注入（API_AUTH_KEYS 未配置时直接放行）。"""
    raw_keys = get_settings().api_auth_keys
    request.state.auth_principal = None
    if not raw_keys:
        return await call_next(request)
    provided = extract_api_key(request)
    principal = authenticate_key(provided, raw_keys) if provided else None
    request.state.auth_principal = principal
    if is_public_path(request.url.path):
        return await call_next(request)
    if principal is None:
        return JSONResponse(
            status_code=401,
            content={"detail": "缺少或无效的 API Key（请通过 Authorization: Bearer / X-API-Key 传入）"},
        )
    return await call_next(request)


def _workflow_brand_id(workflow: dict | None) -> str | None:
    if not isinstance(workflow, dict):
        return None
    meta = workflow.get("metadata")
    if isinstance(meta, dict) and meta.get("brand_id"):
        return str(meta["brand_id"]).strip() or None
    return None


@app.get("/auth/me")
def auth_status(request: Request):
    """查询当前是否启用 API Key 鉴权及当前主体权限（前端用于按需展示登录锁）。"""
    enabled = bool(get_settings().api_auth_keys)
    principal = get_request_principal(request)
    return {
        "auth_enabled": enabled,
        "authenticated": (not enabled) or (principal is not None),
        "principal": principal.to_dict() if principal is not None else None,
    }


def llm_client() -> LLMGateway:
    """按当前配置建一个双协议 LLMGateway（同时兼容 O/ OpenAI 与 A/ Anthropic）。"""
    return LLMGateway.from_settings(get_settings())


def llm_model() -> str:
    return LLMGateway.from_settings(get_settings()).resolve_route().model

class AgentRequest(BaseModel):
    question: str
    max_iterations: int = 5


class TaskSubmitRequest(BaseModel):
    question: str
    max_iterations: int = 5

@app.post("/agent/run")
def run_agent(request: AgentRequest):
    # 必须是普通 def：里面是整个 Agent 循环（同步阻塞，可能跑几分钟）。
    # 写成 async def 会把事件循环卡死（阶段 1 思考题 6）——
    # FastAPI 对 def 端点会自动丢到线程池执行。
    executor = AgentExecutor(
        llm_client=llm_client(), model=llm_model(), max_iterations=request.max_iterations
    )
    result = executor.run(request.question)
    return result

@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/tasks", status_code=202)
async def submit_task(request: TaskSubmitRequest):
    """提交后台任务，立即返回 task_id。"""
    try:
        return create_and_enqueue_task(
            request.question,
            request.max_iterations,
            # ⚠️ 以前这里没传 db_path，函数默认写死库路径 ——
            # 只要 DATABASE_PATH 不是默认值，任务就写进另一个库，
            # 而 worker 去 DATABASE_PATH 里找 → "提交成功、返回 202、永远不执行、零报错"。
            db_path=get_db_path(),
            queue_client=get_redis_client(),
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))


@app.get("/tasks/{task_id}")
async def get_task(task_id: str):
    """返回任务详情以及按 iteration 排序的执行步骤。"""
    conn = connect(row_factory=True)
    try:
        task_row = conn.execute(
            "SELECT id, question, status, answer, max_iterations, created_at, updated_at "
            "FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        if task_row is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        step_rows = conn.execute(
            "SELECT id, iteration, type, tool_name, tool_args, observation, started_at, finished_at "
            "FROM steps WHERE task_id = ? ORDER BY iteration ASC", (task_id,)
        ).fetchall()
        steps = []
        for row in step_rows:
            item = dict(row)
            item["tool_args"] = json.loads(item["tool_args"]) if item["tool_args"] else None
            steps.append(item)
        return {"task": dict(task_row), "steps": steps}
    finally:
        conn.close()


class _ManagedAsyncPubSub:
    """包装 redis.asyncio PubSub 与客户端，确保 SSE 关闭时同步释放连接。"""

    def __init__(self, client, pubsub) -> None:
        self._client = client
        self._pubsub = pubsub

    async def get_message(self, **kwargs):
        return await self._pubsub.get_message(**kwargs)

    async def aclose(self) -> None:
        try:
            await self._pubsub.aclose()
        finally:
            await self._client.aclose()


async def _subscribe_async(channel: str) -> _ManagedAsyncPubSub:
    client = get_async_redis_client()
    pubsub = client.pubsub()
    await pubsub.subscribe(channel)
    return _ManagedAsyncPubSub(client, pubsub)


@app.get("/tasks/{task_id}/events")
async def task_events(task_id: str):
    """通过 SSE 持续返回任务历史步骤和实时进度（原生异步 Redis Pub/Sub，零线程池占用）。"""
    conn = connect()
    try:
        exists = conn.execute("SELECT 1 FROM tasks WHERE id = ?", (task_id,)).fetchone()
    finally:
        conn.close()
    if exists is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    def load_history(loaded_task_id):
        conn = connect(row_factory=True)
        try:
            rows = conn.execute(
                "SELECT iteration, type, tool_name, tool_args, observation, started_at, finished_at "
                "FROM steps WHERE task_id = ? ORDER BY iteration ASC",
                (loaded_task_id,),
            ).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def is_terminal(checked_task_id):
        conn = connect()
        try:
            row = conn.execute(
                "SELECT status FROM tasks WHERE id = ?", (checked_task_id,)
            ).fetchone()
            return row is None or row[0] in TERMINAL_STATUSES
        finally:
            conn.close()

    return EventSourceResponse(event_stream(
        task_id,
        load_history=load_history,
        subscribe=_subscribe_async,
        is_terminal=is_terminal,
    ))


@app.get("/workflows/{workflow_id}/events")
async def workflow_events(workflow_id: str, request: Request):
    """通过 SSE 推送 workflow 级进度：先订阅再发全量快照，再发实时事件（原生异步 Redis）。"""
    store = SQLiteWorkflowStore(get_db_path())
    workflow = store.get_workflow(workflow_id)
    if workflow is None:
        raise HTTPException(status_code=404, detail="workflow 不存在")
    enforce_brand_access(get_request_principal(request), _workflow_brand_id(workflow))

    def load_history(loaded_id):
        wf = store.get_workflow(loaded_id)
        tasks = store.list_node_tasks(loaded_id)  # 已按创建先后排序
        return build_snapshot(wf, tasks)  # 快照 = workflow 级"历史"

    def is_terminal(checked_id):
        wf = store.get_workflow(checked_id)
        return wf is None or is_terminal_workflow(wf["status"])

    return EventSourceResponse(event_stream(
        workflow_id,
        load_history=load_history,
        subscribe=_subscribe_async,
        is_terminal=is_terminal,
        channel=workflow_channel(workflow_id),
    ))


@app.post("/tasks/{task_id}/cancel")
async def cancel_task_endpoint(task_id: str):
    """请求协作式取消任务，并唤醒编排器及时收敛所属 workflow 状态。"""
    try:
        res = cancel_task(task_id, db_path=get_db_path())
        notify_orchestrator_wake(reason=f"task_cancelled:{task_id}")
        return res
    except TaskNotFoundError:
        raise HTTPException(status_code=404, detail="任务不存在")
    except TaskNotCancellableError:
        raise HTTPException(status_code=409, detail="任务已进入终态，不能取消")


class WorkflowSubmitRequest(BaseModel):
    goal: str
    budget_usd: float | None = None
    domain: str = "general"
    playbook_id: str | None = None
    context: dict | None = None


@app.get("/domains")
def list_domains():
    """列出全部已注册的 DomainPack 领域包（含角色、领域工具与预置 Playbook）。"""
    return {"domains": DEFAULT_DOMAIN_REGISTRY.list_domains()}


@app.get("/playbooks")
def list_playbooks(domain: str | None = None):
    """列出可用的确定性行业 SOP Playbook 模板。"""
    return {
        "playbooks": [
            spec.to_summary() for spec in DEFAULT_PLAYBOOK_REGISTRY.list(domain=domain)
        ]
    }


@app.post("/workflows", status_code=202)
def submit_workflow(request: WorkflowSubmitRequest, http_request: Request):
    # 同样必须是普通 def：Planner 的 LLM 调用是同步阻塞的（几秒）。
    # 高并发下 async def 会让所有请求排队等这一次规划（阶段 1 思考题 6 重现）。
    """提交复杂目标：支持按 playbook_id 零规划开销直出 SOP DAG，或由领域感知 Planner 动态拆解。"""
    principal = get_request_principal(http_request)
    req_brand = (
        str((request.context or {}).get("brand_id") or "").strip() or None
        if isinstance(request.context, dict)
        else None
    )
    enforce_brand_access(principal, req_brand)
    try:
        domain_pack = DEFAULT_DOMAIN_REGISTRY.get(request.domain or "general")
    except DomainNotFoundError as error:
        raise HTTPException(status_code=422, detail=str(error))

    client = llm_client()
    planner_kwargs = {}
    if domain_pack.name != "general":
        planner_kwargs = {
            "profiles": domain_pack.profiles,
            "domain_instructions": domain_pack.planner_instructions,
        }
    planner = PlannerAgent(
        client,
        model=None if hasattr(client, "complete") else llm_model(),
        **planner_kwargs,
    )
    store = SQLiteWorkflowStore(get_db_path())
    try:
        created = create_workflow_from_goal(
            request.goal,
            planner,
            store,
            budget_usd=request.budget_usd,
            domain=domain_pack.name,
            playbook_id=request.playbook_id,
            context=request.context,
        )
        notify_orchestrator_wake(reason=f"workflow_submitted:{created.get('workflow_id', '')}")
        return created
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

class ApprovalDecisionRequest(BaseModel):
    approved: bool
    comment: str | None = None
    decided_by: str | None = None


@app.get("/approvals/pending")
def pending_approvals(request: Request):
    """列出所有等待人工审批的节点（前端/审批人用）。

    用 def 而不是 async def：内部是阻塞的 sqlite 读，交给 FastAPI 线程池
    （和 /workflows、/agent/run 同一条规则）。
    """
    db_path = get_db_path()
    approvals = list_pending_approvals(db_path)
    principal = get_request_principal(request)
    if principal is not None and not principal.is_wildcard:
        store = SQLiteWorkflowStore(db_path)
        filtered = []
        for item in approvals:
            wf_id = item.get("workflow_id")
            if not wf_id:
                continue
            wf = store.get_workflow(wf_id)
            if principal.allows_brand(_workflow_brand_id(wf)):
                filtered.append(item)
        approvals = filtered
    return {"approvals": approvals}


@app.post("/approvals/{approval_id}/decide")
def decide_approval_endpoint(approval_id: str, decision: ApprovalDecisionRequest, request: Request):
    """人类做出审批决定：批准 -> 任务重新入队；拒绝 -> 任务终止 + workflow 失败。"""
    db_path = get_db_path()
    principal = get_request_principal(request)
    if principal is not None and not principal.is_wildcard:
        pending = [a for a in list_pending_approvals(db_path) if a.get("id") == approval_id]
        if pending and pending[0].get("workflow_id"):
            wf = SQLiteWorkflowStore(db_path).get_workflow(pending[0]["workflow_id"])
            enforce_brand_access(principal, _workflow_brand_id(wf))
    try:
        result = decide_and_enqueue(
            approval_id,
            decision.approved,
            decision.comment,
            decision.decided_by,
            db_path=db_path,
            enqueue=lambda task_id: enqueue_task(task_id, client=get_redis_client()),
        )
        notify_orchestrator_wake(reason=f"approval_decided:{approval_id}")
        return result
    except ApprovalNotFoundError:
        raise HTTPException(status_code=404, detail="审批不存在")
    except ApprovalAlreadyDecidedError:
        raise HTTPException(status_code=409, detail="审批已决定")


@app.get("/workflows/{workflow_id}/cost")
def workflow_cost_report(workflow_id: str, request: Request):
    """这个 workflow 花了多少 token、多少钱（含 Planner 规划 + 执行节点明细）。"""
    store = SQLiteWorkflowStore(get_db_path())
    workflow = store.get_workflow(workflow_id)
    if workflow is None:
        raise HTTPException(status_code=404, detail="workflow 不存在")
    enforce_brand_access(get_request_principal(request), _workflow_brand_id(workflow))
    model = llm_model()
    from app.cost import workflow_cost
    cost_report = workflow_cost(get_db_path(), workflow_id, model)
    return {
        "workflow_id": workflow_id,
        "model": model,
        "budget_usd": workflow["budget_usd"],
        **cost_report
    }


@app.get("/workflows/{workflow_id}/trace")
async def get_workflow_trace(workflow_id: str, request: Request):
    """返回一条 workflow 的完整时间线（阶段 7-C）。

    回答三个 Metrics 答不了的问题：**哪一步最慢 / 哪一步 token 最多 / 关键路径是哪条**。
    "最慢"给两个数：duration_ms（墙钟，含工具和排队）和 llm_ms（纯模型延迟）——
    只看一个数字永远说不清该优化哪里。
    """
    store = SQLiteWorkflowStore(get_db_path())
    workflow = store.get_workflow(workflow_id)
    if workflow is None:
        raise HTTPException(status_code=404, detail="workflow 不存在")
    enforce_brand_access(get_request_principal(request), _workflow_brand_id(workflow))
    trace = build_trace(
        store, workflow_id, model=llm_model()
    )
    if trace is None:
        raise HTTPException(status_code=404, detail="workflow 不存在")
    return trace


@app.get("/workflows")
def list_workflows(
    request: Request,
    limit: int = 20,
    domain: str | None = None,
    brand_id: str | None = None,
):
    """首页用的最近记录。只返回摘要（不带 DAG），并支持按领域与品牌租户过滤。

    用 def：内部是阻塞的数据库读，交给 FastAPI 线程池
    （和 /approvals/pending 同一条规则）。
    """
    principal = get_request_principal(request)
    if brand_id:
        enforce_brand_access(principal, brand_id)
    allowed_brands = (
        principal.allowed_brands
        if principal is not None and not principal.is_wildcard
        else None
    )
    store = SQLiteWorkflowStore(get_db_path())
    return {
        "workflows": store.list_recent_summaries(
            limit,
            domain=domain,
            brand_id=brand_id,
            allowed_brands=allowed_brands,
        )
    }


@app.get("/workflows/{workflow_id}/artifacts")
def list_workflow_artifacts(workflow_id: str, request: Request, latest_only: bool = False):
    """列出一条 workflow 共享黑板（L2 Artifacts）上的全部结构化产物（含版本号与摘要）。"""
    store = SQLiteWorkflowStore(get_db_path())
    workflow = store.get_workflow(workflow_id)
    if workflow is None:
        raise HTTPException(status_code=404, detail="workflow 不存在")
    enforce_brand_access(get_request_principal(request), _workflow_brand_id(workflow))
    artifacts = ArtifactStore(get_db_path()).list_artifacts(
        workflow_id, latest_only=latest_only
    )
    return {"workflow_id": workflow_id, "artifacts": artifacts}


@app.get("/artifacts/{artifact_id}")
def get_artifact_detail(artifact_id: str, request: Request):
    """获取单条 L2 Artifact 的完整结构化内容与引用来源。"""
    db_path = get_db_path()
    art = ArtifactStore(db_path).get_artifact(artifact_id)
    if art is None:
        raise HTTPException(status_code=404, detail="artifact 不存在")
    principal = get_request_principal(request)
    if principal is not None and not principal.is_wildcard and art.get("workflow_id"):
        wf = SQLiteWorkflowStore(db_path).get_workflow(art["workflow_id"])
        enforce_brand_access(principal, _workflow_brand_id(wf))
    return {"artifact": art}


class BrandMemoryRequest(BaseModel):
    category: str
    memory_key: str
    value: object
    status: str = "ACTIVE"
    source: str = "manual"
    ttl_days: float | None = None


class ComplianceRuleRequest(BaseModel):
    scope: str = "global"
    rule_code: str
    category: str = "custom"
    pattern: str
    description: str
    match_type: str = "regex"
    severity: str = "high"
    suggestion: str | None = None
    status: str = "ACTIVE"


class ComplianceCheckRequest(BaseModel):
    content: str | dict
    brand_id: str | None = None
    channels: list[str] | None = None


class MaterialUploadRequest(BaseModel):
    filename: str
    content: str
    title: str | None = None
    brand_id: str | None = None
    workflow_id: str | None = None
    save_as_memory_category: str | None = None
    memory_key: str | None = None


_ALLOWED_MATERIAL_SUFFIXES = frozenset({"", ".md", ".txt", ".json", ".csv"})


@app.get("/brands")
def list_brands_endpoint(request: Request):
    """列出全部已建档品牌及 L3/L4 记忆概况（受租户权限自动过滤）。"""
    principal = get_request_principal(request)
    allowed = (
        principal.allowed_brands
        if principal is not None and not principal.is_wildcard
        else None
    )
    store = MemoryStore(get_db_path())
    return {"brands": store.list_brands(allowed_brands=allowed)}


@app.post("/brands/demo-seed", status_code=201)
def seed_demo_brand_endpoint(request: Request):
    """幂等初始化露米敏感肌（brand_lumi）演示品牌档案，便于开箱体验工作台。"""
    enforce_brand_access(get_request_principal(request), "brand_lumi")
    store = MemoryStore(get_db_path())
    return store.seed_demo_brand_lumi()


@app.post("/brands/demo-seed-all", status_code=201)
def seed_all_demo_brands_endpoint(request: Request):
    """幂等初始化全部 3 个对照品类演示品牌（护肤/功能性保健品/3C 降噪耳机）。"""
    principal = get_request_principal(request)
    for bid in ("brand_lumi", "brand_vitalpeak", "brand_sonicarc"):
        enforce_brand_access(principal, bid)
    store = MemoryStore(get_db_path())
    return store.seed_all_demo_brands()


@app.post("/materials/upload", status_code=201)
def upload_material_endpoint(payload: MaterialUploadRequest, request: Request):
    """上传产品简报、品牌规范或广告素材文本（.md/.txt/.json/.csv），可直挂 L2 黑板或沉淀 L3 档案。"""
    filename = Path(payload.filename.strip() or "brief.txt").name
    suffix = Path(filename).suffix.lower()
    if suffix not in _ALLOWED_MATERIAL_SUFFIXES:
        raise HTTPException(
            status_code=422,
            detail=f"不支持的素材文件类型 '{suffix}'，仅支持 .md / .txt / .json / .csv",
        )
    text = payload.content or ""
    if not text.strip():
        raise HTTPException(status_code=422, detail="上传内容不能为空")
    max_bytes = get_settings().max_material_upload_bytes
    if len(text.encode("utf-8")) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"上传内容超过大小限制（最大 {max_bytes} 字节）",
        )

    principal = get_request_principal(request)
    brand_id = payload.brand_id.strip() if payload.brand_id and payload.brand_id.strip() else None
    if brand_id or (principal is not None and not principal.is_wildcard):
        enforce_brand_access(principal, brand_id)

    parsed_obj = extract_json_payload(text) if suffix == ".json" else None
    title = (payload.title or "").strip() or filename
    material_id = f"mat-{uuid.uuid4().hex[:12]}"
    brief_excerpt = text.strip()[:1600]
    db_path = get_db_path()

    saved_artifact = None
    if payload.workflow_id and payload.workflow_id.strip():
        wf_id = payload.workflow_id.strip()
        wf = SQLiteWorkflowStore(db_path).get_workflow(wf_id)
        if wf is None:
            raise HTTPException(status_code=404, detail="目标 workflow 不存在")
        enforce_brand_access(principal, _workflow_brand_id(wf))
        art_content = (
            parsed_obj
            if parsed_obj is not None
            else {"filename": filename, "title": title, "text": text}
        )
        saved_artifact = ArtifactStore(db_path).save_artifact(
            wf_id,
            "uploaded_brief",
            art_content,
            artifact_type="uploaded_brief",
            title=title,
            summary=brief_excerpt[:240],
        )

    saved_memory = None
    if payload.save_as_memory_category and payload.save_as_memory_category.strip():
        if not brand_id:
            raise HTTPException(status_code=422, detail="保存到品牌长期记忆时必须指定 brand_id")
        mem_key = (payload.memory_key or "").strip() or Path(filename).stem[:64] or material_id
        mem_val = (
            parsed_obj
            if parsed_obj is not None
            else {"filename": filename, "title": title, "excerpt": brief_excerpt}
        )
        try:
            saved_memory = MemoryStore(db_path).put_brand_memory(
                brand_id,
                payload.save_as_memory_category.strip(),
                mem_key,
                mem_val,
                status="ACTIVE",
                source=f"material_upload:{filename}",
            )
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error))

    return {
        "material_id": material_id,
        "filename": filename,
        "title": title,
        "brand_id": brand_id,
        "char_count": len(text),
        "line_count": len(text.splitlines()),
        "parsed_json": parsed_obj is not None,
        "brief_excerpt": brief_excerpt,
        "artifact": saved_artifact,
        "memory": saved_memory,
    }


@app.get("/brands/{brand_id}/memories")
def list_brand_memories_endpoint(
    brand_id: str,
    request: Request,
    category: str | None = None,
    status: str | None = "ACTIVE",
):
    """查询指定品牌的 L3 长期档案记忆（严格按 brand_id 隔离）。"""
    enforce_brand_access(get_request_principal(request), brand_id)
    store = MemoryStore(get_db_path())
    resolved_status = None if status == "ALL" else status
    return {
        "brand_id": brand_id,
        "memories": store.list_brand_memories(brand_id, category=category, status=resolved_status),
    }


@app.post("/brands/{brand_id}/memories", status_code=201)
def put_brand_memory_endpoint(brand_id: str, payload: BrandMemoryRequest, request: Request):
    """新增或版本化更新品牌 L3 档案（旧同键记录自动标 SUPERSEDED 留痕）。"""
    enforce_brand_access(get_request_principal(request), brand_id)
    store = MemoryStore(get_db_path())
    try:
        saved = store.put_brand_memory(
            brand_id,
            payload.category,
            payload.memory_key,
            payload.value,
            status=payload.status,
            source=payload.source,
            ttl_days=payload.ttl_days,
        )
        return {"memory": saved}
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))


@app.get("/brands/{brand_id}/episodic")
def search_brand_episodic_endpoint(
    brand_id: str,
    request: Request,
    query: str = "",
    memory_type: str | None = None,
    channel: str | None = None,
    limit: int = 10,
):
    """检索指定品牌的 L4 情景记忆（审批教训 / 历史复盘案例 / 竞品 TTL 缓存）。"""
    enforce_brand_access(get_request_principal(request), brand_id)
    store = MemoryStore(get_db_path())
    types = (memory_type,) if memory_type else None
    return {
        "brand_id": brand_id,
        "memories": store.search_episodic_memories(
            brand_id, query=query, memory_types=types, channel=channel, limit=limit
        ),
    }


@app.post("/memories/{table}/{memory_id}/promote")
def promote_memory_endpoint(table: str, memory_id: str, request: Request):
    """写入门控确认：把 CANDIDATE 长期记忆晋升为 ACTIVE。"""
    store = MemoryStore(get_db_path())
    principal = get_request_principal(request)
    try:
        exists, mem_brand = store.get_memory_brand_id(table, memory_id)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))
    if not exists:
        raise HTTPException(status_code=404, detail="记忆记录不存在")
    enforce_brand_access(principal, mem_brand)
    promoted = store.promote_memory(table, memory_id)
    return {"memory": promoted}


@app.post("/memories/{table}/{memory_id}/archive")
def archive_memory_endpoint(table: str, memory_id: str, request: Request):
    """软删除/遗忘单条长期记忆（标为 ARCHIVED）。"""
    store = MemoryStore(get_db_path())
    principal = get_request_principal(request)
    try:
        exists, mem_brand = store.get_memory_brand_id(table, memory_id)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))
    if not exists:
        raise HTTPException(status_code=404, detail="记忆记录不存在")
    enforce_brand_access(principal, mem_brand)
    store.archive_memory(table, memory_id)
    return {"archived": True, "memory_id": memory_id}


@app.get("/compliance/rules")
def list_compliance_rules_endpoint(
    request: Request, brand_id: str | None = None, channel: str | None = None
):
    """查看当前生效的广告法/渠道/品牌 L3 合规规则库。"""
    if brand_id:
        enforce_brand_access(get_request_principal(request), brand_id)
    store = MemoryStore(get_db_path())
    store.seed_default_ad_rules()
    channels = [channel] if channel else None
    return {"rules": store.list_effective_rules(brand_id=brand_id, channels=channels)}


@app.post("/compliance/rules", status_code=201)
def add_compliance_rule_endpoint(payload: ComplianceRuleRequest, request: Request):
    """向 L3 合规规则库新增自定义规则。"""
    principal = get_request_principal(request)
    if payload.scope.startswith("brand:"):
        enforce_brand_access(principal, payload.scope.split(":", 1)[1].strip())
    elif principal is not None and not principal.is_wildcard:
        raise HTTPException(status_code=403, detail="仅管理员可新增全局或渠道级合规规则")
    store = MemoryStore(get_db_path())
    try:
        rule = store.add_compliance_rule(
            scope=payload.scope,
            rule_code=payload.rule_code,
            category=payload.category,
            pattern=payload.pattern,
            description=payload.description,
            match_type=payload.match_type,
            severity=payload.severity,
            suggestion=payload.suggestion,
            status=payload.status,
        )
        return {"rule": rule}
    except Exception as error:
        raise HTTPException(status_code=422, detail=str(error))


@app.post("/compliance/check")
def check_compliance_endpoint(payload: ComplianceCheckRequest, request: Request):
    """直接对一段广告文案或结构化 CreativePack 执行确定性合规扫描。"""
    if payload.brand_id:
        enforce_brand_access(get_request_principal(request), payload.brand_id)
    return check_ad_copy_compliance(
        payload.content,
        brand_id=payload.brand_id,
        channels=payload.channels,
        db_path=get_db_path(),
    )


class ArenaRunRequest(BaseModel):
    goal: str
    brand_id: str = "brand_lumi"
    channels: list[str] = ["xiaohongshu", "douyin"]
    generations: int = 3
    population_size: int = 4
    budget_usd: float | None = 0.50
    mode: str = "auto"  # auto | deterministic_arena_sim | live | replay
    cassette_path: str | None = None
    auto_promote_strategy: bool = False


@app.post("/arena/run", status_code=201)
def run_arena_endpoint(payload: ArenaRunRequest, request: Request):
    """启动一次动态 Actor 驱动的对抗进化广告竞技场（零 Key 自动切换为显式标记的离线仿真模式）。"""
    enforce_brand_access(get_request_principal(request), payload.brand_id)
    from app.arena import ArenaConfig, run_evolutionary_arena
    from app.llm import CassetteMode, CassetteStore

    db_path = get_db_path()
    mem_store = MemoryStore(db_path)
    if payload.brand_id == "brand_lumi":
        mem_store.seed_demo_brand_lumi()
    elif payload.brand_id == "brand_vitalpeak":
        mem_store.seed_demo_brand_vitalpeak()
    elif payload.brand_id == "brand_sonicarc":
        mem_store.seed_demo_brand_sonicarc()

    settings = get_settings()
    has_live_key = bool(
        settings.deepseek_api_key or settings.openai_api_key or settings.anthropic_api_key
    )
    client = None
    cassette = None
    if payload.mode == "replay" and payload.cassette_path:
        cassette = CassetteStore.load(Path(payload.cassette_path), mode=CassetteMode.REPLAY)
        client = LLMGateway.from_settings(settings, cassette=cassette)
    elif payload.mode == "live" or (payload.mode == "auto" and has_live_key):
        if has_live_key:
            client = llm_client()

    cfg = ArenaConfig(
        generations=max(1, min(5, int(payload.generations))),
        population_size=max(2, min(6, int(payload.population_size))),
        channels=list(payload.channels or ["xiaohongshu", "douyin"]),
        budget_usd=payload.budget_usd,
        auto_promote_strategy=payload.auto_promote_strategy,
    )
    from app.tools import DEFAULT_TOOL_REGISTRY

    if cassette is not None:
        DEFAULT_TOOL_REGISTRY.set_cassette(cassette)
    try:
        return run_evolutionary_arena(
            db_path=db_path,
            goal=payload.goal.strip() or f"{payload.brand_id} 多渠道对抗进化广告策划",
            brand_id=payload.brand_id,
            config=cfg,
            llm_client=client,
        )
    finally:
        if cassette is not None:
            DEFAULT_TOOL_REGISTRY.set_cassette(None)


@app.get("/workflows/{workflow_id}/actor-graph")
def get_workflow_actor_graph_endpoint(workflow_id: str, request: Request):
    """获取动态 Actor 图节点、因果边、信箱消息与按 seq 排序的时间轴回放事件流。"""
    db_path = get_db_path()
    store = SQLiteWorkflowStore(db_path)
    workflow = store.get_workflow(workflow_id)
    if workflow is None:
        raise HTTPException(status_code=404, detail="workflow 不存在")
    enforce_brand_access(get_request_principal(request), _workflow_brand_id(workflow))
    from app.actor import ActorGraphStore

    return ActorGraphStore(db_path).get_graph_snapshot(workflow_id)


@app.get("/workflows/{workflow_id}/arena")
def get_workflow_arena_report_endpoint(workflow_id: str, request: Request):
    """获取指定竞技场工作流的最新 arena_report L2 Artifact。"""
    db_path = get_db_path()
    store = SQLiteWorkflowStore(db_path)
    workflow = store.get_workflow(workflow_id)
    if workflow is None:
        raise HTTPException(status_code=404, detail="workflow 不存在")
    enforce_brand_access(get_request_principal(request), _workflow_brand_id(workflow))
    arts = ArtifactStore(db_path).list_artifacts(workflow_id, latest_only=True)
    for art in arts:
        if art.get("artifact_type") == "arena_report":
            return {"workflow_id": workflow_id, "arena_report": art["content"], "artifact_id": art["id"]}
    return {"workflow_id": workflow_id, "arena_report": None}


@app.get("/evolutions")
def list_evolutions_endpoint(
    request: Request,
    brand_id: str | None = None,
    track: str | None = None,
    status: str | None = None,
    limit: int = 50,
):
    """列出双轨自进化候选与已验证记录（含 Before/After Diff 与防退化回测门禁结果）。"""
    principal = get_request_principal(request)
    if brand_id:
        enforce_brand_access(principal, brand_id)
    from app.memory.evolution import list_evolutions

    items = list_evolutions(
        get_db_path(), brand_id=brand_id, track=track, status=status, limit=limit
    )
    if principal is not None and not principal.is_wildcard:
        items = [it for it in items if principal.allows_brand(it.get("brand_id"))]
    return {"evolutions": items}


@app.post("/evolutions/{evolution_id}/promote")
def promote_evolution_endpoint(evolution_id: str, request: Request):
    """人工审核 Diff 与回测门禁后，将候选进化项晋升为 ACTIVE（同步晋升目标表）。"""
    from app.memory.evolution import list_evolutions, promote_evolution

    db_path = get_db_path()
    all_items = list_evolutions(db_path, limit=200)
    target = next((it for it in all_items if it["id"] == evolution_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="进化记录不存在")
    enforce_brand_access(get_request_principal(request), target.get("brand_id"))
    if target.get("status") == "REJECTED":
        raise HTTPException(status_code=409, detail="未通过防退化回测门禁的候选禁止晋升 ACTIVE")
    updated = promote_evolution(db_path, evolution_id)
    return {"evolution": updated}


@app.post("/evolutions/{evolution_id}/archive")
def archive_evolution_endpoint(evolution_id: str, request: Request):
    """一键回滚/归档单条进化记录（同步归档对应记忆或合规规则）。"""
    from app.memory.evolution import archive_evolution, list_evolutions

    db_path = get_db_path()
    all_items = list_evolutions(db_path, limit=200)
    target = next((it for it in all_items if it["id"] == evolution_id), None)
    if target is None:
        raise HTTPException(status_code=404, detail="进化记录不存在")
    enforce_brand_access(get_request_principal(request), target.get("brand_id"))
    return archive_evolution(db_path, evolution_id)


@app.get("/workflows/{workflow_id}")
async def get_workflow_detail(workflow_id: str, request: Request):
    """返回 workflow 详情 + 全部子任务（每个节点的状态和产出）。"""
    store = SQLiteWorkflowStore(get_db_path())
    workflow = store.get_workflow(workflow_id)
    if workflow is None:
        raise HTTPException(status_code=404, detail="workflow 不存在")
    enforce_brand_access(get_request_principal(request), _workflow_brand_id(workflow))
    return {"workflow": workflow, "tasks": store.list_node_tasks(workflow_id)}


# 页面放在全部 API 路由之后挂载。Starlette 按注册顺序匹配，
# 这样 /workflows、/health、/docs 不会被静态文件抢走。
_WEB_DIR = Path(__file__).resolve().parent.parent / "web"
app.mount("/", StaticFiles(directory=_WEB_DIR, html=True), name="ui")