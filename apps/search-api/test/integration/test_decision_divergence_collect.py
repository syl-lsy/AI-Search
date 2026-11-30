"""integration 层：decision 分歧样本旁路采集（data-model §1.21 v1.26 / 方案 §7 末行）。

假图发射 `stage(rewrite,done,extra={decision_source:"shadow",decision_shadow:{...}})` +
`updates`（light 三字段 + answer_md）→ 真库真 INSERT（`ThreadScheduler._execute_turn`
直驱，test_source_truncation_guard 同款口径）。`resolve_shadow_collect` 经
monkeypatch 打桩（采集开关面），其余全走生产代码。

十项用例（方案 §7）：开→分歧轮落行逐列断言 / 开→一致轮零行 / 关→零行 / light
fallback 帧→零行 / canceled→零行 / 同 hash 二次→一行 / 纠错两趟 rewrite_pass_count=2
取末帧 / 删 turn 级联 / 写入异常不改轮终态与 done 事件 / deep 轮零行。
"""

import uuid
from typing import Any

import pytest

pytestmark = pytest.mark.requires_db


# ---- 假图 + 快照 ----


class _ShadowGraph:
    """脚本假图：逐帧发 rewrite done（含 shadow 载荷）+ 一个 updates（light 终态）。"""

    def __init__(self, *, frames: list[dict[str, Any]], final_state: dict[str, Any]) -> None:
        self._frames = frames
        self._final_state = final_state

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        async def gen():
            for extra in self._frames:
                yield (
                    ("fast:stub",),
                    "custom",
                    {"type": "stage", "stage_key": "rewrite", "status": "done", "extra": extra},
                )
            yield (("fast:stub",), "custom",
                   {"type": "stage", "stage_key": "write", "status": "done"})
            yield ((), "updates", {"fast_rewrite": dict(self._final_state)})

        return gen()


_SHADOW_OBS = {
    "query_type": "factoid",
    "search_strategy": "web",
    "answerable": False,
    "safety_shadow": "none",
    "decision_source_fields": {
        "query_type": "decision",
        "search_strategy": "conservative",
        "answerable": "guard",
    },
    "confidence": {"query_type": 0.9, "search_strategy": 0.42},
}


def _shadow_extra(*, obs: dict[str, Any] | None = None, fallback: str | None = None) -> dict[str, Any]:
    extra = {
        "strategy": "verify",
        "decision_source": "shadow",
        "decision_shadow": obs or dict(_SHADOW_OBS),
    }
    if fallback is not None:
        extra["fallback"] = fallback
    return extra


def _final_state(
    *, query_type: str = "factoid", search_strategy: str = "verify", answerable: bool = True
) -> dict[str, Any]:
    return {
        "query_type": query_type,
        "search_strategy": search_strategy,
        "answerable_from_knowledge": answerable,
        "answer_md": "答案正文[1]。",
        "rewritten_queries": ["测试 query"],
        "degraded": False,
    }


def _spec_snapshot() -> Any:
    from app.config_center.cache import AssetSnapshot

    return AssetSnapshot(
        data_id="ai_search.agent.spec.json",
        version=1,
        md5="m",
        updated_at="t",
        payload={
            "turn": {"default_on_conflict": "reject"},
            "fast": {"turn_timeout_s": 30},
            "deep": {"turn_timeout_s": 600},
            "followups": {
                "enabled": False,
                "count": 5,
                "generate_timeout_ms": 8000,
                "sse_hold_window_ms": 10000,
            },
        },
    )


def _mapping_snapshot() -> Any:
    from app.config_center.cache import AssetSnapshot

    return AssetSnapshot(
        data_id="ai_search.model.mapping.json",
        version=1,
        md5="m",
        updated_at="t",
        payload={
            "chat": {
                "options": {"qwen": "qwen3.5-4b-ollama", "glm": "glm-4.7"},
                "default": "qwen",
            },
        },
    )


# ---- 播种 / 读取 ----


