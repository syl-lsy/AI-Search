"""M6 批次 6 MB4 SSE memory 事件单测（全 mock 零网络——REQ-040/memory-api.md §5.2）。

契约锚：
- 发送时机=TurnRunner 注入完成后、首个 stage 事件之前（seq 占号，续传语义自动覆盖）；
- 落库 turn_events(event_type="memory") + turns.memory_hits（注入完成即写一次）；
- 无痕轮绝不发送本事件；memory_hits 恒 {"profile_used": false, "items": []}（api.md §2.5）；
- 无命中且未用 profile 时不发本事件（前端不渲染空区块，对齐 images 先例）；
- payload face={items[{memory_id,text_head,category,channel,score}], profile_used, truncated}。
"""

from contextlib import asynccontextmanager
from typing import Any


from app.agent.tools.registry import ToolRegistry
from app.services.event_bus import EventBus
from app.services.memory_service import InjectionPack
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

_SPEC: dict[str, Any] = {
    "routing": {"default_mode": "fast", "modes": {"fast": "fast", "deep": "deep"}},
    "fast": {"turn_timeout_s": 5, "max_answer_chars": 3000},
    "deep": {"turn_timeout_s": 600},
    "followups": {"enabled": False},
}

_HIT_ITEM = {
    "memory_id": "0b1f3a2e-1111-4111-8111-111111111111",
    "text_head": "回答使用中文，代码注释用英文",
    "category": "style",
    "channel": "prompt",
    "score": 0.62,
}


class _FakeMemoryService:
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

    async def save_explicit(self, **kwargs: Any):  # 兜底（本文件不消费）
        raise AssertionError("本文件不应触发显式写入路径")

    async def get_item(self, *, user_id, memory_id):  # 兜底
        raise AssertionError("本文件不应触发单条读取")


def _memory_factory(service: _FakeMemoryService):
    @asynccontextmanager
    async def _cm():
        yield service

    return _cm


def _updates(state: dict[str, Any]) -> tuple[str, Any]:
    return ("updates", state)


def _scheduler(
    bus: EventBus,
    turn: _TurnRow,
    *,
    memory_service: _FakeMemoryService | None = None,
) -> ThreadScheduler:
    kwargs: dict[str, Any] = {}
    if memory_service is not None:
        kwargs["memory_service_factory"] = _memory_factory(memory_service)
    return ThreadScheduler(
        bus=bus,
        session_factory=_FakeSessionFactory(_FakeSession(turn=turn)),
        graph=_FakeGraph([
            _updates({"rewritten_queries": ["q"], "answer_md": "答案", "errors": []}),
        ]),
        spec_snapshot=_snapshot(_SPEC),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=ToolRegistry(),
        **kwargs,
    )


def _pack(**overrides: Any) -> InjectionPack:
    return InjectionPack(
        memory_hints=overrides.get("memory_hints", []),
        memory_block=overrides.get("memory_block", ""),
        hits=overrides.get("hits", [_HIT_ITEM]),
        profile_used=overrides.get("profile_used", False),
        truncated=overrides.get("truncated", False),
    )


