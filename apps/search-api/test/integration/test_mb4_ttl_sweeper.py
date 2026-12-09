"""integration 层：memory_ttl_sweeper 全链（memory-data-model.md §6，M6 批次 6；
requires_db；真库真 store（确定性嵌入）——分类纯函数单测归 unit 层）。

覆盖面（§6 状态机逐边）：
- expires_at 到期 → expired（全 origin 硬到期）+ 审计 actor=ttl_sweeper；
- extracted 90d 未命中 → stale；decay 穿 floor → stale；显式/手工豁免不衰减；
- stale/superseded/expired ≥180d 未访问 → 迁出 store 入 memory_archive（无向量列
  全量快照）+ 审计 op=archive + current 条目永不归档；
- pending_review 超时（ask_user_timeout_days=7）→ 时间新者优先回落
  （新条 current + 旧条 superseded）+ 审计 op=review reason=timeout_fallback。
"""
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import common_settings
from app.db.models import MemoryArchive, MemoryEvent
from app.db.session import get_session_factory
from app.schemas.memory import MemoryItemValue
from test.integration.test_m5_memory_infra import (
    _clean_memory_tables,
    _clean_store_namespace,
    _install_fake_embedder,
)

pytestmark = pytest.mark.requires_db

_SPEC: dict = {
    "memory": {
        "decay": {"enabled": True, "half_life_days": 30, "floor": 0.15,
                  "archive_after_days": 180},
        "ttl": {"stale_after_days_no_hit": 90, "sweep_interval_hours": 24},
        "conflict": {"policy": "hybrid", "ask_user_timeout_days": 7},
    }
}


def _value_dict(**overrides) -> dict:
    base = {
        "text": "用户在杭州工作",
        "category": "fact",
        "origin": "extracted",
        "confidence": 0.9,
        "importance": 0.8,
        "validity": "current",
        "expires_at": None,
        "usage_count": 0,
        "last_accessed_at": None,
        "thread_id": None,
        "turn_id": None,
        "source_turn_ids": None,
    }
    base.update(overrides)
    return MemoryItemValue.model_validate(base).model_dump(mode="json", exclude_none=True)


async def _seed_store_entries(store, entries: list[tuple[str, dict]]) -> list[str]:
    uid = common_settings.default_user_id
    keys = []
    for name, value in entries:
        key = str(uuid.uuid4())
        await store.aput(("users", uid, "memories"), key, value)
        keys.append(key)
    return keys


async def _store_values(store) -> dict[str, dict]:
    uid = common_settings.default_user_id
    items = await store.asearch(("users", uid, "memories"), limit=10000)
    return {str(i.key): dict(i.value) for i in items}


async def _events() -> list[MemoryEvent]:
    factory = get_session_factory()
    async with factory() as session:
        return (await session.scalars(select(MemoryEvent))).all()


async def _archives() -> list[MemoryArchive]:
    factory = get_session_factory()
    async with factory() as session:
        return (await session.scalars(select(MemoryArchive))).all()


@pytest.fixture
async def sweeper_runtime(migrated_db, monkeypatch: pytest.MonkeyPatch):
    _install_fake_embedder(monkeypatch)
    from app.db.langgraph_store import MemoryStoreRuntime

    runtime = MemoryStoreRuntime()
    await runtime.start()
    try:
        yield runtime
    finally:
        await _clean_store_namespace(runtime.store, common_settings.default_user_id)
        await _clean_memory_tables()


