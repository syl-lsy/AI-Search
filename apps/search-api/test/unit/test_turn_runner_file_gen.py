"""unit：TurnRunner 三件（M7 批次 2 单元⑤——done.artifacts / 包络 reschedule /
followups 抑制）。

契约锚点：
- api.md v1.64 §2.5/§7.2（v1.63 增，REQ-075）：done 帧可选键 `artifacts[]`（条目
  五键 `{artifact_id, artifact_type:"file_gen", filename, content_type, size_bytes}`，
  与 §2.5 artifacts 同形；**非文件轮、失败轮键缺席**——不置 null、不置空数组）；
  落 turn_events 子集沿 done 既有口径（可重放）；
- api.md §7.4 / PRD OQ-61（2026-12-23 确认点①）：轮包络=正文包络+90s
  （`file_gen.turn_extra_timeout_s`）；nacos-config §3：键缺省=零行为；
  reschedule=绝对时刻（asyncio.timeout handle 语义）；
- PRD OQ-65 / api.md §7.4：失败不置 degraded、自动修复重试 1 次、register_error
  不在重试面——done 构造点 fallback/degraded/canceled 三处**零 artifacts**
  （OQ-60 统一成败：任一文件失败=整轮失败零产物行）；
- REQ-076（api.md §7.4 followups 行）：文件生成轮不生成、不发射 followups、不发
  LLM 调用；**判定基于意图而非结果**（失败同样抑制）；非文件轮沿既有矩阵回归
  （test_followups.py 触发矩阵不动——第五参缺省 False=现状逐字节）。

范式：沿 test_followups.py（_FakeGraph 脚本化 updates 帧 + _TimelineBus + 假会话
零真库；本文件自带同构小假体——不跨测试文件 import 私有假体）。
"""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

from app.agent.nodes.synthesis import SynthesisFallback
from app.agent.tools.registry import ToolRegistry
from app.core.config import SseSettings
from app.db.models import TurnEvent
from app.services.event_bus import EventBus, SseEvent
from app.services.turn_service import ThreadScheduler, _RunContext
from test.unit.turn_fakes import (
    _MAPPING_PAYLOAD,
    _SPEC_PAYLOAD,
    _FakeGraph,
    _FakeSession,
    _FakeSessionFactory,
    _TurnRow,
    _drain_all,
    _snapshot,
)


# ---- 假体（test_followups.py 同构）----


@pytest.fixture(autouse=True)
def _no_followups_defer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.turn_service._FOLLOWUPS_DEFER_SECONDS", 0.0)


class _TimelineBus(EventBus):
    def __init__(self, *, turn: _TurnRow) -> None:
        super().__init__(settings=SseSettings(event_ttl_minutes=30, buffer_max_events=2000))
        self._turn = turn
        self.timeline: list[tuple[str, Any]] = []
        self.holds: dict[str, float | None] = {}

    async def publish(self, turn_id: str, event: SseEvent) -> SseEvent:
        stamped = await super().publish(turn_id, event)
        self.timeline.append((event.event_type, event.data))
        if event.event_type == "done":
            self.holds["done"] = self.followups_hold_remaining(turn_id)
        return stamped


class _RecordingGenerator:
    def __init__(self, result: list[str] | None = None) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> list[str] | None:
        self.calls.append(kwargs)
        return self.result


def _scheduler(
    bus: EventBus,
    session: _FakeSession,
    *,
    spec: dict[str, Any],
    graph: Any = None,
) -> ThreadScheduler:
    return ThreadScheduler(
        bus=bus,
        session_factory=_FakeSessionFactory(session),
        graph=graph or _FakeGraph([]),
        spec_snapshot=_snapshot(spec),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=ToolRegistry(),
    )


def _followups_spec(**overrides: Any) -> dict[str, Any]:
    section = {
        "enabled": True,
        "count": 5,
        "generate_timeout_ms": 8000,
        "sse_hold_window_ms": 10000,
        **overrides,
    }
    return {**_SPEC_PAYLOAD, "followups": section}


def _artifact_rows() -> list[dict[str, Any]]:
    """file_gen 节点 update 的登记行形态（register 返回值——size_bytes 为 str 的
    真实形态，done 投影须归一为 int）。"""
    return [
        {
            "artifact_id": "a1aaaaaa-0000-4000-8000-000000000001",
            "filename": "周报_20261223-101010.pdf",
            "rel_path": "threads/t/artifacts/turnc31b9d74/周报_20261223-101010.pdf",
            "size_bytes": "24576",
            "content_type": "application/pdf",
        }
    ]


def _file_gen_update(*, artifacts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "file_gen": {
            "needs_file_gen": True,
            "file_gen_artifacts": artifacts if artifacts is not None else _artifact_rows(),
        }
    }


