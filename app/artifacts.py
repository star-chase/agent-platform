"""L2 工作流共享黑板（Typed Artifacts，Phase 2）。

解决痛点：
- 原调度器把上游节点的纯文本输出按 2000 字符暴力截断拼进下游 prompt，
  复杂业务场景（竞品卖点表、预算分配、多渠道创意 JSON、合规逐条审校清单）一截断就丢关键字段；
- 引入版本化 `artifacts` 表后，上游产出结构化 JSON 产物落盘，下游只拿到精简黑板目录
  （artifact_id + 版本 + 摘要 + 可读字段），再按需调用 `read_artifact(artifact_id, section)` 精确拉取，
  既零信息丢失，又保护 Prefix KV-Cache。
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterable
from typing import Any

from app.db import connect as connect_db
from app.db import ensure_schema


READ_ARTIFACT_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "read_artifact",
        "description": (
            "从当前工作流的共享黑板（L2 Artifacts）按 ID 精确读取上游节点产出的结构化产物。"
            "支持通过 section 点路径（如 'creatives.0' 或 'issues'）读取子字段，并支持 offset/limit 分段读取。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "artifact_id": {"type": "string", "description": "黑板清单中给出的产物 ID"},
                "section": {
                    "type": "string",
                    "description": "可选：按点分隔路径钻取子字段，例如 'budget_plan.xiaohongshu' 或 'issues.0'",
                },
                "offset": {"type": "integer", "description": "起始字符偏移量（默认 0）"},
                "limit": {"type": "integer", "description": "本次读取的字符数上限（默认 3000）"},
            },
            "required": ["artifact_id"],
        },
    },
}

WRITE_ARTIFACT_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "write_artifact",
        "description": (
            "将本节点的结构化阶段产物写入当前工作流的共享黑板（自动递增版本号），供下游节点或审校节点读取。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "artifact_type": {
                    "type": "string",
                    "description": "产物类型，如 'competitor_intel' / 'media_plan' / 'creative_pack' / 'compliance_report'",
                },
                "title": {"type": "string", "description": "简短标题"},
                "summary": {"type": "string", "description": "200 字以内的核心摘要"},
                "content": {
                    "type": "object",
                    "description": "结构化 JSON 内容对象",
                },
                "citations": {
                    "type": "array",
                    "description": "可选：支撑本产物的来源引用列表（URL / 文档名 / 规则编号）",
                    "items": {"type": "string"},
                },
            },
            "required": ["artifact_type", "content"],
        },
    },
}


_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def extract_json_payload(text: str | None) -> Any | None:
    """尝试从节点输出文本中提取结构化 JSON（支持纯 JSON、```json 代码块及自然语言包裹的 JSON 对象）。"""
    if not text or not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    if stripped.startswith(("{", "[")):
        try:
            return json.loads(stripped)
        except json.JSONDecodeError:
            pass
    for match in _FENCED_JSON_RE.finditer(stripped):
        candidate = match.group(1).strip()
        if not candidate:
            continue
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue

    # 兼容 LLM 在纯 JSON 前后附加说明句的场景（仅提取非空 JSON 对象，避免把 `[1]` 引用标号误判为 JSON）
    decoder = json.JSONDecoder()
    best: dict[str, Any] | None = None
    best_span = 0
    pos = 0
    length = len(stripped)
    while pos < length:
        if stripped[pos] == "{":
            try:
                obj, end_idx = decoder.raw_decode(stripped, pos)
            except json.JSONDecodeError:
                pos += 1
                continue
            span = end_idx - pos
            if isinstance(obj, dict) and obj and span > best_span:
                best = obj
                best_span = span
            pos = end_idx
        else:
            pos += 1
    return best


def _auto_summary(content: Any, max_chars: int = 240) -> str:
    if isinstance(content, dict):
        for key in ("summary", "conclusion", "overview", "title"):
            val = content.get(key)
            if isinstance(val, str) and val.strip():
                text = val.strip()
                return text if len(text) <= max_chars else text[:max_chars] + "…"
        raw = json.dumps(content, ensure_ascii=False)
    elif isinstance(content, str):
        raw = content.strip()
    else:
        raw = json.dumps(content, ensure_ascii=False, default=str)
    single_line = " ".join(raw.split())
    return single_line if len(single_line) <= max_chars else single_line[:max_chars] + "…"


def _extract_section(content: Any, section: str | None) -> tuple[Any, str | None]:
    if not section or not section.strip():
        return content, None
    current = content
    parts = [p for p in section.strip().split(".") if p != ""]
    for part in parts:
        if isinstance(current, dict):
            if part not in current:
                return None, f"字段 '{part}' 不存在（可用键：{sorted(current.keys())}）"
            current = current[part]
        elif isinstance(current, list):
            try:
                idx = int(part)
            except ValueError:
                return None, f"路径段 '{part}' 对数组无效，需为整数下标"
            if idx < 0 or idx >= len(current):
                return None, f"数组下标 {idx} 越界（长度 {len(current)}）"
            current = current[idx]
        else:
            return None, f"无法继续钻取 '{part}'（当前值类型为 {type(current).__name__}）"
    return current, None


def _deserialize_row(row: Any) -> dict[str, Any]:
    item = dict(row)
    raw_content = item.pop("content_json", None)
    raw_citations = item.pop("citations_json", None)
    try:
        item["content"] = json.loads(raw_content) if raw_content else None
    except json.JSONDecodeError:
        item["content"] = raw_content
    try:
        item["citations"] = json.loads(raw_citations) if raw_citations else []
    except json.JSONDecodeError:
        item["citations"] = []
    return item


class ArtifactStore:
    """L2 共享黑板存储层（SQLite / PostgreSQL 双库兼容）。"""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path
        conn = connect_db(db_path)
        try:
            ensure_schema(conn)
        finally:
            conn.close()

    def _connect(self):
        return connect_db(self.db_path, row_factory=True)

    def save_artifact(
        self,
        workflow_id: str,
        node_id: str,
        content: Any,
        *,
        task_id: str | None = None,
        artifact_type: str = "document",
        title: str | None = None,
        summary: str | None = None,
        citations: list[Any] | None = None,
    ) -> dict[str, Any]:
        """写入一条新版本 Artifact（按 workflow_id + node_id + artifact_type 自动递增版本）。"""
        if not workflow_id or not node_id:
            raise ValueError("workflow_id 与 node_id 不能为空")
        artifact_id = f"art-{uuid.uuid4().hex[:12]}"
        effective_summary = (summary or "").strip() or _auto_summary(content)
        normalized_citations = list(citations or [])
        content_json = json.dumps(content, ensure_ascii=False, default=str)
        citations_json = json.dumps(normalized_citations, ensure_ascii=False, default=str)

        conn = self._connect()
        try:
            ver_row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_ver FROM artifacts "
                "WHERE workflow_id = ? AND node_id = ? AND artifact_type = ?",
                (workflow_id, node_id, artifact_type),
            ).fetchone()
            next_version = int(ver_row["max_ver"] or 0) + 1
            conn.execute(
                "INSERT INTO artifacts "
                "(id, workflow_id, node_id, task_id, artifact_type, version, title, summary, content_json, citations_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    artifact_id,
                    workflow_id,
                    node_id,
                    task_id,
                    artifact_type,
                    next_version,
                    title,
                    effective_summary,
                    content_json,
                    citations_json,
                ),
            )
            conn.commit()
            saved = conn.execute(
                "SELECT id, workflow_id, node_id, task_id, artifact_type, version, title, summary, "
                "content_json, citations_json, created_at FROM artifacts WHERE id = ?",
                (artifact_id,),
            ).fetchone()
        finally:
            conn.close()
        return _deserialize_row(saved)

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, workflow_id, node_id, task_id, artifact_type, version, title, summary, "
                "content_json, citations_json, created_at FROM artifacts WHERE id = ?",
                (artifact_id,),
            ).fetchone()
        finally:
            conn.close()
        return _deserialize_row(row) if row is not None else None

    def list_artifacts(
        self,
        workflow_id: str,
        *,
        node_id: str | None = None,
        latest_only: bool = False,
    ) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            if node_id is not None:
                rows = conn.execute(
                    "SELECT id, workflow_id, node_id, task_id, artifact_type, version, title, summary, "
                    "content_json, citations_json, created_at FROM artifacts "
                    "WHERE workflow_id = ? AND node_id = ? ORDER BY created_at ASC, version ASC",
                    (workflow_id, node_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, workflow_id, node_id, task_id, artifact_type, version, title, summary, "
                    "content_json, citations_json, created_at FROM artifacts "
                    "WHERE workflow_id = ? ORDER BY created_at ASC, version ASC",
                    (workflow_id,),
                ).fetchall()
        finally:
            conn.close()

        items = [_deserialize_row(r) for r in rows]
        if not latest_only:
            return items
        latest: dict[tuple[str, str], dict[str, Any]] = {}
        for item in items:
            latest[(item["node_id"], item["artifact_type"])] = item
        return list(latest.values())

    def get_latest_by_node(self, workflow_id: str) -> dict[str, dict[str, Any]]:
        """返回 `{node_id: 最新一条 Artifact}`，供调度器渲染下游黑板清单。"""
        items = self.list_artifacts(workflow_id)
        by_node: dict[str, dict[str, Any]] = {}
        for item in items:
            by_node[item["node_id"]] = item
        return by_node

    def has_artifacts_for_task(self, task_id: str) -> bool:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM artifacts WHERE task_id = ? LIMIT 1",
                (task_id,),
            ).fetchone()
            return row is not None
        finally:
            conn.close()

    def read_artifact_text(
        self,
        artifact_id: str,
        *,
        workflow_id: str | None = None,
        section: str | None = None,
        offset: int = 0,
        limit: int = 3000,
        max_limit: int = 6000,
    ) -> str:
        """供 Agent 工具调用：按工作流隔离 + 路径钻取 + 分段读取 Artifact 内容。"""
        if not artifact_id or not isinstance(artifact_id, str):
            return "错误：artifact_id 不能为空。"
        if not isinstance(offset, int) or offset < 0:
            return "错误：offset 必须是 >= 0 的整数。"
        if not isinstance(limit, int) or limit < 1:
            return "错误：limit 必须是 >= 1 的整数。"

        art = self.get_artifact(artifact_id)
        if art is None:
            return f"错误：未找到产物 artifact_id='{artifact_id}'。"
        if workflow_id is not None and art["workflow_id"] != workflow_id:
            return f"错误：产物 '{artifact_id}' 不属于当前 workflow，拒绝跨工作流读取。"

        target, err = _extract_section(art["content"], section)
        if err is not None:
            return f"错误：读取产物 '{artifact_id}' 失败：{err}"

        rendered = (
            target
            if isinstance(target, str)
            else json.dumps(target, ensure_ascii=False, indent=2, default=str)
        )
        total = len(rendered)
        if offset >= total and total > 0:
            return f"已到达产物末尾（总长 {total} 字符，请求 offset={offset}）。"

        eff_limit = min(limit, max_limit)
        end = min(total, offset + eff_limit)
        chunk = rendered[offset:end]
        remaining = total - end
        header = (
            f"[Artifact {art['id']} | node={art['node_id']} | type={art['artifact_type']} | v{art['version']}"
            + (f" | section={section}" if section else "")
            + "]\n"
        )
        footer = (
            f"\n[范围 {offset}:{end} / 共 {total} 字符；剩余 {remaining} 字符]"
            if remaining > 0
            else f"\n[范围 {offset}:{end} / 共 {total} 字符；已读完]"
        )
        return header + chunk + footer


def format_blackboard_manifest(
    artifacts_by_node: dict[str, dict[str, Any]],
    node_ids: Iterable[str],
) -> str:
    """把指定上游节点的最新 Artifact 渲染为精炼黑板索引，注入下游节点 prompt。"""
    lines: list[str] = []
    for node_id in node_ids:
        art = artifacts_by_node.get(node_id)
        if not art:
            continue
        content = art.get("content")
        keys_hint = ""
        if isinstance(content, dict) and content:
            keys_preview = ", ".join(str(k) for k in list(content.keys())[:8])
            keys_hint = f" | 可读字段: {keys_preview}"
        citations = art.get("citations") or []
        cite_hint = f" | 引用数: {len(citations)}" if citations else ""
        lines.append(
            f"- [{node_id}] artifact_id={art['id']} | type={art['artifact_type']} | v{art['version']}"
            f"{keys_hint}{cite_hint}\n  摘要: {art.get('summary') or '（无）'}"
        )
    if not lines:
        return ""
    return (
        "工作流共享黑板（L2 Artifacts，可调用 read_artifact(artifact_id, section) 按需精确读取完整结构化内容）：\n"
        + "\n".join(lines)
    )
