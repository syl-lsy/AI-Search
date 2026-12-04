"""integration 层：M5 批次 1（MB1）记忆基建真库验证（requires_db；跑在 .env.test 测试库）。

覆盖面（⑧ 测试面；**全文件零裸 SQL**——列事实由 `alembic check`（迁移↔ORM 零漂移）
与 unit 层 ORM 元数据契约测试（test_db_models.py）承载，行事实走 ORM 查询，schema
清单走 SQLAlchemy inspector，删行走 ORM 实例删——零裸 SQL 字符串）：
- 迁移 0019_m5_memory：表清单/turns.incognito 列事实 + 默认用户开关 seed（ORM）+
  0018↔0019 降级升级往返（契约 §8 全量可逆）；
- langgraph store setup 幂等两遍（契约 §8「幂等可重入」+ 批次 0 verdict 2）——
  同 runtime 二次 start 复用 + 跨 runtime 实例 setup 二连调零错；store 真库读写往返
  （aput/aget/asearch/adelete）；alembic check 在 langgraph schema 咬合后仍零漂移
  （env.py include_name 过滤防误捕获的活体验证——ADR-M1 规则 1）；
- memory_service 真库流：save_explicit → memory_events 审计行落库 / 去重 / 无痕 /
  PII / list/get/delete/clear / semantic_search（确定性假嵌入——零网络）；
- settings REST 双端点（真库 + 进程内 ASGI；store 依赖假体覆写）。

缺 .env.test / 测试库不可达时整模块 skip（conftest 口径）。嵌入通道 monkeypatch
`app.db.langgraph_store._embed_for_store`（sha256 确定性 1024 维向量——同文本余弦
相似度 1，pgvector 检索可断言「同文本 top1」）。测试自清记忆四表与 store namespace
（conftest 套件级截断不覆盖记忆域——memory_events 无 FK 不会被 CASCADE 联动）。
"""
import hashlib
import uuid

import pytest
from sqlalchemy import func, inspect, select

from app.core.config import common_settings
from test.integration.conftest import run_alembic

pytestmark = pytest.mark.requires_db


# ---- 工具（零裸 SQL 纪律：ORM 实例查询/删除 + inspector + store API） ----


class _DeterministicEmbedder:
    """确定性嵌入（sha256 字节展开 1024 维 [-1,1]；同文本→同向量→余弦相似度 1）。"""

    dims = 1024

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            seed = list(digest) * 32
            out.append([(seed[i % len(seed)] / 1024.0) - 0.5 for i in range(self.dims)])
        return out


def _install_fake_embedder(monkeypatch: pytest.MonkeyPatch) -> None:
    """store 域嵌入通道整体换确定性假体（index.embed 引用模块全局——零网关依赖）。"""

    async def _fake_embed(texts) -> list[list[float]]:
        return _DeterministicEmbedder().embed(list(texts))

    monkeypatch.setattr("app.db.langgraph_store._embed_for_store", _fake_embed)


async def _table_names() -> set[str]:
    """public schema 表清单（SQLAlchemy inspector——零裸 SQL）。"""
    from app.db.session import get_engine

    engine = get_engine()
    async with engine.connect() as conn:
        names = await conn.run_sync(
            lambda sync_conn: set(inspect(sync_conn).get_table_names(schema="public"))
        )
    return names


async def _turns_column_names() -> list[str]:
    from app.db.session import get_engine

    engine = get_engine()
    async with engine.connect() as conn:
        columns = await conn.run_sync(
            lambda sync_conn: [
                col["name"] for col in inspect(sync_conn).get_columns("turns", schema="public")
            ]
        )
    return columns


async def _fetch_settings_row(user_id: str):
    from app.db.models import UserMemorySettings
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        return await session.get(UserMemorySettings, uuid.UUID(user_id))


async def _clean_memory_tables() -> None:
    """记忆辅助四表清空（ORM 实例删——memory_events 无 FK，suite 级截断不覆盖）。"""
    from app.db.models import MemoryArchive, MemoryEvent, MemoryExtractionJob, UserMemorySettings
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        for model in (MemoryEvent, MemoryArchive, MemoryExtractionJob, UserMemorySettings):
            rows = (await session.scalars(select(model))).all()
            for row in rows:
                await session.delete(row)
        await session.commit()