async def _seed_thread(status: str = "running", *, query: str = "测试问题") -> tuple[str, str]:
    """播种 thread + turn 行（ORM 短事务；返回 (thread_id, turn_id)）。"""
    from app.core.config import common_settings
    from app.db.models import Thread, Turn
    from app.db.session import get_session_factory

    user_uuid = uuid.UUID(common_settings.default_user_id)
    thread_uuid, turn_uuid = uuid.uuid4(), uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(Thread(id=thread_uuid, user_id=user_uuid, title="分歧采集实测"))
        await session.flush()
        session.add(
            Turn(
                id=turn_uuid,
                thread_id=thread_uuid,
                user_id=user_uuid,
                mode="fast",
                status=status,
                query=query,
                chat_model_key="qwen",
                model_name="seed",
            )
        )
        await session.commit()
    return str(thread_uuid), str(turn_uuid)


async def _fetch_turn(turn_id: str) -> Any:
    from sqlalchemy import select
    from app.db.models import Turn
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        return (await session.execute(
            select(Turn).where(Turn.id == uuid.UUID(turn_id))
        )).scalars().first()


async def _fetch_samples(turn_id: str | None = None) -> list[Any]:
    from sqlalchemy import select
    from app.db.models import DecisionDivergenceSample
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        query = select(DecisionDivergenceSample).order_by(
            DecisionDivergenceSample.created_at.asc()
        )
        if turn_id is not None:
            query = query.where(DecisionDivergenceSample.turn_id == uuid.UUID(turn_id))
        return list((await session.execute(query)).scalars().all())


async def _run_turn(
    turn_id: str,
    *,
    frames: list[dict[str, Any]],
    final_state: dict[str, Any],
    collect: bool = True,
    monkeypatch: pytest.MonkeyPatch,
    b2_runtime: Any,
    cancel: bool = False,
) -> None:
    """直驱单轮（假图 + 采集开关打桩）。"""
    from app.agent.tools.registry import ToolRegistry
    from app.db.session import get_session_factory
    from app.services import turn_service
    from app.services.turn_service import ThreadScheduler

    monkeypatch.setattr(turn_service, "resolve_shadow_collect", lambda: collect)
    turn_row = await _fetch_turn(turn_id)
    scheduler = ThreadScheduler(
        bus=b2_runtime.bus,
        session_factory=get_session_factory(),
        graph=_ShadowGraph(frames=frames, final_state=final_state),
        spec_snapshot=_spec_snapshot(),
        mapping_snapshot=_mapping_snapshot(),
        tools_registry=ToolRegistry(),
    )
    if cancel:
        scheduler._cancel_flags[turn_id] = "user"
    await scheduler._execute_turn(turn_row)


# ---- 用例 ----


