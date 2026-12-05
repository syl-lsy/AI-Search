"""integration 层：HITL 手动重选 override 轮端到端（真库 requires_db，真 fast 拓扑）。

契约锚点（api.md v1.46；SQL 一律参数绑定——%s 占位符 + params 元组，execute 单行
字符串零拼接）：

- 透传链四环：请求 kwargs（枚举校验环归 unit DTO 面）→ 进程内捕获（on_conflict
  同款零 DDL）→ initial_state 新键落位（为空时键不存在 G3）→ 门入口跳过
  （enforce armed 态零 kb_gate 执行）；
- override 轮端到端：零 approval_requested 帧零 awaiting 零 turn_approvals 行 +
  按范围执行（kb_only 仅 kb Send / web_only 仅 web Send / both 双跑）+ 留痕在场；
- 留痕双面断言（manual_reselect）：turn_events（stage 帧 payload.extra.hitl）与
  GET §2.5 stages[].extra（经 turns.timing.stages 重建——TurnRunner 补写机制同
  _merge_gate_hitl_extra R2 先例）都在场；
- G3 控制：override 缺席 + enforce armed → 现状门链路照常（awaiting +
  approval_requested + 审批行）——既有链回归零破坏的活体控制组；initial_state 无
  override 键（键不存在）。

图形态：真 fast 拓扑（build_fast_graph，search_fanout/kb_route 路由器为真实现）+
LLM 节点桩（rewrite/synthesis/web_search/kb_search/merge_dedupe/fuse_rerank 打桩，
stub rewrite 调真 emit_override_trace——留痕经真 TurnRunner 翻译/落库/聚合路径）。
"""

import asyncio
import copy
import uuid
from typing import Any

import psycopg2
import pytest

from app.agent.graphs import deep as deep_module
from app.agent.graphs import fast as fast_module
from app.agent.graphs.deep import build_deep_graph
from app.agent.graphs.fast import build_fast_graph
from app.agent.graphs.signals import emit_stage
from app.agent.nodes.deep_research import resolve_tool_scope
from app.config_center.defaults import BUILTIN_DEFAULTS
from app.core.config import common_settings
from app.db.session import get_session_factory
from app.services.event_bus import EventBus
from app.services.turn_service import ThreadScheduler, get_turn_detail

pytestmark = pytest.mark.requires_db

_USER_ID = common_settings.default_user_id
_SPEC_DATA_ID = "ai_search.agent.spec.json"
_MAPPING_DATA_ID = "ai_search.model.mapping.json"
_MCP_DATA_ID = "ai_search.agent.mcp.json"


class _Recorder:
    def __init__(self) -> None:
        self.web_calls = 0
        self.kb_calls = 0
        self.state_seen: list[dict[str, Any]] = []


def _build_patched_graph(recorder: _Recorder, queries: list[str]):
    """真 fast 拓扑 + LLM 节点桩；stub rewrite 记录 state 透传键并调真留痕发射。"""

    async def _stub_rewrite(state: Any, config: Any = None) -> dict[str, Any]:
        recorder.state_seen.append(
            {
                "hitl_scope_override": state.get("hitl_scope_override"),
                "hitl_scope_override_present": "hitl_scope_override" in state,
                "hitl_reselect_of": state.get("hitl_reselect_of"),
                "approval_choice": state.get("approval_choice"),
            }
        )
        emit_stage("rewrite", "done", extra={"strategy": "web"})
        from app.agent.nodes.hitl_override import emit_override_trace

        emit_override_trace(state, "rewrite")
        return {
            "rewritten_queries": list(queries),
            "query_type": "factoid",
            "search_strategy": "web",
        }

    async def _stub_web(state: Any, config: Any = None) -> dict[str, Any]:
        recorder.web_calls += 1
        return {"candidates": [], "errors": []}

    async def _stub_kb(state: Any, config: Any = None) -> dict[str, Any]:
        recorder.kb_calls += 1
        return {"candidates": [], "errors": []}

    async def _stub_merge(state: Any, config: Any = None) -> dict[str, Any]:
        return {"fused": [], "images_raw": []}

    async def _stub_fuse(state: Any, config: Any = None) -> dict[str, Any]:
        return {"fused": list(state.get("fused") or [])}

    async def _stub_synthesis(state: Any, config: Any = None) -> dict[str, Any]:
        return {"answer_md": "# override 答案"}

    original = {
        name: getattr(fast_module, name)
        for name in ("rewrite", "web_search", "kb_search", "merge_dedupe", "fuse_rerank", "synthesis")
    }
    fast_module.rewrite = _stub_rewrite
    fast_module.web_search = _stub_web
    fast_module.kb_search = _stub_kb
    fast_module.merge_dedupe = _stub_merge
    fast_module.fuse_rerank = _stub_fuse
    fast_module.synthesis = _stub_synthesis
    try:
        graph = build_fast_graph()
    finally:
        for name, fn in original.items():
            setattr(fast_module, name, fn)
    return graph


