"""integration 层：B23/REQ-070 阶段思考链（聚合帧落库 + §2.5 回填 + SSE 到达）。

钉住的语义（冻结契约，逐条对应）：
- **落库子集**（api.md §7.1 v1.52 / data-model §1.4 v1.31）：thinking **delta 帧**不落
  turn_events；**聚合帧**（payload `{stage_key, content}`）落——每阶段段至多一行、
  轮终态收口时写入、占线程级单调 seq；
- **序列不变量**：聚合帧晚于同段全部 delta、早于轮终态 done；
- **§2.5 回填**（api.md §2.5 v1.52/v1.54）：`stages[].thinking` 自聚合行按
  (stage_key, 段序) 重建；无思考链阶段段省略键；`label` 缺则省略键（不写空串）；
- **SSE 重放**：聚合帧入 EventBus 内存缓冲——晚订阅客户端经重放恢复；
- **缺思考链轮零聚合行**（不渲染空区块的落库面）。

图=脚本假图（真库真 INSERT；stub_flow.FakeScriptedGraph 同款形态），LLM 零调用。
"""

import uuid
from typing import Any

import pytest

pytestmark = pytest.mark.requires_db

_ANSWER = "带引用的答案[1]。"

_SOURCE: dict[str, Any] = {
    "source_id": "11111111-1111-4111-8111-111111111111",  # 占位（TurnRunner 以行 id 回写）
    "ref_no": 1,
    "source_type": "web",
    "title": "B23 思考链来源",
    "url": "https://stub.example/b23",
    "snippet": "思考链聚合帧实测来源片段。",
    "score": 0.88,
    "snapshot_available": False,
    "kb_doc_id": None,
}


class _ThinkingGraph:
    """脚本假图：write 段内两条 reasoning delta（messages 流）→ 段 done → 终态。

    messages 帧 namespace 单段 + metadata.langgraph_node="synthesis"（fast 门控形态）。
    """

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        from langchain_core.messages import AIMessageChunk

        async def gen():
            yield (("fast:stub",), "custom",
                   {"type": "stage", "stage_key": "write", "status": "running", "label": "综合中"})
            yield ((), "messages", (
                AIMessageChunk(content="", additional_kwargs={"reasoning_content": "先比较"}),
                {"langgraph_node": "synthesis"},
            ))
            yield ((), "messages", (
                AIMessageChunk(content=_ANSWER, additional_kwargs={"reasoning_content": "再定位"}),
                {"langgraph_node": "synthesis"},
            ))
            yield (("fast:stub",), "custom",
                   {"type": "sources", "batch": [dict(_SOURCE)], "total": 1})
            yield (("fast:stub",), "custom",
                   {"type": "stage", "stage_key": "write", "status": "done"})
            yield ((), "updates", {"write": {"answer_md": _ANSWER}})

        return gen()


class _PlainGraph:
    """脚本假图：无 reasoning（thinking off / 模型不产思考的常态轮形态）。"""

    def astream(self, payload: Any, config: Any = None, stream_mode: Any = None,
                subgraphs: bool = False) -> Any:
        from langchain_core.messages import AIMessageChunk

        async def gen():
            yield (("fast:stub",), "custom",
                   {"type": "stage", "stage_key": "write", "status": "running"})
            yield ((), "messages", (
                AIMessageChunk(content=_ANSWER),
                {"langgraph_node": "synthesis"},
            ))
            yield (("fast:stub",), "custom",
                   {"type": "stage", "stage_key": "write", "status": "done"})
            yield ((), "updates", {"write": {"answer_md": _ANSWER}})

        return gen()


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


