"""unit 层：盘点全量注入 TurnRunner 接线（图前 sidecar 注入 + 图外记忆列改写）。

覆盖（memory-inject-contract-spec-20261224 §9）：
- G10 `turns.memory_hits` 改写为盘点形态（全量 items / channel=prompt / score=score_eff）；
- G11 事件面零变更：memory 事件恰一条、在首个 stage 之前、payload 为常规 pack、无新事件类型；
- G5 门 2 未命中（strategy=web）不改写；
- G12 候选缺失（构造失败）不改写；改写失败 WARN 不挡主链路（REQ-035）；
- 幂等：纠错第二趟重复 rewrite done 不改写第二次；
- regenerate 微图盘点候选注入（仅 inventory.enabled=true 触发；缺省关零调用）。
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from app.agent.tools.registry import ToolRegistry
from app.services.memory_service import InjectionPack, InventoryPack, MemoryService
from app.services.turn_service import ThreadScheduler
from test.unit.turn_fakes import (
    _FakeGraph,
    _FakeSession,
    _FakeSessionFactory,
    _MAPPING_PAYLOAD,
    _TurnRow,
    _bus,
    _drain_all,
    _snapshot,
)

_HIT_ITEM = {
    "memory_id": "0b1f3a2e-1111-4111-8111-111111111111",
    "text_head": "常规命中一条",
    "category": "style",
    "channel": "prompt",
    "score": 0.62,
}
_INV_HIT_1 = {
    "memory_id": "1b1f3a2e-1111-4111-8111-111111111111",
    "text_head": "盘点条目一",
    "category": "fact",
    "channel": "prompt",
    "score": 0.9,
}
_INV_HIT_2 = {
    "memory_id": "2b1f3a2e-1111-4111-8111-111111111111",
    "text_head": "盘点条目二",
    "category": "fact",
    "channel": "prompt",
    "score": 0.8,
}

_INVENTORY_SPEC = {
    "enabled": True,
    "max_tokens": 2000,
    "keywords": ["记忆", "画像", "我是谁", "我是怎么样", "了解我", "关于我", "你记得"],
}

_SPEC: dict[str, Any] = {
    "routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "deep"}},
    "fast": {"turn_timeout_s": 5, "max_answer_chars": 3000},
    "deep": {"turn_timeout_s": 600},
    "followups": {"enabled": False},
    "memory": {"inventory": _INVENTORY_SPEC},
}

_SPEC_DISABLED: dict[str, Any] = {
    **_SPEC,
    "memory": {"inventory": {**_INVENTORY_SPEC, "enabled": False}},
}


class _FakeMemoryService:
    """假记忆服务（minimal pack + 回写记录）。"""
    def __init__(self, packs: list[InjectionPack] | None = None) -> None:
        self._packs = list(packs or [])
        self.pack_calls = 0
        self.writeback_calls: list[tuple[str, list[str]]] = []

    async def pack_injection(self, *, user_id, query, incognito, spec_payload=None):
        self.pack_calls += 1
        if self._packs:
            return self._packs.pop(0)
        return InjectionPack()

    async def record_usage_writeback(self, *, user_id, memory_ids):
        self.writeback_calls.append((user_id, list(memory_ids)))
        return len(memory_ids)


def _memory_factory(service: _FakeMemoryService):
    @asynccontextmanager
    async def _cm():
        yield service

    return _cm


def _pack(inventory: InventoryPack | None) -> InjectionPack:
    return InjectionPack(
        memory_block="REGULAR_BLOCK",
        hits=[dict(_HIT_ITEM)],
        profile_used=False,
        truncated=False,
        inventory=inventory,
    )


def _inventory() -> InventoryPack:
    return InventoryPack(
        memory_block="INVENTORY_BLOCK",
        hits=[dict(_INV_HIT_1), dict(_INV_HIT_2)],
        profile_used=True,
        truncated=True,
    )


def _scheduler(
    bus: Any,
    turn: _TurnRow,
    steps: list[tuple[str, Any]],
    *,
    memory_service: _FakeMemoryService,
    spec: dict[str, Any] | None = None,
) -> ThreadScheduler:
    return ThreadScheduler(
        bus=bus,
        session_factory=_FakeSessionFactory(_FakeSession(turn=turn)),
        graph=_FakeGraph(steps),
        spec_snapshot=_snapshot(spec or _SPEC),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=ToolRegistry(),
        memory_service_factory=_memory_factory(memory_service),
    )


def _stage(stream: str, payload: Any) -> tuple[str, Any]:
    return (stream, payload)


def _rewrite_done(strategy: str) -> tuple[str, Any]:
    return _stage(
        "custom",
        {
            "type": "stage",
            "stage_key": "rewrite",
            "status": "done",
            "extra": {"strategy": strategy},
        },
    )


_UPDATES_ANSWER = _stage("updates", {"answer_md": "答案", "errors": []})


async def test_g10_g11_recall_rewrites_memory_hits_with_single_regular_event() -> None:
    """G10/G11：recall + 候选成立 → memory_hits 改写为盘点形态；memory 事件仅一条
    且位于首个 stage 之前、payload 为常规 pack；事件类型序列无新增。"""
    bus = _bus()
    turn = _TurnRow(status="running")
    svc = _FakeMemoryService(packs=[_pack(_inventory())])
    scheduler = _scheduler(bus, turn, [_rewrite_done("recall"), _UPDATES_ANSWER], memory_service=svc)
    await scheduler._execute_turn(turn)

    # 图前 sidecar 随 initial_state 入图（常规块不变）
    payload = scheduler._graph.payloads[0]
    assert payload["memory_block"] == "REGULAR_BLOCK"
    assert payload["memory_inventory_block"] == "INVENTORY_BLOCK"
    assert payload["memory_inventory_hits"] == [_INV_HIT_1, _INV_HIT_2]

    published = await _drain_all(bus, str(turn.id))
    memory_events = [e for e in published if e.event_type == "memory"]
    assert len(memory_events) == 1  # 不发第二个 memory 事件
    assert published[0].event_type == "memory"  # 首个 stage 之前
    first_stage_index = next(i for i, e in enumerate(published) if e.event_type == "stage")
    assert 0 < first_stage_index
    assert memory_events[0].data["items"] == [_HIT_ITEM]  # 早发事件=常规 pack
    assert memory_events[0].data["truncated"] is False  # 常规 pack 不受盘点裁剪影响
    # 事件面零变更：仅既有事件类型
    assert {e.event_type for e in published} <= {"memory", "stage", "done"}

    # 终态列=盘点形态（全量 items / channel=prompt / truncated 可省口径保留）
    assert turn.memory_hits == {
        "profile_used": True,
        "items": [_INV_HIT_1, _INV_HIT_2],
        "truncated": True,
    }
    # usage 回写：先常规命中（memory 事件后），再盘点入选（rewrite done 后）
    assert svc.writeback_calls == [
        (str(turn.user_id), [_HIT_ITEM["memory_id"]]),
        (str(turn.user_id), [_INV_HIT_1["memory_id"], _INV_HIT_2["memory_id"]]),
    ]
    assert turn.status == "completed"


async def test_g5_strategy_web_does_not_rewrite() -> None:
    """G5：门 2 未命中（strategy=web）→ 列保持常规首写形态，无盘点回写。"""
    bus = _bus()
    turn = _TurnRow(status="running")
    svc = _FakeMemoryService(packs=[_pack(_inventory())])
    scheduler = _scheduler(bus, turn, [_rewrite_done("web"), _UPDATES_ANSWER], memory_service=svc)
    await scheduler._execute_turn(turn)
    assert turn.memory_hits == {"profile_used": False, "items": [_HIT_ITEM]}
    assert svc.writeback_calls == [(str(turn.user_id), [_HIT_ITEM["memory_id"]])]


async def test_g12_inventory_absent_does_not_rewrite() -> None:
    """G12(c) 候选缺失（构造失败回落）→ recall 也不改写，常规列/事件不变。"""
    bus = _bus()
    turn = _TurnRow(status="running")
    svc = _FakeMemoryService(packs=[_pack(None)])
    scheduler = _scheduler(bus, turn, [_rewrite_done("recall"), _UPDATES_ANSWER], memory_service=svc)
    await scheduler._execute_turn(turn)
    assert scheduler._graph.payloads[0]["memory_inventory_block"] == ""
    assert scheduler._graph.payloads[0]["memory_inventory_hits"] == []
    assert turn.memory_hits == {"profile_used": False, "items": [_HIT_ITEM]}
    published = await _drain_all(bus, str(turn.id))
    assert all(e.event_type != "error" for e in published)
    assert turn.status == "completed"


async def test_duplicate_rewrite_done_rewrites_once() -> None:
    """B19 纠错第二趟再发 rewrite done → 幂等哨兵只改写/回写一次。"""
    bus = _bus()
    turn = _TurnRow(status="running")
    svc = _FakeMemoryService(packs=[_pack(_inventory())])
    scheduler = _scheduler(
        bus,
        turn,
        [_rewrite_done("recall"), _rewrite_done("recall"), _UPDATES_ANSWER],
        memory_service=svc,
    )
    calls: list[dict[str, Any]] = []
    original = scheduler._persist_memory_hits

    async def _counting(turn_id: str, hits: dict[str, Any]) -> None:
        calls.append(dict(hits))
        await original(turn_id, hits)

    scheduler._persist_memory_hits = _counting  # type: ignore[method-assign]
    await scheduler._execute_turn(turn)
    inv_writebacks = [c for c in svc.writeback_calls if _INV_HIT_1["memory_id"] in c[1]]
    assert len(inv_writebacks) == 1
    # _persist_memory_hits：常规首写 1 次 + 盘点改写恰 1 次（删哨兵 → 第二帧再改写 → 2 次）
    inventory_persists = [
        call for call in calls if call.get("items") == [_INV_HIT_1, _INV_HIT_2]
    ]
    assert len(inventory_persists) == 1
    assert len(calls) == 2  # 首写（常规）+ 改写（盘点）各恰一次
    assert turn.memory_hits == {
        "profile_used": True,
        "items": [_INV_HIT_1, _INV_HIT_2],
        "truncated": True,
    }


async def test_rewrite_failure_warns_and_round_completes(log_records: list[dict]) -> None:
    """改写失败降级（REQ-035）：WARN + 不产生 error 事件 + 轮照常 completed。"""
    bus = _bus()
    turn = _TurnRow(status="running")
    svc = _FakeMemoryService(packs=[_pack(_inventory())])
    scheduler = _scheduler(bus, turn, [_rewrite_done("recall"), _UPDATES_ANSWER], memory_service=svc)
    original = scheduler._persist_memory_hits
    calls = {"n": 0}

    async def _flaky(turn_id: str, hits: dict[str, Any]) -> None:
        calls["n"] += 1
        if calls["n"] >= 2:  # 第 1 次=注入首写成功，第 2 次=盘点改写抛错
            raise RuntimeError("db down")
        await original(turn_id, hits)

    scheduler._persist_memory_hits = _flaky  # type: ignore[method-assign]
    await scheduler._execute_turn(turn)
    published = await _drain_all(bus, str(turn.id))
    assert all(e.event_type != "error" for e in published)
    assert turn.status == "completed"
    assert turn.memory_hits == {"profile_used": False, "items": [_HIT_ITEM]}  # 未改写成功
    warn_messages = [
        str(record["message"])
        for record in log_records
        if record.get("level") and record["level"].name == "WARNING"
    ]
    assert any("盘点轮改写失败" in message for message in warn_messages)


class _RegenGraph:
    """regenerate 微图假体：stage(write) + token + updates（answer_md）。"""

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


def _fast_regen_context(turn: _TurnRow) -> Any:
    from app.services.turn_service import _RunContext

    ctx = _RunContext(
        turn_id=str(turn.id),
        thread_id=str(turn.thread_id),
        user_id=turn.user_id,
        mode="fast",
        query="我是怎么样的人",
        query_lang="zh",
        spec_payload=dict(_SPEC),
        mapping_payload=dict(_MAPPING_PAYLOAD),
        regenerate=True,
    )
    ctx.search_strategy = "recall"
    ctx.fused = [
        {
            "url": "https://a/1",
            "title": "t",
            "snippet": "片段",
            "score": 0.9,
            "origin": "tavily",
        }
    ]
    ctx.sources_count = 1
    return ctx


async def test_regenerate_payload_carries_memory_blocks_and_first_write_hits() -> None:
    """G13：regenerate fast initial_state 载齐常规块 + 盘点 sidecar 两键（同款
    _apply_memory_injection）；旧行缺投影时首次写入 memory_hits（盘点形态）。"""
    bus = _bus()
    turn = _TurnRow(status="running", query="我是怎么样的人")
    turn.memory_hits = {}
    svc = _FakeMemoryService(packs=[_pack(_inventory())])
    regen_graph = _RegenGraph()
    scheduler = _scheduler(
        bus, turn, [], memory_service=svc, spec=_SPEC
    )
    scheduler._regenerate_graph = regen_graph
    ctx = _fast_regen_context(turn)
    await scheduler._run_regenerate_graph(turn, ctx)

    payload = regen_graph.payloads[0]
    assert payload["search_strategy"] == "recall"
    assert payload["memory_block"] == "REGULAR_BLOCK"
    assert payload["memory_inventory_block"] == "INVENTORY_BLOCK"
    assert payload["memory_inventory_hits"] == [_INV_HIT_1, _INV_HIT_2]
    assert turn.memory_hits == {
        "profile_used": True,
        "items": [_INV_HIT_1, _INV_HIT_2],
        "truncated": True,
    }
    # 首次写入触发盘点 hits usage 回写（无常规事件 → 无交集防重问题）
    assert svc.writeback_calls == [
        (str(turn.user_id), [_INV_HIT_1["memory_id"], _INV_HIT_2["memory_id"]])
    ]


async def test_regenerate_preserves_existing_memory_hits() -> None:
    """regenerate 复用同一 turns 行：已有 memory_hits 旧值不覆盖（测试计划 G13）。"""
    bus = _bus()
    turn = _TurnRow(status="running", query="我是怎么样的人")
    turn.memory_hits = {"profile_used": False, "items": [_HIT_ITEM]}
    svc = _FakeMemoryService(packs=[_pack(_inventory())])
    regen_graph = _RegenGraph()
    scheduler = _scheduler(bus, turn, [], memory_service=svc, spec=_SPEC)
    scheduler._regenerate_graph = regen_graph
    await scheduler._run_regenerate_graph(turn, _fast_regen_context(turn))
    assert turn.memory_hits == {"profile_used": False, "items": [_HIT_ITEM]}
    assert svc.writeback_calls == []


async def test_usage_writeback_excludes_regular_intersection() -> None:
    """usage 防重口径：盘点入选 ∩ 常规 pack hits 的条目已由常规回写计过，
    盘点列改写只补「不在交集」的条目回写。"""
    bus = _bus()
    turn = _TurnRow(status="running")
    overlap_inv = {**_INV_HIT_1, "memory_id": _HIT_ITEM["memory_id"]}
    inventory = InventoryPack(
        memory_block="INVENTORY_BLOCK",
        hits=[overlap_inv, dict(_INV_HIT_2)],
        profile_used=False,
        truncated=False,
    )
    svc = _FakeMemoryService(packs=[_pack(inventory)])
    scheduler = _scheduler(bus, turn, [_rewrite_done("recall"), _UPDATES_ANSWER], memory_service=svc)
    await scheduler._execute_turn(turn)
    assert svc.writeback_calls == [
        (str(turn.user_id), [_HIT_ITEM["memory_id"]]),  # 常规首写（交集条目）
        (str(turn.user_id), [_INV_HIT_2["memory_id"]]),  # 仅补非交集
    ]
    # 列仍为盘点全量形态（交集条目保留）
    assert [h["memory_id"] for h in turn.memory_hits["items"]] == [
        _HIT_ITEM["memory_id"],
        _INV_HIT_2["memory_id"],
    ]


class _NoQuerySpyStore:
    """最小 store 假体：记录 asearch 调用（query=None 即盘点全量读取）。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def asearch(self, namespace_prefix, /, *, query=None, filter=None, limit=10, offset=0):
        self.calls.append({"query": query, "filter": filter, "limit": limit})
        return []

    async def aget(self, namespace_prefix, key, **kw):
        return None


