"""unit：意图源端到端接真（M7 批次 3 单元③-②——真 fast 拓扑 + 真 rewrite +
真 route_after_synthesis 经 TurnRunner 假会话层，LLM 链桩零网络）。

契约锚点（api.md §7.4 v1.63/64「快速模式文件生成形态」段 / REQ-076 / OQ-66）：
- **shadow 语义**：前置四开关中 shadow=true → rewrite 仍求值意图并经
  stage(rewrite,done).extra.file_gen_intent 落痕（mode="shadow"），**零
  stage(file_gen,*) 帧、零沙箱调用**（路由闸门关闭——route_after_synthesis 在
  shadow is True 时恒 END），轮终态与现状逐字节（done 零 artifacts 键、status=
  completed、answer 正常）；
- **路由三条件相与**（fast_enabled ∧ shadow 非 True ∧ needs_file_gen is True）：
  shadow=false 对照组 file_gen 恰到达一次——反证 shadow 轮的「零到达」是闸门所致
  而非信号缺失（即 rewrite 真产 needs_file_gen 写入 FastState 并被真路由读到的
  端到端证明，任务①核验面）；state 投影键锁 = test_stub_graphs
  _FAST_OUTPUT_KEYS/_DEEP_OUTPUT_KEYS（批次 2 已同步，零改动）+
  test_fast_rewrite.test_rewrite_writes_only_faststate_declared_keys。

范式：test_hitl_two_phase 的「build 前 monkeypatch fast 模块级节点名（编译即持有
桩）」× test_followups 的「_FakeSession/_TimelineBus 零真库」——rewrite 保持真实现
（仅 build_light_model 链桩：结构化输出 fixture dict 经真 pydantic 校验承接），
synthesis/file_gen 打桩（file_gen 桩只记录到达并镜像 running 帧、零沙箱零 LLM）。
"""

from typing import Any

import pytest
from langchain_core.runnables import RunnableConfig

from app.agent.graphs import fast as fast_module
from app.agent.nodes import fast_rewrite
from app.agent.tools.registry import ToolRegistry
from app.core.config import SseSettings, sandbox_settings
from app.services.event_bus import EventBus, SseEvent
from app.services.turn_service import ThreadScheduler
from test.unit.turn_fakes import (
    _MAPPING_PAYLOAD,
    _FakeSession,
    _FakeSessionFactory,
    _TurnRow,
    _drain_all,
    _snapshot,
)


@pytest.fixture(autouse=True)
def _no_followups_defer(monkeypatch: pytest.MonkeyPatch) -> None:
    """单测不真等 5s 排队延迟（test_followups 同款）。"""
    monkeypatch.setattr("app.services.turn_service._FOLLOWUPS_DEFER_SECONDS", 0.0)


# ---- 假体（本地小假体——链桩只承接 rewrite 结构化输出 fixture）----


class _ChainFixture:
    """结构化输出链桩：调用返回 RewriteOutput 形状的 dict（真 pydantic 校验承接）。"""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.calls = 0

    async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
        self.calls += 1
        return dict(self._payload)


class _FakeModel:
    """模型桩：with_structured_output 返回注入链（test_fast_rewrite 同构形态）。"""

    def __init__(self, chain: _ChainFixture) -> None:
        self._chain = chain

    def with_structured_output(self, schema: Any, *, method: str | None = None, **kw: Any) -> _ChainFixture:
        return self._chain


class _RecordingGenerator:
    """generate_followups 假体（test_followups 同构）：记录调用并返回预设结果。"""

    def __init__(self, result: list[str] | None = None) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, **kwargs: Any) -> list[str] | None:
        self.calls.append(kwargs)
        return self.result


class _TimelineBus(EventBus):
    def __init__(self, *, turn: _TurnRow) -> None:
        super().__init__(settings=SseSettings(event_ttl_minutes=30, buffer_max_events=2000))
        self._turn = turn


def _file_gen_direct_fixture(*, with_intent: bool = True) -> dict[str, Any]:
    """rewrite 结构化输出 fixture：direct 直答轮（最短序列 rewrite→synthesis）+
    文件生成意图（direct 与文件生成信号正交——REQ-076 判定面）。"""
    payload: dict[str, Any] = {
        "queries": ["生成周报文件"],
        "query_type": "other",
        "answerable_from_knowledge": False,
        "search_strategy": "direct",
    }
    if with_intent:
        payload["needs_file_gen"] = True
        payload["file_kind"] = "PDF"  # 大写形态——真路径归一（strip→lower→≤32）
    return payload


def _wiring_spec(*, shadow: bool) -> dict[str, Any]:
    return {
        "turn": {"default_on_conflict": "reject"},
        "fast": {"turn_timeout_s": 30, "llm_timeout_s": 30},
        # followups 显式开（意图轮抑制断言有意义——其余条件全达标仍被意图抑制）
        "followups": {
            "enabled": True,
            "count": 5,
            "generate_timeout_ms": 8000,
            "sse_hold_window_ms": 10000,
        },
        "file_gen": {"fast_enabled": True, "shadow": shadow},
    }


