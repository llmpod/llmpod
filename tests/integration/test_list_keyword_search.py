"""部署列表 / 模型列表服务端 keyword 搜索集成测试（MiniDB 驱动，不依赖真实 PG/Redis）。

验证两处列表接口的 ``keyword`` 查询参数：
- ``GET /api/v1/admin/models?keyword=``：按模型名称模糊匹配（大小写不敏感）；
- ``GET /api/v1/admin/model-deployments?keyword=``：按部署名称或所属模型名称模糊匹配；
两条均保持既有分页 envelope 与 total 口径，空/缺省 keyword 不改变结果。
"""

from __future__ import annotations

from datetime import datetime, timezone

from httpx import AsyncClient

from llmpod.app import app
from llmpod.db import get_db
from llmpod.models.model import Model
from llmpod.apps.manager.deployment.models import ModelDeployment

TS = datetime(2026, 1, 1, tzinfo=timezone.utc)


def _override_db(db) -> None:
    async def _db():
        yield db

    return _db


def _model(model_id: int, name: str) -> Model:
    return Model(
        id=model_id,
        name=name,
        model_type="llm",
        source="huggingface",
        source_url=f"org/{name}",
        source_kind="transformers_folder",
        hash_mode="none",
        is_moe=False,
        is_vision=False,
        needs_trust_remote_code=False,
        created_at=TS,
        updated_at=TS,
    )


def _deployment(dep_id: str, name: str, model_id: int) -> ModelDeployment:
    return ModelDeployment(
        deployment_id=dep_id,
        cluster_id=1,
        name=name,
        model_id=model_id,
        engine="vllm",
        status="running",
        phase="RUNNING",
        crash_count=0,
        version=0,
        spec={},
        created_at=TS,
        updated_at=TS,
    )


def _seed_db():
    from tests.unit._minidb import MiniDB

    db = MiniDB()
    db.preload(_model(1, "Qwen2.5-7B-Instruct"))
    db.preload(_model(2, "Llama-3-8B"))
    db.preload(_deployment("dep-1", "qwen-prod", model_id=1))
    db.preload(_deployment("dep-2", "llama-prod", model_id=2))
    db.preload(_deployment("dep-3", "chat-demo", model_id=1))
    return db


class TestModelListSearch:
    async def test_keyword_filters_by_name_case_insensitive(self, admin_client: AsyncClient):
        db = _seed_db()
        app.dependency_overrides[get_db] = _override_db(db)

        resp = await admin_client.get("/api/v1/admin/models", params={"keyword": "QWEN"})

        assert resp.status_code == 200, resp.text
        body = resp.json()["data"]
        assert [m["name"] for m in body["items"]] == ["Qwen2.5-7B-Instruct"]
        assert body["total"] == 1

    async def test_empty_keyword_keeps_all(self, admin_client: AsyncClient):
        db = _seed_db()
        app.dependency_overrides[get_db] = _override_db(db)

        resp = await admin_client.get("/api/v1/admin/models", params={"keyword": "  "})

        assert resp.status_code == 200, resp.text
        body = resp.json()["data"]
        assert body["total"] == 2
        assert [m["id"] for m in body["items"]] == [2, 1]  # 创建时间相同


class TestDeploymentListSearch:
    async def test_keyword_matches_deployment_name(self, admin_client: AsyncClient):
        """关键字只出现在部署名、不在任何模型名里 → 仅部署名分支命中。"""
        db = _seed_db()
        app.dependency_overrides[get_db] = _override_db(db)

        resp = await admin_client.get("/api/v1/admin/model-deployments", params={"keyword": "DEMO"})

        assert resp.status_code == 200, resp.text
        body = resp.json()["data"]
        assert [d["name"] for d in body["items"]] == ["chat-demo"]
        assert body["total"] == 1

    async def test_keyword_matches_model_name(self, admin_client: AsyncClient):
        """部署名本身不含关键字，但所属模型名命中 → 该部署也应出现。"""
        db = _seed_db()
        app.dependency_overrides[get_db] = _override_db(db)

        resp = await admin_client.get("/api/v1/admin/model-deployments", params={"keyword": "qwen"})

        assert resp.status_code == 200, resp.text
        names = [d["name"] for d in resp.json()["data"]["items"]]
        assert names == ["chat-demo", "qwen-prod"]  # 创建时间相同，按部署 ID 倒序

    async def test_empty_keyword_keeps_all(self, admin_client: AsyncClient):
        db = _seed_db()
        app.dependency_overrides[get_db] = _override_db(db)

        resp = await admin_client.get("/api/v1/admin/model-deployments")

        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["total"] == 3