async def _count_memory_events() -> int:
    from app.db.models import MemoryEvent
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        return int(await session.scalar(select(func.count()).select_from(MemoryEvent)))


async def _clean_store_namespace(store, user_id: str) -> None:
    """store namespace 全清（测试用 user_id 的记忆/profile 两域）。"""
    for ns in (("users", user_id, "memories"), ("users", user_id, "profile")):
        items = await store.asearch(ns, limit=10000)
        for item in items:
            await store.adelete(ns, str(item.key))


@pytest.fixture
async def memory_runtime(migrated_db, monkeypatch: pytest.MonkeyPatch):
    """真库 + 已迁移到 head + 真实 store（确定性嵌入）；用后关连接。"""
    _install_fake_embedder(monkeypatch)
    from app.db.langgraph_store import MemoryStoreRuntime

    runtime = MemoryStoreRuntime()
    await runtime.start()
    try:
        yield runtime
    finally:
        await runtime.stop()


@pytest.fixture
async def memory_clean(memory_runtime):
    """store 域 + 记忆四表自清（默认用户 namespace——service 流测试共用）。"""
    try:
        yield memory_runtime
    finally:
        await _clean_store_namespace(memory_runtime.store, common_settings.default_user_id)
        await _clean_memory_tables()


# ---- 迁移 0019_m5_memory（表清单 / 列事实 / seed / 往返） ----


async def test_0019_tables_and_turns_incognito(migrated_db) -> None:
    """upgrade head：四表在 public + turns.incognito 列在位。"""
    tables = await _table_names()
    for name in (
        "user_memory_settings",
        "memory_extraction_jobs",
        "memory_events",
        "memory_archive",
    ):
        assert name in tables
    assert "incognito" in await _turns_column_names()


async def test_0019_default_user_settings_seed(alembic, migrated_db) -> None:
    """默认用户开关 seed 一行（§4.1 迁移内幂等 seed）：三开关缺省值逐项。

    先降级 0018 再升 head：seed 仅随 0019 首次执行落行——测试库常驻 head 态时
    upgrade 为幂等 no-op、不触发 seed（test_0001_default_user_seed 同款先例）。
    """
    alembic(["downgrade", "0018"])
    alembic(["upgrade", "head"])
    row = await _fetch_settings_row(common_settings.default_user_id)
    assert row is not None
    assert row.memory_enabled is True
    assert row.implicit_learning_enabled is True
    assert row.profile_enabled is False  # 画像默认关（REQ-068）


async def test_0019_downgrade_upgrade_roundtrip(alembic, test_db, migrated_db) -> None:
    """0018↔0019 降级升级往返（契约 §8「全量可逆」）：drop 四表与列 → 再建 + seed。"""
    alembic(["downgrade", "0018"])
    tables = await _table_names()
    for name in (
        "user_memory_settings",
        "memory_extraction_jobs",
        "memory_events",
        "memory_archive",
    ):
        assert name not in tables
    assert "incognito" not in await _turns_column_names()
    alembic(["upgrade", "head"])
    tables = await _table_names()
    for name in (
        "user_memory_settings",
        "memory_extraction_jobs",
        "memory_events",
        "memory_archive",
    ):
        assert name in tables
    row = await _fetch_settings_row(common_settings.default_user_id)
    assert row is not None and row.memory_enabled is True  # seed 在全新表上再建（幂等）


# ---- langgraph store setup（幂等两遍 + include_name 防误捕获 + 真库读写） ----