def _completed_chunks(
    *, with_file_gen: bool = True
) -> list[tuple[str, Any]]:
    """synthesis done → file_gen updates 帧（图内真实顺序：file_gen 在 synthesis 后）。"""
    chunks: list[tuple[str, Any]] = [
        ("updates", {"synthesis": {"answer_md": "答案正文"}})
    ]
    if with_file_gen:
        chunks.append(("updates", _file_gen_update()))
    return chunks


class _RaisingAfterGraph:
    """产出若干步后抛控制流信号的假图（SynthesisFallback/取消路径驱动）。"""

    def __init__(self, steps: list[tuple[str, Any]], exc: Exception) -> None:
        self._steps = steps
        self._exc = exc

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        steps = self._steps
        exc = self._exc

        async def gen() -> Iterator[Any]:
            for stream, chunk in steps:
                yield ("()", stream, chunk)
            raise exc

        return gen()


async def _run_completed(
    monkeypatch: pytest.MonkeyPatch,
    *,
    generator: _RecordingGenerator,
    chunks: list[tuple[str, Any]],
    spec: dict[str, Any] | None = None,
    graph: Any = None,
    cancel_first: bool = False,
) -> tuple[_TurnRow, _TimelineBus, _FakeSession]:
    turn = _TurnRow(status="running")
    session = _FakeSession(turn=turn)
    bus = _TimelineBus(turn=turn)
    monkeypatch.setattr("app.services.turn_service.generate_followups", generator)
    scheduler = _scheduler(
        bus, session, spec=spec or _followups_spec(), graph=graph or _FakeGraph(chunks)
    )
    if cancel_first:
        scheduler._cancel_flags[str(turn.id)] = "user"
    await scheduler._execute_turn(turn)
    return turn, bus, session


def _done_event(events: list[SseEvent]) -> SseEvent:
    return next(event for event in events if event.event_type == "done")


def _persisted_done(session: _FakeSession) -> TurnEvent:
    rows = [
        obj
        for obj in session.added
        if isinstance(obj, TurnEvent) and obj.event_type == "done"
    ]
    assert rows, "done 事件必须落 turn_events"
    return rows[-1]


# ---- ①done 帧 artifacts 两态（SSE 帧 + turn_events 落库）----


async def test_done_carries_file_gen_artifacts_briefs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文件生成轮 done 帧带 artifacts[]：契约五键逐键（artifact_type 恒 file_gen、
    size_bytes 归一 int）、无 rel_path/sandbox_path 出事件面；SSE 帧与 turn_events
    落库 payload 同形（done 既有落库子集随带）。"""
    generator = _RecordingGenerator([])  # 抑制面另测；此处 followups 静默放弃合法
    turn, bus, session = await _run_completed(
        monkeypatch, generator=generator, chunks=_completed_chunks()
    )

    events = await _drain_all(bus, str(turn.id))
    done = _done_event(events)
    briefs = done.data["artifacts"]
    assert len(briefs) == 1
    assert briefs[0] == {
        "artifact_id": "a1aaaaaa-0000-4000-8000-000000000001",
        "artifact_type": "file_gen",
        "filename": "周报_20261223-101010.pdf",
        "content_type": "application/pdf",
        "size_bytes": 24576,  # str → int 归一（契约数字形态）
    }
    assert set(briefs[0]) == {
        "artifact_id",
        "artifact_type",
        "filename",
        "content_type",
        "size_bytes",
    }
    # turn_events 落库子集：done 行 payload 携带同形 artifacts（可重放）
    assert _persisted_done(session).payload["artifacts"] == briefs


async def test_done_omits_artifacts_for_plain_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非文件轮 done 帧零 artifacts 键（键可省口径——不置 null 不置空数组）；
    落库 payload 同口径。"""
    generator = _RecordingGenerator(["追问？"])
    turn, bus, session = await _run_completed(
        monkeypatch, generator=generator, chunks=_completed_chunks(with_file_gen=False)
    )

    events = await _drain_all(bus, str(turn.id))
    done = _done_event(events)
    assert "artifacts" not in done.data
    assert "artifacts" not in _persisted_done(session).payload
    # 既有 followups 行为不变（回归锚）
    assert len(generator.calls) == 1


