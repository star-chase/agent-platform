from app.config import get_settings
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

ORCHESTRATOR_WAKE_KEY = "agent:orchestrator:wake"
ORCHESTRATOR_LEADER_KEY = "agent:orchestrator:leader"

# 原子比较并续期/抢占 Leader 租约：仅当前持有者续期，避免多副本编排器重复派发。
_RENEW_LEADER_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('PEXPIRE', KEYS[1], tonumber(ARGV[2]))
end
return 0
"""


def event_channel(task_id: str) -> str:
    """返回某个任务的 Redis Pub/Sub 频道名。"""
    return f"task:{task_id}:events"


def get_redis_client(url: str | None = None) -> Any:
    """创建同步 Redis 客户端；实际连接在第一次命令执行时发生。"""
    import redis

    return redis.Redis.from_url(
        url or get_settings().redis_url,
        decode_responses=True,
    )


def get_async_redis_client(url: str | None = None) -> Any:
    """创建原生异步 Redis 客户端（供 FastAPI SSE 使用，避免每连接占用线程池线程）。"""
    import redis.asyncio as aioredis

    return aioredis.Redis.from_url(
        url or get_settings().redis_url,
        decode_responses=True,
    )


def notify_orchestrator_wake(reason: str = "update", client: Any = None) -> None:
    """向编排器发送即时唤醒信号（fail-soft，不阻塞主链路；保留有界队列长度）。"""
    try:
        r = client or get_redis_client()
        r.lpush(ORCHESTRATOR_WAKE_KEY, reason)
        r.ltrim(ORCHESTRATOR_WAKE_KEY, 0, 15)
    except Exception as exc:  # noqa: BLE001
        logger.debug("orchestrator_wake_notify_failed", extra={"error": str(exc)})


def wait_orchestrator_wake(timeout: float, client: Any = None) -> bool:
    """阻塞等待唤醒信号（有界超时退化为兜底轮询）；返回 True 表示被事件即时唤醒。"""
    if timeout <= 0:
        return False
    if client is None:
        time.sleep(timeout)
        return False
    try:
        popped = client.brpop(ORCHESTRATOR_WAKE_KEY, timeout=max(1, int(round(timeout))))
        return popped is not None
    except Exception as exc:  # noqa: BLE001
        logger.debug("orchestrator_wake_wait_fallback", extra={"error": str(exc)})
        time.sleep(timeout)
        return False


def try_acquire_or_renew_leader(
    owner_id: str,
    ttl_seconds: float,
    client: Any,
    key: str = ORCHESTRATOR_LEADER_KEY,
) -> bool:
    """基于 Redis SET NX + Lua 续期的 Active-Standby 选主锁，消除 Orchestrator 单点限制。"""
    ttl_ms = max(1000, int(ttl_seconds * 1000))
    if client.set(key, owner_id, nx=True, px=ttl_ms):
        return True
    renewed = client.eval(_RENEW_LEADER_LUA, 1, key, owner_id, str(ttl_ms))
    return bool(renewed)


def publish_event(task_id: str, event: dict[str, Any], client: Any = None) -> None:
    """向任务频道发布一条 JSON 事件（子任务级进度）。"""
    client = client or get_redis_client()
    payload = dict(event)
    payload.setdefault("ts", datetime.now(timezone.utc).isoformat())
    client.publish(event_channel(task_id), json.dumps(payload, ensure_ascii=False))


def workflow_channel(workflow_id: str) -> str:
    """返回某个 workflow 的 Redis Pub/Sub 频道名（workflow 级进度）。"""
    return f"workflow:{workflow_id}:events"


def publish_workflow_event(workflow_id: str, event: dict[str, Any], client: Any = None) -> None:
    """向 workflow 频道发布一条 JSON 事件（节点完成、workflow 终态等）。

    两个频道是**两层进度**：
        task 级     —— 一个 Agent 内部的每一步（阶段 4 已有）
        workflow 级 —— 整个目标的状态 + 每个节点跑到哪了（阶段 5-H）
    """
    client = client or get_redis_client()
    payload = dict(event)
    payload.setdefault("ts", datetime.now(timezone.utc).isoformat())
    client.publish(workflow_channel(workflow_id), json.dumps(payload, ensure_ascii=False))
