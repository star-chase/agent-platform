"""首页静态页和 workflow 列表接口。

列表是给页面用的只读摘要。页面由 API 进程直接提供，
所以这里同时钉住：GET / 返回 HTML，GET /workflows 仍是 JSON。
"""

import inspect
import sqlite3

from fastapi.testclient import TestClient

from app.main import app, list_workflows
from app.workflow_store import SQLiteWorkflowStore


def test_list_workflows_is_sync():
    """阻塞的数据库读必须是普通 def，交给线程池。"""
    assert not inspect.iscoroutinefunction(list_workflows)


def test_index_and_workflow_list(tmp_path, monkeypatch):
    db_path = str(tmp_path / "ui.db")
    monkeypatch.setattr("app.main.get_db_path", lambda: db_path)
    store = SQLiteWorkflowStore(db_path)
    older = store.create_workflow("第一条", {"nodes": []}, status="COMPLETED")
    newer = store.create_workflow("第二条", {"nodes": []}, status="RUNNING", budget_usd=1.5)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE workflows SET created_at = ? WHERE id = ?",
            ("2026-01-01 00:00:00.000", older),
        )
        conn.execute(
            "UPDATE workflows SET created_at = ? WHERE id = ?",
            ("2026-02-01 00:00:00.000", newer),
        )
        conn.commit()
    finally:
        conn.close()

    with TestClient(app) as client:
        listed = client.get("/workflows")
        assert listed.status_code == 200
        assert listed.headers["content-type"].startswith("application/json")
        body = listed.json()
        assert [item["id"] for item in body["workflows"]] == [newer, older]
        assert "dag" not in body["workflows"][0]
        assert body["workflows"][0]["goal"] == "第二条"

        capped = client.get("/workflows", params={"limit": 1})
        assert [item["id"] for item in capped.json()["workflows"]] == [newer]

        page = client.get("/")
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert "Agent Platform" in page.text
        assert 'src="/app.js' in page.text

        script = client.get("/app.js")
        assert script.status_code == 200
        assert "openWorkflow" in script.text

        health = client.get("/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