class _SpyDb:
    async def get(self, model, key):
        return SimpleNamespace(
            memory_enabled=True,
            implicit_learning_enabled=True,
            profile_enabled=False,
            updated_at=datetime.now(UTC),
        )


def _real_service_factory(store: Any):
    @asynccontextmanager
    async def _cm():
        yield MemoryService(_SpyDb(), store)

    return _cm


def _real_scheduler(bus: Any, turn: _TurnRow, store: Any) -> ThreadScheduler:
    return ThreadScheduler(
        bus=bus,
        session_factory=_FakeSessionFactory(_FakeSession(turn=turn)),
        graph=_FakeGraph([("updates", {"answer_md": "答案", "errors": []})]),
        spec_snapshot=_snapshot(_SPEC),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=ToolRegistry(),
        memory_service_factory=_real_service_factory(store),
    )


async def test_deep_round_skips_inventory_full_read() -> None:
    """deep 轮不消费盘点块 → 不构造盘点 pack（门 1 命中也不发全量读取）。"""
    store = _NoQuerySpyStore()
    turn = _TurnRow(status="running", mode="deep", query="我是怎么样的人")
    scheduler = _real_scheduler(_bus(), turn, store)
    await scheduler._execute_turn(turn)
    assert not any(call["query"] is None for call in store.calls)
    assert scheduler._graph.payloads[0]["memory_inventory_block"] == ""

    # 反证：fast 轮同输入会触发全量读取（门 1 命中）
    store_fast = _NoQuerySpyStore()
    turn_fast = _TurnRow(status="running", mode="fast", query="我是怎么样的人")
    scheduler_fast = _real_scheduler(_bus(), turn_fast, store_fast)
    await scheduler_fast._execute_turn(turn_fast)
    assert any(call["query"] is None for call in store_fast.calls)


async def test_g1_inventory_absent_persists_hits_once_even_recall() -> None:
    """G1：无盘点候选（缺省关）时 strategy=recall 也不二次改写——_persist 恰 1 次。"""
    bus = _bus()
    turn = _TurnRow(status="running")
    svc = _FakeMemoryService(packs=[_pack(None)])
    scheduler = _scheduler(bus, turn, [_rewrite_done("recall"), _UPDATES_ANSWER], memory_service=svc)
    calls = {"n": 0}
    original = scheduler._persist_memory_hits

    async def _counting(turn_id: str, hits: dict[str, Any]) -> None:
        calls["n"] += 1
        await original(turn_id, hits)

    scheduler._persist_memory_hits = _counting  # type: ignore[method-assign]
    await scheduler._execute_turn(turn)
    assert calls["n"] == 1
    assert turn.memory_hits == {"profile_used": False, "items": [_HIT_ITEM]}