async def test_canceled_and_degraded_done_omit_artifacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """canceled 与 fallback degraded 两个 done 构造点**不带 artifacts**——即便轮内
    曾聚合到产物帧（失败/取消轮零产物行的收口面，OQ-60/OQ-72）。"""
    generator = _RecordingGenerator([])
    # canceled：取消标志首帧即断（updates 帧已带 file_gen 产物聚合入 ctx）
    turn, bus, _ = await _run_completed(
        monkeypatch,
        generator=generator,
        chunks=_completed_chunks(),
        cancel_first=True,
    )
    events = await _drain_all(bus, str(turn.id))
    done = _done_event(events)
    assert done.data["finish"] == "canceled"
    assert "artifacts" not in done.data

    # fallback degraded：SynthesisFallback 控制流（兜底正文轮）——done 不带 artifacts
    generator2 = _RecordingGenerator([])
    turn2 = _TurnRow(status="running")
    session2 = _FakeSession(turn=turn2)
    bus2 = _TimelineBus(turn=turn2)
    monkeypatch.setattr("app.services.turn_service.generate_followups", generator2)
    graph = _RaisingAfterGraph(_completed_chunks(), SynthesisFallback(
        answer_md="来源速览", kind="synthesis_digest",
        failure="timeout", attempts=2, source_count=7,
    ))
    scheduler = _scheduler(bus2, session2, spec=_followups_spec(), graph=graph)
    await scheduler._execute_turn(turn2)
    events2 = await _drain_all(bus2, str(turn2.id))
    done2 = _done_event(events2)
    assert done2.data["finish"] == "degraded"
    assert "artifacts" not in done2.data


# ---- ③followups 抑制（判定基于意图，REQ-076）----


async def test_intent_suppresses_followups_on_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """intent=true 成功轮：零生成（LLM 调用 0）、零 followups 事件、零保活窗口。"""
    generator = _RecordingGenerator(["不该出现？"])
    turn, bus, _ = await _run_completed(
        monkeypatch, generator=generator, chunks=_completed_chunks()
    )

    assert generator.calls == []  # 不生成、不调 LLM
    events = await _drain_all(bus, str(turn.id))
    assert all(event.event_type != "followups" for event in events)
    assert bus.holds["done"] is None  # 零保活窗口（判定先于 done 登记）
    assert turn.followups is None


async def test_intent_suppresses_followups_on_failure_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """intent=true + 文件生成失败轮（diagnostics 留痕）：正文照常 completed、
    followups 仍被抑制——判定基于意图而非结果（REQ-076 硬口径）。"""
    generator = _RecordingGenerator(["不该出现？"])
    chunks = [
        ("updates", {"synthesis": {"answer_md": "答案正文"}}),
        (
            "updates",
            {
                "file_gen": {
                    "needs_file_gen": True,
                    "file_gen_artifacts": [],
                    "errors": [
                        {
                            "code": "file_gen_failed",
                            "detail": {"stage": "file_gen", "kind": "type_not_allowed"},
                        }
                    ],
                }
            },
        ),
    ]
    turn, bus, _ = await _run_completed(monkeypatch, generator=generator, chunks=chunks)

    assert turn.status == "completed"  # 正文照常完成、轮不 failed
    assert generator.calls == []
    events = await _drain_all(bus, str(turn.id))
    assert all(event.event_type != "followups" for event in events)


async def test_intent_absent_keeps_followups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """intent 缺席（非文件轮）→ 既有行为逐字节：生成+落库+发事件（回归锚；
    完整矩阵回归由 test_followups.py 既有用例承担——第五参缺省 False）。"""
    generator = _RecordingGenerator(["追问一？"])
    turn, bus, _ = await _run_completed(
        monkeypatch,
        generator=generator,
        chunks=_completed_chunks(with_file_gen=False),
    )

    assert len(generator.calls) == 1
    events = await _drain_all(bus, str(turn.id))
    assert any(event.event_type == "followups" for event in events)


def test_should_generate_followups_file_gen_intent_param() -> None:
    """判定纯函数第五参：intent=true 恒 False（其余条件全满足也不复活）；
    缺省 False=既有矩阵逐字节。"""
    from app.services.followups_service import FollowupsSettings, should_generate_followups

    enabled = FollowupsSettings(
        enabled=True, count=5, generate_timeout_ms=8000, sse_hold_window_ms=10000
    )
    assert (
        should_generate_followups(
            settings=enabled, mode="fast", status="completed",
            answer_md="答案正文", file_gen_intent=True,
        )
        is False
    )
    assert (
        should_generate_followups(
            settings=enabled, mode="fast", status="completed", answer_md="答案正文"
        )
        is True
    )  # 缺省=现状逐字节


# ---- ②包络 reschedule（绝对时刻语义）----


class _FakeTimeoutHandle:
    def __init__(self, *, when: float = 1000.0, expired: bool = False) -> None:
        self._when = when
        self._expired = expired
        self.reschedules: list[float] = []

    def when(self) -> float:
        return self._when

    def reschedule(self, when: float) -> None:
        if self._expired:
            raise RuntimeError("Can't reschedule expired Timeout")
        self.reschedules.append(when)


