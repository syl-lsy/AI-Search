"""integration 层：KB 供给硬底线 + rerank 分落库（REQ-071 / A57 批 2 B 段，真库）。

形态：**真 fast 拓扑**（build_fast_graph——路由/条件边/纠错回边真实现）+ LLM/检索
节点桩（rewrite/web_search/kb_search/merge_dedupe/synthesis 打桩）+ **真 fuse_rerank**
（rerank 网关经 monkeypatch 注入假体，零网络）→ 真 TurnRunner 翻译/落库路径。

断言面（契约锚点只读）：
- data-model.md §1.5 v1.32：`sources.rerank_score numeric(6,4)` web/KB 行均写；
  rerank 未跑/失败/单条无分=null；KB 行 `score` 仍为 RRF 序数分（不被 rerank 分覆盖）；
- api.md v1.53：sources 事件与 §2.5 `sources[]` 零字段变更——`rerank_score` 仅库内
  落盘（turn_events sources payload 无该键）；flag 档诊断码 `kb_low_relevance`
  `{code, stage:"search", count}` 经 done.diagnostics 载体（不置 degraded）；
- plan §3.2：drop 档剔除卡不进 sources；rerank 失败不过滤（GWT#5）；kb_only 全 drop
  沿既有 kb_only_fallback_web 纠错回边补 web（不新造终止态、不走 500101）。
"""

import uuid
from typing import Any

import pytest

pytestmark = pytest.mark.requires_db

_SPEC_DATA_ID = "ai_search.agent.spec.json"
_MAPPING_DATA_ID = "ai_search.model.mapping.json"
_MCP_DATA_ID = "ai_search.agent.mcp.json"

_ANSWER = "供给底线实测答案[1]。"


def _web_card(url: str = "https://web.example/a", *, score: float = 0.8) -> dict[str, Any]:
    return {
        "url": url,
        "title": f"网络来源 {url}",
        "snippet": "网络来源片段。",
        "score": score,
        "origin": "tavily",
    }


def _kb_card(chunk_id: str, *, score: float = 0.02) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "kb_doc_id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"doc-{chunk_id}")),
        "title": f"知识库章节 {chunk_id}",
        "content": f"知识库正文 {chunk_id}",
        "snippet": f"知识库片段 {chunk_id}",
        "score": score,
        "origin": "kb",
        "heading_path": ["知识库文档", f"知识库章节 {chunk_id}"],
    }


class _Recorder:
    def __init__(self, *, kb_route: str | None = None, kb_cards: list[dict[str, Any]] | None = None) -> None:
        self.rewrite_calls = 0
        self.merge_calls = 0
        self.kb_route = kb_route
        self.kb_cards = kb_cards or []
        self.fused_by_call: list[list[dict[str, Any]]] = []


def _build_graph(recorder: _Recorder, *, fused_first: list[dict[str, Any]], fused_second: list[dict[str, Any]] | None = None):
    """真 fast 拓扑 + LLM/检索/融合桩；fuse_rerank 保留真实现（本批被测面）。"""
    from app.agent.graphs import fast as fast_module

    recorder.fused_by_call = [list(fused_first), list(fused_second or [])]

    async def _stub_rewrite(state: Any, config: Any = None) -> dict[str, Any]:
        recorder.rewrite_calls += 1
        from app.agent.graphs.signals import emit_stage

        emit_stage("rewrite", "done", extra={"strategy": "web"})
        update: dict[str, Any] = {
            "rewritten_queries": ["供给底线测试 query"],
            "query_type": "factoid",
            "search_strategy": "web",
        }
        if "correction_round" in state:
            update["correction_round"] = state.get("correction_round")
        if recorder.kb_route is not None and recorder.rewrite_calls == 1:
            update["kb_route"] = recorder.kb_route
        elif recorder.rewrite_calls > 1:
            # 纠错第二趟强制 hybrid（真 rewrite 同口径；本桩只需路由面）
            update["kb_route"] = "hybrid"
        return update

    async def _stub_web(state: Any, config: Any = None) -> dict[str, Any]:
        return {"candidates": []}

    async def _stub_kb(state: Any, config: Any = None) -> dict[str, Any]:
        return {"candidates": []}

    async def _stub_merge(state: Any, config: Any = None) -> dict[str, Any]:
        index = min(recorder.merge_calls, len(recorder.fused_by_call) - 1)
        recorder.merge_calls += 1
        return {"fused": list(recorder.fused_by_call[index]), "images_raw": []}

    async def _stub_synthesis(state: Any, config: Any = None) -> dict[str, Any]:
        from langchain_core.messages import AIMessage

        from app.agent.graphs.signals import emit_stage

        emit_stage("write", "done")
        return {"answer_md": _ANSWER, "messages": [AIMessage(content=_ANSWER)]}

    original = {
        name: getattr(fast_module, name)
        for name in (
            "rewrite",
            "web_search",
            "kb_search",
            "merge_dedupe",
            "synthesis",
        )
    }
    fast_module.rewrite = _stub_rewrite
    fast_module.web_search = _stub_web
    fast_module.kb_search = _stub_kb
    fast_module.merge_dedupe = _stub_merge
    fast_module.synthesis = _stub_synthesis
    try:
        graph = fast_module.build_fast_graph()
    finally:
        for name, fn in original.items():
            setattr(fast_module, name, fn)
    return graph


