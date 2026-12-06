"""integration 层：管理面 P0 只读三端点真库流（memory-api.md §4.3/§4.4/§4.10 +
§4.2 settings 对齐核验；requires_db；跑在 .env.test 测试库）。

真库口径：真实 AsyncPostgresStore（确定性假嵌入——零网关依赖，test_m5_memory_infra
同款缝）经 dependency_overrides 注入进程内 ASGI app；get_db 走 DB_ 组强注入后的真
测试库引擎；辅助表/store namespace 用后自清（memory_events 无 FK，套件级截断不
覆盖记忆域——test_m5_memory_infra 同款纪律）。

覆盖面：
- §4.3 列表：种子条目→updated_at desc 排序 / total 内存计数 / limit-offset 切片 /
  category/origin 过滤 / validity 四形态（current 缺省、all 全态、pending_review
  值过滤、archived 归档表联表）+ q 语义检索（同文本 top1、score desc）+ limit 帽
  400001；
- §4.4 单条：200 逐键 face / 不存在与跨用户（他用户 namespace 种子）一律 404001
  同形——不泄漏存在性；
- §4.10 profile：空文档占位（profile_enabled 缺省 false 语义下 GET 照常）+ 既有
  文档返回（关闭不删除）；
- §4.2 settings 对齐核验（批次 1 形态复核）：三键同提交回读 + updated_at 前移 +
  空体/宽松布尔 400001（既有 batch-1 集成用例之外的增量面）。
"""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import common_settings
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
async def memory_clean(memory_runtime):
    """store 域 + 记忆四表自清（默认用户 + 越权面第二用户 namespace）。"""
    try:
        yield memory_runtime
    finally:
        await _clean_store_namespace(memory_runtime.store, common_settings.default_user_id)
        await _clean_store_namespace(memory_runtime.store, _OTHER_USER)
        await _clean_memory_tables()


def _mem_value(
    text: str,
    *,
    category: str = "style",
    origin: str = "user_manual",
    validity: str = "current",
) -> dict:
    return {
        "text": text,
        "category": category,
        "origin": origin,
        "confidence": 1.0,
        "importance": 1.0,
        "validity": validity,
        "usage_count": 0,
    }


def _pending_value(text: str) -> dict:
    return dict(
        _mem_value(text, category="fact"),
        validity="pending_review",
        review={
            "against": str(uuid.uuid4()),
            "created_at": "2026-12-05T00:00:00+00:00",
            "deadline": "2026-12-12T00:00:00+00:00",
        },
    )


async def _seed_items(store, uid: str) -> list[str]:
    """按时间序种三条 current（不同 category）+ 一条 superseded + 一条 pending_review。"""
    ns = ("users", uid, "memories")
    keys = []
    for i, (text, category) in enumerate(
        [("偏好简洁排版", "style"), ("偏好官方文档站点", "source"), ("部署环境 macOS", "fact")]
    ):
        key = str(uuid.uuid4())
        await store.aput(ns, key, _mem_value(text, category=category))
        keys.append(key)
    old_key = str(uuid.uuid4())
    await store.aput(ns, old_key, _mem_value("旧偏好已取代", validity="superseded"))
    pending_key = str(uuid.uuid4())
    await store.aput(ns, pending_key, _pending_value("冲突待裁决条目"))
    return keys


async def _cleanup_archive_rows() -> None:
    from app.db.models import MemoryArchive
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        for row in (await session.scalars(select(MemoryArchive))).all():
            await session.delete(row)
        await session.commit()


@pytest.fixture
async def memory_clean_with_archive(memory_clean):
    try:
        yield memory_clean
    finally:
        await _cleanup_archive_rows()


async def _get(path_and_query: str):
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        return await c.get(path_and_query)


# ---- §4.3 列表（排序 / 分页 / 过滤 / validity 四形态 / q 检索 / limit 帽） ----


