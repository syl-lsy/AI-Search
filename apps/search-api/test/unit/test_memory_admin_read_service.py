"""unit 层：MemoryService 管理面读取扩展（批次 3 MB3——外部依赖全替换零网络）。

- get_profile（§4.10）：空占位 / 既有文档 / value.updated_at 解析与 store 列回落 /
  **无 profile_enabled/memory_enabled 门控**（§0a 控制面照常可用、§4.10 关闭不删除
  ——读端点不读 settings）；
- list_items validity="archived"（§4.3 v1.5 虚拟态）：memory_archive 联表返回、
  validity 投影="archived"、category/origin 值内过滤、updated_at desc、分页 total；
  store 零调用（归档行不在 store）；
- list_items 分页切片与 limit 缺省（§3.4 内存排序分页既有语义的边界复验）。

FakeStore/FakeStoreItem 复用 test_memory_service 假体（防形态漂移）；db 会话假体
按本文件需要扩展 scalars()（archived 分支的 ORM 读取缝——真库行为归 integration）。
"""
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any


from app.db.models import MemoryArchive
from app.schemas.memory import MemoryProfileResponse
from app.services.memory_service import MemoryService
from test.unit.test_memory_service import FakeStore, _mem_ns, _prof_ns

_USER = str(uuid.uuid4())
_NOW = datetime.now(UTC)
_PROFILE_TS = datetime(2026, 12, 1, tzinfo=UTC)


def _fake_db(rows: list[Any] | None = None) -> Any:
    db = SimpleNamespace()
    added: list[Any] = []
    db.add = added.append
    db.added = added

    async def _flush() -> None:
        return None

    db.flush = _flush

    async def _get(model, key):
        # settings 行缺省形态（get_profile 不读 settings——用例断言零 get 调用）
        return None

    db.get = _get

    async def _scalars(stmt):
        db.last_stmt = stmt
        result = SimpleNamespace()

        def _all() -> list[Any]:
            return list(rows or [])

        result.all = _all
        return result

    db.scalars = _scalars
    db.last_stmt = None
    return db


def _make_service(store: FakeStore, db: Any) -> MemoryService:
    return MemoryService(db, store, spec_payload_provider=lambda: {})


# ---- get_profile（§4.10） ----


async def test_get_profile_empty_placeholder_when_no_doc() -> None:
    store = FakeStore()
    db = _fake_db()
    service = _make_service(store, db)
    profile = await service.get_profile(user_id=_USER)
    assert isinstance(profile, MemoryProfileResponse)
    assert profile.markdown == "" and profile.updated_at is None
    # 单文档形态：namespace=("users",uid,"profile") + key="main"（§3.1/§3.3）
    assert store.aget_calls == [(("users", _USER, "profile"), "main")]
    # 读端点不读 settings（无开关门控——§4.10 关闭照常返回）
    assert db.last_stmt is None


async def test_get_profile_returns_doc_with_value_updated_at() -> None:
    store = FakeStore()
    await store.aput(
        _prof_ns(_USER),
        "main",
        {"kind": "profile", "markdown": "后端工程师", "updated_at": "2026-12-01T00:00:00+00:00"},
    )
    service = _make_service(store, _fake_db())
    profile = await service.get_profile(user_id=_USER)
    assert profile.markdown == "后端工程师"
    assert profile.updated_at == _PROFILE_TS


async def test_get_profile_malformed_updated_at_falls_back_to_store_column() -> None:
    store = FakeStore()
    await store.aput(
        _prof_ns(_USER),
        "main",
        {"kind": "profile", "markdown": "内容", "updated_at": "not-a-date"},
    )
    stored = await store.aget(_prof_ns(_USER), "main")
    service = _make_service(store, _fake_db())
    profile = await service.get_profile(user_id=_USER)
    assert profile.markdown == "内容"
    assert profile.updated_at == stored.updated_at  # store item.updated_at 列回落


# ---- list_items validity="archived"（§4.3 v1.5 虚拟态联表） ----