async def test_store_setup_idempotent_two_pass(memory_runtime, alembic) -> None:
    """setup 幂等两遍：① 同 runtime 二次 start 复用实例；② 跨 runtime 实例（等价
    进程重启）setup 二连调零错（契约 §8「幂等可重入」）；③ store 建表后 alembic
    check 仍零漂移（include_name 只管 public——ADR-M1 规则 1 活体验证）。"""
    from app.db.langgraph_store import MemoryStoreRuntime

    store = memory_runtime.store
    await store.setup()  # 第二遍直接 setup（首遍在 fixture 的 start 内）——零错
    first = await memory_runtime.start()  # 同实例幂等（零重连）
    assert first is store

    second_runtime = MemoryStoreRuntime()
    await second_runtime.start()  # 独立连接再跑一遍全套 provisioning——零错
    try:
        await second_runtime.store.setup()  # 第三遍——仍零错
    finally:
        await second_runtime.stop()
    # 库自建表全部落 langgraph schema（search_path 首位真实存在）——public 零残留
    public_tables = await _table_names()
    for name in ("store", "store_vectors", "store_migrations", "vector_migrations"):
        assert name not in public_tables, f"{name} 误落 public（schema 前置建失守）"
    alembic(["check"])  # langgraph schema 表存在后零漂移（include_name 过滤生效）


async def test_store_roundtrip_and_semantic_search(memory_clean) -> None:
    """store 真库读写往返 + 语义检索（确定性向量）：aput→aget 对称 + filter 预过滤 +
    同文本 top1 + adelete。"""
    store = memory_clean.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    value = {
        "text": "用户偏好官方文档站点",
        "category": "source",
        "origin": "explicit",
        "confidence": 1.0,
        "importance": 1.0,
        "validity": "current",
        "usage_count": 0,
    }
    key = str(uuid.uuid4())
    await store.aput(ns, key, value)
    item = await store.aget(ns, key)
    assert item is not None
    assert dict(item.value) == value
    # superseded 条目被 filter 服务端预过滤（批次 0 verdict 1 语义）
    old_key = str(uuid.uuid4())
    await store.aput(ns, old_key, dict(value, validity="superseded"))
    results = await store.asearch(
        ns, query="用户偏好官方文档站点", filter={"validity": "current"}, limit=5
    )
    assert results, "current 条目应命中"
    assert str(results[0].key) == key  # 同文本向量余弦相似度 1 → top1
    assert all(r.value["validity"] == "current" for r in results)
    # 全列表检索（无 query——列表/去重/清空面的形态基础）
    listing = await store.asearch(ns, filter=None, limit=100)
    assert {str(i.key) for i in listing} >= {key, old_key}
    await store.adelete(ns, key)
    assert await store.aget(ns, key) is None


# ---- memory_service 真库流（审计落库 / 去重 / 门控 / CRUD / 注入打包） ----


async def test_save_explicit_persists_store_and_audit(memory_clean) -> None:
    """save_explicit：store 写入 + memory_events 审计行落库（真库 flush→commit）。"""
    from app.db.session import get_session_factory
    from app.services.memory_service import MemoryService

    store = memory_clean.store
    uid = common_settings.default_user_id
    factory = get_session_factory()
    async with factory() as session:
        service = MemoryService(session, store, spec_payload_provider=lambda: {})
        outcome = await service.save_explicit(
            user_id=uid, text="用户偏好官方文档站点", category="source",
            thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()), incognito=False,
        )
        assert outcome.status == "saved"
        await session.commit()  # 测试内收口事务（get_db 等价）
    item = await store.aget(("users", uid, "memories"), outcome.memory_id)
    assert item is not None and item.value["origin"] == "explicit"
    assert await _count_memory_events() == 1  # 审计行真库落位（add 事件恰一）


async def test_save_explicit_gates_do_not_persist(memory_clean) -> None:
    """无痕 / PII（占位词）两条门控路径：零 store 写入、零审计行。"""
    from app.db.session import get_session_factory
    from app.services.memory_service import MemoryService

    store = memory_clean.store
    uid = common_settings.default_user_id
    factory = get_session_factory()
    async with factory() as session:
        service = MemoryService(session, store, spec_payload_provider=lambda: {})
        incognito_outcome = await service.save_explicit(
            user_id=uid, text="无痕轮指令", thread_id=str(uuid.uuid4()),
            turn_id=str(uuid.uuid4()), incognito=True,
        )
        pii_outcome = await service.save_explicit(
            user_id=uid, text="记住电话是[手机号]", thread_id=str(uuid.uuid4()),
            turn_id=str(uuid.uuid4()), incognito=False,
        )
        assert incognito_outcome.status == "discarded_incognito"
        assert pii_outcome.status == "pii_rejected"
    assert await _count_memory_events() == 0
    items = await store.asearch(("users", uid, "memories"), limit=100)
    assert items == []