def _translate_ctx(
    *, spec_payload: dict[str, Any], handle: Any = None
) -> _RunContext:
    return _RunContext(
        turn_id="c31b9d74-abcd-0000-1111-222233334444",
        thread_id="0b1f3a2e-0000-4000-8000-000000000001",
        spec_payload=spec_payload,
        timeout_handle=handle,
    )


def test_reschedule_extends_envelope_on_file_gen_running() -> None:
    """stage(file_gen, running) → reschedule(当前 deadline + turn_extra_timeout_s)
    ——绝对时刻语义（when()+增量）。"""
    scheduler = _scheduler(
        _TimelineBus(turn=_TurnRow()), _FakeSession(),
        spec={},
    )
    handle = _FakeTimeoutHandle(when=1000.0)
    ctx = _translate_ctx(
        spec_payload={"file_gen": {"turn_extra_timeout_s": 90}}, handle=handle
    )
    asyncio.run(
        scheduler._translate_custom(
            ctx, {"type": "stage", "stage_key": "file_gen", "status": "running"}
        )
    )
    assert handle.reschedules == [1090.0]


def test_reschedule_skips_without_key_or_wrong_frame() -> None:
    """键缺省/0=零行为（G3）；stage_key 非 file_gen 或 status 非 running 不触发。"""
    scheduler = _scheduler(
        _TimelineBus(turn=_TurnRow()), _FakeSession(), spec={}
    )
    handle = _FakeTimeoutHandle(when=1000.0)
    for spec_payload, business in (
        ({}, {"type": "stage", "stage_key": "file_gen", "status": "running"}),
        (
            {"file_gen": {"turn_extra_timeout_s": 0}},
            {"type": "stage", "stage_key": "file_gen", "status": "running"},
        ),
        (
            {"file_gen": {"turn_extra_timeout_s": 90}},
            {"type": "stage", "stage_key": "write", "status": "running"},
        ),
        (
            {"file_gen": {"turn_extra_timeout_s": 90}},
            {"type": "stage", "stage_key": "file_gen", "status": "done"},
        ),
    ):
        asyncio.run(
            scheduler._translate_custom(
                _translate_ctx(spec_payload=spec_payload, handle=handle), business
            )
        )
    assert handle.reschedules == []


def test_reschedule_expired_handle_swallowed() -> None:
    """handle 已过期（超时收尾竞态）→ 静默跳过，不炸翻译面。"""
    scheduler = _scheduler(
        _TimelineBus(turn=_TurnRow()), _FakeSession(), spec={}
    )
    handle = _FakeTimeoutHandle(expired=True)
    ctx = _translate_ctx(
        spec_payload={"file_gen": {"turn_extra_timeout_s": 90}}, handle=handle
    )
    asyncio.run(
        scheduler._translate_custom(
            ctx, {"type": "stage", "stage_key": "file_gen", "status": "running"}
        )
    )
    assert handle.reschedules == []


def test_timeout_handle_stashed_into_ctx() -> None:
    """接线：_execute_turn 进入 asyncio.timeout 后把句柄暂存 ctx（as tm 取 handle）
    ——翻译面 reschedule 的可达前提；用受控图 + 包络 spy 断言翻译面消费到
    file_gen running 帧时真的调用了扩展面。"""
    calls: list[tuple[str, str]] = []

    original = ThreadScheduler._maybe_extend_file_gen_envelope

    def _spy(self: Any, ctx: _RunContext, business: dict[str, Any]) -> None:
        calls.append((str(business.get("stage_key")), str(business.get("status"))))
        assert ctx.timeout_handle is not None  # as tm 句柄已入 ctx
        original(self, ctx, business)

    async def _scenario() -> None:
        import app.services.turn_service as ts

        ts.ThreadScheduler._maybe_extend_file_gen_envelope = _spy  # type: ignore[method-assign]
        try:
            turn = _TurnRow(status="running")
            session = _FakeSession(turn=turn)
            bus = _TimelineBus(turn=turn)
            graph = _FakeGraph(
                [
                    ("custom", {"type": "stage", "stage_key": "write", "status": "running"}),
                    ("custom", {"type": "stage", "stage_key": "file_gen", "status": "running"}),
                    ("updates", {"synthesis": {"answer_md": "答案正文"}}),
                ]
            )
            scheduler2 = _scheduler(bus, session, spec=_followups_spec(), graph=graph)
            await scheduler2._execute_turn(turn)
        finally:
            ts.ThreadScheduler._maybe_extend_file_gen_envelope = original  # type: ignore[method-assign]

    asyncio.run(_scenario())
    assert ("file_gen", "running") in calls
