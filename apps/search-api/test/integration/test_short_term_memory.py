"""integration 层：ADR-M3 短期记忆真库验证（requires_db；跑在 .env.test 测试库）。

覆盖面（批次 2a 工作项 ⑤⑨⑧）：
- checkpointer 真库装配：psycopg 装配四参数钉版（autocommit=True / prepare_threshold=0 /
  dict_row / options="-c search_path=langgraph,public"）+ langgraph schema 前置 provision
  （经 MemoryStoreRuntime.start 生产路径——测试零自拼 DDL）+ `await saver.setup()`
  （真实 API 无 asetup——批次 0 verdict 2）幂等两遍；
- 跨轮累积：真 ThreadScheduler + 真主图壳 + 真 AsyncPostgresSaver——两轮 thread_id=
  threads.id，messages 通道跨轮累积、per-turn 通道零跨轮污染（逐轮重置面）、
  沉淀面（AIMessage ≤500）经 aupdate_state 真库读写回；
- incognito×checkpoint 预裁决：无痕轮照常沉淀与读取——不过滤（§0a「无痕轮问答主链路
  完全不变」；现行 history 注入对无痕轮也不过滤=机制迁移不改语义）。

零裸 SQL 纪律：checkpoint 域全部经 saver/库 API 读写（memory-data-model §2）；
langgraph schema provisioning 走 MemoryStoreRuntime 生产实现（嵌入通道整体换确定性
假体——零网关依赖，m5 批次 1 同款）。
"""

from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.outputs import (
    ChatGeneration,
    ChatGenerationChunk,
    ChatResult,
)
from langgraph._internal._constants import CONFIG_KEY_CHECKPOINTER

pytestmark = pytest.mark.requires_db

# ---- 图/LLM 假体（unit recall_round 同款形态——零网络零密钥）----

from app.agent.graphs.main import graph as main_graph  # noqa: E402
from app.agent.nodes import fast_rewrite as rewrite_module  # noqa: E402
from app.agent.nodes import synthesis as synthesis_module  # noqa: E402
from app.services.event_bus import EventBus  # noqa: E402
from test.unit.turn_fakes import (  # noqa: E402
    _MAPPING_PAYLOAD,
    _R14_SPEC,
    _R14FakeRegistry,
    _FakeSession,
    _FakeSessionFactory,
    _TurnRow,
    _bus,
    _drain_all,
    _snapshot,
)


class _WebChain:
    """rewrite 结构化输出假体：web 全管道判定（queries 驱动检索扇出）。"""

    def __init__(self, captured: list[Any]) -> None:
        self._captured = captured

    async def ainvoke(self, prompt: Any, config: Any = None) -> dict[str, Any]:
        self._captured.append(prompt)
        return {
            "queries": ["检索式"],
            "query_type": "factoid",
            "answerable_from_knowledge": False,
            "search_strategy": "web",
            "time_range": None,
            "memory_directive": None,
        }


class _FakeStreamChatModel(BaseChatModel):
    """synthesis 流式假体（真 BaseChatModel）：逐片产出 + prompt 捕获。"""

    pieces: list[str] = []
    prompts: list[Any] = []

    @property
    def _llm_type(self) -> str:
        return "short-term-memory-fake-chat"

    async def _astream(self, messages: Any, stop: Any = None, **kwargs: Any) -> Any:
        self.prompts.append(messages)
        for text in self.pieces:
            yield ChatGenerationChunk(message=AIMessageChunk(content=text))

    async def _generate(self, messages: Any, stop: Any = None, **kwargs: Any) -> Any:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="".join(self.pieces)))])


def _install_models(monkeypatch: pytest.MonkeyPatch, *, pieces: list[str]) -> _FakeStreamChatModel:
    monkeypatch.setattr(
        rewrite_module,
        "build_light_model",
        lambda mapping: type(
            "M",
            (),
            {"with_structured_output": lambda self, schema, *, method=None, **kw: _WebChain([])},
        )(),
    )
    model = _FakeStreamChatModel(pieces=pieces, prompts=[])
    monkeypatch.setattr(synthesis_module, "build_chat_model", lambda alias, **kw: model)
    return model