async def test_divergence_turn_persists_row(
    migrated_db, b2_runtime, monkeypatch
) -> None:
    """开 + 分歧轮 → 一行落库，逐列断言（decision 侧 shadow 载荷 / light 侧 final_state）。"""
    _, turn_id = await _seed_thread()
    await _run_turn(
        turn_id,
        frames=[_shadow_extra()],
        final_state=_final_state(search_strategy="verify", answerable=True),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    rows = await _fetch_samples(turn_id)
    assert len(rows) == 1
    row = rows[0]
    assert row.sample_kind == "divergence"
    assert row.query == "测试问题"
    assert row.query_lang == "zh"
    assert len(row.query_hash) == 64
    assert row.pii_hit is False
    assert row.decision_query_type == "factoid"
    assert row.decision_search_strategy == "web"
    assert row.decision_answerable is False
    assert row.decision_safety_shadow == "none"
    assert row.decision_sources == _SHADOW_OBS["decision_source_fields"]
    assert row.decision_confidence == _SHADOW_OBS["confidence"]
    assert row.light_query_type == "factoid"
    assert row.light_search_strategy == "verify"
    assert row.light_answerable is True
    assert row.divergence_mask == 2 | 4  # strategy + answerable
    assert row.rewrite_pass_count == 1
    assert row.turn_status == "completed"
    assert row.label_status == "pending"
    # turn 终态正常
    turn = await _fetch_turn(turn_id)
    assert turn.status == "completed"


async def test_agreement_turn_no_row(migrated_db, b2_runtime, monkeypatch) -> None:
    """开 + 一致轮（三字段全同）→ 零行（mask=0）。"""
    _, turn_id = await _seed_thread()
    obs = dict(_SHADOW_OBS)
    obs["search_strategy"] = "verify"
    obs["answerable"] = True
    await _run_turn(
        turn_id,
        frames=[_shadow_extra(obs=obs)],
        final_state=_final_state(search_strategy="verify", answerable=True),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    assert await _fetch_samples(turn_id) == []


async def test_collect_disabled_no_row(migrated_db, b2_runtime, monkeypatch) -> None:
    """关（shadow_collect=false）→ 零行（G3：缺省关=旧行为）。"""
    _, turn_id = await _seed_thread()
    await _run_turn(
        turn_id,
        frames=[_shadow_extra()],
        final_state=_final_state(),
        collect=False,
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    assert await _fetch_samples(turn_id) == []


async def test_light_fallback_frame_no_row(migrated_db, b2_runtime, monkeypatch) -> None:
    """light 兜底帧（extra 含 fallback）→ 非真实分类、零行。"""
    _, turn_id = await _seed_thread()
    await _run_turn(
        turn_id,
        frames=[_shadow_extra(fallback="mechanism")],
        final_state=_final_state(),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    assert await _fetch_samples(turn_id) == []


async def test_canceled_turn_no_row(migrated_db, b2_runtime, monkeypatch) -> None:
    """取消轮（入口即收 canceled）→ 零行（_finish_completed 不可达）。"""
    _, turn_id = await _seed_thread()
    await _run_turn(
        turn_id,
        frames=[_shadow_extra()],
        final_state=_final_state(),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
        cancel=True,
    )
    assert await _fetch_samples(turn_id) == []
    turn = await _fetch_turn(turn_id)
    assert turn.status == "canceled"


async def test_same_hash_second_turn_one_row(migrated_db, b2_runtime, monkeypatch) -> None:
    """同 query+空 history 二轮（两独立线程，history 均空）→ query_hash 冲突
    ON CONFLICT 静默 → 全库一行（第一轮保留）。"""
    _, turn1 = await _seed_thread(query="同问题")
    await _run_turn(
        turn1,
        frames=[_shadow_extra()],
        final_state=_final_state(),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    # 第二个独立线程（空历史——同 hash 的去重前提；同线程第二轮会带入首轮 a_head）
    _, turn2 = await _seed_thread(query="同问题")
    await _run_turn(
        turn2,
        frames=[_shadow_extra()],
        final_state=_final_state(),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    rows = await _fetch_samples()
    assert len(rows) == 1
    assert str(rows[0].turn_id) == turn1


async def test_correction_two_passes_takes_last_frame(
    migrated_db, b2_runtime, monkeypatch
) -> None:
    """B19 纠错两趟 rewrite done（两 shadow 帧）→ rewrite_pass_count=2 且取末帧载荷。"""
    _, turn_id = await _seed_thread()
    first = dict(_SHADOW_OBS)
    first["search_strategy"] = "web"
    last = dict(_SHADOW_OBS)
    last["search_strategy"] = "direct"  # 末帧覆盖首帧
    last["answerable"] = True
    await _run_turn(
        turn_id,
        frames=[_shadow_extra(obs=first), _shadow_extra(obs=last)],
        final_state=_final_state(search_strategy="verify", answerable=True),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    rows = await _fetch_samples(turn_id)
    assert len(rows) == 1
    assert rows[0].rewrite_pass_count == 2
    assert rows[0].decision_search_strategy == "direct"  # 末帧


async def test_delete_turn_cascades_sample(migrated_db, b2_runtime, monkeypatch) -> None:
    """删 turn → 样本行经 FK CASCADE 消失（OQ-07）。"""
    thread_id, turn_id = await _seed_thread()
    await _run_turn(
        turn_id,
        frames=[_shadow_extra()],
        final_state=_final_state(),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    assert len(await _fetch_samples(turn_id)) == 1
    from sqlalchemy import delete
    from app.db.models import Turn
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        await session.execute(delete(Turn).where(Turn.id == uuid.UUID(turn_id)))
        await session.commit()
    assert await _fetch_samples(turn_id) == []


async def _drain_done_events(bus: Any, turn_id: str) -> tuple[int, list[str]]:
    """订阅 EventBus 重放缓冲（last_seq=0）直至 done；返回 (done 计数, 事件类型序列)。"""
    types: list[str] = []
    done_count = 0
    async for ev in bus.subscribe(turn_id, 0):
        types.append(ev.event_type)
        if ev.event_type == "done":
            done_count += 1
            break
    return done_count, types


async def _fetch_turn_event_types(turn_id: str) -> list[str]:
    from sqlalchemy import select
    from app.db.models import TurnEvent
    from app.db.session import get_session_factory

    factory = get_session_factory()
    async with factory() as session:
        rows = (await session.execute(
            select(TurnEvent)
            .where(TurnEvent.turn_id == uuid.UUID(turn_id))
            .order_by(TurnEvent.seq.asc())
        )).scalars().all()
    return [r.event_type for r in rows]


async def test_write_error_does_not_affect_turn(
    migrated_db, b2_runtime, monkeypatch
) -> None:
    """采集写入异常只告警吞掉——轮仍 completed、done 事件照发（EventBus + turn_events
    面无 error；Fix 3 事件面断言）。"""
    from app.services import turn_service

    _, turn_id = await _seed_thread()

    def _boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("模拟落库故障")

    monkeypatch.setattr(turn_service, "pg_insert", _boom)
    await _run_turn(
        turn_id,
        frames=[_shadow_extra()],
        final_state=_final_state(),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    assert await _fetch_samples(turn_id) == []
    turn = await _fetch_turn(turn_id)
    assert turn.status == "completed"
    # 事件面（Fix 3）：EventBus 恰好一条 done；turn_events 有 done、无 error
    done_count, _types = await _drain_done_events(b2_runtime.bus, turn_id)
    assert done_count == 1
    persisted_types = await _fetch_turn_event_types(turn_id)
    assert "done" in persisted_types
    assert "error" not in persisted_types


async def test_invalid_enum_frame_no_row_and_warns(
    migrated_db, b2_runtime, monkeypatch, log_records
) -> None:
    """非法 LLM 枚举（decision query_type 越界）→ 跳过采集（零行）+ turn_id 告警留痕（Fix 4）。"""
    _, turn_id = await _seed_thread()
    obs = dict(_SHADOW_OBS)
    obs["query_type"] = "opinion"  # 越出 QueryType 八值
    await _run_turn(
        turn_id,
        frames=[_shadow_extra(obs=obs)],
        final_state=_final_state(),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    assert await _fetch_samples(turn_id) == []  # 脏行不落
    warnings = [
        r for r in log_records
        if r["level"].name == "WARNING" and "枚举列非法" in str(r["message"])
    ]
    assert warnings, "枚举非法须落 WARNING 留痕"
    assert any(turn_id in str(r["message"]) for r in warnings), "告警须带 turn_id"
    # 告警零 query 内容
    assert all("测试问题" not in str(r["message"]) for r in warnings)


async def test_deep_turn_no_row(migrated_db, b2_runtime, monkeypatch) -> None:
    """deep 轮（无 rewrite/decision）→ 零行（mode 门）。"""
    from sqlalchemy import select
    from app.core.config import common_settings
    from app.db.models import Thread, Turn
    from app.db.session import get_session_factory

    user_uuid = uuid.UUID(common_settings.default_user_id)
    thread_uuid, turn_uuid = uuid.uuid4(), uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(Thread(id=thread_uuid, user_id=user_uuid, title="deep"))
        await session.flush()
        session.add(
            Turn(
                id=turn_uuid,
                thread_id=thread_uuid,
                user_id=user_uuid,
                mode="deep",
                status="running",
                query="深度问题",
                chat_model_key="qwen",
                model_name="seed",
            )
        )
        await session.commit()
    await _run_turn(
        str(turn_uuid),
        frames=[_shadow_extra()],
        final_state=_final_state(),
        monkeypatch=monkeypatch,
        b2_runtime=b2_runtime,
    )
    assert await _fetch_samples(str(turn_uuid)) == []


# ---- 日志捕获 sink（integration conftest 未内置，test_source_truncation_guard 同款）----


@pytest.fixture
def log_records() -> Any:
    from loguru import logger

    records: list[Any] = []
    sink_id = logger.add(
        lambda message: records.append(message.record), format="{message}", level=0
    )
    yield records
    try:
        logger.remove(sink_id)
    except ValueError:  # setup_logging 已 logger.remove() 全清（sink 不存在属预期）
        pass