async def test_dedup_and_crud_roundtrip(memory_clean) -> None:
    """去重 / list / get / delete / clear 全链（真 store + 真审计）。"""
    from app.db.session import get_session_factory
    from app.services.memory_service import MemoryService

    store = memory_clean.store
    uid = common_settings.default_user_id
    ns = ("users", uid, "memories")
    factory = get_session_factory()
    async with factory() as session:
        service = MemoryService(session, store, spec_payload_provider=lambda: {})
        first = await service.save_explicit(
            user_id=uid, text="喜欢简洁排版", category="style",
            thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()), incognito=False,
        )
        assert first.status == "saved"
        dup = await service.save_explicit(
            user_id=uid, text="喜欢简洁排版", category="style",
            thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()), incognito=False,
        )
        assert dup.status == "duplicate"
        await session.commit()

        items, total = await service.list_items(user_id=uid)
        assert total == 1 and items[0].memory_id == first.memory_id
        got = await service.get_item(user_id=uid, memory_id=first.memory_id)
        assert got.text == "喜欢简洁排版" and got.category == "style"
        assert await service.delete_item(user_id=uid, memory_id=first.memory_id) is True
        await session.commit()
    assert await store.aget(ns, first.memory_id) is None
    # clear（scope=all）连 profile 文档一并清空（v1.6）——先种 profile 再清
    await store.aput(
        ("users", uid, "profile"), "main",
        {"kind": "profile", "markdown": "后端工程师", "updated_at": "2026-12-04T00:00:00Z"},
    )
    async with factory() as session:
        service = MemoryService(session, store, spec_payload_provider=lambda: {})
        manual = await service.save_manual(user_id=uid, text="部署环境 macOS")
        assert manual.status == "saved"
        deleted = await service.clear_memories(user_id=uid, scope="all")
        assert deleted == 1  # 仅 manual 条目被清（显式条已删）
        await session.commit()
    profile_after = await store.aget(("users", uid, "profile"), "main")
    assert profile_after is None  # scope=all 联动清空 profile（v1.6）


async def test_semantic_search_current_only(memory_clean) -> None:
    """semantic_search：filter={validity:"current"} 服务端预过滤（superseded 排除）。"""
    from app.db.session import get_session_factory
    from app.services.memory_service import MemoryService

    store = memory_clean.store
    uid = common_settings.default_user_id
    thread_id = str(uuid.uuid4())
    turn_id = str(uuid.uuid4())
    await store.aput(
        ("users", uid, "memories"), str(uuid.uuid4()),
        {
            "text": "项目使用 pgvector", "category": "fact", "origin": "explicit",
            "confidence": 1.0, "importance": 1.0, "validity": "superseded",
            "usage_count": 0, "thread_id": thread_id, "turn_id": turn_id,
        },
    )
    await store.aput(
        ("users", uid, "memories"), str(uuid.uuid4()),
        {
            "text": "项目使用 pgvector", "category": "fact", "origin": "explicit",
            "confidence": 1.0, "importance": 1.0, "validity": "current",
            "usage_count": 0, "thread_id": thread_id, "turn_id": turn_id,
        },
    )
    factory = get_session_factory()
    async with factory() as session:
        service = MemoryService(session, store, spec_payload_provider=lambda: {})
        items = await service.semantic_search(user_id=uid, query="项目使用 pgvector")
        assert len(items) == 1
        assert items[0].validity == "current"