def _scheduler(bus: EventBus, turn: _TurnRow, saver: Any, spec: dict[str, Any]) -> Any:
    from app.services.turn_service import ThreadScheduler

    async def _provider() -> Any:
        return saver

    return ThreadScheduler(
        bus=bus,
        session_factory=_FakeSessionFactory(_FakeSession(turn=turn)),
        graph=main_graph,
        spec_snapshot=_snapshot(spec),
        mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
        tools_registry=_R14FakeRegistry(),
        checkpointer_provider=_provider,
    )


async def _checkpoint_messages(saver: Any, thread_id: str) -> list[Any]:
    snap = await main_graph.aget_state(
        {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": "",
                CONFIG_KEY_CHECKPOINTER: saver,
            }
        }
    )
    values = getattr(snap, "values", None) or {}
    messages = values.get("messages")
    return messages if isinstance(messages, list) else []


# ---- 装配 fixture（真库 + schema 生产路径 provision + 真实 saver）----


@pytest.fixture
async def memory_runtime(migrated_db, monkeypatch: pytest.MonkeyPatch):
    """真库 + 已迁移 head + langgraph schema provision（MemoryStoreRuntime 生产路径；
    store 域嵌入通道换确定性假体——零网关依赖）。"""
    import hashlib

    from app.db.langgraph_store import MemoryStoreRuntime

    class _DeterministicEmbedder:
        dims = 1024

        def embed(self, texts: list[str]) -> list[list[float]]:
            out = []
            for text in texts:
                digest = hashlib.sha256(text.encode("utf-8")).digest()
                seed = list(digest) * 32
                out.append([(seed[i % len(seed)] / 1024.0) - 0.5 for i in range(self.dims)])
            return out

    async def _fake_embed(texts) -> list[list[float]]:
        return _DeterministicEmbedder().embed(list(texts))

    monkeypatch.setattr("app.db.langgraph_store._embed_for_store", _fake_embed)
    runtime = MemoryStoreRuntime()
    await runtime.start()  # schema provision + store setup（生产实现）
    try:
        yield runtime
    finally:
        await runtime.stop()


@pytest.fixture
async def real_saver(memory_runtime):
    """真测试库 saver：独立 psycopg 连接（装配四参数钉版）+ setup 幂等两遍零错。"""
    import psycopg

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row

    from app.db.langgraph_store import build_langgraph_conn_kwargs

    kwargs = build_langgraph_conn_kwargs()
    assert kwargs["autocommit"] is True
    assert kwargs["prepare_threshold"] == 0
    assert kwargs["row_factory"] is dict_row
    assert "langgraph,public" in str(kwargs["options"])
    conn: psycopg.AsyncConnection[Any] = await psycopg.AsyncConnection.connect(**kwargs)  # type: ignore[arg-type]
    saver = AsyncPostgresSaver(conn)
    await saver.setup()
    await saver.setup()  # 幂等两遍零错（批次 0 verdict 2 锁死）
    try:
        yield saver
    finally:
        await conn.close()


# ---- 用例 ----


def _unique_thread(tag: str) -> str:
    """每测试唯一 thread id（checkpoint 行跨 pytest 调用持久——测试库不清 langgraph
    schema；固定 id 会在重跑时累积旧消息污染断言）。"""
    import uuid as _uuid

    return str(_uuid.uuid5(_uuid.NAMESPACE_URL, f"mb2a-{tag}-{_uuid.uuid4()}"))


async def test_saver_setup_idempotent_and_checkpoint_roundtrip(real_saver) -> None:
    """setup 幂等两遍（fixture 内已连跑零错）+ checkpoint 域真库读写回（批次 0
    verdict 2 aput/aget 形态；thread_id=UUID 字符串、checkpoint_ns 必含——缺失即
    KeyError 的批次 0 钉版负路径由库实现保证）。"""
    thread_id = _unique_thread("roundtrip")
    config = {
        "configurable": {
            "thread_id": thread_id,
            "checkpoint_ns": "",
            CONFIG_KEY_CHECKPOINTER: real_saver,
        }
    }
    await main_graph.aupdate_state(
        config,
        {"messages": [HumanMessage("探针问", id="ph"), AIMessage("探针答", id="pa")]},
    )
    messages = await _checkpoint_messages(real_saver, thread_id)
    assert [m.content for m in messages] == ["探针问", "探针答"]


