"""动态图 / Actor 持久化存储与因果事件时间线（SQLite & PostgreSQL 双兼容）。

支持运行时原语：
- spawn_node：动态拉起子节点并校验深度/数量/预算/无环护栏；
- fork_nodes：并行扇出多个变体分支；
- splice_node：向既有节点前/后动态插入新节点或重写依赖（受保护门禁不可绕过）；
- send_message / read_inbox：Actor 间强类型异步信箱；
- cancel_node：早停非受保护分支（受保护合规/发布节点硬拒绝）；
- build_timeline_replay：按严格单调 `seq` 导出时间轴快照，供前端时间轴回放。
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from app.actor.guardrails import ActorGuardrails, GuardrailViolationError
from app.db import connect as connect_db
from app.db import ensure_schema, utc_now_ms

ACTOR_NODE_STATUSES = frozenset({
    "PENDING",
    "RUNNING",
    "WAITING_APPROVAL",
    "COMPLETED",
    "FAILED",
    "CANCELLED",
    "BUDGET_EXCEEDED",
})
VALID_EDGE_TYPES = frozenset({
    "depends_on",
    "spawn",
    "fork",
    "send",
    "splice",
    "cancel",
    "veto",
})
VALID_MSG_TYPES = frozenset({
    "mail",
    "feedback",
    "objection",
    "verdict",
    "telemetry",
})


def _decode_node(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["depends_on"] = json.loads(item.pop("depends_on_json", None) or "[]")
    item["metadata"] = json.loads(item.pop("metadata_json", None) or "{}")
    item["protected"] = bool(item.get("protected"))
    item["requires_approval"] = bool(item.get("requires_approval"))
    return item


def _decode_edge(row: Any) -> dict[str, Any]:
    item = dict(row)
    raw = item.pop("metadata_json", None)
    item["metadata"] = json.loads(raw) if raw else {}
    return item


def _decode_event(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["payload"] = json.loads(item.pop("payload_json", None) or "{}")
    return item


def _decode_message(row: Any) -> dict[str, Any]:
    item = dict(row)
    item["payload"] = json.loads(item.pop("payload_json", None) or "{}")
    return item


class ActorGraphStore:
    """动态 Actor 图、信箱与因果事件流的统一存储入口。"""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path
        conn = connect_db(db_path)
        try:
            ensure_schema(conn)
        finally:
            conn.close()

    def _connect(self):
        return connect_db(self.db_path, row_factory=True)

    def _next_seq(self, conn, workflow_id: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM actor_events WHERE workflow_id = ?",
            (workflow_id,),
        ).fetchone()
        return int(row["max_seq"] or 0) + 1 if row else 1

    def _append_event(
        self,
        conn,
        workflow_id: str,
        event_type: str,
        *,
        actor_node_id: str | None = None,
        target_node_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        seq = self._next_seq(conn, workflow_id)
        event_id = f"aev-{uuid.uuid4().hex[:12]}"
        payload_dict = payload or {}
        created_at = utc_now_ms()
        conn.execute(
            "INSERT INTO actor_events "
            "(id, workflow_id, seq, event_type, actor_node_id, target_node_id, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event_id,
                workflow_id,
                seq,
                event_type,
                actor_node_id,
                target_node_id,
                json.dumps(payload_dict, ensure_ascii=False, default=str),
                created_at,
            ),
        )
        return {
            "id": event_id,
            "workflow_id": workflow_id,
            "seq": seq,
            "event_type": event_type,
            "actor_node_id": actor_node_id,
            "target_node_id": target_node_id,
            "payload": payload_dict,
            "created_at": created_at,
        }

    def record_event(
        self,
        workflow_id: str,
        event_type: str,
        *,
        actor_node_id: str | None = None,
        target_node_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        conn = self._connect()
        try:
            event = self._append_event(
                conn,
                workflow_id,
                event_type,
                actor_node_id=actor_node_id,
                target_node_id=target_node_id,
                payload=payload,
            )
            conn.commit()
            return event
        finally:
            conn.close()

    def _add_edge(
        self,
        conn,
        workflow_id: str,
        from_node_id: str,
        to_node_id: str,
        edge_type: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if edge_type not in VALID_EDGE_TYPES:
            edge_type = "depends_on"
        conn.execute(
            "INSERT INTO actor_graph_edges "
            "(id, workflow_id, from_node_id, to_node_id, edge_type, metadata_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                f"aedg-{uuid.uuid4().hex[:12]}",
                workflow_id,
                from_node_id,
                to_node_id,
                edge_type,
                json.dumps(metadata or {}, ensure_ascii=False, default=str),
                utc_now_ms(),
            ),
        )

    def _load_nodes_map(self, conn, workflow_id: str) -> dict[str, dict[str, Any]]:
        rows = conn.execute(
            "SELECT * FROM actor_graph_nodes WHERE workflow_id = ? ORDER BY created_at ASC, node_id ASC",
            (workflow_id,),
        ).fetchall()
        return {row["node_id"]: _decode_node(row) for row in rows}

    def _count_actor_splices(self, conn, workflow_id: str, actor_node_id: str) -> int:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM actor_events "
            "WHERE workflow_id = ? AND actor_node_id = ? AND event_type = 'edge_spliced'",
            (workflow_id, actor_node_id),
        ).fetchone()
        return int(row["cnt"] or 0) if row else 0

    def _sum_allocated_budget(self, nodes_by_id: dict[str, dict[str, Any]]) -> float:
        return sum(
            float(node["budget_quota_usd"])
            for node in nodes_by_id.values()
            if node.get("budget_quota_usd") is not None
            and node.get("status") not in ("CANCELLED", "FAILED")
        )

    def spawn_node(
        self,
        workflow_id: str,
        *,
        node_id: str,
        description: str,
        agent_type: str | None = None,
        parent_node_id: str | None = None,
        depends_on: list[str] | None = None,
        generation: int = 0,
        protected: bool = False,
        requires_approval: bool = False,
        output_artifact_type: str | None = None,
        budget_quota_usd: float | None = None,
        metadata: dict[str, Any] | None = None,
        created_by_actor: str | None = None,
        guardrails: ActorGuardrails | None = None,
        edge_type: str = "spawn",
    ) -> dict[str, Any]:
        """在运行时向动态图中新增一个 Actor 节点（强校验安全护栏）。"""
        rules = guardrails or ActorGuardrails()
        deps = list(dict.fromkeys(str(d).strip() for d in (depends_on or []) if str(d).strip()))
        is_protected = rules.is_protected(agent_type=agent_type, protected_flag=protected)
        actor = created_by_actor or parent_node_id or "system"

        conn = self._connect()
        try:
            nodes_by_id = self._load_nodes_map(conn, workflow_id)
            parent_depth = -1
            if parent_node_id and parent_node_id in nodes_by_id:
                parent_depth = int(nodes_by_id[parent_node_id].get("depth") or 0)
            elif deps:
                parent_depth = max(int(nodes_by_id.get(d, {}).get("depth") or 0) for d in deps)
            next_depth = max(0, parent_depth + 1)

            try:
                rules.validate_spawn(
                    current_node_count=len(nodes_by_id),
                    parent_depth=parent_depth,
                    generation=generation,
                    existing_node_ids=set(nodes_by_id),
                    new_node_id=node_id,
                    depends_on=deps,
                    budget_quota_usd=budget_quota_usd,
                    allocated_budget_usd=self._sum_allocated_budget(nodes_by_id),
                )
            except GuardrailViolationError as exc:
                self._append_event(
                    conn,
                    workflow_id,
                    "guardrail_blocked",
                    actor_node_id=actor,
                    target_node_id=node_id,
                    payload={"op": "spawn", "code": exc.code, "message": exc.message},
                )
                conn.commit()
                raise

            now = utc_now_ms()
            row_id = f"anod-{uuid.uuid4().hex[:12]}"
            conn.execute(
                "INSERT INTO actor_graph_nodes "
                "(id, workflow_id, node_id, parent_node_id, agent_type, description, "
                "depends_on_json, depth, generation, status, protected, requires_approval, "
                "output_artifact_type, budget_quota_usd, metadata_json, created_by_actor, "
                "created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row_id,
                    workflow_id,
                    node_id,
                    parent_node_id,
                    agent_type,
                    description,
                    json.dumps(deps, ensure_ascii=False),
                    next_depth,
                    int(generation),
                    1 if is_protected else 0,
                    1 if requires_approval else 0,
                    output_artifact_type,
                    budget_quota_usd,
                    json.dumps(metadata or {}, ensure_ascii=False, default=str),
                    actor,
                    now,
                    now,
                ),
            )
            if parent_node_id and parent_node_id in nodes_by_id:
                self._add_edge(
                    conn,
                    workflow_id,
                    parent_node_id,
                    node_id,
                    edge_type,
                    {"generation": generation},
                )
            for dep in deps:
                if dep != parent_node_id:
                    self._add_edge(conn, workflow_id, dep, node_id, "depends_on")
            ev_type = "node_forked" if edge_type == "fork" else "node_spawned"
            self._append_event(
                conn,
                workflow_id,
                ev_type,
                actor_node_id=actor,
                target_node_id=node_id,
                payload={
                    "agent_type": agent_type,
                    "depth": next_depth,
                    "generation": generation,
                    "depends_on": deps,
                    "protected": is_protected,
                    "requires_approval": bool(requires_approval),
                    "metadata": metadata or {},
                },
            )
            conn.commit()
            created = conn.execute(
                "SELECT * FROM actor_graph_nodes WHERE id = ?", (row_id,)
            ).fetchone()
            return _decode_node(created)
        finally:
            conn.close()

    def fork_nodes(
        self,
        workflow_id: str,
        *,
        parent_node_id: str,
        branches: list[dict[str, Any]],
        generation: int = 0,
        guardrails: ActorGuardrails | None = None,
    ) -> list[dict[str, Any]]:
        """并行扇出多个分支 Actor（强校验宽度与总节点上限）。"""
        rules = guardrails or ActorGuardrails()
        conn = self._connect()
        try:
            current_count = len(self._load_nodes_map(conn, workflow_id))
            try:
                rules.validate_fork(width=len(branches), current_node_count=current_count)
            except GuardrailViolationError as exc:
                self._append_event(
                    conn,
                    workflow_id,
                    "guardrail_blocked",
                    actor_node_id=parent_node_id,
                    payload={"op": "fork", "code": exc.code, "message": exc.message},
                )
                conn.commit()
                raise
        finally:
            conn.close()

        created: list[dict[str, Any]] = []
        for branch in branches:
            node = self.spawn_node(
                workflow_id,
                node_id=str(branch["node_id"]),
                description=str(branch["description"]),
                agent_type=branch.get("agent_type"),
                parent_node_id=parent_node_id,
                depends_on=list(branch.get("depends_on") or [parent_node_id]),
                generation=int(branch.get("generation", generation)),
                protected=bool(branch.get("protected", False)),
                requires_approval=bool(branch.get("requires_approval", False)),
                output_artifact_type=branch.get("output_artifact_type"),
                budget_quota_usd=branch.get("budget_quota_usd"),
                metadata=branch.get("metadata"),
                created_by_actor=parent_node_id,
                guardrails=rules,
                edge_type="fork",
            )
            created.append(node)
        return created

    def splice_node(
        self,
        workflow_id: str,
        *,
        actor_node_id: str,
        target_node_id: str,
        new_node_id: str | None = None,
        new_node_description: str | None = None,
        new_node_agent_type: str | None = None,
        add_depends_on: list[str] | None = None,
        remove_depends_on: list[str] | None = None,
        guardrails: ActorGuardrails | None = None,
    ) -> dict[str, Any]:
        """动态改图：向目标节点依赖中安全插入新节点或调整边（禁止绕过受保护门禁或造环）。"""
        rules = guardrails or ActorGuardrails()
        conn = self._connect()
        try:
            nodes_by_id = self._load_nodes_map(conn, workflow_id)
            if target_node_id not in nodes_by_id:
                raise GuardrailViolationError(
                    "TARGET_NOT_FOUND", f"目标节点 '{target_node_id}' 不存在"
                )
            target = nodes_by_id[target_node_id]
            old_deps = list(target.get("depends_on") or [])
            splice_count = self._count_actor_splices(conn, workflow_id, actor_node_id)

            new_deps = [d for d in old_deps if d not in set(remove_depends_on or [])]
            for dep in add_depends_on or []:
                if dep not in new_deps:
                    new_deps.append(dep)
            if new_node_id and new_node_id not in new_deps:
                new_deps.append(new_node_id)

            # 如果要插入全新节点，先临时放到 nodes_by_id 做环检测和配额校验
            simulated_nodes = dict(nodes_by_id)
            if new_node_id and new_node_id not in nodes_by_id:
                parent_depth = int(nodes_by_id.get(actor_node_id, {}).get("depth") or 0)
                try:
                    rules.validate_spawn(
                        current_node_count=len(nodes_by_id),
                        parent_depth=parent_depth,
                        generation=int(target.get("generation") or 0),
                        existing_node_ids=set(nodes_by_id),
                        new_node_id=new_node_id,
                        depends_on=list(old_deps if new_node_agent_type else []),
                        budget_quota_usd=None,
                        allocated_budget_usd=self._sum_allocated_budget(nodes_by_id),
                    )
                except GuardrailViolationError as exc:
                    self._append_event(
                        conn,
                        workflow_id,
                        "guardrail_blocked",
                        actor_node_id=actor_node_id,
                        target_node_id=target_node_id,
                        payload={"op": "splice", "code": exc.code, "message": exc.message},
                    )
                    conn.commit()
                    raise
                simulated_nodes[new_node_id] = {
                    "node_id": new_node_id,
                    "depends_on": list(old_deps),
                    "agent_type": new_node_agent_type,
                    "protected": rules.is_protected(agent_type=new_node_agent_type),
                }

            try:
                rules.validate_splice_dependencies(
                    actor_splice_count=splice_count,
                    target_node_id=target_node_id,
                    old_depends_on=old_deps,
                    new_depends_on=new_deps,
                    nodes_by_id=simulated_nodes,
                )
            except GuardrailViolationError as exc:
                self._append_event(
                    conn,
                    workflow_id,
                    "guardrail_blocked",
                    actor_node_id=actor_node_id,
                    target_node_id=target_node_id,
                    payload={"op": "splice", "code": exc.code, "message": exc.message},
                )
                conn.commit()
                raise

            now = utc_now_ms()
            if new_node_id and new_node_id not in nodes_by_id:
                parent_depth = int(nodes_by_id.get(actor_node_id, {}).get("depth") or 0)
                is_prot = rules.is_protected(agent_type=new_node_agent_type)
                conn.execute(
                    "INSERT INTO actor_graph_nodes "
                    "(id, workflow_id, node_id, parent_node_id, agent_type, description, "
                    "depends_on_json, depth, generation, status, protected, requires_approval, "
                    "metadata_json, created_by_actor, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, 0, '{}', ?, ?, ?)",
                    (
                        f"anod-{uuid.uuid4().hex[:12]}",
                        workflow_id,
                        new_node_id,
                        actor_node_id,
                        new_node_agent_type,
                        new_node_description or f"由 {actor_node_id} 动态插入的协作节点",
                        json.dumps(old_deps, ensure_ascii=False),
                        max(0, parent_depth + 1),
                        int(target.get("generation") or 0),
                        1 if is_prot else 0,
                        actor_node_id,
                        now,
                        now,
                    ),
                )
                self._add_edge(conn, workflow_id, actor_node_id, new_node_id, "splice")
                self._add_edge(conn, workflow_id, new_node_id, target_node_id, "depends_on")
            else:
                for dep in new_deps:
                    if dep not in old_deps:
                        self._add_edge(conn, workflow_id, dep, target_node_id, "splice")

            conn.execute(
                "UPDATE actor_graph_nodes SET depends_on_json = ?, updated_at = ? "
                "WHERE workflow_id = ? AND node_id = ?",
                (json.dumps(new_deps, ensure_ascii=False), now, workflow_id, target_node_id),
            )
            self._append_event(
                conn,
                workflow_id,
                "edge_spliced",
                actor_node_id=actor_node_id,
                target_node_id=target_node_id,
                payload={
                    "new_node_id": new_node_id,
                    "old_depends_on": old_deps,
                    "new_depends_on": new_deps,
                },
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM actor_graph_nodes WHERE workflow_id = ? AND node_id = ?",
                (workflow_id, target_node_id),
            ).fetchone()
            return _decode_node(updated)
        finally:
            conn.close()

    def cancel_node(
        self,
        workflow_id: str,
        node_id: str,
        *,
        actor_node_id: str = "system",
        reason: str = "",
        workflow_cancelling: bool = False,
        guardrails: ActorGuardrails | None = None,
    ) -> dict[str, Any]:
        """取消一个非受保护节点；受保护合规/发布门禁节点会被硬拒绝并记录 guardrail_blocked 事件。"""
        rules = guardrails or ActorGuardrails()
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM actor_graph_nodes WHERE workflow_id = ? AND node_id = ?",
                (workflow_id, node_id),
            ).fetchone()
            if row is None:
                raise GuardrailViolationError("TARGET_NOT_FOUND", f"节点 '{node_id}' 不存在")
            node = _decode_node(row)
            try:
                rules.validate_cancel(
                    node_id=node_id,
                    agent_type=node.get("agent_type"),
                    protected_flag=bool(node.get("protected")),
                    workflow_cancelling=workflow_cancelling,
                )
            except GuardrailViolationError as exc:
                self._append_event(
                    conn,
                    workflow_id,
                    "guardrail_blocked",
                    actor_node_id=actor_node_id,
                    target_node_id=node_id,
                    payload={"op": "cancel", "code": exc.code, "message": exc.message},
                )
                conn.commit()
                raise

            now = utc_now_ms()
            conn.execute(
                "UPDATE actor_graph_nodes SET status = 'CANCELLED', updated_at = ? "
                "WHERE workflow_id = ? AND node_id = ?",
                (now, workflow_id, node_id),
            )
            conn.execute(
                "UPDATE tasks SET status = 'CANCELLED', answer = COALESCE(answer, ?), updated_at = ? "
                "WHERE workflow_id = ? AND node_id = ? AND status IN ('PENDING', 'RUNNING')",
                (reason or f"由 {actor_node_id} 早停淘汰", now, workflow_id, node_id),
            )
            self._add_edge(
                conn, workflow_id, actor_node_id, node_id, "cancel", {"reason": reason}
            )
            self._append_event(
                conn,
                workflow_id,
                "node_cancelled",
                actor_node_id=actor_node_id,
                target_node_id=node_id,
                payload={"reason": reason},
            )
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM actor_graph_nodes WHERE workflow_id = ? AND node_id = ?",
                (workflow_id, node_id),
            ).fetchone()
            return _decode_node(updated)
        finally:
            conn.close()

    def send_message(
        self,
        workflow_id: str,
        *,
        from_node_id: str,
        to_node_id: str,
        msg_type: str = "mail",
        payload: dict[str, Any] | str,
    ) -> dict[str, Any]:
        """向另一个 Actor 的信箱投递消息，并记入 causal edges 与事件流。"""
        mtype = msg_type if msg_type in VALID_MSG_TYPES else "mail"
        body = payload if isinstance(payload, dict) else {"text": str(payload)}
        msg_id = f"amsg-{uuid.uuid4().hex[:12]}"
        now = utc_now_ms()
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO actor_messages "
                "(id, workflow_id, from_node_id, to_node_id, msg_type, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    msg_id,
                    workflow_id,
                    from_node_id,
                    to_node_id,
                    mtype,
                    json.dumps(body, ensure_ascii=False, default=str),
                    now,
                ),
            )
            edge_kind = "veto" if mtype == "objection" else "send"
            self._add_edge(conn, workflow_id, from_node_id, to_node_id, edge_kind, {"msg_type": mtype})
            self._append_event(
                conn,
                workflow_id,
                "message_sent",
                actor_node_id=from_node_id,
                target_node_id=to_node_id,
                payload={"msg_id": msg_id, "msg_type": mtype, "preview": str(body)[:180]},
            )
            conn.commit()
            return {
                "id": msg_id,
                "workflow_id": workflow_id,
                "from_node_id": from_node_id,
                "to_node_id": to_node_id,
                "msg_type": mtype,
                "payload": body,
                "created_at": now,
            }
        finally:
            conn.close()

    def pop_unread_messages(
        self, workflow_id: str, node_id: str, *, mark_read: bool = True
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM actor_messages "
                "WHERE workflow_id = ? AND to_node_id = ? AND read_at IS NULL "
                "ORDER BY created_at ASC",
                (workflow_id, node_id),
            ).fetchall()
            messages = [_decode_message(r) for r in rows]
            if mark_read and messages:
                now = utc_now_ms()
                for msg in messages:
                    conn.execute(
                        "UPDATE actor_messages SET read_at = ? WHERE id = ?",
                        (now, msg["id"]),
                    )
                conn.commit()
            return messages
        finally:
            conn.close()

    def update_node_status(
        self,
        workflow_id: str,
        node_id: str,
        status: str,
        *,
        metadata_patch: dict[str, Any] | None = None,
    ) -> None:
        if status not in ACTOR_NODE_STATUSES:
            raise ValueError(f"非法 Actor 节点状态：{status}")
        conn = self._connect()
        try:
            if metadata_patch:
                row = conn.execute(
                    "SELECT metadata_json FROM actor_graph_nodes WHERE workflow_id = ? AND node_id = ?",
                    (workflow_id, node_id),
                ).fetchone()
                current_meta = json.loads(row["metadata_json"] or "{}") if row else {}
                current_meta.update(metadata_patch)
                conn.execute(
                    "UPDATE actor_graph_nodes SET status = ?, metadata_json = ?, updated_at = ? "
                    "WHERE workflow_id = ? AND node_id = ?",
                    (
                        status,
                        json.dumps(current_meta, ensure_ascii=False, default=str),
                        utc_now_ms(),
                        workflow_id,
                        node_id,
                    ),
                )
            else:
                conn.execute(
                    "UPDATE actor_graph_nodes SET status = ?, updated_at = ? "
                    "WHERE workflow_id = ? AND node_id = ?",
                    (status, utc_now_ms(), workflow_id, node_id),
                )
            conn.commit()
        finally:
            conn.close()

    def list_nodes(self, workflow_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM actor_graph_nodes WHERE workflow_id = ? "
                "ORDER BY generation ASC, depth ASC, created_at ASC, node_id ASC",
                (workflow_id,),
            ).fetchall()
            return [_decode_node(r) for r in rows]
        finally:
            conn.close()

    def list_edges(self, workflow_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM actor_graph_edges WHERE workflow_id = ? ORDER BY created_at ASC",
                (workflow_id,),
            ).fetchall()
            return [_decode_edge(r) for r in rows]
        finally:
            conn.close()

    def list_events(self, workflow_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM actor_events WHERE workflow_id = ? ORDER BY seq ASC",
                (workflow_id,),
            ).fetchall()
            return [_decode_event(r) for r in rows]
        finally:
            conn.close()

    def list_messages(self, workflow_id: str) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM actor_messages WHERE workflow_id = ? ORDER BY created_at ASC",
                (workflow_id,),
            ).fetchall()
            return [_decode_message(r) for r in rows]
        finally:
            conn.close()

    def get_graph_snapshot(self, workflow_id: str) -> dict[str, Any]:
        """返回完整动态图快照 + 因果事件时间线 + 信箱消息 + 护栏拦截统计。"""
        nodes = self.list_nodes(workflow_id)
        edges = self.list_edges(workflow_id)
        events = self.list_events(workflow_id)
        messages = self.list_messages(workflow_id)
        guardrail_blocks = [e for e in events if e["event_type"] == "guardrail_blocked"]
        return {
            "workflow_id": workflow_id,
            "nodes": nodes,
            "edges": edges,
            "events": events,
            "messages": messages,
            "stats": {
                "total_nodes": len(nodes),
                "protected_nodes": sum(1 for n in nodes if n["protected"]),
                "cancelled_nodes": sum(1 for n in nodes if n["status"] == "CANCELLED"),
                "completed_nodes": sum(1 for n in nodes if n["status"] == "COMPLETED"),
                "total_edges": len(edges),
                "total_messages": len(messages),
                "total_events": len(events),
                "guardrail_blocks": len(guardrail_blocks),
                "max_depth": max((int(n.get("depth") or 0) for n in nodes), default=0),
                "max_generation": max((int(n.get("generation") or 0) for n in nodes), default=0),
            },
        }
