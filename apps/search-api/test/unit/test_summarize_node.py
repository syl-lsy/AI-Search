"""summarize 节点单测（ADR-M3 摘要节点——失败语义红先行）。

契约锚：ADR-M3「消息超 max_tokens_before_summary(4000) 触发 summarize 节点（一次 LLM
调用，旧消息 RemoveMessage 只留摘要与最近消息）」+ memory-api §0「记忆子系统故障降级
原则」（记忆是增强层而非依赖层——摘要失败不阻塞主链路、保留原消息、WARN+Langfuse 留痕）。
"""

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.nodes import summarize as summarize_module
from app.agent.nodes.summarize import summarize


def _long_messages(pairs: int = 40, answer_chars: int = 300) -> list:
    messages = []
    for i in range(pairs):
        messages.append(HumanMessage(f"问题{i}", id=f"q{i}"))
        messages.append(AIMessage("答" * answer_chars, id=f"a{i}"))
    return messages


class _FakeModel:
    def __init__(self, reply: str = "摘要内容", error: Exception | None = None):
        self.reply = reply
        self.error = error
        self.calls: list = []

    async def ainvoke(self, messages, config=None, **kwargs):
        self.calls.append({"messages": messages, "config": config})
        if self.error is not None:
            raise self.error
        return AIMessage(self.reply)


@pytest.fixture()
def fake_model(monkeypatch) -> _FakeModel:
    model = _FakeModel()
    monkeypatch.setattr(summarize_module, "build_summarize_model", lambda: model)
    return model


def _spec(threshold: int = 4000, window_turns: int = 6, max_summary_tokens: int = 400):
    return {
        "memory": {
            "short_term": {
                "window_turns": window_turns,
                "max_tokens_before_summary": threshold,
                "max_summary_tokens": max_summary_tokens,
            }
        }
    }


class TestNoOpPath:
    async def test_below_threshold_zero_llm(self, fake_model: _FakeModel) -> None:
        """窗口消息未超阈值 → 零 LLM 调用、零 state 更新（纯直通）。"""
        result = await summarize({"messages": [HumanMessage("q", id="q"), AIMessage("a", id="a")], "spec": _spec()})
        assert result == {}
        assert fake_model.calls == []

    async def test_first_turn_no_pairs_zero_llm(self, fake_model: _FakeModel) -> None:
        """首问轮（单 HumanMessage 无配对）不触发——零 LLM 开销。"""
        result = await summarize({"messages": [HumanMessage("长" * 9999, id="q")], "spec": _spec(threshold=10)})
        assert result == {}

    async def test_resume_turn_skipped(self, fake_model: _FakeModel) -> None:
        """阶段 2 恢复轮（approval_choice 在场）跳过压缩——不在恢复链路加 LLM 段。"""
        result = await summarize(
            {
                "messages": _long_messages(),
                "spec": _spec(threshold=10),
                "approval_choice": "both",
            }
        )
        assert result == {}
        assert fake_model.calls == []

    async def test_hitl_override_turn_skipped(self, fake_model: _FakeModel) -> None:
        """HITL 手动重选轮（hitl_scope_override 在场）同样跳过。"""
        result = await summarize(
            {
                "messages": _long_messages(),
                "spec": _spec(threshold=10),
                "hitl_scope_override": "kb_only",
            }
        )
        assert result == {}

    async def test_malformed_state_defensive(self, fake_model: _FakeModel) -> None:
        """messages 缺失/畸形 → 空转直通不抛。"""
        assert await summarize({"spec": _spec()}) == {}
        assert await summarize({}) == {}
        assert await summarize({"messages": "not-a-list", "spec": _spec()}) == {}


class TestTriggerPath:
    async def test_single_llm_call_and_update_shape(
        self, fake_model: _FakeModel, monkeypatch
    ) -> None:
        """触发 → 恰一次 LLM 调用；update = {summary, messages:[RemoveMessage...]}——
        只删窗口外旧消息；零 SSE 信号（无 emit_stage 调用面）。"""
        emitted = []
        monkeypatch.setattr(
            summarize_module, "emit_stage", lambda *a, **k: emitted.append(a)
        )
        messages = _long_messages(pairs=30)
        result = await summarize({"messages": messages, "spec": _spec(threshold=100)})
        assert len(fake_model.calls) == 1
        assert result["summary"] == "摘要内容"
        removed_ids = {m.id for m in result["messages"]}
        assert removed_ids
        # 最近 window_turns=6 对（12 条）保留
        for keep in messages[-12:]:
            assert keep.id not in removed_ids
        assert emitted == []  # 零 SSE 信号

    async def test_threshold_from_spec(self, fake_model: _FakeModel) -> None:
        """触发阈值读 spec.memory.short_term（OQ-11 快照）；低于阈值不触发。"""
        messages = _long_messages(pairs=10, answer_chars=50)  # 估算 ~520
        await summarize({"messages": messages, "spec": _spec(threshold=100)})
        assert len(fake_model.calls) == 1
        await summarize({"messages": messages, "spec": _spec(threshold=4000)})
        assert len(fake_model.calls) == 1  # 未再触发


