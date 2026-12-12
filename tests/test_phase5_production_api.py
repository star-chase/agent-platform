"""Phase 5 后端生产能力测试：API Key 鉴权、品牌级租户隔离、素材简报上传与品牌目录。"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.config import reset_settings_cache
from app.main import app
from app.memory import MemoryStore
from app.workflow_store import SQLiteWorkflowStore


def _setup_isolated_db(tmp_path, monkeypatch) -> str:
    db_path = str(tmp_path / "phase5.db")
    monkeypatch.setattr("app.main.get_db_path", lambda: db_path)
    monkeypatch.delenv("API_AUTH_KEYS", raising=False)
    reset_settings_cache()
    return db_path


def test_auth_disabled_by_default_and_demo_seed_brands(tmp_path, monkeypatch):
    _setup_isolated_db(tmp_path, monkeypatch)
    with TestClient(app) as client:
        me = client.get("/auth/me")
        assert me.status_code == 200
        assert me.json() == {"auth_enabled": False, "authenticated": True, "principal": None}

        seeded = client.post("/brands/demo-seed")
        assert seeded.status_code == 201
        assert seeded.json()["brand_id"] == "brand_lumi"
        assert seeded.json()["seeded_items"] >= 4

        # 幂等性：再次调用不重复写
        seeded_again = client.post("/brands/demo-seed")
        assert seeded_again.status_code == 201
        assert seeded_again.json()["seeded_items"] == 0

        brands = client.get("/brands").json()["brands"]
        assert len(brands) == 1
        assert brands[0]["brand_id"] == "brand_lumi"
        assert brands[0]["active_memories"] >= 3
        assert brands[0]["candidate_memories"] == 1
        assert brands[0]["episodic_memories"] >= 1

        # status=ALL 可同时拉回 ACTIVE 与 CANDIDATE 记忆供前端审核面板展示
        all_mems = client.get("/brands/brand_lumi/memories", params={"status": "ALL"}).json()["memories"]
        statuses = {m["status"] for m in all_mems}
        assert {"ACTIVE", "CANDIDATE"} <= statuses


def test_api_key_auth_and_brand_tenant_isolation(tmp_path, monkeypatch):
    db_path = _setup_isolated_db(tmp_path, monkeypatch)
    auth_map = {
        "sk-lumi-only": {"tenant_id": "lumi_team", "allowed_brands": ["brand_lumi"], "role": "operator"},
        "sk-admin-all": {"tenant_id": "platform_admin", "allowed_brands": ["*"], "role": "admin"},
    }
    monkeypatch.setenv("API_AUTH_KEYS", json.dumps(auth_map))
    reset_settings_cache()

    try:
        # 预置两个品牌的记忆与工作流
        mem = MemoryStore(db_path)
        mem.put_brand_memory("brand_lumi", "tone", "v", "温和科学")
        other_mem = mem.put_brand_memory("brand_other", "forbidden_phrase", "ban", {"phrase": "禁词"}, status="CANDIDATE")

        wf_store = SQLiteWorkflowStore(db_path)
        wf_lumi = wf_store.create_workflow(
            "露米双11",
            {"nodes": []},
            status="COMPLETED",
            domain="ad_studio",
            playbook_id="ad_campaign_full",
            metadata={"brand_id": "brand_lumi"},
        )
        wf_other = wf_store.create_workflow(
            "友商新品",
            {"nodes": []},
            status="COMPLETED",
            domain="ad_studio",
            playbook_id="ad_campaign_full",
            metadata={"brand_id": "brand_other"},
        )

        with TestClient(app) as client:
            # 1. 公开路径始终放行，受保护接口无 Key 返回 401
            assert client.get("/health").status_code == 200
            assert client.get("/").status_code == 200
            me_anon = client.get("/auth/me").json()
            assert me_anon["auth_enabled"] is True
            assert me_anon["authenticated"] is False

            assert client.get("/workflows").status_code == 401
            assert client.get("/brands", headers={"X-API-Key": "wrong-key"}).status_code == 401

            # 2. 受限租户仅可见并操作 brand_lumi，跨品牌读/写/晋升均返回 403
            lumi_headers = {"Authorization": "Bearer sk-lumi-only"}
            me_lumi = client.get("/auth/me", headers=lumi_headers).json()
            assert me_lumi["authenticated"] is True
            assert me_lumi["principal"]["tenant_id"] == "lumi_team"

            listed = client.get("/workflows", headers=lumi_headers).json()["workflows"]
            assert [w["id"] for w in listed] == [wf_lumi]
            assert listed[0]["brand_id"] == "brand_lumi"
            assert listed[0]["domain"] == "ad_studio"

            brands = client.get("/brands", headers=lumi_headers).json()["brands"]
            assert [b["brand_id"] for b in brands] == ["brand_lumi"]

            assert client.get(f"/workflows/{wf_lumi}", headers=lumi_headers).status_code == 200
            assert client.get(f"/workflows/{wf_other}", headers=lumi_headers).status_code == 403
            assert client.get("/brands/brand_other/memories", headers=lumi_headers).status_code == 403
            assert (
                client.post(
                    f"/memories/brand_memories/{other_mem['id']}/promote",
                    headers=lumi_headers,
                ).status_code
                == 403
            )
            assert (
                client.post(
                    "/compliance/check",
                    headers=lumi_headers,
                    json={"content": "测试", "brand_id": "brand_other"},
                ).status_code
                == 403
            )

            # 3. 管理员通配符 Key 可跨品牌访问全部资源
            admin_headers = {"X-API-Key": "sk-admin-all"}
            all_wfs = client.get("/workflows", headers=admin_headers).json()["workflows"]
            assert {w["id"] for w in all_wfs} == {wf_lumi, wf_other}
            assert client.get(f"/workflows/{wf_other}", headers=admin_headers).status_code == 200
    finally:
        monkeypatch.delenv("API_AUTH_KEYS", raising=False)
        reset_settings_cache()


def test_material_upload_attaches_to_blackboard_and_brand_memory(tmp_path, monkeypatch):
    db_path = _setup_isolated_db(tmp_path, monkeypatch)
    wf_store = SQLiteWorkflowStore(db_path)
    wf_id = wf_store.create_workflow(
        "双11 简报测试",
        {"nodes": []},
        status="RUNNING",
        domain="ad_studio",
        metadata={"brand_id": "brand_lumi"},
    )

    with TestClient(app) as client:
        # 非法扩展名拦截
        bad_ext = client.post(
            "/materials/upload",
            json={"filename": "payload.exe", "content": "binary"},
        )
        assert bad_ext.status_code == 422

        # 超大内容拦截
        monkeypatch.setenv("MAX_MATERIAL_UPLOAD_BYTES", "32")
        reset_settings_cache()
        too_big = client.post(
            "/materials/upload",
            json={"filename": "brief.md", "content": "x" * 64},
        )
        assert too_big.status_code == 413
        monkeypatch.delenv("MAX_MATERIAL_UPLOAD_BYTES", raising=False)
        reset_settings_cache()

        # 正常上传 Markdown 产品简报，同时写入 L2 黑板与 L3 品牌记忆
        resp = client.post(
            "/materials/upload",
            json={
                "filename": "lumi_q4_brief.md",
                "title": "露米双11核心产品简报",
                "content": "# 露米神经酰胺修护精华\n- 客单价：¥299\n- 获批检测报告：CERT-2026-088",
                "brand_id": "brand_lumi",
                "workflow_id": wf_id,
                "save_as_memory_category": "product_spec",
            },
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["filename"] == "lumi_q4_brief.md"
        assert body["artifact"]["artifact_type"] == "uploaded_brief"
        assert body["memory"]["category"] == "product_spec"
        assert "CERT-2026-088" in body["brief_excerpt"]

        # 核实 L2 黑板接口已可见该上传简报
        arts = client.get(f"/workflows/{wf_id}/artifacts").json()["artifacts"]
        assert any(a["artifact_type"] == "uploaded_brief" for a in arts)

        # 核实 L3 品牌记忆已可查到
        mems = client.get(
            "/brands/brand_lumi/memories", params={"category": "product_spec"}
        ).json()["memories"]
        assert len(mems) == 1
        assert mems[0]["memory_key"] == "lumi_q4_brief"


def test_postgres_ensure_schema_skips_ddl_and_caches_when_up_to_date(monkeypatch):
    """防回归：PostgreSQL 下表列已齐全时 ensure_schema 绝不执行 ALTER TABLE（零 AccessExclusiveLock 死锁）。"""
    from app import db as db_mod

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/test_cache")
    reset_settings_cache()
    db_mod.reset_schema_cache()

    full_rows = []
    for tbl, _, _ in db_mod._PG_TABLE_DDL:
        full_rows.append((tbl, "id"))
    for tbl, cols in db_mod._PG_REQUIRED_COLUMNS.items():
        for col, _ in cols:
            full_rows.append((tbl, col))

    executed: list[str] = []

    class _FakeCursor:
        def fetchall(self):
            return list(full_rows)

    class _FakePGConn:
        dialect = "postgres"

        def execute(self, sql, params=()):
            executed.append(sql)
            return _FakeCursor()

        def commit(self):
            executed.append("COMMIT")

    try:
        conn = _FakePGConn()
        db_mod.ensure_schema(conn)
        assert len(executed) == 1
        assert "information_schema.columns" in executed[0]
        assert not any("ALTER TABLE" in s or "CREATE TABLE" in s for s in executed)

        # 第二次调用命中进程级缓存，连目录查询都不发（零数据库往返）
        db_mod.ensure_schema(conn)
        assert len(executed) == 1
    finally:
        monkeypatch.delenv("DATABASE_URL", raising=False)
        reset_settings_cache()
        db_mod.reset_schema_cache()
