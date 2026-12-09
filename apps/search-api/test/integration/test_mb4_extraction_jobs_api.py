"""integration 层：MB4 抽取任务三端点真库流（memory-api.md §4.12~4.14，M6 批次 6；
requires_db；跑在 .env.test 测试库）。

真库口径同 test_memory_p1_write_admin（真 AsyncPostgresStore + 确定性假嵌入，零网关
依赖）；**worker 运行时不启动**（get_extraction_runtime().start() 不在测试内调用——
enqueue 只进进程内队列零消费），任务行停留 pending → 三错误码与列表/详情面确定性
可断言；管线执行（run_job）归 test_mb4_extraction_pipeline.py 直驱。

覆盖面：
- POST /memory/extraction/jobs：201 face {job_id, status:"pending"} + 404001 线程
  不存在 + 403001 memory_enabled=false + 409004 已有 pending/running（预查 + DB 部分
  唯一索引兜底双防线——绕过预查直插撞 uq_mem_jobs_thread_active 亦 409004）；
  **不受 implicit_learning_enabled 限制**（关掉自动抽取手动仍 201）；
- GET /memory/extraction/jobs：列表 face + status/thread_id 过滤 + input_turn_count
  只计非无痕轮（无痕轮物理不进 input_turn_ids）+ 跨用户隔离（他用户任务不可见）；
- GET /memory/extraction/jobs/{job_id}：详情 face（+applied+input_turn_ids；
  candidates 不进 API）+ 404001 不存在/跨用户同形。
"""
import uuid

import pytest
from sqlalchemy import select

from app.core.config import common_settings
from app.db.models import MemoryExtractionJob, Thread, Turn
from app.db.session import get_session_factory
from test.integration.test_m5_memory_infra import (
    _clean_memory_tables,
    _clean_store_namespace,
    _install_fake_embedder,
)

pytestmark = pytest.mark.requires_db

_OTHER_USER = "00000000-0000-4000-8000-000000000042"


@pytest.fixture
async def memory_runtime(migrated_db, monkeypatch: pytest.MonkeyPatch):
    """真库 + 已迁移到 head + 真实 store（确定性嵌入）+ app store 依赖注入。"""
    _install_fake_embedder(monkeypatch)
    from app import dependencies
    from app.db.langgraph_store import MemoryStoreRuntime
    from app.main import app

    runtime = MemoryStoreRuntime()
    await runtime.start()
    app.dependency_overrides[dependencies.get_store] = lambda: runtime.store
    try:
        yield runtime
    finally:
        app.dependency_overrides.pop(dependencies.get_store, None)
        await runtime.stop()


@pytest.fixture
async def jobs_clean(memory_runtime):
    """store 域 + 记忆四表 + 本文件种下的 threads/turns 行自清。"""
    seeded: list[tuple[object, object]] = []
    try:
        yield seeded
    finally:
        await _clean_memory_tables()  # 先清记忆四表（jobs FK→threads——后删线程防 FK）
        factory = get_session_factory()
        async with factory() as session:
            for model, ids in reversed(seeded):
                for row_id in ids:
                    row = await session.get(model, row_id)
                    if row is not None:
                        await session.delete(row)
            await session.commit()
        await _clean_store_namespace(memory_runtime.store, common_settings.default_user_id)
        await _clean_store_namespace(memory_runtime.store, _OTHER_USER)


async def _ensure_user(uid_str: str, *, seeded: list | None = None) -> None:
    """幂等补种第二用户行（threads FK→users；登记清理——只在测试内自行建行时删）。"""
    from app.db.models import User

    uid = uuid.UUID(uid_str)
    factory = get_session_factory()
    async with factory() as session:
        if await session.get(User, uid) is not None:
            return
        row = User(id=uid, name="mb4-cross-user-probe")
        session.add(row)
        await session.commit()
    if seeded is not None:
        seeded.append((User, [uid]))