class TestFailureSemantics:
    async def test_llm_failure_returns_empty_no_raise(
        self, monkeypatch, capsys
    ) -> None:
        """红测试（失败语义先行）：摘要 LLM 失败 → 返回空更新、不抛异常——
        保留原消息、不阻塞主链路（memory-api §0 增强层降级原则）。"""
        model = _FakeModel(error=RuntimeError("llm down"))
        monkeypatch.setattr(summarize_module, "build_summarize_model", lambda: model)
        messages = _long_messages()
        result = await summarize({"messages": messages, "spec": _spec(threshold=100)})
        assert result == {}
        assert len(model.calls) == 1  # 调用确实发生且失败

    async def test_llm_failure_warn_logged(self, monkeypatch) -> None:
        """失败落 WARN 日志（AgentLog warning 通道）。"""
        model = _FakeModel(error=RuntimeError("boom"))
        monkeypatch.setattr(summarize_module, "build_summarize_model", lambda: model)
        warnings = []

        class _FakeWarnLog:
            def __init__(self, *, message, **kwargs):
                self.message = message

            def warning(self):
                warnings.append(self.message)

        monkeypatch.setattr(summarize_module, "AgentLog", _FakeWarnLog)
        await summarize({"messages": _long_messages(), "spec": _spec(threshold=100)})
        assert any("短期记忆摘要失败" in w for w in warnings)




class TestProductionTopologyTrigger:
    """P0 锁（评审 1）：主壳真拓扑触发轮——种子 6 大对 + 本轮 HumanMessage 注入，
    summarize 触发后当前轮 HumanMessage 必须在 checkpointer 终态存活（删除规划
    不得波及尾部未配对的当前轮消息）。"""

    def _spec(self) -> dict:
        return {
            "memory": {
                "short_term": {
                    "window_turns": 6,
                    "max_tokens_before_summary": 4000,
                    "max_summary_tokens": 400,
                }
            }
        }

    async def test_trigger_round_preserves_current_turn_human(self, monkeypatch) -> None:
        import asyncio

        from langchain_core.language_models.chat_models import BaseChatModel
        from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
        from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
        from langgraph._internal._constants import CONFIG_KEY_CHECKPOINTER
        from langgraph.checkpoint.memory import MemorySaver

        from app.agent.graphs.main import graph as main_graph
        from app.agent.nodes import fast_rewrite as rewrite_module
        from app.agent.nodes import synthesis as synthesis_module
        from app.agent.nodes import summarize as summarize_module

        class _ScriptedRewriteChain:
            async def ainvoke(self, prompt, config=None):
                # recall 直达 synthesis（免检索——unit 无搜索链注入面）
                return {
                    "queries": ["触发轮回顾"],
                    "query_type": "other",
                    "answerable_from_knowledge": False,
                    "search_strategy": "recall",
                    "time_range": None,
                    "memory_directive": None,
                }

        class _StreamFake(BaseChatModel):
            pieces: list = []
            prompts: list = []

            @property
            def _llm_type(self) -> str:
                return "topology-fake"

            async def _astream(self, messages, stop=None, **kwargs):
                self.prompts.append(messages)
                for text in self.pieces:
                    yield ChatGenerationChunk(message=AIMessageChunk(content=text))

            def _generate(self, messages, stop=None, *args, **kwargs):
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="".join(self.pieces)))])

            async def _agenerate(self, messages, stop=None, *args, **kwargs):
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="".join(self.pieces)))])

        monkeypatch.setattr(
            rewrite_module,
            "build_light_model",
            lambda mapping: type(
                "M",
                (),
                {"with_structured_output": lambda self, schema, *, method=None, **kw: _ScriptedRewriteChain()},
            )(),
        )
        synth_model = _StreamFake(pieces=["触发轮回答正文。"], prompts=[])
        monkeypatch.setattr(synthesis_module, "build_chat_model", lambda alias, **kw: synth_model)
        summarize_model = _StreamFake(pieces=["历史摘要正文。"], prompts=[])
        monkeypatch.setattr(summarize_module, "build_summarize_model", lambda: summarize_model)

        saver = MemorySaver()
        thread_id = "topology-lock"
        config = {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": "",
                CONFIG_KEY_CHECKPOINTER: saver,
            },
            "recursion_limit": 25,
        }
        # 种子 6 大对（每答案 ~700 字 → 总估算 > 4000 触发阈值）
        seed_pairs = [
            (HumanMessage(f"历史问题{i}", id=f"h{i}"), AIMessage("历史答案" * 350, id=f"a{i}"))
            for i in range(6)
        ]
        await main_graph.aupdate_state(
            config, {"messages": [m for pair in seed_pairs for m in pair]}
        )
        # 初始 state 校准：初始 aupdate_state 会把种子消息过 add_messages（首建即原样）

        initial = {
            "turn_id": "t-topo",
            "thread_id": thread_id,
            "user_id": "u",
            "mode": "fast",
            "query": "触发轮问题",
            "chat_model_key": "qwen",
            "query_lang": "zh",
            "spec": {
                "routing": {"modes": {"fast": "fast"}, "default_mode": "fast"},
                **self._spec(),
            },
            "images": [],
            "messages": [HumanMessage("触发轮问题", id="h-cur")],
            "correction_round": 0,
            "candidates": [],
            "errors": [],
            "degraded": False,
            "approval_choice": "",
            "parent_block": "",
            "parent_sources": [],
            "vision_note": "",
        }
        async def _drain():
            async for _ns, _mode, _chunk in main_graph.astream(
                initial, config=config, stream_mode=["updates"], subgraphs=True
            ):
                pass

        await asyncio.wait_for(_drain(), 30)

        snap = await main_graph.aget_state(config)
        msgs = snap.values.get("messages") or []
        contents = [m.content for m in msgs]
        assert "触发轮问题" in contents, (
            f"当前轮 HumanMessage 被删除（评审 P0）：终态消息={contents!r}"
        )
        # summarize 确已触发（running summary 落盘）
        assert snap.values.get("summary"), "summarize 未触发（测试种子不足）"
        # 触发轮未配对 Human 存活，且被窗口保留的历史对不少于 1 对
        assert any(m.content.startswith("历史答案") for m in msgs) or any(
            getattr(m, "content", "") == "历史问题0" for m in msgs
        )