async def _seed_thread_turn() -> tuple[str, str]:
    from app.core.config import common_settings
    from app.db.models import Thread, Turn
    from app.db.session import get_session_factory

    user_uuid = uuid.UUID(common_settings.default_user_id)
    thread_uuid, turn_uuid = uuid.uuid4(), uuid.uuid4()
    async with get_session_factory()() as session:
        session.add(Thread(id=thread_uuid, user_id=user_uuid, title="B23 思考链实测"))
        await session.flush()
        session.add(
            Turn(
                id=turn_uuid,
                thread_id=thread_uuid,
                user_id=user_uuid,
                mode="fast",
                status="running",
                query="B23 阶段思考链实测",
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

    async with get_session_factory()() as session:
        row = (await session.execute(
            select(Turn).where(Turn.id == uuid.UUID(turn_id))
        )).scalars().first()
        assert row is not None
        return row


async def _fetch_events(turn_id: str) -> list[Any]:
    from sqlalchemy import select

    from app.db.models import TurnEvent
    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        return list((await session.execute(
            select(TurnEvent)
            .where(TurnEvent.turn_id == uuid.UUID(turn_id))
            .order_by(TurnEvent.seq.asc())
        )).scalars().all())


async def _drain_replay(bus: Any, turn_id: str) -> list[Any]:
    """订阅通道重放全部已缓冲事件（晚订阅/断线重连恢复路径）。"""
    import asyncio

    gen = bus.subscribe(turn_id)
    events: list[Any] = []
    while True:
        try:
            events.append(await asyncio.wait_for(gen.__anext__(), timeout=0.2))
        except (StopAsyncIteration, TimeoutError):
            break
    await gen.aclose()
    return events


def _scheduler(b2_runtime: Any, graph: Any) -> Any:
    from app.agent.tools.registry import ToolRegistry
    from app.db.session import get_session_factory
    from app.services.turn_service import ThreadScheduler

    return ThreadScheduler(
        bus=b2_runtime.bus,
        session_factory=get_session_factory(),
        graph=graph,
        spec_snapshot=_spec_snapshot(),
        mapping_snapshot=_mapping_snapshot(),
        tools_registry=ToolRegistry(),  # 裸 registry：假图零检索零触网
    )


async def test_thinking_aggregate_persisted_projected_and_replayed(
    migrated_db, b2_runtime
) -> None:
    """write 段两条 reasoning delta → 轮终态聚合帧落库（delta 帧不落）+ §2.5 回填 +
    SSE 重放到达；聚合帧 seq 晚于 delta、早于 done。"""
    from app.services.turn_service import get_turn_detail

    _, turn_id = await _seed_thread_turn()
    scheduler = _scheduler(b2_runtime, _ThinkingGraph())

    await scheduler._execute_turn(await _fetch_turn(turn_id))

    events = await _fetch_events(turn_id)
    thinking_rows = [e for e in events if e.event_type == "thinking"]
    assert len(thinking_rows) == 1, "每阶段段至多一条聚合行"
    assert thinking_rows[0].payload == {"stage_key": "write", "content": "先比较再定位"}
    # delta 帧不落库：库内无一行带 delta 键
    assert all("delta" not in (e.payload or {}) for e in thinking_rows)
    done_rows = [e for e in events if e.event_type == "done"]
    assert thinking_rows[0].seq < done_rows[0].seq  # 聚合帧恒早于 done
    stage_rows = [e for e in events if e.event_type == "stage"]
    write_running = next(
        e for e in stage_rows
        if e.payload.get("stage_key") == "write" and e.payload.get("status") == "running"
    )
    assert thinking_rows[0].seq > write_running.seq  # 晚于同段起点（delta 窗内）

    # SSE 重放（晚订阅）：delta 帧 + 聚合帧均可得，聚合帧恒在 done 之前
    replay = await _drain_replay(b2_runtime.bus, turn_id)
    replayed = [(e.event_type, e.data) for e in replay]
    thinking_replay = [
        data for evt, data in replayed if evt == "thinking" and "content" in data
    ]
    assert thinking_replay == [{"stage_key": "write", "content": "先比较再定位"}]
    replay_types = [evt for evt, _ in replayed]
    assert replay_types.index("thinking") < replay_types.index("done")

    # §2.5 回填：stages[].thinking 全文；label 缺则省略键（v1.52 钉正面）
    from app.core.config import common_settings
    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        detail = await get_turn_detail(
            session, turn_id, user_id=common_settings.default_user_id
        )
    payload = detail.model_dump(mode="json")
    write_stage = next(s for s in payload["stages"] if s["stage_key"] == "write")
    assert write_stage["thinking"] == "先比较再定位"
    assert write_stage.get("label") == "综合中"  # running 帧携带 → 保留


async def test_plain_round_has_zero_thinking_rows_and_no_projection(
    migrated_db, b2_runtime
) -> None:
    """无 reasoning 的轮：零聚合行（不渲染空区块的落库面）；§2.5 无 thinking 键。"""
    from app.services.turn_service import get_turn_detail

    _, turn_id = await _seed_thread_turn()
    scheduler = _scheduler(b2_runtime, _PlainGraph())

    await scheduler._execute_turn(await _fetch_turn(turn_id))

    events = await _fetch_events(turn_id)
    assert all(e.event_type != "thinking" for e in events)
    replay = await _drain_replay(b2_runtime.bus, turn_id)
    assert all(e.event_type != "thinking" for e in replay)

    from app.core.config import common_settings
    from app.db.session import get_session_factory

    async with get_session_factory()() as session:
        detail = await get_turn_detail(
            session, turn_id, user_id=common_settings.default_user_id
        )
    payload = detail.model_dump(mode="json")
    for stage in payload["stages"]:
        assert "thinking" not in stage
