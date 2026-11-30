"""integration：deep code_exec 全链（M4 批次 1 段 2——REQ-023 真图接线活体面）。

两面貌：
- **graph-direct**（零 DB）：真 deep 拓扑（build_deep_graph，含段 2 code_exec 节点+
  route_guards 三出口）+ LLM 节点桩 + 沙箱缝假体——final state 断言（errors[] 诊断码/
  summary 注入块/零 degraded/报告非空）；test_deep_content_guard.py 直跑范式同源；
- **scheduler DB 真链**（requires_db）：直造 spec（code_exec_enabled=true——沿 B22
  批次 2 直造先例，不依赖运行态翻键）+ running 轮播种 → scheduler._execute_turn →
  turn_events 帧落库 + artifacts 行登记 + turns.status=completed 断言；失败链
  （execute_code 必败假体）断言 completed/零 degraded/failed 帧/报告非空——REQ-023
  「失败不阻断」真链证据。

G3：双开关缺省形态（enabled=false 任一）由存量 deep 测试套件承担（零改动通过）。
SQL 纪律：psycopg2 %s 参数绑定两参式（项目铁律；语句全字面量单行内联 cursor.execute
——test_hitl_deep_two_phase.py 同款先例）。
"""

import asyncio
import copy
import uuid
from datetime import UTC, datetime
from typing import Any

import psycopg2
import pytest

from app.agent.graphs import deep as deep_mod
from app.agent.graphs.deep import build_deep_graph
from app.config_center.defaults import BUILTIN_DEFAULTS
from app.core.config import common_settings, sandbox_settings
from app.db.session import get_session_factory
from app.services.event_bus import EventBus
from app.services.turn_service import ThreadScheduler

_USER_ID = common_settings.default_user_id
_SPEC_DATA_ID = "ai_search.agent.spec.json"
_MAPPING_DATA_ID = "ai_search.model.mapping.json"
_MCP_DATA_ID = "ai_search.agent.mcp.json"

_THREAD_ID = uuid.uuid5(uuid.NAMESPACE_URL, "code-exec-it-thread")
_TURN_ID = uuid.uuid5(uuid.NAMESPACE_URL, "code-exec-it-turn")
_SUBTOPICS = ["EV 销量数据汇总", "五年趋势图绘制"]
_OUTLINE = [
    {"section": "销量数据", "intent": "汇总近五年数据"},
    {"section": "趋势图", "intent": "绘制趋势图"},
]

_ARTIFACT = {
    "filename": "artifacts/ev_trend.png",
    "rel_path": f"threads/{_THREAD_ID}/artifacts/turn{str(_TURN_ID)[:8]}/ev_trend.png",
    "sandbox_path": "/root/workspace/out/ev_trend.png",
    "size_bytes": 42,
    "content_type": "image/png",
}


class _Recorder:
    def __init__(self) -> None:
        self.writer_summaries: list[str] = []


def _install_graph_stubs(monkeypatch: pytest.MonkeyPatch, recorder: _Recorder, *, needs: bool) -> Any:
    """LLM 节点桩 + writer 捕获（真拓扑：route_guards/kb_gate 路由器/approval_wait
    为真实现——被测面=第三出口 code_exec 与 writer 注入）。"""

    async def _stub_planner(state: Any, config: Any = None) -> dict[str, Any]:
        return {
            "subtopics": list(_SUBTOPICS),
            "outline": copy.deepcopy(_OUTLINE),
            "query_type": "factoid",
            "time_range": None,
            "needs_code_exec": needs,
        }

    async def _stub_research(state: Any, config: Any = None) -> dict[str, Any]:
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
        recorder.writer_summaries.append(str(state.get("code_exec_summary") or ""))
        return {"report_md": "# 深度报告正文"}

    async def _stub_finalize(state: Any, config: Any = None) -> dict[str, Any]:
        from app.agent.graphs.signals import emit_stage

        emit_stage("write", "done")
        return {"answer_md": "# 深度报告正文", "usage_total": 0}

    original = {
        name: getattr(deep_mod, name)
        for name in (
            "planner", "research", "reflect", "supplement_node",
            "guards_node", "writer_node", "finalize_node",
        )
    }
    deep_mod.planner = _stub_planner
    deep_mod.research = _stub_research
    deep_mod.reflect = _stub_reflect
    deep_mod.supplement_node = _stub_research
    deep_mod.guards_node = _stub_guards
    deep_mod.writer_node = _stub_writer
    deep_mod.finalize_node = _stub_finalize
    try:
        graph = build_deep_graph()
    finally:
        for name, fn in original.items():
            setattr(deep_mod, name, fn)
    return graph


