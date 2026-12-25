"""integration：记忆盘点全量注入端到端（真 Postgres store + 真设置表 + TurnRunner）。

覆盖面（memory-inject-contract-spec-20261224 §9，requires_db）：
- G1 缺省关闭：spec 无 inventory 与 enabled=false 两形态 pack_injection 逐字节一致
  （常规块/命中同形，无全量读取）；
- G4/G10/G11：34 current + 1 superseded + profile 九节 → recall 轮全量注入：
  synthesis 输入侧车含全部 current 条目全文与画像九节（不含 superseded）；
  `turns.memory_hits` 改写为盘点形态（34 条、键集/通道/text_head/score 口径）；
  SSE memory 事件恰一条且位于首个 stage 之前、payload 为常规 pack（事件面零变更）；
  usage 触点回写每个条目恰一次（交集条目防 +2）；
- G12：incognito / memory_enabled=false 零 store 调用与空投影；盘点全量读取异常
  → WARN 降级不挡主链路（completed / 无 error / degraded false / 落回常规块）；
- G13（追加）：regenerate 微图 initial_state 载入盘点块（同一 synthesis 判据）。

嵌入通道换确定性假体（m5 批次 1 先例——零网关依赖）；store 域全部经库 API。
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
import uuid

import pytest
from sqlalchemy import select

pytestmark = pytest.mark.requires_db

from app.schemas.memory import MemoryItemValue  # noqa: E402
from app.services.memory_service import (  # noqa: E402
    InventoryPack,
    MemoryService,
    compute_score_eff,
)
from app.services.turn_service import (  # noqa: E402
    ThreadScheduler,
    _RunContext,
    _normalize_memory_hits,
)
from test.unit.turn_fakes import (  # noqa: E402
    _FakeSession,
    _FakeSessionFactory,
    _MAPPING_PAYLOAD,
    _TurnRow,
    _bus,
    _drain_all,
    _snapshot,
)


def _uuid(value: str):
    return uuid.UUID(value)


def _unique_user(tag: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"meminv-{tag}-{uuid.uuid4()}"))


def uuid_uuid() -> str:
    return str(uuid.uuid4())


_PROFILE_MD = "\n\n".join(
    f"## 第{i}节\n" + f"section-{i} " + "画像要点" * 10 for i in range(1, 10)
)


def _corpus_text(index: int) -> str:
    return f"盘点条目{index:02d}-" + "detail info " * 10


def _spec(
    *,
    inventory_enabled: bool | None = True,
    max_inventory_tokens: int = 2000,
) -> dict[str, Any]:
    memory: dict[str, Any] = {
        "inject_top_k": 5,
        "inject_min_score": -1.0,  # 假嵌入任意相似度均入常规 pack（测试确定性口径）
        "max_inject_tokens": 500,
        "profile_max_tokens": 800,
    }
    if inventory_enabled is not None:
        memory["inventory"] = {
            "enabled": inventory_enabled,
            "max_tokens": max_inventory_tokens,
            "keywords": ["记忆", "画像", "我是谁", "我是怎么样", "了解我", "关于我", "你记得"],
        }
    spec: dict[str, Any] = {
        "routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "deep"}},
        "fast": {"turn_timeout_s": 10, "max_answer_chars": 3000},
        "deep": {"turn_timeout_s": 600},
        "followups": {"enabled": False},
        "memory": memory,
    }
    return spec


class _UpdatesGraph:
    """假主图：捕获 initial_state payload + 按脚本发 updates 帧。"""

    def __init__(self, steps: list[tuple[str, Any]]) -> None:
        self._steps = steps
        self.payloads: list[Any] = []

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        self.payloads.append(dict(payload))

        async def gen():
            for stream, chunk in self._steps:
                if stream == "updates":
                    yield ((), "updates", {"node": chunk})
                else:
                    yield (("fast:run",), stream, chunk)

        return gen()


class _RegenGraph:
    """regenerate 微图假体：stage(write) + token + updates(answer_md)。"""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        self.payloads.append(dict(payload))

        async def gen():
            yield ((), "custom", {"type": "stage", "stage_key": "write", "status": "running", "label": "综合中"})
            yield ((), "messages", (SimpleNamespace(content="新答案"), {"langgraph_node": "synthesis"}))
            yield ((), "custom", {"type": "stage", "stage_key": "write", "status": "done"})
            yield ((), "updates", {"synthesis": {"answer_md": "新答案", "degraded": False}})

        return gen()


@pytest.fixture
async def memory_runtime(migrated_db, monkeypatch: pytest.MonkeyPatch):
    """真库 + 真实 store + 确定性嵌入假体（零网关依赖）。"""
    import hashlib

    from app.db.langgraph_store import MemoryStoreRuntime

    class _DeterministicEmbedder:
        dims = 1024

        def embed(self, texts: list[str]) -> list[list[float]]:
            out = []
            for text in texts:
                digest = hashlib.sha256(text.encode("utf-8")).digest()
                seed = list(digest) * 32
                out.append([(seed[i % len(seed)] / 1024.0) - 0.5 for i in range(self.dims)])
            return out

    async def _fake_embed(texts) -> list[list[float]]:
        return _DeterministicEmbedder().embed(list(texts))

    monkeypatch.setattr("app.db.langgraph_store._embed_for_store", _fake_embed)
    runtime = MemoryStoreRuntime()
    await runtime.start()
    try:
        yield runtime
    finally:
        await runtime.stop()


@pytest.fixture
async def loop_env(memory_runtime):
    """真 store + 真辅助表 + 唯一用户隔离；用后清该用户 namespace 与审计行。"""
    from app.db.models import User, UserMemorySettings
    from app.db.session import get_session_factory

    user_id = _unique_user("loop")
    factory = get_session_factory()
    async with factory() as session:
        session.add(User(id=_uuid(user_id), name="meminv-loop", created_at=datetime.now(UTC)))
        await session.commit()
    yield {"store": memory_runtime.store, "user_id": user_id}
    store = memory_runtime.store
    for ns in (("users", user_id, "memories"), ("users", user_id, "profile")):
        items = await store.asearch(ns, limit=10000)
        for item in items:
            await store.adelete(ns, str(item.key))
    from app.db.models import MemoryEvent, User
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        for model in (MemoryEvent, UserMemorySettings):
            rows = (await session.scalars(select(model))).all()
            for row in rows:
                if str(row.user_id) == user_id:
                    await session.delete(row)
        user_row = await session.get(User, _uuid(user_id))
        if user_row is not None:
            await session.delete(user_row)
        await session.commit()


def _real_memory_factory(store: Any):
    @asynccontextmanager
    async def _cm():
        from app.db.session import get_session_factory

        factory = get_session_factory()
        async with factory() as session:
            yield MemoryService(session, store)
            await session.commit()

    return _cm


async def _set_settings(
    user_id: str, *, profile_enabled: bool = True, memory_enabled: bool = True
) -> None:
    from app.db.models import UserMemorySettings
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        session.add(
            UserMemorySettings(
                user_id=_uuid(user_id),
                memory_enabled=memory_enabled,
                implicit_learning_enabled=True,
                profile_enabled=profile_enabled,
            )
        )
        await session.commit()


async def _seed_memories(store: Any, user_id: str) -> dict[str, str]:
    """34 current + 1 superseded + profile 九节。"""
    ids: dict[str, str] = {}
    for index in range(34):
        value = MemoryItemValue(
            text=_corpus_text(index),
            category="fact",
            origin="user_manual",
            confidence=1.0,
            importance=round(0.99 - index * 0.01, 2),
            validity="current",
        ).model_dump(mode="json", exclude_none=True)
        key = str(uuid_uuid())
        await store.aput(("users", user_id, "memories"), key, value)
        ids[f"entry_{index:02d}"] = key
    superseded_value = MemoryItemValue(
        text="过期条目禁止注入",
        category="fact",
        origin="user_manual",
        confidence=1.0,
        importance=1.0,
        validity="superseded",
    ).model_dump(mode="json", exclude_none=True)
    superseded_key = str(uuid_uuid())
    await store.aput(("users", user_id, "memories"), superseded_key, superseded_value)
    ids["superseded"] = superseded_key
    await store.aput(
        ("users", user_id, "profile"),
        "main",
        {"kind": "profile", "markdown": _PROFILE_MD, "updated_at": "2026-12-24T00:00:00Z"},
    )
    return ids


def _recall_steps() -> list[tuple[str, Any]]:
    return [
        (
            "custom",
            {
                "type": "stage",
                "stage_key": "rewrite",
                "status": "done",
                "extra": {"strategy": "recall"},
            },
        ),
        ("updates", {"answer_md": "答案", "errors": []}),
    ]


def _scheduler(
    env: dict[str, Any], turn: _TurnRow, graph: _UpdatesGraph, spec: dict[str, Any]
) -> ThreadScheduler:
    return ThreadScheduler(
        bus=_bus(),
        session_factory=_FakeSessionFactory(_FakeSession(turn=turn)),
        graph=graph,
        spec_snapshot=_snapshot(spec),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=None,
        memory_service_factory=_real_memory_factory(env["store"]),
    )


async def test_g1_default_off_matches_disabled(loop_env) -> None:
    """G1：spec 缺 inventory 与 inventory.enabled=false 两形态 pack 逐字节一致。"""
    store = loop_env["store"]
    user_id = loop_env["user_id"]
    await _set_settings(user_id, profile_enabled=True)
    await _seed_memories(store, user_id)

    from app.db.session import get_session_factory

    results = []
    factory = get_session_factory()
    for spec in (_spec(inventory_enabled=None), _spec(inventory_enabled=False)):
        async with factory() as session:
            service = MemoryService(session, store)
            pack = await service.pack_injection(
                user_id=user_id, query="我是怎么样的人", incognito=False, spec_payload=spec
            )
        results.append(pack)
    first, second = results
    assert first.inventory is None and second.inventory is None
    assert first.memory_block == second.memory_block
    assert first.hits == second.hits
    assert first.memory_hints == second.memory_hints
    assert first.truncated == second.truncated
    assert "过期条目禁止注入" not in first.memory_block


async def test_g4_g10_g11_inventory_round_end_to_end(loop_env) -> None:
    """G4/G10/G11：真 store 34 条 → recall 轮盘点全量注入 + 列改写 + 事件面不变。"""
    store = loop_env["store"]
    user_id = loop_env["user_id"]
    await _set_settings(user_id, profile_enabled=True)
    ids = await _seed_memories(store, user_id)

    turn = _TurnRow(status="running", query="我是怎么样的人", user_id=user_id)
    graph = _UpdatesGraph(_recall_steps())
    scheduler = _scheduler(loop_env, turn, graph, _spec(inventory_enabled=True))
    await scheduler._execute_turn(turn)

    payload = graph.payloads[0]
    inv_block = payload["memory_inventory_block"]
    assert inv_block
    for index in range(34):
        assert _corpus_text(index) in inv_block  # 全文
    for section in range(1, 10):
        assert f"第{section}节" in inv_block
    assert "过期条目禁止注入" not in inv_block
    assert all(
        "过期条目禁止注入" not in item["text_head"] for item in turn.memory_hits["items"]
    )
    assert payload["memory_block"]  # 常规块照常

    # G10：turns.memory_hits 盘点形态（34 条；键集/通道/text_head/score 口径）
    hits = _normalize_memory_hits(turn.memory_hits)
    assert hits["profile_used"] is True
    assert len(hits["items"]) == 34
    hit_ids = {item["memory_id"] for item in hits["items"]}
    assert set(ids.values()) - {ids["superseded"]} == hit_ids
    assert ids["superseded"] not in hit_ids
    importance_by_id = {
        ids[f"entry_{index:02d}"]: round(0.99 - index * 0.01, 2) for index in range(34)
    }
    for item in hits["items"]:
        assert set(item) == {"memory_id", "text_head", "category", "channel", "score"}
        assert item["channel"] == "prompt"
        assert len(item["text_head"]) <= 80
        expected_score = compute_score_eff(
            relevance=1.0,
            origin="user_manual",
            importance=importance_by_id[item["memory_id"]],
            confidence=1.0,
            last_accessed_at=None,
            created_at=datetime.now(UTC),
        )
        assert item["score"] == expected_score
    assert "truncated" not in turn.memory_hits  # 未截断（2000 预算全量）

    # G11：事件面零变更——memory 恰一条且首帧、payload 为常规 pack
    published = await _drain_all(scheduler._bus, str(turn.id))
    memory_events = [event for event in published if event.event_type == "memory"]
    assert len(memory_events) == 1
    assert published[0].event_type == "memory"
    assert len(memory_events[0].data["items"]) <= 5  # 常规 pack（top_k=5）
    assert memory_events[0].data["items"] != turn.memory_hits["items"]
    assert memory_events[0].data["truncated"] is False  # 常规 pack 事件面不受盘点裁剪影响
    assert {event.event_type for event in published} <= {"memory", "stage", "done"}
    assert turn.status == "completed"

    # usage 触点回写防重：每个 current 条目恰 +1（交集不 +2），superseded 不动
    stored = await store.asearch(("users", user_id, "memories"), filter={"validity": "current"}, limit=100)
    usage_by_id = {str(item.key): dict(item.value)["usage_count"] for item in stored}
    assert len(usage_by_id) == 34
    assert set(usage_by_id.values()) == {1}
    expired = await store.aget(("users", user_id, "memories"), ids["superseded"])
    assert expired is not None and dict(expired.value)["usage_count"] == 0


async def test_g12_incognito_and_disabled_zero_store_calls(loop_env, monkeypatch) -> None:
    """G12(a)(b)：incognito / memory_enabled=false → 零 store 调用 + 空投影。"""
    store = loop_env["store"]
    user_id = loop_env["user_id"]
    await _seed_memories(store, user_id)
    calls: list[dict[str, Any]] = []
    original = store.asearch

    async def _spy(namespace_prefix, /, *, query=None, filter=None, limit=10, offset=0):
        calls.append({"query": query, "filter": filter})
        return await original(
            namespace_prefix, query=query, filter=filter, limit=limit, offset=offset
        )

    monkeypatch.setattr(store, "asearch", _spy)

    # (a) incognito + enabled + Q_HIT：整段跳过，零 store 调用
    turn = _TurnRow(status="running", query="我是怎么样的人", user_id=user_id)
    turn.incognito = True
    graph = _UpdatesGraph(_recall_steps())
    scheduler = _scheduler(loop_env, turn, graph, _spec(inventory_enabled=True))
    await scheduler._execute_turn(turn)
    assert calls == []
    assert graph.payloads[0]["memory_inventory_block"] == ""
    assert turn.memory_hits == {"profile_used": False, "items": []}
    published = await _drain_all(scheduler._bus, str(turn.id))
    assert all(event.event_type != "memory" for event in published)

    # (b) memory_enabled=false：service 前置门跳过，零 store 调用
    await _set_settings(user_id, profile_enabled=True, memory_enabled=False)
    turn2 = _TurnRow(status="running", query="我是怎么样的人", user_id=user_id)
    graph2 = _UpdatesGraph(_recall_steps())
    scheduler2 = _scheduler(loop_env, turn2, graph2, _spec(inventory_enabled=True))
    await scheduler2._execute_turn(turn2)
    assert calls == []
    assert graph2.payloads[0]["memory_inventory_block"] == ""
    assert graph2.payloads[0]["memory_block"] == ""
    assert turn2.memory_hits == {"profile_used": False, "items": []}


async def test_g12_inventory_read_failure_degrades_to_regular(loop_env, monkeypatch) -> None:
    """G12(c)：盘点全量读取抛异常 → WARN 降级不挡主链路（completed/无 error/degraded
    false/回落常规块/列保留常规形态）。"""
    store = loop_env["store"]
    user_id = loop_env["user_id"]
    await _set_settings(user_id, profile_enabled=True)
    await _seed_memories(store, user_id)
    original = store.asearch

    async def _fail_no_query(namespace_prefix, /, *, query=None, filter=None, limit=10, offset=0):
        if query is None:
            raise RuntimeError("inventory enumeration boom")
        return await original(
            namespace_prefix, query=query, filter=filter, limit=limit, offset=offset
        )

    monkeypatch.setattr(store, "asearch", _fail_no_query)

    turn = _TurnRow(status="running", query="我是怎么样的人", user_id=user_id)
    graph = _UpdatesGraph(_recall_steps())
    scheduler = _scheduler(loop_env, turn, graph, _spec(inventory_enabled=True))
    await scheduler._execute_turn(turn)

    assert turn.status == "completed"
    published = await _drain_all(scheduler._bus, str(turn.id))
    assert all(event.event_type != "error" for event in published)
    done = next(event.data for event in published if event.event_type == "done")
    assert done.get("degraded") is False
    assert graph.payloads[0]["memory_inventory_block"] == ""
    assert graph.payloads[0]["memory_block"]  # 常规块保留
    assert len(turn.memory_hits["items"]) <= 5  # 常规形态（未改写）
    assert turn.memory_hits["items"] == next(
        event.data["items"] for event in published if event.event_type == "memory"
    )
    monkeypatch.setattr(store, "asearch", original)  # 恢复（fixture teardown 要清 namespace）


async def test_g13_regenerate_payload_carries_inventory_block(loop_env) -> None:
    """G13（追加）：regenerate 微图载入盘点块（同一 synthesis 判据）；旧列不破坏。"""
    store = loop_env["store"]
    user_id = loop_env["user_id"]
    await _set_settings(user_id, profile_enabled=True)
    await _seed_memories(store, user_id)

    turn = _TurnRow(status="running", query="我是怎么样的人", user_id=user_id)
    turn.memory_hits = {"profile_used": False, "items": []}
    graph = _RegenGraph()
    scheduler = _scheduler(loop_env, turn, graph, _spec(inventory_enabled=True))
    scheduler._regenerate_graph = graph
    ctx = _RunContext(
        turn_id=str(turn.id),
        thread_id=str(turn.thread_id),
        user_id=turn.user_id,
        mode="fast",
        query="我是怎么样的人",
        query_lang="zh",
        spec_payload=dict(_spec(inventory_enabled=True)),
        mapping_payload=dict(_MAPPING_PAYLOAD),
        regenerate=True,
    )
    ctx.search_strategy = "recall"
    ctx.fused = [
        {"url": "https://a/1", "title": "t", "snippet": "片段", "score": 0.9, "origin": "tavily"}
    ]
    ctx.sources_count = 1
    await scheduler._run_regenerate_graph(turn, ctx)

    payload = graph.payloads[0]
    assert payload["search_strategy"] == "recall"
    assert payload["memory_inventory_block"]
    assert _corpus_text(0) in payload["memory_inventory_block"]
    assert payload["memory_block"]
    # 旧列空投影 → regenerate 首次写入盘点形态
    assert len(turn.memory_hits["items"]) == 34
    assert turn.status == "completed"


async def test_cross_round_inventory_reset_same_thread(loop_env) -> None:
    """同 thread 连续两轮：第一轮盘点候选产生侧车，第二轮门 1 未命中 → 两新键为空；
    ctx 三承载字段不复位残留（memory_inventory/rewritten/regular_hit_ids）。"""
    store = loop_env["store"]
    user_id = loop_env["user_id"]
    await _set_settings(user_id, profile_enabled=True)
    await _seed_memories(store, user_id)
    thread_id = str(uuid.uuid4())

    turn1 = _TurnRow(
        status="running", query="我是怎么样的人", user_id=user_id, thread_id=thread_id
    )
    graph1 = _UpdatesGraph(_recall_steps())
    scheduler1 = _scheduler(loop_env, turn1, graph1, _spec(inventory_enabled=True))
    await scheduler1._execute_turn(turn1)
    assert graph1.payloads[0]["memory_inventory_block"]
    assert graph1.payloads[0]["memory_inventory_hits"]

    turn2 = _TurnRow(
        status="running", query="今天上海天气", user_id=user_id, thread_id=thread_id
    )
    graph2 = _UpdatesGraph(_recall_steps())
    scheduler2 = _scheduler(loop_env, turn2, graph2, _spec(inventory_enabled=True))
    await scheduler2._execute_turn(turn2)
    assert graph2.payloads[0]["memory_inventory_block"] == ""
    assert graph2.payloads[0]["memory_inventory_hits"] == []
    assert len(turn2.memory_hits["items"]) <= 5  # 常规形态（盘点未构造）

    # ctx 承载字段复位（模拟同 ctx 被污染后再次注入）
    ctx = _RunContext(
        turn_id=str(turn2.id),
        thread_id=thread_id,
        user_id=turn2.user_id,
        mode="fast",
        query="今天上海天气",
        query_lang="zh",
        spec_payload=dict(_spec(inventory_enabled=True)),
        mapping_payload=dict(_MAPPING_PAYLOAD),
    )
    ctx.memory_inventory = InventoryPack(memory_block="STALE_BLOCK")
    ctx.memory_inventory_rewritten = True
    ctx.memory_regular_hit_ids = {"stale-id"}
    initial_state: dict[str, Any] = {}
    scheduler3 = _scheduler(
        loop_env, turn2, _UpdatesGraph([]), _spec(inventory_enabled=True)
    )
    await scheduler3._apply_memory_injection(ctx, turn2, initial_state)
    assert ctx.memory_inventory is None
    assert ctx.memory_inventory_rewritten is False
    assert "stale-id" not in ctx.memory_regular_hit_ids
    assert initial_state["memory_inventory_block"] == ""
    assert initial_state["memory_inventory_hits"] == []