class TestMemoryEventEmission:
    async def test_hits_event_published_before_first_stage(self) -> None:
        """命中轮：memory 事件在首个 stage 之前发布（§5.2 时序钉定）；payload face 对齐。"""
        bus = _bus()
        turn = _TurnRow(status="running")
        svc = _FakeMemoryService(packs=[_pack()])
        scheduler = _scheduler(bus, turn, memory_service=svc)
        await scheduler._execute_turn(turn)
        published = await _drain_all(bus, str(turn.id))
        types = [e.event_type for e in published]
        assert types[0] == "memory", f"memory 事件须为首帧（实际序列：{types}）"
        assert types[1] == "stage", f"首 stage 紧随其后（实际序列：{types}）"
        payload = published[0].data
        assert set(payload) == {"items", "profile_used", "truncated"}
        assert payload["items"] == [_HIT_ITEM]
        assert payload["profile_used"] is False
        assert payload["truncated"] is False
        # memory_hits 落轮行（注入完成即写一次；§5.2/数据侧 turns.memory_hits）
        assert turn.memory_hits == {"profile_used": False, "items": [_HIT_ITEM]}
        # turn_events 落库（fake session add 记录）
        session = scheduler._session_factory._session
        memory_rows = [row for row in session.added if getattr(row, "event_type", None) == "memory"]
        assert len(memory_rows) == 1
        assert memory_rows[0].payload == payload

    async def test_profile_used_event_without_items(self) -> None:
        """零命中但用了 profile → 照发（profile_used=true 非空区块）。"""
        bus = _bus()
        turn = _TurnRow(status="running")
        svc = _FakeMemoryService(packs=[_pack(hits=[], profile_used=True)])
        scheduler = _scheduler(bus, turn, memory_service=svc)
        await scheduler._execute_turn(turn)
        published = await _drain_all(bus, str(turn.id))
        memory_events = [e for e in published if e.event_type == "memory"]
        assert len(memory_events) == 1
        assert memory_events[0].data["profile_used"] is True
        assert memory_events[0].data["items"] == []
        assert turn.memory_hits == {"profile_used": True, "items": []}

    async def test_no_hits_no_profile_no_event_but_hits_persisted(self) -> None:
        """无命中且未用 profile → 不发本事件（空区块先例）；memory_hits 仍落空形态。"""
        bus = _bus()
        turn = _TurnRow(status="running")
        svc = _FakeMemoryService(packs=[_pack(hits=[])])
        scheduler = _scheduler(bus, turn, memory_service=svc)
        await scheduler._execute_turn(turn)
        published = await _drain_all(bus, str(turn.id))
        assert all(e.event_type != "memory" for e in published)
        assert turn.memory_hits == {"profile_used": False, "items": []}

    async def test_truncated_flag_carried_when_set(self) -> None:
        bus = _bus()
        turn = _TurnRow(status="running")
        svc = _FakeMemoryService(packs=[_pack(truncated=True)])
        scheduler = _scheduler(bus, turn, memory_service=svc)
        await scheduler._execute_turn(turn)
        published = await _drain_all(bus, str(turn.id))
        assert published[0].data["truncated"] is True
        # 列形态：truncated 仅 true 时出现（键可省口径）
        assert turn.memory_hits == {"profile_used": False, "items": [_HIT_ITEM], "truncated": True}


class TestIncognitoExemption:
    async def test_incognito_round_never_emits_and_service_not_called(self) -> None:
        """无痕轮绝不发送 memory 事件（§0a 矩阵）；注入整段跳过（service 零调用）。"""
        bus = _bus()
        turn = _TurnRow(status="running")
        turn.incognito = True
        svc = _FakeMemoryService(packs=[_pack()])
        scheduler = _scheduler(bus, turn, memory_service=svc)
        await scheduler._execute_turn(turn)
        published = await _drain_all(bus, str(turn.id))
        assert all(e.event_type != "memory" for e in published)
        assert svc.pack_calls == 0
        # 无痕轮 memory_hits 恒空形态（api.md §2.5 逐字）
        assert turn.memory_hits == {"profile_used": False, "items": []}

    async def test_incognito_memory_hits_persisted_even_when_service_skipped(self) -> None:
        """无痕轮列写入走空形态（注入完成即写一次的统一出口，非空形态不可达）。"""
        bus = _bus()
        turn = _TurnRow(status="running")
        turn.incognito = True
        scheduler = _scheduler(bus, turn)  # 无 memory service（防御面：不应触工厂）
        await scheduler._execute_turn(turn)
        assert turn.memory_hits == {"profile_used": False, "items": []}