def _install_sandbox_seams(monkeypatch: pytest.MonkeyPatch, *, mode: str) -> dict[str, Any]:
    """deep_code_exec 沙箱缝假体：mode=ok（产一图）｜boom（必败 CodeExecError）。"""
    from types import SimpleNamespace

    from app.agent.nodes import deep_code_exec
    from app.agent.tools.code_exec import CodeExecError

    captured: dict[str, Any] = {}

    async def _gen(state: Any, spec: Any, config: Any) -> str:
        captured["codegen"] = True
        return "print('ok')"

    async def _ok_execute(**kwargs: Any) -> Any:
        captured["execute_kwargs"] = kwargs
        return SimpleNamespace(
            ok=True, exit_code=0, stdout="汇总完成\n",
            artifacts=[SimpleNamespace(**_ARTIFACT)],
            failures=[], duration_ms=100, sandbox_id="sbx-it",
        )

    async def _boom_execute(**kwargs: Any) -> Any:
        raise type("E", (CodeExecError,), {"kind": "code_exec_unavailable"})(
            "沙箱不可达（必败假体）"
        )

    async def _real_register(session_factory: Any, **kwargs: Any) -> list[dict[str, str]]:
        from app.agent.tools.code_exec import register_code_artifacts

        return await register_code_artifacts(session_factory, **kwargs)

    monkeypatch.setattr(deep_code_exec, "_generate_code", _gen)
    monkeypatch.setattr(
        deep_code_exec, "execute_code", _ok_execute if mode == "ok" else _boom_execute
    )
    monkeypatch.setattr(deep_code_exec, "register_code_artifacts", _real_register)
    return captured


def _graph_state(*, code_exec_on: bool) -> dict[str, Any]:
    spec = copy.deepcopy(BUILTIN_DEFAULTS[_SPEC_DATA_ID])
    spec["deep"]["code_exec_enabled"] = code_exec_on
    spec["hitl"]["enabled"] = False
    spec["hitl"]["deep_enabled"] = False
    return {
        "thread_id": str(_THREAD_ID),
        "turn_id": str(_TURN_ID),
        "user_id": _USER_ID,
        "query": "统计近五年全球 EV 销量并绘制趋势图",
        "query_lang": "zh",
        "history": [],
        "spec": spec,
        "subtopics": [],
        "outline": [],
        "subagent_reports": [],
        "needs_code_exec": True,
    }


def _graph_config() -> dict[str, Any]:
    return {"configurable": {"thread_id": str(_THREAD_ID), "turn_id": str(_TURN_ID)}}