async def test_two_turns_accumulate_and_consume_window(real_saver, monkeypatch) -> None:
    """跨轮累积 + 窗口消费 + per-turn 零污染：真 TurnRunner + 真主图壳两轮。

    断言价值（ADR-M3 核心）：①终态 messages=4 条（两问两答——答侧=沉淀）；
    ②轮 2 正常 completed（无跨轮残留引发的误降级/误短路——逐轮重置面）；
    ③轮 2 沉淀=轮 2 答案头（HumanMessage 注入 fresh-only：无重复条目）。
    """
    model = _install_models(monkeypatch, pieces=["第二问回答正文。"])
    bus = _bus()
    spec = {**_R14_SPEC}
    turn1 = _TurnRow(
        status="running", query="第一问：什么是 RRF 融合？",
        thread_id=_unique_thread("two-turns"),
    )
    await _run_turn_ok(_scheduler(bus, turn1, real_saver, spec), turn1)
    thread_id = str(turn1.thread_id)
    messages_after_t1 = await _checkpoint_messages(real_saver, thread_id)
    assert [type(m).__name__ for m in messages_after_t1] == ["HumanMessage", "AIMessage"]
    assert messages_after_t1[0].content == "第一问：什么是 RRF 融合？"

    turn2 = _TurnRow(
        status="running", query="第二问：它和线性合并有什么区别？",
        thread_id=str(turn1.thread_id),  # 同线程（跨轮累积语义）
    )
    await _run_turn_ok(_scheduler(bus, turn2, real_saver, spec), turn2)

    messages_after_t2 = await _checkpoint_messages(real_saver, thread_id)
    assert len(messages_after_t2) == 4  # (问1,答1,问2,答2)——无重复注入无丢失
    assert [type(m).__name__ for m in messages_after_t2] == [
        "HumanMessage",
        "AIMessage",
        "HumanMessage",
        "AIMessage",
    ]
    assert messages_after_t2[2].content == "第二问：它和线性合并有什么区别？"
    assert messages_after_t2[3].content == "第二问回答正文。"
    published = await _drain_all(bus, str(turn2.id))
    done = next(e for e in published if e.event_type == "done")
    assert done.data["finish"] == "completed"
    assert done.data["degraded"] is False
    assert model.prompts  # 轮 2 synthesis 确经图执行（非早退）


async def test_settle_sanitizes_pii_and_clips_head(real_saver, monkeypatch) -> None:
    """沉淀脱敏 + ≤500 头：safety 开 → 答案 PII 占位化后截 500；落库 turns.answer_md
    原文口径不变（脱敏只作用于 messages 副本——§2.5 事实源口径）。"""
    from app.agent.safety import load_safety_config

    spec = {
        **_R14_SPEC,
        "safety": {
            "enabled": True,
            "mode": "lexicon",
            "danger_terms": [],
            "profanity_terms": [],
            "grey_rules": [],
        },
    }
    model = _install_models(
        monkeypatch,
        pieces=["查询结果：手机号 13812345678 已登记。" + "细节" * 300],
    )
    bus = _bus()
    turn = _TurnRow(
        status="running", query="帮我把 13812345678 标记为已存证",
        thread_id=_unique_thread("settle-pii"),
    )
    await _run_turn_ok(_scheduler(bus, turn, real_saver, spec), turn)

    assert load_safety_config(spec) is not None
    messages = await _checkpoint_messages(real_saver, str(turn.thread_id))
    settled = messages[-1]
    assert isinstance(settled, AIMessage)
    assert len(settled.content) == 500  # ADR-M3 沉淀口径
    assert "13812345678" not in settled.content  # messages 载体零 PII 原文
    assert "[手机号]" in settled.content
    assert turn.answer_md is not None and "13812345678" in turn.answer_md  # 落库原文口径不变