class TestUsageWriteback:
    """MB4 usage 回写接线（memory-api.md §2 P1 行：命中即触点回写，失败忽略，
    无痕轮无此步；memory-data-model §6 LRU 两字段——service 侧细粒度见
    test_memory_service.py usage 回写节）。"""

    async def test_hit_round_writeback_called_with_hit_ids(self) -> None:
        """命中轮：memory 事件发布后按 hits 内 memory_id 触发回写（命中即回写）。"""
        bus = _bus()
        turn = _TurnRow(status="running")
        svc = _FakeMemoryService(packs=[_pack()])
        scheduler = _scheduler(bus, turn, memory_service=svc)
        await scheduler._execute_turn(turn)
        published = await _drain_all(bus, str(turn.id))
        # memory 事件照常发出（回写不挤占事件面）
        assert published[0].event_type == "memory"
        assert svc.writeback_calls == [(str(turn.user_id), [_HIT_ITEM["memory_id"]])]

    async def test_incognito_round_no_writeback(self) -> None:
        """无痕轮无此步（§2 P1 行逐字）——假体误产 hits 也不回写。"""
        bus = _bus()
        turn = _TurnRow(status="running")
        turn.incognito = True
        svc = _FakeMemoryService(packs=[_pack()])
        scheduler = _scheduler(bus, turn, memory_service=svc)
        await scheduler._execute_turn(turn)
        assert svc.writeback_calls == []

    async def test_zero_hits_round_no_writeback_even_with_profile(self) -> None:
        """零命中（profile_used=true）轮：无注入即无命中，不回写。"""
        bus = _bus()
        turn = _TurnRow(status="running")
        svc = _FakeMemoryService(packs=[_pack(hits=[], profile_used=True)])
        scheduler = _scheduler(bus, turn, memory_service=svc)
        await scheduler._execute_turn(turn)
        published = await _drain_all(bus, str(turn.id))
        assert any(e.event_type == "memory" for e in published)  # 事件照发
        assert svc.writeback_calls == []

    async def test_writeback_failure_ignored_round_completes(self) -> None:
        """回写失败（增强层降级）：WARN 忽略——memory 事件照发、零 SSE error、
        轮照常完成（REQ-035 主链路永不为记忆让路）。"""
        bus = _bus()
        turn = _TurnRow(status="running")

        class _BoomWriteback(_FakeMemoryService):
            async def record_usage_writeback(self, *, user_id, memory_ids):
                raise RuntimeError("store down")

        svc = _BoomWriteback(packs=[_pack()])
        scheduler = _scheduler(bus, turn, memory_service=svc)
        await scheduler._execute_turn(turn)
        published = await _drain_all(bus, str(turn.id))
        assert any(e.event_type == "memory" for e in published)
        assert all(e.event_type != "error" for e in published)
        assert turn.status == "completed"




class TestDegradedPaths:
    async def test_pack_failure_still_persists_empty_hits_and_no_event(self) -> None:
        """注入失败（增强层降级）：本轮不注入 + 空形态落列 + 零事件（不产生 SSE error）。"""
        from app.services.turn_service import ThreadScheduler as _T  # noqa: F401

        bus = _bus()
        turn = _TurnRow(status="running")

        class _Boom:
            pack_calls = 0

            async def pack_injection(self, **kwargs):
                self.pack_calls += 1
                raise RuntimeError("store down")

        svc = _Boom()

        @asynccontextmanager
        async def _cm():
            yield svc

        scheduler = ThreadScheduler(
            bus=bus,
            session_factory=_FakeSessionFactory(_FakeSession(turn=turn)),
            graph=_FakeGraph([
                _updates({"rewritten_queries": ["q"], "answer_md": "答案", "errors": []}),
            ]),
            spec_snapshot=_snapshot(_SPEC),
            mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
            tools_registry=ToolRegistry(),
            memory_service_factory=_cm,
        )
        await scheduler._execute_turn(turn)
        published = await _drain_all(bus, str(turn.id))
        assert all(e.event_type != "memory" for e in published)
        assert all(e.event_type != "error" for e in published)
        assert turn.memory_hits == {"profile_used": False, "items": []}