class TestModelBuild:
    def test_build_summarize_model_speed_off(self, monkeypatch) -> None:
        """批次 0 钉版：别名 chat-speed、thinking off（extra_body 含禁思考键组）。

        P3-a（批次 2b §11 清偿）：直构真 LLM 工厂改 monkeypatch
        `langchain.chat_models.init_chat_model`（build_chat_model 函数内延迟导入
        该符号——无凭据环境零真构造，红形态=无凭据实例化失败/网络面）；
        断言面=工厂参数（别名/禁思考键组），不触网关。"""
        import json as _json

        captured: dict = {}

        def _fake_init_chat_model(**kwargs):
            captured.update(kwargs)
            return object()  # 零真模型——断言只在工厂参数面

        import langchain.chat_models as _chat_models

        monkeypatch.setattr(_chat_models, "init_chat_model", _fake_init_chat_model)
        summarize_module.build_summarize_model()
        assert captured.get("model") == "chat-speed"  # MQ-3：记忆族 Speed 档
        extra_body = captured.get("extra_body") or {}
        assert _json.dumps(extra_body, ensure_ascii=False)  # extra_body 为 JSON 可序列化 dict
        # thinking off：禁思考键组在位（批次 0 钉版形态——think/enable_thinking 关键字）
        assert any(
            key in extra_body for key in ("think", "enable_thinking")
        ), f"extra_body 缺禁思考键组：{extra_body!r}"


class TestSpecCoverage:
    """P2-1（批次 2b §11 清偿）：摘要长度预算读 spec.memory.short_term.
    max_summary_tokens——spec 覆盖生效（原硬编码 400 使该键成死键）。"""

    async def test_max_summary_tokens_spec_override(self, fake_model: _FakeModel) -> None:
        """spec 覆盖值进模板（250 ≠ 400 缺省）；缺省回落 400。"""
        await summarize({"messages": _long_messages(), "spec": _spec(threshold=100, max_summary_tokens=250)})
        assert len(fake_model.calls) == 1
        system_texts = [
            getattr(m, "content", "")
            for m in fake_model.calls[0]["messages"]
            if isinstance(getattr(m, "content", ""), str)
        ]
        assert any("250" in text for text in system_texts), system_texts
        assert not any("400" in text for text in system_texts)

    async def test_max_summary_tokens_default_400(self, fake_model: _FakeModel) -> None:
        await summarize({"messages": _long_messages(), "spec": _spec(threshold=100)})
        system_texts = [
            getattr(m, "content", "")
            for m in fake_model.calls[0]["messages"]
            if isinstance(getattr(m, "content", ""), str)
        ]
        assert any("400" in text for text in system_texts)