def _spec(*, supply_floor: dict[str, Any] | None, kb_route_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    import copy

    from app.config_center.defaults import BUILTIN_DEFAULTS

    spec = copy.deepcopy(BUILTIN_DEFAULTS[_SPEC_DATA_ID])
    spec["hitl"]["enabled"] = False
    spec["kb"]["es_enabled"] = True
    spec["kb"]["embedding_enabled"] = False
    if supply_floor is not None:
        spec["kb"]["supply_floor"] = supply_floor
    if kb_route_cfg is not None:
        spec["kb"]["route"].update(kb_route_cfg)
    spec["followups"] = {
        "enabled": False,
        "count": 5,
        "generate_timeout_ms": 8000,
        "sse_hold_window_ms": 10000,
    }
    return spec


def _scheduler(monkeypatch: pytest.MonkeyPatch, *, graph: Any, spec: dict[str, Any]):
    from app.agent.tools.registry import ToolRegistry
    from app.config_center.defaults import BUILTIN_DEFAULTS
    from app.db.session import get_session_factory
    from app.services.event_bus import EventBus
    from app.services.turn_service import ThreadScheduler

    scheduler = ThreadScheduler(
        bus=EventBus(),
        session_factory=get_session_factory(),
        graph=graph,
        tools_registry=ToolRegistry(),
    )
    monkeypatch.setattr(scheduler, "_capture_spec_payload", lambda: spec)
    monkeypatch.setattr(
        scheduler, "_capture_mapping_payload", lambda: BUILTIN_DEFAULTS[_MAPPING_DATA_ID]
    )
    monkeypatch.setattr(
        scheduler, "_capture_mcp_payload", lambda: BUILTIN_DEFAULTS[_MCP_DATA_ID]
    )
    return scheduler


def _mock_rerank(monkeypatch: pytest.MonkeyPatch, scores: list[float]) -> list[list[str]]:
    from app.agent.nodes import fuse_rerank as fuse_module

    seen: list[list[str]] = []

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        seen.append(list(documents))
        return list(scores)

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)
    return seen


def _mock_rerank_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agent.nodes import fuse_rerank as fuse_module

    async def _fake(query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float]:
        raise RuntimeError("rerank 网关不可用")

    monkeypatch.setattr(fuse_module, "rerank_via_gateway", _fake)


async def _seed_thread_turn() -> Any:
    from app.core.config import common_settings
    from app.db.models import Thread, Turn
    from app.db.session import get_session_factory

    user_uuid = uuid.UUID(common_settings.default_user_id)
    thread_uuid, turn_uuid = uuid.uuid4(), uuid.uuid4()
    factory = get_session_factory()
    async with factory() as session:
        session.add(Thread(id=thread_uuid, user_id=user_uuid, title="供给底线实测"))
        await session.flush()
        session.add(
            Turn(
                id=turn_uuid,
                thread_id=thread_uuid,
                user_id=user_uuid,
                mode="fast",
                status="running",
                query="KB 供给底线怎么生效",
                chat_model_key="qwen",
                model_name="seed",
            )
        )
        await session.commit()
        row = await session.get(Turn, turn_uuid)
        assert row is not None
        return row