async def test_incognito_turn_settles_and_reads_normally(real_saver, monkeypatch) -> None:
    """incognito×checkpoint 预裁决执行（主会话已裁决）：无痕轮照常 checkpoint 沉淀
    与读取——不过滤。依据=memory-api §0a「无痕轮问答主链路完全不变」+ IncognitoBanner
    文案「个人记忆」=长期记忆域；现行 history 注入对无痕轮也不过滤=机制迁移不改语义。"""
    model = _install_models(monkeypatch, pieces=["无痕轮回答。"])
    bus = _bus()
    turn = _TurnRow(
        status="running", query="无痕轮的问题",
        thread_id=_unique_thread("incognito"),
    )
    turn.incognito = True  # ADR-M4：随轮次持久化的轮次级布尔（_TurnRow 假体补 attr）
    await _run_turn_ok(_scheduler(bus, turn, real_saver, {**_R14_SPEC}), turn)

    # 沉淀照常（无痕轮问答仍进线程短期记忆——后续轮可消费）
    messages = await _checkpoint_messages(real_saver, str(turn.thread_id))
    assert [type(m).__name__ for m in messages] == ["HumanMessage", "AIMessage"]
    assert messages[1].content == "无痕轮回答。"
    # 读取照常：后续轮窗口含无痕轮条目（recall/rewrite 消费同源，零无痕过滤）
    turn2 = _TurnRow(status="running", query="接着刚才的继续", thread_id=str(turn.thread_id))
    await _run_turn_ok(_scheduler(bus, turn2, real_saver, {**_R14_SPEC}), turn2)
    messages2 = await _checkpoint_messages(real_saver, str(turn.thread_id))
    assert len(messages2) == 4  # 无痕轮两条 + 本轮两条（窗口读回不受无痕过滤）


async def _run_turn_ok(scheduler: Any, turn: _TurnRow) -> None:
    """执行单轮并断言正常终态（failed 收尾即测试失败——ADR-M3 主链路回归前置）。"""
    await scheduler._execute_turn(turn)
    assert turn.status == "completed", f"轮非 completed：status={turn.status} error={turn.error!r}"


class TestP24SummarizeRealTrigger:
    """P2-4（批次 2b §11 清偿）：summarize 真触发路径 integration 用例——4000 线
    （真实 checkpointer 真库）+ 尾部当前轮 HumanMessage 存活（评审 P0 修复的
    真库锁死；unit 层 TestProductionTopologyTrigger 为 MemorySaver 同构面）。"""

    def _spec(self) -> dict:
        return {
            **_R14_SPEC,
            "memory": {
                "short_term": {
                    "window_turns": 6,
                    "max_tokens_before_summary": 4000,
                    "max_summary_tokens": 400,
                }
            },
        }

    async def test_real_db_trigger_preserves_current_turn_human(
        self, real_saver, monkeypatch
    ) -> None:
        """种子 >4000 估算 + 本轮 HumanMessage → 真 checkpointer 触发压缩：summary
        落盘、当前轮 HumanMessage 在真库终态存活、窗口内历史对保留。"""
        from langgraph.checkpoint.memory import MemorySaver  # noqa: F401 —— 形态对齐自证

        class _ScriptedRewriteChain:
            async def ainvoke(self, prompt, config=None):
                return {
                    "queries": ["回顾轮"],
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
                return "p24-fake"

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

        from app.agent.nodes import summarize as summarize_module

        summarize_model = _StreamFake(pieces=["历史摘要正文。"], prompts=[])
        monkeypatch.setattr(summarize_module, "build_summarize_model", lambda: summarize_model)

        bus = _bus()
        thread_id = _unique_thread("p24-trigger")
        # 种子 6 大对（每答案 ~700 字 → 估算 >4000 触发线）
        seed_pairs = [
            (HumanMessage(f"历史问题{i}", id=f"h{i}"), AIMessage("历史答案" * 350, id=f"a{i}"))
            for i in range(6)
        ]
        await main_graph.aupdate_state(
            {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": "",
                    CONFIG_KEY_CHECKPOINTER: real_saver,
                }
            },
            {"messages": [m for pair in seed_pairs for m in pair]},
        )
        turn = _TurnRow(status="running", query="触发轮问题", thread_id=thread_id)
        scheduler = _scheduler(bus, turn, real_saver, self._spec())
        await _run_turn_ok(scheduler, turn)

        messages = await _checkpoint_messages(real_saver, thread_id)
        contents = [m.content for m in messages]
        assert "触发轮问题" in contents, f"当前轮 HumanMessage 被删除（P0）：终态={contents!r}"
        snap_values = await _snapshot_values(real_saver, thread_id)
        assert snap_values.get("summary"), "summarize 未触发（种子不足）"