class TestTtlSweep:
    async def test_expiry_marks_expired_all_origins(self, sweeper_runtime) -> None:
        from app.crons.memory_ttl_sweeper import run_memory_ttl_sweep

        store = sweeper_runtime.store
        now = datetime.now(UTC)
        keys = await _seed_store_entries(store, [
            ("extracted_due", _value_dict(
                origin="extracted", thread_id=str(uuid.uuid4()),
                turn_id=str(uuid.uuid4()), source_turn_ids=[str(uuid.uuid4())],
                expires_at=(now - timedelta(days=1)).isoformat(),
                last_accessed_at=now.isoformat(),
            )),
            ("explicit_due", _value_dict(
                origin="explicit", thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()),
                expires_at=(now - timedelta(days=1)).isoformat(),
                last_accessed_at=now.isoformat(),
            )),
            ("fresh", _value_dict(
                origin="extracted", thread_id=str(uuid.uuid4()),
                turn_id=str(uuid.uuid4()), source_turn_ids=[str(uuid.uuid4())],
                last_accessed_at=now.isoformat(),
            )),
        ])
        result = await run_memory_ttl_sweep(
            store=store, spec_provider=lambda: _SPEC, now=now
        )
        assert result.expired == 2
        values = await _store_values(store)
        assert values[keys[0]]["validity"] == "expired"
        assert values[keys[1]]["validity"] == "expired"
        assert values[keys[2]]["validity"] == "current"
        events = await _events()
        expiry_events = [e for e in events if e.op == "invalidate"]
        assert len(expiry_events) == 2
        assert all(e.actor == "ttl_sweeper" for e in expiry_events)

    async def test_stale_90d_no_hit_and_decay_floor_exempt_origins(
        self, sweeper_runtime
    ) -> None:
        from app.crons.memory_ttl_sweeper import run_memory_ttl_sweep

        store = sweeper_runtime.store
        now = datetime.now(UTC)
        old = (now - timedelta(days=120)).isoformat()
        keys = await _seed_store_entries(store, [
            ("extracted_90d", _value_dict(
                thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()),
                source_turn_ids=[str(uuid.uuid4())], last_accessed_at=old,
                expires_at=None,
            )),
            ("explicit_old_exempt", _value_dict(
                origin="explicit", thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()),
                last_accessed_at=old,
            )),
            ("manual_old_exempt", _value_dict(origin="user_manual", last_accessed_at=old)),
        ])
        result = await run_memory_ttl_sweep(
            store=store, spec_provider=lambda: _SPEC, now=now
        )
        assert result.staled == 1
        values = await _store_values(store)
        assert values[keys[0]]["validity"] == "stale"
        assert values[keys[1]]["validity"] == "current"  # 显式豁免（衰减因子恒 1）
        assert values[keys[2]]["validity"] == "current"

    async def test_archive_after_days_moves_to_archive_table(
        self, sweeper_runtime
    ) -> None:
        from app.crons.memory_ttl_sweeper import run_memory_ttl_sweep

        store = sweeper_runtime.store
        now = datetime.now(UTC)
        stale_old = _value_dict(
            validity="stale", thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()),
            source_turn_ids=[str(uuid.uuid4())],
            last_accessed_at=(now - timedelta(days=200)).isoformat(),
        )
        stale_fresh = _value_dict(
            validity="stale", thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()),
            source_turn_ids=[str(uuid.uuid4())], last_accessed_at=now.isoformat(),
        )
        keys = await _seed_store_entries(store, [
            ("stale_old", stale_old), ("stale_fresh", stale_fresh),
        ])
        result = await run_memory_ttl_sweep(
            store=store, spec_provider=lambda: _SPEC, now=now
        )
        assert result.archived == 1
        values = await _store_values(store)
        assert keys[0] not in values  # 迁出 store（检索索引瘦身）
        assert keys[1] in values
        archives = await _archives()
        assert len(archives) == 1
        assert str(archives[0].memory_key) == keys[0]  # 原 store key 保持（restore 可回植）
        assert dict(archives[0].value)["text"] == "用户在杭州工作"
        events = await _events()
        assert [e.op for e in events] == ["archive"]

    async def test_pending_review_timeout_falls_back_newest_wins(
        self, sweeper_runtime
    ) -> None:
        from app.crons.memory_ttl_sweeper import run_memory_ttl_sweep

        store = sweeper_runtime.store
        now = datetime.now(UTC)
        uid = common_settings.default_user_id
        old_key = str(uuid.uuid4())
        new_key = str(uuid.uuid4())
        await store.aput(("users", uid, "memories"), old_key, _value_dict(
            origin="extracted", thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()),
            source_turn_ids=[str(uuid.uuid4())],
            last_accessed_at=now.isoformat(),
        ))
        await store.aput(("users", uid, "memories"), new_key, _value_dict(
            text="用户讨厌喝咖啡", validity="pending_review", category="interest",
            importance=0.85, thread_id=str(uuid.uuid4()), turn_id=str(uuid.uuid4()),
            source_turn_ids=[str(uuid.uuid4())],
            review={
                "against": old_key,
                "created_at": (now - timedelta(days=8)).isoformat(),
                "deadline": (now - timedelta(days=1)).isoformat(),
            },
            last_accessed_at=now.isoformat(),
        ))
        result = await run_memory_ttl_sweep(
            store=store, spec_provider=lambda: _SPEC, now=now
        )
        assert result.timeout_resolved == 1
        values = await _store_values(store)
        assert values[new_key]["validity"] == "current"  # 时间新者优先
        assert values[new_key].get("review") is None
        assert values[old_key]["validity"] == "superseded"
        assert values[old_key]["superseded_by"] == new_key
        events = await _events()
        reviews = [e for e in events if e.op == "review"]
        assert len(reviews) == 2
        assert all(e.actor == "ttl_sweeper" for e in reviews)
        assert all("timeout_fallback" in (e.reason or "") for e in reviews)

    async def test_sweep_interval_seconds_spec_reading(self) -> None:
        from app.crons.memory_ttl_sweeper import sweep_interval_seconds

        assert sweep_interval_seconds(_SPEC) == 86400
        assert sweep_interval_seconds(
            {"memory": {"ttl": {"sweep_interval_hours": 2}}}
        ) == 7200