async def _run(scheduler: Any, turn_row: Any) -> dict[str, Any]:
    from sqlalchemy import select

    from app.db.models import Source, Turn, TurnEvent
    from app.db.session import get_session_factory

    await scheduler._execute_turn(turn_row)
    factory = get_session_factory()
    async with factory() as session:
        turn = (await session.execute(
            select(Turn).where(Turn.id == turn_row.id)
        )).scalars().first()
        sources = (await session.execute(
            select(Source).where(Source.turn_id == turn_row.id).order_by(Source.ref_no.asc())
        )).scalars().all()
        events = (await session.execute(
            select(TurnEvent).where(TurnEvent.turn_id == turn_row.id).order_by(TurnEvent.seq.asc())
        )).scalars().all()
        assert turn is not None
        turn_view = {"status": turn.status, "answer_md": turn.answer_md}
    return {"turn": turn_view, "sources": sources, "events": events}


def _done(events: list[Any]) -> dict[str, Any]:
    return next(e.payload for e in events if e.event_type == "done")


# ---- rerank_score 落库无条件（PRD A57 GWT#6：不受 supply_floor.enabled 门控）----


async def test_disabled_supply_floor_still_persists_rerank_scores(
    migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """enabled=false（缺省灰度）→ 供给面零变化（三卡全留、零诊断），但 rerank 分
    仍无条件写 web/KB 两行（GWT#6）。"""
    recorder = _Recorder()
    fused = [_web_card(), _kb_card("kb-low"), _kb_card("kb-high", score=0.03)]
    graph = _build_graph(recorder, fused_first=fused)
    _mock_rerank(monkeypatch, [0.2, 0.1, 0.9])
    spec = _spec(supply_floor={"enabled": False, "min_rerank_score": 0.9, "action": "drop"})
    scheduler = _scheduler(monkeypatch, graph=graph, spec=spec)
    turn_row = await _seed_thread_turn()

    result = await _run(scheduler, turn_row)
    assert result["turn"]["status"] == "completed"
    rows = result["sources"]
    assert len(rows) == 3  # 底线关闭：零剔除
    assert [r.source_type for r in rows] == ["kb", "web", "kb"]
    assert [str(r.rerank_score) for r in rows] == ["0.9000", "0.2000", "0.1000"]
    done = _done(result["events"])
    assert done["degraded"] is False
    assert "diagnostics" not in done  # 门槛关闭零诊断


# ---- drop 档：剔除卡不进 sources；rerank 分 web/KB 双行落库 ----


async def test_drop_removes_low_kb_card_and_persists_rerank_scores(
    migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """drop 档端到端：kb_low 被剔除（不进 sources 行/事件批次）；KB 与 web 行均写
    rerank_score；KB 行 score 仍为 RRF 序数分；事件 payload 无 rerank_score 键。"""
    recorder = _Recorder()
    fused = [_web_card(), _kb_card("kb-low"), _kb_card("kb-high", score=0.03)]
    graph = _build_graph(recorder, fused_first=fused)
    _mock_rerank(monkeypatch, [0.2, 0.1, 0.9])  # kb-high 0.9 / web 0.2 / kb-low 0.1
    spec = _spec(supply_floor={"enabled": True, "min_rerank_score": 0.5, "action": "drop"})
    scheduler = _scheduler(monkeypatch, graph=graph, spec=spec)
    turn_row = await _seed_thread_turn()

    result = await _run(scheduler, turn_row)
    assert result["turn"]["status"] == "completed"
    rows = result["sources"]
    assert [r.ref_no for r in rows] == [1, 2]
    kb_row, web_row = rows
    assert kb_row.source_type == "kb" and kb_row.kb_chunk_ids == ["kb-high"]
    assert str(kb_row.rerank_score) == "0.9000"
    assert str(kb_row.score) == "0.0300"  # KB 行 score 不随 rerank 分改写（RRF 序数分）
    assert web_row.source_type == "web"
    assert str(web_row.rerank_score) == "0.2000"  # web 低于阈值也不受控
    assert str(web_row.score) == "0.8000"
    assert "kb-low" not in [cid for r in rows for cid in (r.kb_chunk_ids or [])]
    # sources 事件 payload 零字段变更（内部传输键剥离）
    payload = next(e.payload for e in result["events"] if e.event_type == "sources")
    assert all("rerank_score" not in item for item in payload["batch"])
    assert [item["source_type"] for item in payload["batch"]] == ["kb", "web"]
    done = _done(result["events"])
    assert done["source_count"] == 2
    assert "diagnostics" not in done  # drop 档无诊断码


# ---- flag 档：不剔除 + done.diagnostics 读回 ----


async def test_flag_keeps_cards_and_emits_diagnostic(
    migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """flag 档端到端：低分 KB 卡保留（3 行落库）、rerank 分照写；done.diagnostics
    `{code:"kb_low_relevance", stage:"search", count:1}`；不置 degraded；REST
    errors[] 重建面同形。"""
    from app.services.turn_diagnostics import rebuild_errors

    recorder = _Recorder()
    fused = [_web_card(), _kb_card("kb-low"), _kb_card("kb-high", score=0.03)]
    graph = _build_graph(recorder, fused_first=fused)
    _mock_rerank(monkeypatch, [0.2, 0.1, 0.9])
    spec = _spec(supply_floor={"enabled": True, "min_rerank_score": 0.5, "action": "flag"})
    scheduler = _scheduler(monkeypatch, graph=graph, spec=spec)
    turn_row = await _seed_thread_turn()

    result = await _run(scheduler, turn_row)
    assert result["turn"]["status"] == "completed"
    rows = result["sources"]
    assert [r.source_type for r in rows] == ["kb", "web", "kb"]  # rerank 序：kb-high/web/kb-low
    assert [str(r.rerank_score) for r in rows] == ["0.9000", "0.2000", "0.1000"]
    done = _done(result["events"])
    expected = [{"code": "kb_low_relevance", "stage": "search", "count": 1}]
    assert done["diagnostics"] == expected
    assert done["degraded"] is False  # 诊断不置 degraded
    assert rebuild_errors(done["diagnostics"]) == expected  # §2.5 REST 投影同形


# ---- rerank 失败（GWT#5）：KB 卡照常供给 + 分 null ----


async def test_rerank_failure_keeps_kb_cards_with_null_scores(
    migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """rerank 失败 → 不过滤（KB 卡照常供给）；行 rerank_score=null、score 原值；
    done.diagnostics 仅 rerank_fallback（无 kb_low_relevance）。"""
    recorder = _Recorder()
    fused = [_web_card(), _kb_card("kb-low")]
    graph = _build_graph(recorder, fused_first=fused)
    _mock_rerank_failure(monkeypatch)
    spec = _spec(supply_floor={"enabled": True, "min_rerank_score": 0.5, "action": "drop"})
    scheduler = _scheduler(monkeypatch, graph=graph, spec=spec)
    turn_row = await _seed_thread_turn()

    result = await _run(scheduler, turn_row)
    assert result["turn"]["status"] == "completed"
    rows = result["sources"]
    assert len(rows) == 2  # 零过滤（兜底按 score 排序：web 0.8 → kb 0.02）
    assert [r.source_type for r in rows] == ["web", "kb"]
    assert all(r.rerank_score is None for r in rows)  # 无分=null（不伪造）
    assert str(rows[1].score) == "0.0200"
    done = _done(result["events"])
    assert done["degraded"] is False
    assert done["diagnostics"] == [
        {"code": "rerank_fallback", "stage": "search", "count": 1}
    ]


# ---- kb_only 全 drop：既有 kb_only_fallback_web 纠错回边补 web ----


async def test_kb_only_all_dropped_corrects_to_web(
    migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """kb_only + 唯一 KB 卡被 drop → 纠错回边（第二趟 hybrid）补 web 供给；
    轮 completed（零 500101）；留痕 kb_only_fallback_web；最终 sources 为 web 行。"""
    recorder = _Recorder(kb_route="kb_only")
    graph = _build_graph(
        recorder,
        fused_first=[_kb_card("kb-low", score=0.02)],
        fused_second=[_web_card()],
    )
    _mock_rerank(monkeypatch, [0.1])
    spec = _spec(
        supply_floor={"enabled": True, "min_rerank_score": 0.5, "action": "drop"},
        kb_route_cfg={
            "default": "hybrid",
            "correction_enabled": True,
            "min_kb_sources": 1,
            "min_top1_score": 0.012,
        },
    )
    scheduler = _scheduler(monkeypatch, graph=graph, spec=spec)
    turn_row = await _seed_thread_turn()

    result = await _run(scheduler, turn_row)
    assert result["turn"]["status"] == "completed"
    assert recorder.rewrite_calls == 2  # 纠错第二趟（回边）
    rows = result["sources"]
    assert len(rows) == 1 and rows[0].source_type == "web"  # KB 全灭 → 纠错补 web
    error_events = [e for e in result["events"] if e.event_type == "error"]
    assert not error_events  # 不走 500101
    done = _done(result["events"])
    assert done["degraded"] is False
    assert done["diagnostics"] == [
        {"code": "kb_only_fallback_web", "stage": "search", "count": 1}
    ]