def _make_scheduler(
    monkeypatch: pytest.MonkeyPatch,
    recorder: _Recorder,
    *,
    queries: list[str],
    hitl_enabled: bool,
    shadow: bool = False,
) -> ThreadScheduler:
    graph = _build_patched_graph(recorder, queries)
    scheduler = ThreadScheduler(
        bus=EventBus(), session_factory=get_session_factory(), graph=graph
    )
    spec = copy.deepcopy(BUILTIN_DEFAULTS[_SPEC_DATA_ID])
    spec["hitl"]["enabled"] = hitl_enabled
    spec["hitl"]["shadow"] = shadow
    spec["hitl"]["deep_enabled"] = False
    spec["kb"]["es_enabled"] = True
    spec["kb"]["embedding_enabled"] = True
    monkeypatch.setattr(scheduler, "_capture_spec_payload", lambda: spec)
    monkeypatch.setattr(scheduler, "_capture_mapping_payload", lambda: BUILTIN_DEFAULTS[_MAPPING_DATA_ID])
    monkeypatch.setattr(scheduler, "_capture_mcp_payload", lambda: BUILTIN_DEFAULTS[_MCP_DATA_ID])
    return scheduler


def _connect(info: Any):
    return psycopg2.connect(
        host=info.host,
        port=int(info.port),
        user=info.user,
        password=info.password,
        dbname=info.name,
        connect_timeout=5,
    )


def _seed(info: Any, thread_id: uuid.UUID, turn_id: uuid.UUID) -> None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute("INSERT INTO threads (id, user_id, title, mode_summary, turn_count) VALUES (%s, %s, %s, %s, 1)", (str(thread_id), _USER_ID, "override 重选测试线程", "fast"))
            cursor.execute("INSERT INTO turns (id, thread_id, user_id, mode, status, query, rewritten_queries, chat_model_key, model_name, timing, usage, query_lang) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb, %s)", (str(turn_id), str(thread_id), _USER_ID, "fast", "pending", "知识库里有 RRF 融合的资料吗？", '["知识库 RRF 融合"]', "qwen", "chat-standard", "{}", "{}", "zh"))
        conn.commit()
    finally:
        conn.close()


def _turn_row(info: Any, turn_id: uuid.UUID) -> dict[str, Any] | None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT status, answer_md, cancel_reason FROM turns WHERE id = %s", (str(turn_id),))
            row = cursor.fetchone()
            if row is None:
                return None
            return dict(zip(("status", "answer_md", "cancel_reason"), row))
    finally:
        conn.close()


def _events(info: Any, turn_id: uuid.UUID) -> list[tuple[str, dict[str, Any]]]:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT event_type, payload FROM turn_events WHERE turn_id = %s ORDER BY seq ASC", (str(turn_id),))
            return [(r[0], r[1]) for r in cursor.fetchall()]
    finally:
        conn.close()


def _approval_rows(info: Any, turn_id: uuid.UUID) -> int:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM turn_approvals WHERE turn_id = %s", (str(turn_id),))
            return int(cursor.fetchone()[0])
    finally:
        conn.close()