async def _seed_thread_with_turns(
    *,
    user_id: str | None = None,
    turns: list[dict] | None = None,
    seeded: list | None = None,
) -> tuple[Thread, list[Turn]]:
    """直种 threads/turns 行（ORM 单元工作，零裸 SQL）；调用方负责登记清理。"""
    uid = uuid.UUID(user_id or common_settings.default_user_id)
    if user_id:
        await _ensure_user(user_id, seeded=seeded)
    factory = get_session_factory()
    thread = Thread(user_id=uid, title="MB4 抽取任务测试线程")
    async with factory() as session:
        session.add(thread)
        await session.flush()
        rows: list[Turn] = []
        for spec in turns or []:
            row = Turn(
                thread_id=thread.id,
                user_id=uid,
                mode=spec.get("mode", "fast"),
                status=spec.get("status", "completed"),
                query=spec.get("query", "测试问题？"),
                answer_md=spec.get("answer_md", "测试答案。"),
                chat_model_key=spec.get("chat_model_key", "qwen"),
                model_name=spec.get("model_name", "test-model"),
                incognito=bool(spec.get("incognito", False)),
                cancel_reason=spec.get("cancel_reason"),
            )
            session.add(row)
            rows.append(row)
        await session.flush()
        await session.commit()
        return thread, rows


async def _call(method: str, path: str, *, json_body: dict | None = None):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, json=json_body)


async def _job_rows() -> list[MemoryExtractionJob]:
    factory = get_session_factory()
    async with factory() as session:
        return (await session.scalars(select(MemoryExtractionJob))).all()


