"""integration 层：TurnRunner 消费 rerank 分信号 → `sources.rerank_score` 真库落列（P1-2）。

修复轮背景（code-reviewer P1-2）：单元层已覆盖对位/清空/畸形值，但缺真库断言
——本用例以脚本假图直驱真 TurnRunner 翻译 + 真 INSERT，钉住三面：

1. `rerank_scores` 信号按 batch index 对位写 `sources.rerank_score`（numeric(6,4)）；
2. 信号消费后清空——同轮第二批 sources（无新信号）全 null（不串分）；
3. **长度不齐 = 对位失配证据 → 整批全 null**（错位分值比无分更危险，不猜测）；
4. sources 事件 payload 零字段变更（api.md v1.53：rerank_score 仅库内不暴露）。

零 LLM / 零真源 / 真调度器（ThreadScheduler）+ 真测试库。
"""

import uuid
from typing import Any

import pytest

pytestmark = pytest.mark.requires_db

_ANSWER = "rerank 分落列实测答案[1]。"


def _source_card(ref_no: int) -> dict[str, Any]:
    return {
        "source_id": f"11111111-1111-4111-8111-{ref_no:012d}",  # 占位（TurnRunner 回写行 id）
        "ref_no": ref_no,
        "source_type": "web",
        "title": f"来源 {ref_no}",
        "url": f"https://stub.example/{ref_no}",
        "snippet": f"来源 {ref_no} 片段",
        "score": 0.9,
        "snapshot_available": False,
        "kb_doc_id": None,
    }


class _RerankSignalGraph:
    """脚本假图：rerank 信号 + 三批 sources（对位/无信号/长度不齐）+ write 段。"""

    def astream(
        self,
        payload: Any,
        config: Any = None,
        stream_mode: Any = None,
        subgraphs: bool = False,
    ) -> Any:
        from langchain_core.messages import AIMessageChunk

        async def gen():
            yield (("fast:stub",), "custom",
                   {"type": "stage", "stage_key": "rewrite", "status": "done"})
            # ① 对位：1 张卡 + 1 个分
            yield (("fast:stub",), "custom", {"type": "rerank_scores", "scores": [0.7]})
            yield (("fast:stub",), "custom",
                   {"type": "sources", "batch": [_source_card(1)], "total": 1})
            # ② 信号已消费：2 张卡无信号 → 全 null
            yield (("fast:stub",), "custom",
                   {"type": "sources", "batch": [_source_card(2), _source_card(3)], "total": 2})
            # ③ 长度不齐（2 分 vs 1 卡）→ 整批 null（不猜测对位）
            yield (("fast:stub",), "custom",
                   {"type": "rerank_scores", "scores": [0.5, 0.6]})
            yield (("fast:stub",), "custom",
                   {"type": "sources", "batch": [_source_card(4)], "total": 1})
            yield (("fast:stub",), "custom",
                   {"type": "stage", "stage_key": "write", "status": "running", "label": "综合中"})
            yield ((), "messages", (AIMessageChunk(content=_ANSWER),
                                    {"langgraph_node": "synthesis"}))
            yield (("fast:stub",), "custom",
                   {"type": "stage", "stage_key": "write", "status": "done"})
            yield ((), "updates", {
                "write": {
                    "answer_md": _ANSWER,
                    "rewritten_queries": ["rerank 分落列桩 query"],
                    "degraded": False,
                },
            })

        return gen()


def _spec_snapshot() -> Any:
    """Agent Spec 快照假体（followups 显式关闭——图外钩子零 LLM 依赖）。"""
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


async def _seed_thread_turn() -> Any:
    from app.core.config import common_settings
    from app.db.models import Thread, Turn
    from app.db.session import get_session_factory

    user_uuid = uuid.UUID(common_settings.default_user_id)
    thread_uuid, turn_uuid = uuid.uuid4(), uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(Thread(id=thread_uuid, user_id=user_uuid, title="rerank 落列实测"))
        await session.flush()
        session.add(
            Turn(
                id=turn_uuid,
                thread_id=thread_uuid,
                user_id=user_uuid,
                mode="fast",
                status="running",
                query="rerank 分怎么落库",
                chat_model_key="qwen",
                model_name="seed",
            )
        )
        await session.commit()
        row = await session.get(Turn, turn_uuid)
        assert row is not None
        return row


async def test_turn_runner_persists_rerank_scores_into_source_rows(
    migrated_db: Any, b2_runtime: Any
) -> None:
    """真库：对位分值落列、第二批（无信号）全 null、长度不齐整批 null、事件零泄漏。"""
    from sqlalchemy import select

    from app.agent.tools.registry import ToolRegistry
    from app.db.models import Source, TurnEvent
    from app.db.session import get_session_factory
    from app.services.turn_service import ThreadScheduler

    turn_row = await _seed_thread_turn()
    scheduler = ThreadScheduler(
        bus=b2_runtime.bus,
        session_factory=get_session_factory(),
        graph=_RerankSignalGraph(),
        spec_snapshot=_spec_snapshot(),
        mapping_snapshot=_mapping_snapshot(),
        tools_registry=ToolRegistry(),  # 裸 registry：假图零检索零触网
    )

    await scheduler._execute_turn(turn_row)

    factory = get_session_factory()
    async with factory() as session:
        rows = (await session.execute(
            select(Source)
            .where(Source.turn_id == turn_row.id)
            .order_by(Source.ref_no.asc())
        )).scalars().all()
        events = (await session.execute(
            select(TurnEvent)
            .where(TurnEvent.turn_id == turn_row.id)
            .order_by(TurnEvent.seq.asc())
        )).scalars().all()

    assert [row.ref_no for row in rows] == [1, 2, 3, 4]
    assert str(rows[0].rerank_score) == "0.7000"  # ① 对位落列（numeric(6,4)）
    assert rows[1].rerank_score is None  # ② 信号已消费清空
    assert rows[2].rerank_score is None
    assert rows[3].rerank_score is None  # ③ 长度不齐整批 null
    # ④ 事件 payload 零字段变更（rerank_score 仅库内不暴露）
    sources_payloads = [e.payload for e in events if e.event_type == "sources"]
    assert len(sources_payloads) == 3
    assert all(
        "rerank_score" not in item
        for payload in sources_payloads
        for item in payload["batch"]
    )
    done = next(e.payload for e in events if e.event_type == "done")
    assert done["source_count"] == 4
    assert done["finish"] == "completed"