def _hitl_frames(events: list[tuple[str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """stage 事件 payload.extra.hitl 提取（turn_events 面）。"""
    frames: list[dict[str, Any]] = []
    for event_type, payload in events:
        if event_type != "stage":
            continue
        extra = payload.get("extra") if isinstance(payload, dict) else None
        if isinstance(extra, dict) and isinstance(extra.get("hitl"), dict):
            frames.append(extra["hitl"])
    return frames


def _detail_hitl(detail: Any) -> list[dict[str, Any]]:
    """§2.5 stages[].extra.hitl 提取（timing.stages 重建面）。"""
    frames: list[dict[str, Any]] = []
    for stage in detail.stages or []:
        extra = stage.extra if isinstance(stage.extra, dict) else None
        if isinstance(extra, dict) and isinstance(extra.get("hitl"), dict):
            frames.append(extra["hitl"])
    return frames


async def _detail(info: Any, turn_id: uuid.UUID):
    """GET §2.5 轮次终态详情（get_turn_detail——stages[].extra 重建面准源）。"""
    async with get_session_factory()() as session:
        return await get_turn_detail(session, str(turn_id), user_id=_USER_ID)


async def _submit_and_run(
    scheduler: ThreadScheduler,
    info: Any,
    thread_id: uuid.UUID,
    turn_id: uuid.UUID,
    *,
    scope: str | None,
    reselect_of: str | None = None,
) -> None:
    """捕获环（resolve_conflict_on_submit 进程内捕获）→ 执行环（_execute_turn 注入）。"""
    async with get_session_factory()() as session:
        from app.db.models import Turn

        row = await session.get(Turn, turn_id)
        assert row is not None
        await scheduler.resolve_conflict_on_submit(
            session,
            thread_id=str(thread_id),
            turn_id=str(turn_id),
            on_conflict="reject",
            hitl_scope_override=scope,
            hitl_reselect_of=reselect_of,
        )
        # 请求级 get_db 在 teardown commit；裸 session 工厂须显式提交（running 态
        # 落库——否则 awaiting/终态条件 UPDATE 以 pending 为基失败）
        await session.commit()
    async with get_session_factory()() as session:
        from app.db.models import Turn

        row = await session.get(Turn, turn_id)
        assert row is not None
        await scheduler._execute_turn(row)
    for _ in range(100):
        row = _turn_row(info, turn_id)
        if row is not None and row["status"] in ("completed", "failed", "canceled"):
            return
        await asyncio.sleep(0.05)


async def test_override_kb_only_end_to_end(migrated_db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """kb_only override（enforce armed 态）：捕获→注入→门跳过→仅 kb Send→留痕双面
    （turn_events + §2.5 stages[].extra 都在场）；零审批面。"""
    info = migrated_db
    thread_id = uuid.uuid4()
    turn_id = uuid.uuid4()
    src_turn = str(uuid.uuid4())  # 纯回带零存在性校验——不播种源轮
    _seed(info, thread_id, turn_id)
    recorder = _Recorder()
    scheduler = _make_scheduler(monkeypatch, recorder, queries=["知识库 RRF 融合"], hitl_enabled=True, shadow=False)
    await _submit_and_run(scheduler, info, thread_id, turn_id, scope="kb_only", reselect_of=src_turn)

    row = _turn_row(info, turn_id)
    assert row is not None and row["status"] == "completed"
    # 按范围执行：kb_only 仅 kb Send（门跳过——enforce armed 态本会弹窗）
    assert recorder.kb_calls == 1 and recorder.web_calls == 0
    # 零审批面：零 awaiting（终态直达 completed）+ 零 approval_requested + 零审批行
    assert _approval_rows(info, turn_id) == 0
    events = _events(info, turn_id)
    assert not [t for t, _ in events if t == "approval_requested"]
    # 透传链：initial_state 新键落位 + 零 approval_choice（绝不写审批通道）
    assert recorder.state_seen and recorder.state_seen[0]["hitl_scope_override"] == "kb_only"
    assert recorder.state_seen[0]["hitl_scope_override_present"] is True
    assert recorder.state_seen[0]["hitl_reselect_of"] == src_turn
    assert not recorder.state_seen[0]["approval_choice"]  # falsy=无裁决（批次 2a 重置面空串）
    # 留痕双面①：turn_events stage 帧 payload.extra.hitl
    expected = {"gate": "override", "scope": "kb_only", "origin": "manual_reselect", "reselect_of": src_turn}
    assert expected in _hitl_frames(events)
    # 留痕双面②：§2.5 stages[].extra（timing.stages 重建面——TurnRunner 补写）
    detail = await _detail(info, turn_id)
    assert expected in _detail_hitl(detail)


async def test_override_web_only_with_hitl_disabled(migrated_db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """enabled=false × override（矩阵格）：仍按 override 直跑（生效不依赖灰度键）
    ——web_only 仅 web Send；留痕 gate=override；reselect_of 键可省（请求未携带）。"""
    info = migrated_db
    thread_id = uuid.uuid4()
    turn_id = uuid.uuid4()
    _seed(info, thread_id, turn_id)
    recorder = _Recorder()
    scheduler = _make_scheduler(monkeypatch, recorder, queries=["q1"], hitl_enabled=False)
    await _submit_and_run(scheduler, info, thread_id, turn_id, scope="web_only")

    row = _turn_row(info, turn_id)
    assert row is not None and row["status"] == "completed"
    assert recorder.web_calls == 1 and recorder.kb_calls == 0
    assert _approval_rows(info, turn_id) == 0
    frames = _hitl_frames(_events(info, turn_id))
    assert frames and frames[0]["gate"] == "override"
    assert frames[0]["scope"] == "web_only"
    assert "reselect_of" not in frames[0]


async def test_override_both_with_shadow_spec(migrated_db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """shadow 态 × override（矩阵格）：shadow 被跳过（不借 shadow 观测行为）——
    both 双跑现状扇出；零门检索零审计行。"""
    info = migrated_db
    thread_id = uuid.uuid4()
    turn_id = uuid.uuid4()
    _seed(info, thread_id, turn_id)
    recorder = _Recorder()
    scheduler = _make_scheduler(monkeypatch, recorder, queries=["q1"], hitl_enabled=True, shadow=True)
    await _submit_and_run(scheduler, info, thread_id, turn_id, scope="both")

    row = _turn_row(info, turn_id)
    assert row is not None and row["status"] == "completed"
    assert recorder.web_calls == 1 and recorder.kb_calls == 1
    assert _approval_rows(info, turn_id) == 0  # shadow 观测行也不落（门整个没跑）
    detail = await _detail(info, turn_id)
    frames = _detail_hitl(detail)
    assert frames and frames[0]["scope"] == "both"


async def test_absent_g3_gate_chain_unchanged(migrated_db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """G3 控制（override 缺席 + enforce armed）：现状门链路照常——awaiting 挂起 +
    approval_requested + 审批行落库；initial_state 无 override 键（键不存在）。"""

    class _FakeRetriever:
        async def bm25_search(self, query: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
            return [{"chunk_id": "x", "kb_doc_id": "d1", "content": "KB 命中", "score": 0.8, "heading_path": ["文档"], "node_id": None, "channel": "bm25", "search_query_index": 0}]

        async def vector_search(self, query_text: str, *, user_id: Any, k: int) -> list[dict[str, Any]]:
            return []

    class _FakeRerank:
        async def __call__(self, query: str, documents: list[str], *, model_alias: str, timeout_s: float) -> list[float | None]:
            return [0.9] * len(documents)

    monkeypatch.setattr("app.agent.nodes.kb_gate.rerank_via_gateway", _FakeRerank())
    recorder = _Recorder()
    scheduler = _make_scheduler(monkeypatch, recorder, queries=["知识库 RRF 融合"], hitl_enabled=True, shadow=False)
    monkeypatch.setattr(scheduler, "_kb_retriever", lambda: _FakeRetriever(), raising=False)

    info = migrated_db
    thread_id = uuid.uuid4()
    turn_id = uuid.uuid4()
    _seed(info, thread_id, turn_id)
    async with get_session_factory()() as session:
        from app.db.models import Turn

        row = await session.get(Turn, turn_id)
        assert row is not None
        await scheduler.resolve_conflict_on_submit(
            session,
            thread_id=str(thread_id),
            turn_id=str(turn_id),
            on_conflict="reject",
            hitl_scope_override=None,
            hitl_reselect_of=None,
        )
        await session.commit()  # 同 _submit_and_run——running 态落库（条件 UPDATE 基）
    async with get_session_factory()() as session:
        from app.db.models import Turn

        row = await session.get(Turn, turn_id)
        assert row is not None
        await scheduler._execute_turn(row)
    for _ in range(100):
        row = _turn_row(info, turn_id)
        if row is not None and row["status"] == "awaiting_approval":
            break
        await asyncio.sleep(0.05)

    row = _turn_row(info, turn_id)
    assert row is not None and row["status"] == "awaiting_approval"  # 现状两阶段挂起
    assert _approval_rows(info, turn_id) == 1
    events = _events(info, turn_id)
    assert [t for t, _ in events if t == "approval_requested"]
    # initial_state 无 override 键（键不存在——G3 逐字节）
    assert recorder.state_seen and not recorder.state_seen[0]["hitl_scope_override"]
    # 批次 2a：键恒在（逐轮重置面注入空串）——G3 语义=非 override 轮零作用，falsy 等价缺键


# ---- deep override（评审修复轮 finding 2：deep KB 不可用回落集成面）----


def _build_patched_deep_graph(recorder: _Recorder, subtopics: list[str]):
    """真 deep 拓扑 + LLM 节点桩（deep.py from-import 持模块命名空间——patch 后编译
    即持有桩，test_hitl_deep_two_phase.py 先例姿势）；deep 三路由器为真实现（被测面
    ——deep_route_after_planner override 分流）。

    stub research 调**真 resolve_tool_scope(state)** 记录装载结果——deep KB 不可用
    回落的集成断言面（web 不桩化=web 供给可达）。"""

    from app.agent.nodes.hitl_override import emit_override_trace as _real_trace

    async def _stub_planner(state: Any, config: Any = None) -> dict[str, Any]:
        recorder.state_seen.append(
            {
                "hitl_scope_override": state.get("hitl_scope_override"),
                "hitl_reselect_of": state.get("hitl_reselect_of"),
            }
        )
        emit_stage("plan", "done", extra={"subtopics": len(subtopics)})
        _real_trace(state, "plan")
        return {
            "subtopics": list(subtopics),
            "outline": [{"section": "背景", "intent": "i"}],
            "query_type": "factoid",
            "time_range": None,
        }

    async def _stub_research(state: Any, config: Any = None) -> dict[str, Any]:
        recorder.state_seen.append({"tool_scope": resolve_tool_scope(state)})
        return {
            "subagent_reports": [],
            "visited_urls": [],
            "searched_queries": [],
            "collected_sources": [],
            "snapshots": [],
            "errors": [],
        }

    async def _stub_reflect(state: Any, config: Any = None) -> dict[str, Any]:
        return {"gaps": [], "reflect_round": 1}

    async def _stub_guards(state: Any, config: Any = None) -> dict[str, Any]:
        return {}

    async def _stub_writer(state: Any, config: Any = None) -> dict[str, Any]:
        return {"report_md": "# deep override 报告"}

    async def _stub_finalize(state: Any, config: Any = None) -> dict[str, Any]:
        emit_stage("write", "done")
        return {"answer_md": "# deep override 报告", "usage_total": 0}

    original = {
        name: getattr(deep_module, name)
        for name in (
            "planner",
            "research",
            "reflect",
            "supplement_node",
            "guards_node",
            "writer_node",
            "finalize_node",
        )
    }
    deep_module.planner = _stub_planner
    deep_module.research = _stub_research
    deep_module.reflect = _stub_reflect
    deep_module.supplement_node = _stub_research  # 不可达（gaps 恒空）——桩防误入
    deep_module.guards_node = _stub_guards
    deep_module.writer_node = _stub_writer
    deep_module.finalize_node = _stub_finalize
    try:
        graph = build_deep_graph()
    finally:
        for name, fn in original.items():
            setattr(deep_module, name, fn)
    return graph


def _make_deep_scheduler(
    monkeypatch: pytest.MonkeyPatch,
    recorder: _Recorder,
    *,
    subtopics: list[str],
    kb_on: bool,
) -> ThreadScheduler:
    graph = _build_patched_deep_graph(recorder, subtopics)
    scheduler = ThreadScheduler(
        bus=EventBus(), session_factory=get_session_factory(), graph=graph
    )
    spec = copy.deepcopy(BUILTIN_DEFAULTS[_SPEC_DATA_ID])
    spec["hitl"]["enabled"] = False
    spec["hitl"]["deep_enabled"] = False
    spec["hitl"]["shadow"] = False
    spec["kb"]["es_enabled"] = kb_on
    spec["kb"]["embedding_enabled"] = kb_on
    monkeypatch.setattr(scheduler, "_capture_spec_payload", lambda: spec)
    monkeypatch.setattr(scheduler, "_capture_mapping_payload", lambda: BUILTIN_DEFAULTS[_MAPPING_DATA_ID])
    monkeypatch.setattr(scheduler, "_capture_mcp_payload", lambda: BUILTIN_DEFAULTS[_MCP_DATA_ID])
    return scheduler


def _seed_deep(info: Any, thread_id: uuid.UUID, turn_id: uuid.UUID) -> None:
    conn = _connect(info)
    try:
        with conn.cursor() as cursor:
            cursor.execute("INSERT INTO threads (id, user_id, title, mode_summary, turn_count) VALUES (%s, %s, %s, %s, 1)", (str(thread_id), _USER_ID, "deep override 测试线程", "deep"))
            cursor.execute("INSERT INTO turns (id, thread_id, user_id, mode, status, query, rewritten_queries, chat_model_key, model_name, timing, usage, query_lang) VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s::jsonb, %s::jsonb, %s)", (str(turn_id), str(thread_id), _USER_ID, "deep", "pending", "深度调研两库对比", "[]", "qwen", "chat-long", "{}", "{}", "zh"))
        conn.commit()
    finally:
        conn.close()


async def test_deep_override_kb_only_kb_unavailable_unstubs_web(
    migrated_db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """deep override kb_only ∧ KB 不可用（评审修复轮 finding 2 集成面）：research
    装载点 resolve_tool_scope 返回 None（web 不桩化——与 fast 回落 web 扇出对称，
    api.md §1.2/§2.1 v1.46 两模式同构）；deep 载体 trace（plan-done 第二帧）双面
    在场；门跳过（armed 判定前分流——enabled/deep_enabled 任何态不参与）。"""
    info = migrated_db
    thread_id = uuid.uuid4()
    turn_id = uuid.uuid4()
    src_turn = str(uuid.uuid4())
    _seed_deep(info, thread_id, turn_id)
    recorder = _Recorder()
    scheduler = _make_deep_scheduler(monkeypatch, recorder, subtopics=["子课题A"], kb_on=False)
    await _submit_and_run(scheduler, info, thread_id, turn_id, scope="kb_only", reselect_of=src_turn)

    row = _turn_row(info, turn_id)
    assert row is not None and row["status"] == "completed"
    # 深面回落核心断言：research 装载点 tool_scope=None（web 真实供给不桩化）
    scopes = [s.get("tool_scope") for s in recorder.state_seen if "tool_scope" in s]
    assert scopes == [None]
    # 门跳过 + 审批面零在场
    assert _approval_rows(info, turn_id) == 0
    assert not [t for t, _ in _events(info, turn_id) if t == "approval_requested"]
    # 透传链：initial_state 注入（deep 态）+ 审计回带
    assert recorder.state_seen[0]["hitl_scope_override"] == "kb_only"
    assert recorder.state_seen[0]["hitl_reselect_of"] == src_turn
    # deep 载体 trace 双面：turn_events plan-done 第二帧 + §2.5 stages[].extra
    expected = {"gate": "override", "scope": "kb_only", "origin": "manual_reselect", "reselect_of": src_turn}
    assert expected in _hitl_frames(_events(info, turn_id))
    detail = await _detail(info, turn_id)
    assert expected in _detail_hitl(detail)
