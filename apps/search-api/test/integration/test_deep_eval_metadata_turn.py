"""integration 层：deep 轮 eval metadata 发射面全链路（契约
docs/research/deep-travel-eval-coverage-plan-20261223.md §8.3）。

真依赖面：真 ThreadScheduler（TurnRunner 短事务/事件翻译/终态落库）+ 真 deep 子图
经主图壳装配（build_deep_graph → GRAPH_REGISTRY → build_main_graph）；LLM 全假体
（planner/reflect/writer 假体、research 瞬时化桩——零网络零真模型）。

核心断言（契约 §8.3）：
1. **messages 放行门回归锁**：writer 的 config 经 `with_eval_metadata` 浅拷贝后，
   `langgraph_node` 元数据仍在——`turn_service._messages_gate` 放行 writer 帧 →
   TurnRunner 发出 token 事件（这是 metadata 合并重构最容易碰坏的面）；
2. 假体捕获的 config 直接取证：planner 调用带 `eval_plan`/`eval_mode="deep"`、
   writer 调用带 `eval_answer`/`eval_mode="deep"`/`user_query`（且无 `search_strategy`）；
3. 终态 done(completed) 零 error、answer 持久化。
"""

import json
from typing import Any

import pytest

from test.unit.turn_fakes import (
    _MAPPING_PAYLOAD,
    _FakeSession,
    _FakeSessionFactory,
    _TurnRow,
    _bus,
    _drain_all,
    _snapshot,
)

_QUERY = "deep 评估 metadata 全链路：LangGraph 子图与观测键的关系？"


class _StubRegistry:
    """research 瞬时化桩形态下轮启动 resolve 面兜底（零真实源调用）。"""

    def __init__(self) -> None:
        from app.agent.tools.registry import ReadChain, SearchChain

        self._search = SearchChain(
            sources=["tavily"], backup=None, degraded=False, detail="tavily（假体）"
        )
        self._read = ReadChain(
            sources=["firecrawl"], backup=None, degraded=False, detail="firecrawl（假体）"
        )

    def bind(self, payload: Any) -> None:
        return None

    def resolve(self, mcp_payload: Any, query_lang: str) -> Any:
        return self._search

    def resolve_read(self, mcp_payload: Any) -> Any:
        return self._read

    def credential_ready(self, server: str) -> bool:
        return True


