import asyncio
import inspect
import json
from collections.abc import AsyncIterator
from typing import Any, Callable

from app.events import event_channel


async def _close_subscription(subscription: Any) -> None:
    aclose = getattr(subscription, "aclose", None)
    if callable(aclose):
        res = aclose()
        if inspect.isawaitable(res):
            await res
        return
    close = getattr(subscription, "close", None)
    if callable(close):
        res = close()
        if inspect.isawaitable(res):
            await res


async def event_stream(
    resource_id: str,
    load_history: Callable[[str], list[dict[str, Any]]],
    subscribe: Callable[[str], Any],
    is_terminal: Callable[[str], bool],
    read_message: Callable[[Any], Any] | None = None,
    channel: str | None = None,
) -> AsyncIterator[dict[str, str]]:
    """先发快照（历史事件），再持续发实时事件。

    P1 异步升级：
    - 当 subscribe 返回原生异步订阅对象（如 redis.asyncio.PubSub）时，直接在事件循环
      await get_message(timeout=1.0)，**零线程池线程占用**，消除 40 并发 SSE 打爆线程池的天花板；
    - 当 subscribe 返回同步订阅对象（如离线单测假订阅或旧客户端）时，继续走 asyncio.to_thread 兜底。
    """
    channel = channel or event_channel(resource_id)
    subscription = subscribe(channel)
    if inspect.isawaitable(subscription):
        subscription = await subscription
    try:
        for item in load_history(resource_id):
            yield {"event": item.get("type", "step"), "data": json.dumps(item, ensure_ascii=False)}

        # 快照发完就已经是终态：不会有新事件了，直接收尾（finally 会关掉订阅）
        if is_terminal(resource_id):
            return

        get_msg_fn = getattr(subscription, "get_message", None)
        is_async_sub = inspect.iscoroutinefunction(get_msg_fn)

        while True:
            if read_message is not None:
                message = await read_message(subscription)
            elif is_async_sub:
                message = await subscription.get_message(
                    ignore_subscribe_messages=True,
                    timeout=1.0,
                )
            else:
                # 同步订阅客户端必须丢到线程里等待，避免阻塞事件循环
                message = await asyncio.to_thread(
                    subscription.get_message,
                    ignore_subscribe_messages=True,
                    timeout=1.0,
                )
            if not message:
                if is_terminal(resource_id):
                    break
                continue
            data = message.get("data", message)
            event = json.loads(data) if isinstance(data, str) else data
            # 事件名透传事件自身的 type：前端靠 SSE 的 event 字段区分两层进度
            yield {"event": event.get("type", "step"), "data": json.dumps(event, ensure_ascii=False)}
            if is_terminal(resource_id):
                break
    finally:
        await _close_subscription(subscription)