async def _run_round(
    monkeypatch: pytest.MonkeyPatch,
    *,
    fixture: dict[str, Any],
    spec: dict[str, Any],
    generator: _RecordingGenerator,
    master_on: bool = True,
) -> tuple[_TurnRow, list[SseEvent], list[Any]]:
    """真 fast 拓扑（synthesis/file_gen 桩 + 真 rewrite）经 TurnRunner 假会话跑一轮。

    返回 (turn 行, 总线事件, file_gen 节点到达记录)。synthesis/file_gen 经 build 前
    monkeypatch 打桩（编译即持有——test_hitl_two_phase 同款）；rewrite 保持真实现，
    仅 build_light_model 链桩。master_on=True 钉总闸开（api.md §7.4:1156 前置四开关
    第一开关——现状逐字节基准）；False 显式走总闸关断言面。"""
    monkeypatch.setattr(sandbox_settings, "enabled", master_on)
    file_gen_arrivals: list[Any] = []

    async def _stub_synthesis(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
        return {"answer_md": "ok"}

    async def _stub_file_gen(state: Any, config: RunnableConfig | None = None) -> dict[str, Any]:
        from app.agent.graphs.signals import emit_stage

        file_gen_arrivals.append(state)
        emit_stage("file_gen", "running")  # 真节点帧形态镜像（到达即发）
        return {"file_gen_artifacts": [], "file_gen_error": "", "errors": []}

    monkeypatch.setattr(fast_module, "synthesis", _stub_synthesis)
    monkeypatch.setattr(fast_module, "file_gen", _stub_file_gen)
    graph = fast_module.build_fast_graph()
    chain = _ChainFixture(fixture)
    monkeypatch.setattr(
        fast_rewrite, "build_light_model", lambda mapping=None: _FakeModel(chain)
    )

    turn = _TurnRow(status="running", query="帮我生成一份项目周报的 PDF 文件")
    session = _FakeSession(turn=turn)
    bus = _TimelineBus(turn=turn)
    monkeypatch.setattr("app.services.turn_service.generate_followups", generator)
    scheduler = ThreadScheduler(
        bus=bus,
        session_factory=_FakeSessionFactory(session),
        graph=graph,
        spec_snapshot=_snapshot(spec),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=ToolRegistry(),
    )
    await scheduler._execute_turn(turn)
    events = await _drain_all(bus, str(turn.id))
    return turn, events, file_gen_arrivals


def _stage_events(events: list[SseEvent]) -> list[SseEvent]:
    return [event for event in events if event.event_type == "stage"]


def _rewrite_done_extra(events: list[SseEvent]) -> dict[str, Any]:
    done = [
        event
        for event in _stage_events(events)
        if event.data.get("stage_key") == "rewrite" and event.data.get("status") == "done"
    ]
    assert len(done) == 1
    return done[0].data.get("extra") or {}


# ---- shadow 集成用例：intent 落痕在场 ∧ 零 stage(file_gen,*) 帧 ∧ 零沙箱 ∧ 现状逐字节 ----


async def test_shadow_round_trace_only_end_to_end(monkeypatch: pytest.MonkeyPatch) -> None:
    """shadow=true + fast_enabled=true + 意图在场 → 仅落痕：rewrite done
    extra.file_gen_intent={needs,kind,mode:"shadow"} 在场；零 stage(file_gen,*) 帧；
    file_gen 节点零到达（零沙箱零脚本 LLM）；轮终态与现状逐字节（completed + done
    零 artifacts 键 + done 键集与纯咨询轮一致）；followups 抑制（shadow 轮同为
    意图轮——判定基于意图 REQ-076）。"""
    generator = _RecordingGenerator(["追问？"])
    turn, events, file_gen_arrivals = await _run_round(
        monkeypatch,
        fixture=_file_gen_direct_fixture(),
        spec=_wiring_spec(shadow=True),
        generator=generator,
    )

    # ① intent 落痕在场（mode=shadow；kind 经真路径归一小写）
    extra = _rewrite_done_extra(events)
    assert extra["file_gen_intent"] == {"needs": True, "kind": "pdf", "mode": "shadow"}
    assert extra["strategy"] == "direct"  # 与检索策略正交（同帧并存）
    # ② 零 stage(file_gen,*) 帧（running/done/failed 全形态）
    assert all(
        event.data.get("stage_key") != "file_gen" for event in _stage_events(events)
    )
    # ③ 零沙箱：file_gen 节点零到达（真节点到达即发帧 + 预检后接脚本 LLM 与
    # execute_code——零到达记录=零沙箱零 LLM）
    assert file_gen_arrivals == []
    # ④ 轮终态与现状逐字节
    assert turn.status == "completed"
    assert turn.answer_md == "ok"
    assert turn.followups is None
    assert generator.calls == []  # 意图轮 followups 抑制（shadow 轮同为意图轮）
    done = next(event for event in events if event.event_type == "done")
    assert done.data["finish"] == "completed"
    assert "artifacts" not in done.data  # 非产物轮键可省（shadow 轮=非产物轮）
    assert "file_gen_intent" not in done.data  # 落痕只在 stage extra、零 done 键
    # done 键集与纯咨询轮逐键一致（现状逐字节——零新增键零缺键）
    plain_generator = _RecordingGenerator(["追问？"])
    plain_turn, plain_events, _ = await _run_round(
        monkeypatch,
        fixture=_file_gen_direct_fixture(with_intent=False),
        spec=_wiring_spec(shadow=True),  # 同 spec——差异只有意图信号本身
        generator=plain_generator,
    )
    plain_done = next(event for event in plain_events if event.event_type == "done")
    assert set(done.data) == set(plain_done.data)
    for key in ("finish", "degraded", "degraded_reason", "source_count"):
        assert done.data[key] == plain_done.data[key]
    assert plain_turn.status == "completed"
    # 纯咨询轮（意图缺席）：followups 照常（A29 回归锚——抑制仅意图驱动）
    assert len(plain_generator.calls) == 1


# ---- 对照组：shadow=false → 同图同信号 file_gen 恰到达（路由真读 state 信号）----


async def test_enforce_round_reaches_file_gen(monkeypatch: pytest.MonkeyPatch) -> None:
    """shadow=false 对照：同拓扑同信号下 file_gen 节点恰到达一次（synthesis 之后），
    落痕 mode="enforce"，stage(file_gen,running) 帧在场——反证 shadow 用例的零到达
    是 shadow 闸门所致而非信号缺失（rewrite 真产 needs_file_gen 写入 FastState 并
    被真路由消费的端到端证明）。"""
    generator = _RecordingGenerator(None)
    turn, events, file_gen_arrivals = await _run_round(
        monkeypatch,
        fixture=_file_gen_direct_fixture(),
        spec=_wiring_spec(shadow=False),
        generator=generator,
    )

    extra = _rewrite_done_extra(events)
    assert extra["file_gen_intent"] == {"needs": True, "kind": "pdf", "mode": "enforce"}
    file_gen_stages = [
        event for event in _stage_events(events) if event.data.get("stage_key") == "file_gen"
    ]
    assert [event.data.get("status") for event in file_gen_stages] == ["running"]
    assert len(file_gen_arrivals) == 1  # 恰到达一次（真路由消费 state.needs_file_gen）
    assert turn.status == "completed"
    assert turn.answer_md == "ok"
    # 意图轮 followups 抑制与到达无关（判定基于意图——REQ-076）
    assert generator.calls == []


# ---- 终审 #3 端到端：总闸关=零 stage 帧/零到达/现状逐字节（对照 shadow 语义同款断言面）----


async def test_master_switch_off_round_zero_frames_zero_arrivals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SANDBOX_ENABLED=false（总闸关）+ fast_enabled=true + shadow=false + 意图在场
    → 路由四条件相与断一 → END：零 stage(file_gen,*) 帧、file_gen 节点零到达（零
    沙箱零脚本 LLM——轮结构性到不了 file_gen）；落痕不受影响（mode=enforce 照落——
    落痕面在 rewrite 与路由无关）；轮终态与现状逐字节（done 键集与纯咨询轮一致）。"""
    generator = _RecordingGenerator(None)
    turn, events, file_gen_arrivals = await _run_round(
        monkeypatch,
        fixture=_file_gen_direct_fixture(),
        spec=_wiring_spec(shadow=False),
        generator=generator,
        master_on=False,
    )

    # 落痕照常（rewrite extra 与路由闸门正交）
    extra = _rewrite_done_extra(events)
    assert extra["file_gen_intent"] == {"needs": True, "kind": "pdf", "mode": "enforce"}
    # 零 stage(file_gen,*) 帧（running/done/failed 全形态）
    assert all(
        event.data.get("stage_key") != "file_gen" for event in _stage_events(events)
    )
    # 零到达（零沙箱零脚本 LLM）
    assert file_gen_arrivals == []
    # 轮终态现状逐字节
    assert turn.status == "completed"
    assert turn.answer_md == "ok"
    done = next(event for event in events if event.event_type == "done")
    assert done.data["finish"] == "completed"
    assert "artifacts" not in done.data
    # done 键集与纯咨询轮逐键一致（零新增键零缺键）
    plain_generator = _RecordingGenerator(["追问？"])
    plain_turn, plain_events, _ = await _run_round(
        monkeypatch,
        fixture=_file_gen_direct_fixture(with_intent=False),
        spec=_wiring_spec(shadow=False),
        generator=plain_generator,
    )
    plain_done = next(event for event in plain_events if event.event_type == "done")
    assert set(done.data) == set(plain_done.data)
    for key in ("finish", "degraded", "degraded_reason", "source_count"):
        assert done.data[key] == plain_done.data[key]
    assert plain_turn.status == "completed"