async def _run_graph(graph: Any, state: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    final: dict[str, Any] = {}
    async for stream_mode, chunk in graph.astream(state, config=config, stream_mode=["updates"]):
        if stream_mode == "updates":
            for node_update in chunk.values():
                if isinstance(node_update, dict):
                    final.update(node_update)
    return final


class TestCodeExecGraphDirect:
    """graph-direct 面零 DB：真拓扑三出口路由 + code_exec 节点缝假体。"""

    @pytest.mark.asyncio
    async def test_happy_path_routes_code_exec_and_writer_consumes_summary(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sandbox_settings, "enabled", True)
        recorder = _Recorder()
        graph = _install_graph_stubs(monkeypatch, recorder, needs=True)
        _install_sandbox_seams(monkeypatch, mode="ok")
        # 登记假体（本类零 DB 设计——真行登记由 scheduler DB 面覆盖；FK 依赖 thread
        # 行在位，graph-direct 不播种）
        from app.agent.nodes import deep_code_exec

        async def _fake_register(session_factory: Any, **kwargs: Any) -> list[dict[str, str]]:
            return [{"artifact_id": "a1", "filename": _ARTIFACT["filename"],
                     "rel_path": _ARTIFACT["rel_path"], "size_bytes": "42",
                     "content_type": _ARTIFACT["content_type"]}]

        monkeypatch.setattr(deep_code_exec, "register_code_artifacts", _fake_register)

        final = await asyncio.wait_for(
            _run_graph(graph, _graph_state(code_exec_on=True), _graph_config()), timeout=30.0
        )
        assert recorder.writer_summaries and "artifacts/ev_trend.png" in recorder.writer_summaries[0]
        assert final.get("code_exec_artifacts"), "产物登记清单回填"
        assert final.get("errors") == []
        assert not final.get("degraded_reason")
        assert final.get("report_md")
        assert final.get("answer_md")

    @pytest.mark.asyncio
    async def test_failure_chain_writer_continues_zero_degraded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """REQ-023 失败不阻断：execute_code 必败 → errors[] code_exec_failed +
        summary 空 + writer 照常 + 零 degraded（final state 面）。"""
        monkeypatch.setattr(sandbox_settings, "enabled", True)
        recorder = _Recorder()
        graph = _install_graph_stubs(monkeypatch, recorder, needs=True)
        _install_sandbox_seams(monkeypatch, mode="boom")

        final = await asyncio.wait_for(
            _run_graph(graph, _graph_state(code_exec_on=True), _graph_config()), timeout=30.0
        )
        assert recorder.writer_summaries == [""]  # 失败零注入，writer 照常
        codes = [e.get("code") for e in final.get("errors", [])]
        assert "code_exec_failed" in codes
        kinds = [e.get("detail", {}).get("kind") for e in final.get("errors", [])]
        assert "code_exec_unavailable" in kinds
        assert not final.get("degraded_reason")  # 零 degraded（REQ-023 硬口径）
        assert final.get("report_md")
        assert final.get("answer_md")

    @pytest.mark.asyncio
    async def test_switch_off_routes_writer_directly(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """G3 变异：总闸关（needs_code_exec=true 仍在）→ 直达 writer（零 code_exec
        访问）。"""
        monkeypatch.setattr(sandbox_settings, "enabled", False)
        recorder = _Recorder()
        graph = _install_graph_stubs(monkeypatch, recorder, needs=True)
        seams = _install_sandbox_seams(monkeypatch, mode="ok")

        final = await asyncio.wait_for(
            _run_graph(graph, _graph_state(code_exec_on=True), _graph_config()), timeout=30.0
        )
        assert "codegen" not in seams  # code_exec 节点零进入
        assert recorder.writer_summaries == [""]
        assert final.get("report_md")


class TestCodeExecSchedulerDb:
    """scheduler DB 真链（requires_db）：直造 spec + running 轮播种 → 轮生命周期断言。"""

    def _connect(self, info: Any):
        return psycopg2.connect(
            host=info.host, port=int(info.port), user=info.user,
            password=info.password, dbname=info.name, connect_timeout=5,
        )

    def _seed(self, info: Any) -> None:
        conn = self._connect(info)
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO threads (id, user_id, title, mode_summary, turn_count) VALUES (%s, %s, %s, %s, 1)",
                    (str(_THREAD_ID), _USER_ID, "code_exec 真链测试线程", "deep"),
                )
                cursor.execute(
                    "INSERT INTO turns (id, thread_id, user_id, mode, status, query, rewritten_queries, chat_model_key, model_name, timing, usage, query_lang, started_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (
                        str(_TURN_ID), str(_THREAD_ID), _USER_ID, "deep", "running",
                        "统计近五年全球 EV 销量并绘制趋势图", "[]", "qwen", "chat-standard",
                        "{}", "{}", "zh", datetime.now(UTC),
                    ),
                )
            conn.commit()
        finally:
            conn.close()

    def _make_scheduler(self, monkeypatch: pytest.MonkeyPatch, recorder: _Recorder) -> ThreadScheduler:
        graph = _install_graph_stubs(monkeypatch, recorder, needs=True)
        scheduler = ThreadScheduler(
            bus=EventBus(), session_factory=get_session_factory(), graph=graph
        )
        spec = copy.deepcopy(BUILTIN_DEFAULTS[_SPEC_DATA_ID])
        spec["hitl"]["enabled"] = False
        spec["hitl"]["deep_enabled"] = False
        spec["deep"]["code_exec_enabled"] = True  # 直造 spec——不依赖运行态翻键
        monkeypatch.setattr(scheduler, "_capture_spec_payload", lambda: spec)
        monkeypatch.setattr(scheduler, "_capture_mapping_payload", lambda: BUILTIN_DEFAULTS[_MAPPING_DATA_ID])
        monkeypatch.setattr(scheduler, "_capture_mcp_payload", lambda: BUILTIN_DEFAULTS[_MCP_DATA_ID])
        return scheduler

    @pytest.mark.asyncio
    async def test_happy_path_turn_lifecycle_and_artifact_row(
        self, migrated_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(sandbox_settings, "enabled", True)
        self._seed(migrated_db)
        recorder = _Recorder()
        scheduler = self._make_scheduler(monkeypatch, recorder)
        _install_sandbox_seams(monkeypatch, mode="ok")

        async with get_session_factory()() as session:
            from app.db.models import Turn

            row = await session.get(Turn, _TURN_ID)
            assert row is not None
            await scheduler._execute_turn(row)

        conn = self._connect(migrated_db)
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT artifact_type, filename, rel_path, size_bytes, content_type FROM artifacts WHERE turn_id = %s", (str(_TURN_ID),))
                artifact_rows = list(cursor.fetchall())
                cursor.execute("SELECT payload FROM turn_events WHERE turn_id = %s AND event_type = 'stage'", (str(_TURN_ID),))
                frames = [r[0] for r in cursor.fetchall()]
                cursor.execute("SELECT status, answer_md, error, query_type FROM turns WHERE id = %s", (str(_TURN_ID),))
                turn_row = cursor.fetchone()
        finally:
            conn.close()

        assert artifact_rows and artifact_rows[0][0] == "code_output"
        assert artifact_rows[0][1] == _ARTIFACT["filename"]
        assert artifact_rows[0][3] == _ARTIFACT["size_bytes"]
        assert any(f.get("stage_key") == "code_exec" for f in frames), "stage(code_exec) 落 turn_events"
        assert turn_row[0] == "completed"
        assert turn_row[1]
        assert turn_row[2] is None
        # B22 落痕写侧（0015/§1.3 v1.24）：planner 产出的题型终态落库（stub planner
        # 产出 factoid——「TurnRunner 终态落库自 final_state 写入」的活体断言）
        assert turn_row[3] == "factoid"

    @pytest.mark.asyncio
    async def test_failure_chain_round_still_completes(
        self, migrated_db: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """REQ-023 真链证据：execute_code 必败 → completed/零 degraded/failed 帧/报告
        非空/零 error 收束/零产物行。"""
        monkeypatch.setattr(sandbox_settings, "enabled", True)
        self._seed(migrated_db)
        recorder = _Recorder()
        scheduler = self._make_scheduler(monkeypatch, recorder)
        _install_sandbox_seams(monkeypatch, mode="boom")

        async with get_session_factory()() as session:
            from app.db.models import Turn

            row = await session.get(Turn, _TURN_ID)
            await scheduler._execute_turn(row)

        conn = self._connect(migrated_db)
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT payload FROM turn_events WHERE turn_id = %s AND event_type = 'stage'", (str(_TURN_ID),))
                frames = [r[0] for r in cursor.fetchall()]
                cursor.execute("SELECT status, answer_md, error, degraded_reason FROM turns WHERE id = %s", (str(_TURN_ID),))
                turn_row = cursor.fetchone()
                cursor.execute("SELECT id FROM artifacts WHERE turn_id = %s", (str(_TURN_ID),))
                artifact_rows = list(cursor.fetchall())
        finally:
            conn.close()

        failed_frames = [f for f in frames if f.get("stage_key") == "code_exec" and f.get("status") == "failed"]
        assert failed_frames, "stage(code_exec, failed) 落 turn_events"
        assert turn_row[0] == "completed"  # 失败不阻断：轮照常 completed（degraded 派生态零入口）
        assert turn_row[1]  # 报告非空
        assert turn_row[2] is None  # 零 error 事件收束
        assert turn_row[3] is None  # 零 degraded_reason（REQ-023 硬口径——降级语义专属 timeout/budget）
        assert artifact_rows == []  # 执行失败无产物登记