async def test_deep_turn_emits_eval_metadata_and_writer_frames_pass_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from app.agent.nodes import deep_planner as deep_planner_module
    from app.agent.nodes import deep_reflect as deep_reflect_module
    from app.agent.nodes import deep_writer as deep_writer_module
    from app.config_center.defaults import SPEC_CONFIG
    from app.services.turn_service import ThreadScheduler
    from test.integration.conftest import DEEP_WRITER_FAKE_PIECES

    planner_configs: list[Any] = []
    writer_configs: list[Any] = []

    class _PlanChain:
        async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
            planner_configs.append(config)
            return {
                "subtopics": ["LangGraph 子图边界"],
                "outline": [
                    {"section": "背景", "intent": "问题背景"},
                    {"section": "结论", "intent": "综合结论"},
                ],
                "query_type": "factoid",
                "time_range": None,
                "memory_directive": None,
                "safety": "none",
            }

    class _PlannerModel:
        def with_structured_output(
            self, schema: Any, *, method: str | None = None, **kw: Any
        ) -> _PlanChain:
            return _PlanChain()

    class _ReflectChain:
        async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
            return {"sufficient": True, "gaps": []}

    class _ReflectModel:
        def with_structured_output(
            self, schema: Any, *, method: str | None = None, **kw: Any
        ) -> _ReflectChain:
            return _ReflectChain()

    class _WriterModel(GenericFakeChatModel):
        """writer 流式假体：记录 config（评估 metadata 直接取证）并经父类回调冒泡
        token 帧（BaseChatModel 子类）。astream 内断言放行门依赖键仍在——切中
        「config 浅拷贝后 langgraph_node 仍在」而非仅流帧外表现象。"""

        def bind(self, *args: Any, **kw: Any) -> "_WriterModel":
            return self

        def astream(self, input: Any, config: Any = None, **kw: Any) -> Any:  # noqa: ANN201
            metadata = (config or {}).get("metadata") or {}
            assert metadata.get("langgraph_node") == "writer", (
                "writer config.metadata 浅拷贝后必须保留 langgraph_node（messages 放行门依赖键）"
            )
            writer_configs.append(config)
            return super().astream(input, config=config, **kw)

    async def _failed_research_stub(state: Any, config: Any = None) -> dict[str, Any]:
        return {
            "subagent_reports": [
                {
                    "subtopic": "LangGraph 子图边界",
                    "summary": "",
                    "hard_facts": [],
                    "quotes": [],
                    "sources": [],
                    "failed": True,
                }
            ],
            "visited_urls": [],
            "searched_queries": [],
            "snapshots": [],
            "collected_sources": [],
            "errors": [
                {"stage": "research", "reason": "research_agent_failed", "error": "NotImplementedError"}
            ],
        }

    monkeypatch.setattr(deep_planner_module, "build_chat_model", lambda alias, **kw: _PlannerModel())
    monkeypatch.setattr(deep_reflect_module, "build_chat_model", lambda alias, **kw: _ReflectModel())
    monkeypatch.setattr(
        deep_writer_module,
        "build_chat_model",
        lambda alias, **kw: _WriterModel(
            messages=iter([AIMessage(content="".join(DEEP_WRITER_FAKE_PIECES))])
        ),
    )

    # research 整节点替换（编译图固化节点函数引用——patch graphs/deep 模块引用 +
    # 重建 deep 图 + 替换 GRAPH_REGISTRY 项 + 重建 main，test_deep_full_chain 先例）
    from app.agent.graphs import deep as deep_mod
    from app.agent.graphs import main as main_mod
    from app.agent.graphs import registry as graphs_registry_mod

    monkeypatch.setattr(deep_mod, "research", _failed_research_stub)
    monkeypatch.setattr(deep_mod, "graph", deep_mod.build_deep_graph())
    monkeypatch.setitem(graphs_registry_mod.GRAPH_REGISTRY, "deep", deep_mod.graph)
    rebuilt_main = main_mod.build_main_graph()

    bus = _bus()
    turn = _TurnRow(status="running", mode="deep", query=_QUERY)
    session = _FakeSession(turn=turn)
    scheduler = ThreadScheduler(
        bus=bus,
        session_factory=_FakeSessionFactory(session),
        graph=rebuilt_main,
        spec_snapshot=_snapshot(dict(SPEC_CONFIG)),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=_StubRegistry(),
    )
    await scheduler._execute_turn(turn)
    published = await _drain_all(bus, str(turn.id))

    # ---- ① messages 放行门回归锁：writer 帧经浅拷贝 config 后仍放行 → token 事件 ----
    tokens = [e for e in published if e.event_type == "token"]
    assert tokens, "writer token 事件（messages 放行门读 langgraph_node——浅拷贝后仍须放行）"
    assert turn.answer_md == "".join(DEEP_WRITER_FAKE_PIECES)  # 假 writer 产出原样落库（finalize 零越界引用改动）
    assert turn.status == "completed"
    done = published[-1]
    assert done.event_type == "done"
    assert done.data["finish"] == "completed"
    assert [e.event_type for e in published if e.event_type == "error"] == []
    stages = [e.data.get("stage_key") for e in published if e.event_type == "stage"]
    assert "plan" in stages and "write" in stages

    # ---- ② planner 调用 config：eval_plan + eval_mode + user_query，无 search_strategy ----
    assert planner_configs, "planner 假体应收到至少一次调用（主调用）"
    for config in planner_configs:
        metadata = (config or {}).get("metadata") or {}
        assert metadata.get("eval_plan") is True
        assert metadata.get("eval_mode") == "deep"
        assert metadata.get("user_query") == _QUERY
        assert "eval_answer" not in metadata
        assert "search_strategy" not in metadata

    # ---- ③ writer 调用 config：eval_answer + eval_mode + user_query + 来源面键 ----
    assert writer_configs, "writer 假体应收到 astream 调用"
    metadata = (writer_configs[0] or {}).get("metadata") or {}
    assert metadata.get("eval_answer") is True
    assert metadata.get("eval_mode") == "deep"
    assert metadata.get("user_query") == _QUERY
    assert metadata.get("sources_ledger_size") == 0
    assert "sources_compact" not in metadata  # 零来源轮键可省
    assert "search_strategy" not in metadata
    assert "eval_plan" not in metadata
    # 既有 config 面保留（configurable 原样透传——callbacks 由 TurnRunner 注入）
    assert "configurable" in (writer_configs[0] or {})
    assert "callbacks" in (writer_configs[0] or {})