async def test_pack_injection_end_to_end_with_profile(memory_clean) -> None:
    """pack_injection 骨架真库端到端：条目分流 + profile 读段 + 门控短路。"""
    from app.db.session import get_session_factory
    from app.services.memory_service import MemoryService

    store = memory_clean.store
    uid = common_settings.default_user_id
    async with get_session_factory()() as session:
        service = MemoryService(session, store, spec_payload_provider=lambda: {})
        pack = await service.pack_injection(user_id=uid, query="任意", incognito=True)
        assert pack.hits == [] and pack.memory_block == ""  # 无痕整段跳过
        await service.save_explicit(
            user_id=uid, text="偏好官方文档", category="source",
            thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()), incognito=False,
        )
        await service.save_explicit(
            user_id=uid, text="回答保持简洁风格", category="style",
            thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()), incognito=False,
        )
        await session.commit()
        pack = await service.pack_injection(user_id=uid, query="检索偏好", incognito=False)
        assert {h["category"] for h in pack.hits} == {"source", "style"}
        assert pack.memory_hints == ["偏好官方文档"]  # source → rewrite 通道
        assert "回答保持简洁风格" in pack.memory_block  # style → prompt 通道
        assert pack.profile_used is False  # profile_enabled 缺省 false（REQ-068 默认关）
        # profile_enabled=true（显式开）+ 非空 markdown → 读段生效
        from app.schemas.memory import MemorySettingsUpdateRequest

        await service.update_settings(uid, MemorySettingsUpdateRequest(profile_enabled=True))
        await session.commit()
        await store.aput(
            ("users", uid, "profile"), "main",
            {"kind": "profile", "markdown": "后端工程师", "updated_at": "2026-12-04T00:00:00Z"},
        )
        pack = await service.pack_injection(user_id=uid, query="检索偏好", incognito=False)
        assert pack.profile_used is True
        assert "用户画像" in pack.memory_block


# ---- settings REST 双端点（真库 + 进程内 ASGI） ----


@pytest.fixture
def memory_rest_overrides() -> None:
    """settings 端点的 store 依赖假体覆写（settings 面不触 store；lifespan 未跑）。"""
    from app import dependencies
    from app.main import app

    app.dependency_overrides[dependencies.get_store] = lambda: object()
    yield
    app.dependency_overrides.pop(dependencies.get_store, None)


async def test_settings_rest_roundtrip(migrated_db, memory_rest_overrides) -> None:
    """GET（信封 + 缺省值）/ PUT（落库）/ 再 GET（读回更新值）——统一成功信封。"""
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    uid = common_settings.default_user_id
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/memory/settings")
        assert resp.status_code == 200
        body = resp.json()
        assert body["code"] == "0" and body["message"] == "ok"
        assert body["data"]["memory_enabled"] is True
        assert body["data"]["implicit_learning_enabled"] is True
        assert body["data"]["profile_enabled"] is False
        assert body["data"]["updated_at"] is not None

        resp = await client.put("/api/v1/memory/settings", json={"memory_enabled": False})
        assert resp.status_code == 200
        body = resp.json()
        assert body["code"] == "0"
        assert body["data"]["memory_enabled"] is False
        assert body["data"]["profile_enabled"] is False  # 未触及字段不变

        row = await _fetch_settings_row(uid)
        assert row is not None and row.memory_enabled is False  # 真库落位

        resp = await client.get("/api/v1/memory/settings")
        assert resp.json()["data"]["memory_enabled"] is False


async def test_settings_rest_rejects_empty_and_loose_types(
    migrated_db, memory_rest_overrides
) -> None:
    """PUT：零有效字段 → 400001；宽松布尔（"yes"/1）→ 400001（strict 纪律）。"""
    from httpx import ASGITransport, AsyncClient

    from app.main import app

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.put("/api/v1/memory/settings", json={})
        assert resp.status_code == 400
        assert resp.json()["code"] == "400001"
        for bad in ({"memory_enabled": "yes"}, {"memory_enabled": 1}):
            resp = await client.put("/api/v1/memory/settings", json=bad)
            assert resp.status_code == 400, bad
            assert resp.json()["code"] == "400001", bad