class TestManualTrigger:
    async def test_create_returns_201_pending_face(self, memory_runtime, jobs_clean) -> None:
        thread, turns = await _seed_thread_with_turns(
            turns=[{"query": "怎么选向量数据库？", "answer_md": "选型要点……"}]
        )
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        resp = await _call(
            "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(thread.id)}
        )
        assert resp.status_code == 201
        body = resp.json()
        assert body["code"] == "0"
        assert body["data"]["status"] == "pending"
        assert uuid.UUID(body["data"]["job_id"])
        # 行落库：trigger_type=manual、input 含该非无痕轮
        rows = await _job_rows()
        assert len(rows) == 1
        assert rows[0].trigger_type == "manual"
        assert [str(t) for t in rows[0].input_turn_ids] == [str(turns[0].id)]

    async def test_404001_thread_not_exists_or_cross_user(
        self, memory_runtime, jobs_clean
    ) -> None:
        missing = await _call(
            "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(uuid.uuid4())}
        )
        assert missing.status_code == 404
        assert missing.json()["code"] == "404001"
        # 跨用户线程同形（不泄漏存在性）
        other_thread, turns = await _seed_thread_with_turns(
            user_id=_OTHER_USER, turns=[{"query": "q"}], seeded=jobs_clean
        )
        jobs_clean.append((Thread, [other_thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        cross = await _call(
            "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(other_thread.id)}
        )
        assert cross.status_code == 404
        assert cross.json()["code"] == "404001"

    async def test_403001_memory_disabled(self, memory_runtime, jobs_clean) -> None:
        thread, turns = await _seed_thread_with_turns(turns=[{"query": "q"}])
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        off = await _call(
            "PUT", "/api/v1/memory/settings", json_body={"memory_enabled": False}
        )
        assert off.status_code == 200
        try:
            resp = await _call(
                "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(thread.id)}
            )
            assert resp.status_code == 403
            assert resp.json()["code"] == "403001"
            assert await _job_rows() == []
        finally:
            back = await _call(
                "PUT", "/api/v1/memory/settings", json_body={"memory_enabled": True}
            )
            assert back.status_code == 200

    async def test_409004_active_job_exists(self, memory_runtime, jobs_clean) -> None:
        thread, turns = await _seed_thread_with_turns(turns=[{"query": "q"}])
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        first = await _call(
            "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(thread.id)}
        )
        assert first.status_code == 201
        second = await _call(
            "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(thread.id)}
        )
        assert second.status_code == 409
        assert second.json()["code"] == "409004"

    async def test_409004_db_partial_unique_index_fallback(
        self, memory_runtime, jobs_clean
    ) -> None:
        """绕过预查直插活动任务行 → 二次插入撞 uq_mem_jobs_thread_active → 409004
        （DB 级兜底防线——memory-data-model §4.2 部分唯一索引逐字）。"""
        thread, turns = await _seed_thread_with_turns(turns=[{"query": "q"}])
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        factory = get_session_factory()
        async with factory() as session:
            session.add(
                MemoryExtractionJob(
                    user_id=uuid.UUID(common_settings.default_user_id),
                    thread_id=thread.id,
                    trigger_type="thread_idle",
                    status="running",
                    input_turn_ids=[str(turns[0].id)],
                )
            )
            await session.commit()
        resp = await _call(
            "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(thread.id)}
        )
        assert resp.status_code == 409
        assert resp.json()["code"] == "409004"

    async def test_not_restricted_by_implicit_learning_disabled(
        self, memory_runtime, jobs_clean
    ) -> None:
        """手动触发不受 implicit_learning_enabled 限制（用户显式动作优先，§4.14 逐字）。"""
        thread, turns = await _seed_thread_with_turns(turns=[{"query": "q"}])
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        off = await _call(
            "PUT", "/api/v1/memory/settings", json_body={"implicit_learning_enabled": False}
        )
        assert off.status_code == 200
        try:
            resp = await _call(
                "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(thread.id)}
            )
            assert resp.status_code == 201
        finally:
            back = await _call(
                "PUT", "/api/v1/memory/settings", json_body={"implicit_learning_enabled": True}
            )
            assert back.status_code == 200


class TestJobsList:
    async def test_list_face_and_incognito_count(self, memory_runtime, jobs_clean) -> None:
        """列表 face + input_turn_count 只计非无痕轮（无痕轮物理不进输入）。"""
        thread, turns = await _seed_thread_with_turns(
            turns=[
                {"query": "正常问题", "answer_md": "答案"},
                {"query": "无痕问题", "answer_md": "答案", "incognito": True},
                {"query": "回滚问题", "answer_md": None, "cancel_reason": "rolled_back",
                 "status": "canceled"},
            ]
        )
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        created = await _call(
            "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(thread.id)}
        )
        assert created.status_code == 201
        job_id = created.json()["data"]["job_id"]

        listing = await _call("GET", "/api/v1/memory/extraction/jobs?limit=50&offset=0")
        assert listing.status_code == 200
        body = listing.json()
        assert body["code"] == "0"
        items = body["data"]["items"]
        assert len(items) == 1
        item = items[0]
        assert set(item) == {
            "job_id", "thread_id", "trigger_type", "status", "input_turn_count",
            "applied_count", "fail_reason", "usage", "started_at", "finished_at",
            "created_at",
        }
        assert item["job_id"] == job_id
        assert item["trigger_type"] == "manual"
        assert item["status"] == "pending"
        # 只计非无痕且非 rolled_back 轮：3 轮增量中仅 1 轮进输入
        assert item["input_turn_count"] == 1
        assert item["applied_count"] == 0
        assert item["fail_reason"] is None
        assert set(item["usage"]) == {"total_tokens", "cost_usd"}
        assert item["usage"]["total_tokens"] is None and item["usage"]["cost_usd"] is None

    async def test_list_status_and_thread_filters(self, memory_runtime, jobs_clean) -> None:
        thread, turns = await _seed_thread_with_turns(turns=[{"query": "q"}])
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        factory = get_session_factory()
        async with factory() as session:
            session.add(
                MemoryExtractionJob(
                    user_id=uuid.UUID(common_settings.default_user_id),
                    thread_id=thread.id,
                    trigger_type="manual",
                    status="skipped",
                    input_turn_ids=[],
                )
            )
            await session.commit()
        by_status = await _call("GET", "/api/v1/memory/extraction/jobs?status=skipped")
        assert by_status.status_code == 200
        assert len(by_status.json()["data"]["items"]) == 1
        by_status_empty = await _call("GET", "/api/v1/memory/extraction/jobs?status=failed")
        assert by_status_empty.json()["data"]["total"] == 0
        by_thread = await _call(
            "GET", f"/api/v1/memory/extraction/jobs?thread_id={thread.id}"
        )
        assert by_thread.json()["data"]["total"] == 1

    async def test_list_cross_user_isolated(self, memory_runtime, jobs_clean) -> None:
        """他用户的任务不可见（user_id 归属过滤——列表天然隔离）。"""
        thread, turns = await _seed_thread_with_turns(
            user_id=_OTHER_USER, turns=[{"query": "q"}], seeded=jobs_clean
        )
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        factory = get_session_factory()
        async with factory() as session:
            session.add(
                MemoryExtractionJob(
                    user_id=uuid.UUID(_OTHER_USER),
                    thread_id=thread.id,
                    trigger_type="manual",
                    status="pending",
                    input_turn_ids=[str(turns[0].id)],
                )
            )
            await session.commit()
        listing = await _call("GET", "/api/v1/memory/extraction/jobs")
        assert listing.json()["data"]["total"] == 0


class TestJobDetail:
    async def test_detail_face_applied_and_input_turn_ids(
        self, memory_runtime, jobs_clean
    ) -> None:
        thread, turns = await _seed_thread_with_turns(
            turns=[{"query": "q1", "answer_md": "a1"}, {"query": "q2 无痕", "incognito": True}]
        )
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        created = await _call(
            "POST", "/api/v1/memory/extraction/jobs", json_body={"thread_id": str(thread.id)}
        )
        job_id = created.json()["data"]["job_id"]
        detail = await _call("GET", f"/api/v1/memory/extraction/jobs/{job_id}")
        assert detail.status_code == 200
        data = detail.json()["data"]
        # 详情 = 列表项字段 + applied + input_turn_ids；candidates 不进 API
        assert set(data) == {
            "job_id", "thread_id", "trigger_type", "status", "input_turn_count",
            "applied_count", "fail_reason", "usage", "started_at", "finished_at",
            "created_at", "applied", "input_turn_ids",
        }
        assert data["input_turn_count"] == 1
        assert len(data["input_turn_ids"]) == 1
        assert data["input_turn_ids"][0] == str(turns[0].id)
        assert data["applied"] == []
        assert "candidates" not in data

    async def test_detail_404001_missing_and_cross_user(
        self, memory_runtime, jobs_clean
    ) -> None:
        missing = await _call("GET", f"/api/v1/memory/extraction/jobs/{uuid.uuid4()}")
        assert missing.status_code == 404
        assert missing.json()["code"] == "404001"
        # 跨用户任务同形
        thread, turns = await _seed_thread_with_turns(
            user_id=_OTHER_USER, turns=[{"query": "q"}], seeded=jobs_clean
        )
        jobs_clean.append((Thread, [thread.id]))
        jobs_clean.append((Turn, [t.id for t in turns]))
        factory = get_session_factory()
        async with factory() as session:
            row = MemoryExtractionJob(
                user_id=uuid.UUID(_OTHER_USER),
                thread_id=thread.id,
                trigger_type="manual",
                status="pending",
                input_turn_ids=[str(turns[0].id)],
            )
            session.add(row)
            await session.flush()
            row_id = row.id
            await session.commit()
        cross = await _call("GET", f"/api/v1/memory/extraction/jobs/{row_id}")
        assert cross.status_code == 404
        assert cross.json()["code"] == "404001"