async def test_deep_kb_round_sources_rows_match_writer_ledger_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """修复 1 端到端闭环（B19 回归）：纯 KB deep 轮——真 research 节点 + kb_search
    工具（kb_retriever 桩）+ 真 deep/主图 + 真 TurnRunner 翻译与落库面（假 session
    记录 add）→ 落库 sources 行数 == 发射批次条目数 == writer GENERATION
    metadata.sources_ledger_size（且 sources_compact 含 KB 切片、url=""）。"""
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage

    from app.agent.nodes import deep_planner as deep_planner_module
    from app.agent.nodes import deep_reflect as deep_reflect_module
    from app.agent.nodes import deep_research as deep_research_module
    from app.agent.nodes import deep_writer as deep_writer_module
    from app.config_center.defaults import SPEC_CONFIG
    from app.db.models import Source
    from app.services.turn_service import ThreadScheduler
    from test.integration.conftest import DEEP_WRITER_FAKE_PIECES

    writer_configs: list[Any] = []

    class _PlanChain:
        async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
            return {
                "subtopics": ["LangGraph 子图边界"],
                "outline": [
                    {"section": "背景", "intent": "问题背景"},
                    {"section": "结论", "intent": "综合结论"},
                ],
                "query_type": "factoid",
                "time_range": None,
                "memory_directive": None,
                "safety": "none",
            }

    class _PlannerModel:
        def with_structured_output(
            self, schema: Any, *, method: str | None = None, **kw: Any
        ) -> _PlanChain:
            return _PlanChain()

    class _ReflectChain:
        async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
            return {"sufficient": True, "gaps": []}

    class _ReflectModel:
        def with_structured_output(
            self, schema: Any, *, method: str | None = None, **kw: Any
        ) -> _ReflectChain:
            return _ReflectChain()

    class _WriterModel(GenericFakeChatModel):
        def bind(self, *args: Any, **kw: Any) -> "_WriterModel":
            return self

        def astream(self, input: Any, config: Any = None, **kw: Any) -> Any:  # noqa: ANN201
            writer_configs.append(config)
            return super().astream(input, config=config, **kw)

    class _ScriptedAgentModel(GenericFakeChatModel):
        """deepagents 主/子代理桩模型：tool_calls 脚本 + bind_tools 返回 self。

        `_stream` 覆写：GenericFakeChatModel 流式路径只发 content 不发 tool_calls
        （TurnRunner 的 messages stream_mode 会走流式）——此处在流式面直接产
        tool_call_chunks，保证宿主的 task/kb_search 工具调用链路在真 TurnRunner
        语境下可驱动。"""

        def bind_tools(self, tools: Any, **kwargs: Any) -> "_ScriptedAgentModel":
            return self

        def _stream(
            self,
            messages: Any,
            stop: Any = None,
            run_manager: Any = None,
            **kwargs: Any,
        ) -> Any:
            from langchain_core.messages import AIMessageChunk
            from langchain_core.outputs import ChatGenerationChunk

            message = next(self.messages)
            if isinstance(message, str):
                message = AIMessage(content=message)
            tool_calls = getattr(message, "tool_calls", None)
            if tool_calls:
                chunk = ChatGenerationChunk(
                    message=AIMessageChunk(
                        content="",
                        tool_call_chunks=[
                            {
                                "name": call["name"],
                                "args": json.dumps(call["args"], ensure_ascii=False),
                                "id": call["id"],
                                "index": index,
                            }
                            for index, call in enumerate(tool_calls)
                        ],
                    )
                )
                if run_manager:
                    run_manager.on_llm_new_token("", chunk=chunk)
                yield chunk
                return
            content = message.content if isinstance(message.content, str) else ""
            chunk = ChatGenerationChunk(message=AIMessageChunk(content=content))
            if run_manager:
                run_manager.on_llm_new_token(content, chunk=chunk)
            yield chunk

    sub_model = _ScriptedAgentModel(
        messages=iter(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "kb_search", "args": {"query": "混合检索"}, "id": "c-kb"}
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "SummarySchema",
                            "args": {
                                "subtopic": "LangGraph 子图边界",
                                "summary": "KB 摘要",
                                "hard_facts": [],
                                "quotes": [],
                                "sources": [],
                                "failed": False,
                            },
                            "id": "s-kb",
                        }
                    ],
                ),
            ]
        )
    )
    main_model = _ScriptedAgentModel(
        messages=iter(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {
                                "description": "研究 LangGraph 子图边界",
                                "subagent_type": "research-0",
                            },
                            "id": "tk-0",
                        }
                    ],
                ),
                AIMessage(content="全部子课题回传完毕"),
            ]
        )
    )

    class _KbRetriever:
        async def bm25_search(self, query: Any, *, user_id: Any, k: Any) -> list[dict[str, Any]]:
            return [
                {
                    "chunk_id": "chunk-1",
                    "kb_doc_id": "44444444-4444-4444-8444-000000000001",
                    "content": "KB 切片正文一",
                    "score": 10.0,
                    "heading_path": ["示例文档", "第一章"],
                    "channel": "bm25",
                },
                {
                    "chunk_id": "chunk-2",
                    "kb_doc_id": "44444444-4444-4444-8444-000000000001",
                    "content": "KB 切片正文二",
                    "score": 9.0,
                    "heading_path": ["示例文档", "第二章"],
                    "channel": "bm25",
                },
            ]

        async def vector_search(self, query_text: Any, *, user_id: Any, k: Any) -> list[dict[str, Any]]:
            return []

    monkeypatch.setattr(deep_planner_module, "build_chat_model", lambda alias, **kw: _PlannerModel())
    monkeypatch.setattr(deep_reflect_module, "build_chat_model", lambda alias, **kw: _ReflectModel())
    monkeypatch.setattr(
        deep_writer_module,
        "build_chat_model",
        lambda alias, **kw: _WriterModel(
            messages=iter([AIMessage(content="".join(DEEP_WRITER_FAKE_PIECES))])
        ),
    )
    monkeypatch.setattr(
        deep_research_module, "build_chat_model", lambda alias, **kw: main_model
    )
    monkeypatch.setattr(
        deep_research_module, "_subagent_model", lambda alias, index: sub_model
    )

    from app.agent.graphs import main as main_mod

    rebuilt_main = main_mod.build_main_graph()
    spec = dict(SPEC_CONFIG)
    spec["kb"] = {**SPEC_CONFIG["kb"], "es_enabled": True, "embedding_enabled": False}

    bus = _bus()
    turn = _TurnRow(status="running", mode="deep", query=_QUERY)
    session = _FakeSession(turn=turn)
    scheduler = ThreadScheduler(
        bus=bus,
        session_factory=_FakeSessionFactory(session),
        graph=rebuilt_main,
        spec_snapshot=_snapshot(spec),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=_StubRegistry(),
    )
    monkeypatch.setattr(scheduler, "_kb_retriever", lambda: _KbRetriever())

    await scheduler._execute_turn(turn)
    published = await _drain_all(bus, str(turn.id))

    # 终态收束
    assert [e.event_type for e in published if e.event_type == "error"] == []
    assert turn.status == "completed"
    assert [e for e in published if e.event_type == "token"], "writer 帧仍过 messages 放行门"

    # sources 落库行（TurnRunner 同事务 session.add(Source)）
    source_rows = [obj for obj in session.added if isinstance(obj, Source)]
    emitted = [
        item
        for e in published
        if e.event_type == "sources"
        for item in (e.data.get("batch") or [])
    ]
    assert len(source_rows) == 2
    assert len(emitted) == len(source_rows)
    assert sorted(row.ref_no for row in source_rows) == [1, 2]
    for row in source_rows:
        assert row.source_type == "kb"
        assert row.url is None
        assert row.kb_doc_id is not None
        assert row.kb_chunk_ids and len(row.kb_chunk_ids) == 1

    # writer GENERATION metadata：账本上界 == 落库 sources 行数；compact 为 KB 切片
    assert writer_configs, "writer 假体应收到调用"
    metadata = (writer_configs[0] or {}).get("metadata") or {}
    assert metadata.get("eval_answer") is True
    assert metadata.get("eval_mode") == "deep"
    assert metadata.get("sources_ledger_size") == len(source_rows) == 2
    compact = metadata.get("sources_compact")
    assert [item["ref_no"] for item in compact] == [1, 2]
    assert all(item["url"] == "" for item in compact)  # KB 候选无 url（口径同 fast 空串）