class TestP23CanceledWithAnswerSettle:
    """P2-3（批次 2b §11 清偿，2026-12-05 用户裁定）：canceled-with-answer 打断轮
    恢复纳入短期记忆沉淀（旧 history 口径含 canceled 有答案轮）；regenerate 取消
    （merge_stages=True）不重复沉淀。"""

    async def test_canceled_with_answer_settles(self, real_saver) -> None:
        from app.services.turn_service import ThreadScheduler

        async def _provider() -> Any:
            return real_saver

        thread_id = _unique_thread("p23-settle")
        bus = _bus()
        # 行状态 running（假会话直返该行——_persist_terminal FINAL_STATUSES 门以
        # 运行态进、出参写 canceled；真实取消轮收尾前必为 running）
        turn = _TurnRow(status="running", query="被打断的问题", thread_id=thread_id)
        turn.answer_md = "被打断前已产出的答案正文。"
        scheduler = ThreadScheduler(
            bus=bus,
            session_factory=_FakeSessionFactory(_FakeSession(turn=turn)),
            graph=main_graph,
            spec_snapshot=_snapshot({**_R14_SPEC}),
            mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
            tools_registry=_R14FakeRegistry(),
            checkpointer_provider=_provider,
        )

        await scheduler._finish_canceled(
            str(turn.id), thread_id, reason="user", merge_stages=False
        )

        messages = await _checkpoint_messages(real_saver, thread_id)
        # 种子空线程：本轮入口 HumanMessage 未注入（取消发生在图前）——沉淀的
        # AIMessage 直接落通道（旧口径恢复：canceled-with-answer 进历史）
        assert any(
            isinstance(m, AIMessage) and "被打断前已产出" in str(m.content)
            for m in messages
        ), f"canceled-with-answer 未沉淀：终态消息={[type(m).__name__ for m in messages]}"

    async def test_regenerate_cancel_does_not_settle_again(self, real_saver) -> None:
        """merge_stages=True（regenerate 取消）：原答案已在原 completed 轮沉淀——
        不追加（防历史窗重复条目）。"""
        from app.services.turn_service import ThreadScheduler

        async def _provider() -> Any:
            return real_saver

        thread_id = _unique_thread("p23-regen-cancel")
        turn = _TurnRow(status="running", query="重生成后被取消", thread_id=thread_id)
        turn.answer_md = "重生成前的旧答案。"
        scheduler = ThreadScheduler(
            bus=_bus(),
            session_factory=_FakeSessionFactory(_FakeSession(turn=turn)),
            graph=main_graph,
            spec_snapshot=_snapshot({**_R14_SPEC}),
            mapping_snapshot=_snapshot(_MAPPING_PAYLOAD),
            tools_registry=_R14FakeRegistry(),
            checkpointer_provider=_provider,
        )

        await scheduler._finish_canceled(
            str(turn.id), thread_id, reason="user", merge_stages=True
        )

        messages = await _checkpoint_messages(real_saver, thread_id)
        assert not any(
            isinstance(m, AIMessage) and "重生成前的旧答案" in str(m.content)
            for m in messages
        )


async def _snapshot_values(saver: Any, thread_id: str) -> dict[str, Any]:
    """checkpoint values 读回（summary 面——_checkpoint_messages 的姊妹缝）。"""
    snap = await main_graph.aget_state(
        {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": "",
                CONFIG_KEY_CHECKPOINTER: saver,
            }
        }
    )
    values = getattr(snap, "values", None)
    return values if isinstance(values, dict) else {}