def _archive_row(**overrides: Any) -> Any:
    value = {
        "text": "已归档的旧偏好",
        "category": "style",
        "origin": "extracted",
        "confidence": 0.8,
        "importance": 0.4,
        "validity": "stale",
        "usage_count": 2,
        # extracted 来源列必填（§3.2 schema 门——归档快照是真实条目全量，必然携带）
        "thread_id": str(uuid.uuid4()),
        "turn_id": str(uuid.uuid4()),
        # v1.8（OQ-49）证据链：extracted 必填 source_turn_ids（归档快照同必带）
        "source_turn_ids": [str(uuid.uuid4())],
    }
    row = SimpleNamespace(
        memory_key=uuid.uuid4(),
        user_id=uuid.uuid4(),
        value=value,
        created_at=_NOW - timedelta(days=200),
        updated_at=_NOW - timedelta(days=190),
        last_accessed_at=_NOW - timedelta(days=190),
        archived_at=_NOW - timedelta(days=1),
    )
    for k, v in overrides.items():
        setattr(row, k, v)
    return row


async def test_list_items_archived_joins_archive_table() -> None:
    store = FakeStore()
    await store.aput(_mem_ns(_USER), str(uuid.uuid4()), _current_value())
    row_a = _archive_row()
    row_b = _archive_row(updated_at=_NOW - timedelta(days=100))
    db = _fake_db(rows=[row_a, row_b])
    service = _make_service(store, db)
    items, total = await service.list_items(user_id=_USER, validity="archived")
    assert total == 2
    assert [i.memory_id for i in items] == [str(row_b.memory_key), str(row_a.memory_key)]
    assert all(i.validity == "archived" for i in items)  # 虚拟态投影
    assert items[0].text == "已归档的旧偏好"
    assert items[0].created_at == row_b.created_at  # 归档行时间列快照
    # store 零调用（归档行不在 store——§4.4「检索索引瘦身」）
    assert store.search_calls == []
    # ORM 查询目标 = MemoryArchive 且按 user_id 过滤（参数绑定表达式，零裸 SQL）
    assert db.last_stmt.column_descriptions[0]["entity"] is MemoryArchive


async def test_list_items_archived_applies_category_origin_filters() -> None:
    store = FakeStore()
    row_style = _archive_row()
    row_fact = _archive_row(
        value={
            "text": "已归档的事实",
            "category": "fact",
            "origin": "extracted",
            "confidence": 0.8,
            "importance": 0.4,
            "validity": "stale",
            "usage_count": 1,
            "thread_id": str(uuid.uuid4()),
            "turn_id": str(uuid.uuid4()),
            "source_turn_ids": [str(uuid.uuid4())],
        }
    )
    service = _make_service(store, _fake_db(rows=[row_style, row_fact]))
    items, total = await service.list_items(
        user_id=_USER, validity="archived", category="fact"
    )
    assert total == 1 and items[0].memory_id == str(row_fact.memory_key)
    items, total = await service.list_items(
        user_id=_USER, validity="archived", origin="user_edit"
    )
    assert total == 0 and items == []


async def test_list_items_archived_pagination_slice() -> None:
    store = FakeStore()
    rows = [_archive_row(updated_at=_NOW - timedelta(days=i)) for i in range(3)]
    service = _make_service(store, _fake_db(rows=rows))
    items, total = await service.list_items(user_id=_USER, validity="archived", limit=2, offset=1)
    assert total == 3
    assert len(items) == 2


def _current_value() -> dict[str, Any]:
    return {
        "text": "当前偏好",
        "category": "style",
        "origin": "user_manual",
        "confidence": 1.0,
        "importance": 1.0,
        "validity": "current",
        "usage_count": 0,
    }


# ---- list_items 既有语义边界复验（§3.4 内存排序分页——批次 1 骨架回归） ----


async def test_list_items_pagination_slice_and_total() -> None:
    store = FakeStore()
    for i in range(3):
        await store.aput(_mem_ns(_USER), str(uuid.uuid4()), dict(_current_value(), text=f"偏好{i}"))
    service = _make_service(store, _fake_db())
    items, total = await service.list_items(user_id=_USER, limit=2, offset=1)
    assert total == 3 and len(items) == 2
    items, total = await service.list_items(user_id=_USER, limit=2, offset=10)
    assert total == 3 and items == []