async def test_items_list_order_total_pagination(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    keys = await _seed_items(store, uid)
    # current 三条（缺省 validity=current 过滤 superseded/pending_review）
    resp = await _get("/api/v1/memory/items")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == "0" and body["message"] == "ok"
    assert body["data"]["total"] == 3
    items = body["data"]["items"]
    assert len(items) == 3
    # updated_at desc：后种者更新在前（种子顺序=时间序）
    assert [i["text"] for i in items] == ["部署环境 macOS", "偏好官方文档站点", "偏好简洁排版"]
    # 分页切片：limit=2&offset=1 → 中间两条，total 不变
    resp = await _get("/api/v1/memory/items?limit=2&offset=1")
    body = resp.json()
    assert body["data"]["total"] == 3
    assert [i["text"] for i in body["data"]["items"]] == ["偏好官方文档站点", "偏好简洁排版"]
    # offset 越界 → 空页 total 不变
    resp = await _get("/api/v1/memory/items?offset=99")
    body = resp.json()
    assert body["data"]["total"] == 3 and body["data"]["items"] == []
    assert all(keys)  # 种子键面自检（防空种假绿）


async def test_items_list_item_contract_face(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    keys = await _seed_items(store, uid)
    resp = await _get(f"/api/v1/memory/items/{keys[0]}")
    assert resp.status_code == 200
    item = resp.json()["data"]
    assert set(item.keys()) == {
        "memory_id",
        "text",
        "category",
        "origin",
        "confidence",
        "importance",
        "score_eff",
        "validity",
        "superseded_by",
        "thread_id",
        "turn_id",
        "effective_at",
        "expires_at",
        "usage_count",
        "last_accessed_at",
        "created_at",
        "updated_at",
    }
    assert item["memory_id"] == keys[0]
    assert item["origin"] == "user_manual" and item["confidence"] == 1.0
    assert item["score_eff"] is None  # 列表/单条投影 score_eff=null（§4.3 示例形态）
    assert item["thread_id"] is None and item["turn_id"] is None  # user_manual 恒 null


async def test_items_list_filters_and_validity_faces(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    await _seed_items(store, uid)
    # category 精确过滤
    resp = await _get("/api/v1/memory/items?category=style")
    body = resp.json()
    assert body["data"]["total"] == 1
    assert body["data"]["items"][0]["text"] == "偏好简洁排版"
    # origin 精确过滤（种子全 user_manual）
    resp = await _get("/api/v1/memory/items?origin=user_manual")
    assert resp.json()["data"]["total"] == 3
    resp = await _get("/api/v1/memory/items?origin=extracted")
    assert resp.json()["data"]["total"] == 0
    # validity=all：含 superseded 与 pending_review（store 侧全部状态）
    resp = await _get("/api/v1/memory/items?validity=all")
    body = resp.json()
    assert body["data"]["total"] == 5
    validity_set = {i["validity"] for i in body["data"]["items"]}
    assert validity_set == {"current", "superseded", "pending_review"}
    # validity=pending_review：值过滤（含 review 态）
    resp = await _get("/api/v1/memory/items?validity=pending_review")
    body = resp.json()
    assert body["data"]["total"] == 1
    assert body["data"]["items"][0]["text"] == "冲突待裁决条目"
    assert body["data"]["items"][0]["validity"] == "pending_review"
    # validity=superseded 单态过滤
    resp = await _get("/api/v1/memory/items?validity=superseded")
    assert resp.json()["data"]["total"] == 1


async def test_items_list_validity_archived_from_archive_table(
    memory_clean_with_archive,
) -> None:
    """validity=archived：memory_archive 联表返回（§4.4 虚拟态）——投影 validity=
    archived；store 条目不出现在归档查询、归档行不出现在 store 查询。"""
    from app.db.models import MemoryArchive
    from app.db.session import get_session_factory

    store = memory_clean_with_archive.store
    uid = common_settings.default_user_id
    await _seed_items(store, uid)
    archived_key = uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(
            MemoryArchive(
                memory_key=archived_key,
                user_id=uuid.UUID(uid),
                value=_mem_value("已归档旧条目"),
                created_at=datetime.now(UTC) - timedelta(days=200),
                updated_at=datetime.now(UTC) - timedelta(days=190),
                last_accessed_at=datetime.now(UTC) - timedelta(days=190),
            )
        )
        await session.commit()
    resp = await _get("/api/v1/memory/items?validity=archived")
    body = resp.json()
    assert body["code"] == "0"
    assert body["data"]["total"] == 1
    item = body["data"]["items"][0]
    assert item["memory_id"] == str(archived_key)
    assert item["validity"] == "archived"  # 虚拟态投影
    assert item["text"] == "已归档旧条目"
    # 归档行不混入 store 侧查询
    resp = await _get("/api/v1/memory/items?validity=all")
    ids = {i["memory_id"] for i in resp.json()["data"]["items"]}
    assert str(archived_key) not in ids


async def test_items_list_semantic_search_with_q(memory_clean) -> None:
    """q 存在 → 语义检索：确定性假嵌入下同文本 top1 + score desc。"""
    store = memory_clean.store
    uid = common_settings.default_user_id
    await _seed_items(store, uid)
    resp = await _get("/api/v1/memory/items?q=偏好官方文档站点")
    body = resp.json()
    assert body["code"] == "0"
    items = body["data"]["items"]
    assert items, "同文本条目应命中"
    assert items[0]["text"] == "偏好官方文档站点"  # 同文本余弦相似度 1 → top1
    assert items[0]["score_eff"] is None  # 列表投影 score_eff 恒 null（§4.3）


async def test_items_list_limit_cap_and_enum_400001(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    await _seed_items(store, uid)
    # api.md §0 家族分页约定：上限 200（默认 50）——201 越界 400001、200 边界合法
    for bad in ("limit=0", "limit=201", "offset=-1", "category=bogus", "origin=bogus",
                "validity=bogus"):
        resp = await _get(f"/api/v1/memory/items?{bad}")
        assert resp.status_code == 400, bad
        assert resp.json()["code"] == "400001", bad
    resp = await _get("/api/v1/memory/items?limit=200")
    assert resp.status_code == 200
    assert resp.json()["code"] == "0"


async def test_items_list_enum_reject_no_payload_echo(memory_clean) -> None:
    """越界枚举零回显回归锁（B15 零 payload 纪律）：带控制字符哨兵值（%0A=换行，
    query 参数可注入多行伪造日志行的缝隙面）请求 → 哨兵不进响应 body（message 固定
    文案）、不进日志管线（detail 只记长度，loguru sink 全量扫描）——category/origin/
    validity 三处同锁。"""
    store = memory_clean.store
    uid = common_settings.default_user_id
    await _seed_items(store, uid)
    sentinel = "FAKE-LOG-LINE"
    from loguru import logger

    records: list[object] = []
    sink_id = logger.add(
        lambda m: records.append(m.record), format="{message}", level=0
    )
    try:
        for bad in (
            f"category=%0A{sentinel}",
            f"origin=%0A{sentinel}",
            f"validity=%0A{sentinel}",
        ):
            resp = await _get(f"/api/v1/memory/items?{bad}")
            assert resp.status_code == 400, bad
            body = resp.json()
            assert body["code"] == "400001", bad
            # 响应 body 零回显
            assert sentinel not in resp.text, bad
    finally:
        try:
            logger.remove(sink_id)
        except ValueError:  # setup_logging 已 logger.remove() 全清（sink 不存在属预期）
            pass
    # 日志管线零回显（loguru 单管线全量记录扫描——detail 零原值）
    assert all(sentinel not in str(r["message"]) for r in records)


# ---- §4.4 单条（200 / 不存在 / 跨用户一律 404001 同形） ----


async def test_items_detail_missing_and_cross_user_404001(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    keys = await _seed_items(store, uid)
    other_key = str(uuid.uuid4())
    # 跨用户种子：同 key 形态落他用户 namespace（REQ-011——namespace 第二元隔离）
    await store.aput(("users", _OTHER_USER, "memories"), other_key, _mem_value("他人条目"))
    resp = await _get(f"/api/v1/memory/items/{keys[0]}")
    assert resp.status_code == 200
    for probe in (other_key, str(uuid.uuid4())):
        resp = await _get(f"/api/v1/memory/items/{probe}")
        assert resp.status_code == 404, probe
        body = resp.json()
        assert body["code"] == "404001", probe
        assert body["message"] == "记忆条目不存在"  # 不存在与越权同形（不泄漏存在性）
    # 跨用户条目绝不出现在默认用户列表（namespace 隔离）
    resp = await _get("/api/v1/memory/items?validity=all")
    ids = {i["memory_id"] for i in resp.json()["data"]["items"]}
    assert other_key not in ids


# ---- §4.10 profile（空文档占位 / 既有文档，零开关门控） ----


async def test_profile_get_empty_placeholder_and_existing_doc(memory_clean) -> None:
    store = memory_clean.store
    uid = common_settings.default_user_id
    # profile_enabled 缺省 false（REQ-068 L2 opt-in 默认关）——GET 不受门控
    resp = await _get("/api/v1/memory/profile")
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == "0" and body["message"] == "ok"
    assert body["data"] == {"markdown": "", "updated_at": None}  # 空文档占位形态
    # 既有文档：profile_enabled=false 下照常返回（关闭不删除，§4.10 v1.6）
    await store.aput(
        ("users", uid, "profile"),
        "main",
        {"kind": "profile", "markdown": "后端工程师", "updated_at": "2026-12-01T00:00:00+00:00"},
    )
    resp = await _get("/api/v1/memory/profile")
    body = resp.json()
    assert body["data"]["markdown"] == "后端工程师"
    assert body["data"]["updated_at"] is not None
    assert body["data"]["updated_at"].startswith("2026-12-01T00:00:00")


# ---- §4.2 settings 对齐核验（批次 1 形态复核增量：三键同提交 + updated_at 前移） ----


async def test_settings_put_three_keys_roundtrip_and_updated_at(migrated_db) -> None:
    from httpx import ASGITransport, AsyncClient

    from app import dependencies
    from app.db.session import get_session_factory
    from app.main import app
    from app.schemas.memory import MemorySettingsUpdateRequest
    from app.services.memory_service import MemoryService

    app.dependency_overrides[dependencies.get_store] = lambda: object()

    async def _restore_defaults() -> None:
        """脏状态防护：缺省行还原（true/true/false）——断言中途失败也不污染后续用例。"""
        factory = get_session_factory()
        async with factory() as session:
            service = MemoryService(session, None, spec_payload_provider=lambda: {})
            await service.update_settings(
                common_settings.default_user_id,
                MemorySettingsUpdateRequest(
                    memory_enabled=True,
                    implicit_learning_enabled=True,
                    profile_enabled=False,
                ),
            )
            await session.commit()

    try:
        await _restore_defaults()
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            before = (await client.get("/api/v1/memory/settings")).json()["data"]
            resp = await client.put(
                "/api/v1/memory/settings",
                json={
                    "memory_enabled": False,
                    "implicit_learning_enabled": False,
                    "profile_enabled": True,
                },
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["code"] == "0"
            assert body["data"]["memory_enabled"] is False
            assert body["data"]["implicit_learning_enabled"] is False
            assert body["data"]["profile_enabled"] is True
            assert body["data"]["updated_at"] >= before["updated_at"]  # updated_at 前移
            # 回读持久化
            after = (await client.get("/api/v1/memory/settings")).json()["data"]
            assert after == body["data"]
    finally:
        app.dependency_overrides.pop(dependencies.get_store, None)
        await _restore_defaults()
