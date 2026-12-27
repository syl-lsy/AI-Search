"""unit 层：rewrite 节点（B3 节点 1/5——ARCH §4.1 rewrite 行 / §6.2 P1 修复回喂）。

钉住的语义（冻结契约，逐条对应测试）：
- light 模型经 with_structured_output(Schema, method="function_calling")（R7 结论：
  本地 qwen3.5:4b 合法率 95%，ARCH §10 R7 行 S0 PASS）；模型别名 = 轮内模型映射快照
  `model.mapping.light`（configurable 注入，OQ-11 同源）；
- 7 类 query_type 合法输出经 type_query_map 夹取（上限截断、同义重复先去重——
  nacos-config §3「超出的会被丢弃」；下限不足不伪造 query 内容）；
- answerable_from_knowledge/time_range 透传；memory_directive 为 M5 记忆通道——
  不写 state（FastState 无该字段），仅经 stage done.extra 留档；
- 校验失败 → 修复回喂 1 次（§6.2 P1：校验错误文本回喂）→ 仍失败按 factoid 档 /
  3 query 机制兜底（显式常量，不经 type_query_map 夹取——ARCH §4.1 v1.4 澄清）；
- LLM 调用重试耗尽（传输类，default_retry_on 分类）→ 降级原始 query 单发（不终止）；
  退避 = initial_interval_s × backoff_factor^attempt + jitter（spec.retry）；重试尝试
  前查轮级剩余预算（deadline-aware，§6.2 P0——预算不足直接放弃重试走降级）；
- stage(rewrite, running→done) 夹住全部内部动作（api.md §7.2；兜底路径 done 带
  extra.fallback 标注）；节点纯函数（无 DB/EventBus；LLM 工厂可注入可 mock）。
"""

import json
from typing import Any

import httpx
import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.nodes import fast_rewrite
from app.agent.nodes.fast_rewrite import rewrite

#: 契约默认 type_query_map（nacos-config §3 初值）
_TYPE_QUERY_MAP: dict[str, list[int]] = {
    "factoid": [1, 2],
    "list": [2, 3],
    "comparison": [2, 4],
    "multi_facet": [3, 4],
    "temporal": [2, 3],
    "how_to": [1, 2],
    "other": [2, 3],
}

_SPEC: dict[str, Any] = {
    "fast": {
        "type_query_map": _TYPE_QUERY_MAP,
        "llm_timeout_s": 30,
        "tool_timeout_s": 10,
        "turn_timeout_s": 60,
        "retry": {
            "max_attempts": 2,
            "initial_interval_s": 0.01,
            "backoff_factor": 2.0,
            "jitter": False,
        },
    }
}

_STATE: dict[str, Any] = {
    "query": "pgvector 和 Milvus 个人知识库场景怎么选？",
    "query_lang": "zh",
    "messages": [
        HumanMessage("什么是向量数据库", id="m-h1"),
        AIMessage("向量数据库是…", id="m-a1"),
    ],
    "spec": _SPEC,
}

#: 成功 fixture（结构化输出，S15；unit 全 mock）
_OK_OUTPUT: dict[str, Any] = {
    "queries": ["pgvector Milvus 个人知识库选型对比", "pgvector vs Milvus 性能成本"],
    "query_type": "comparison",
    "answerable_from_knowledge": False,
    "time_range": None,
    "memory_directive": None,
}


class _FakeChain:
    """结构化输出链假体：ainvoke 按脚本逐次弹出 dict/异常；记录收到的 prompt。"""

    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.prompts: list[str] = []

    async def ainvoke(self, prompt: Any, config: Any = None) -> Any:
        self.prompts.append(str(prompt))
        if not self.script:  # 脚本耗尽即失败（防被测代码静默多调）
            raise AssertionError("FakeChain 脚本耗尽：被测代码调用次数超出预期")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeModel:
    """模型假体：with_structured_output 返回注入的链（记录 schema 与 method）。"""

    def __init__(self, chain: _FakeChain) -> None:
        self._chain = chain
        self.schema_seen: Any = None
        self.method_seen: str | None = None
        self.kwargs_seen: dict[str, Any] = {}

    def with_structured_output(
        self, schema: Any, *, method: str | None = None, **kw: Any
    ) -> _FakeChain:
        self.schema_seen = schema
        self.method_seen = method
        self.kwargs_seen = dict(kw)
        return self._chain


def _install(
    monkeypatch: pytest.MonkeyPatch, chain: _FakeChain, *, mapping: dict[str, Any] | None = None
) -> tuple[_FakeModel, list[tuple[str, str, dict[str, Any]]]]:
    """注入模型假体 + stage 发射记录器；返回 (假模型, stage 记录) 供断言。"""
    model = _FakeModel(chain)
    monkeypatch.setattr(fast_rewrite, "build_light_model", lambda m: model)
    emitted: list[tuple[str, str, dict[str, Any]]] = []
    monkeypatch.setattr(
        fast_rewrite, "emit_stage", lambda key, status, **kw: emitted.append((key, status, kw))
    )
    return model, emitted


def _config(mapping: dict[str, Any] | None = None) -> dict[str, Any]:
    """TurnRunner 注入形态的 RunnableConfig（configurable 三键）。"""
    return {
        "configurable": {
            "thread_id": "th-1",
            "turn_id": "t-1",
            "model_mapping": mapping if mapping is not None else {"light": "qwen3.5-4b-ollama"},
        }
    }


# ---- 成功路径：7 类透传 + type_query_map 夹取 ----


@pytest.mark.parametrize(
    ("query_type", "llm_queries", "expected_count"),
    [
        ("factoid", ["q1", "q2", "q3", "q4", "q5"], 2),  # [1,2] 上限截断（超出的会被丢弃）
        ("list", ["q1", "q2", "q3"], 3),  # [2,3] 区间内原样
        ("comparison", ["q1", "q2"], 2),  # [2,4] 下限不足不伪造（LLM 给几条用几条）
        ("multi_facet", ["q1", "q2", "q3", "q4"], 4),  # [3,4] 上限内
        ("temporal", ["q1"], 1),  # [2,3] 下限不足不伪造
        ("how_to", ["q1", "q2"], 2),  # [1,2] 区间内
        ("other", ["q1", "q2", "q3", "q4"], 3),  # [2,3] 上限截断
    ],
)
async def test_rewrite_seven_types_with_type_query_map_clamp(
    monkeypatch: pytest.MonkeyPatch,
    query_type: str,
    llm_queries: list[str],
    expected_count: int,
) -> None:
    """7 类 query_type 合法输出：类型透传 + queries 经 type_query_map 夹取（nacos §3）。"""
    chain = _FakeChain([{**_OK_OUTPUT, "queries": llm_queries, "query_type": query_type}])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["query_type"] == query_type
    assert update["rewritten_queries"] == llm_queries[:expected_count]


async def test_rewrite_clamp_uses_spec_snapshot_not_builtin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """夹取表读轮内 spec 快照（OQ-11）：热改 spec 的 factoid 上限立即对当轮生效。"""
    spec = {
        **_SPEC,
        "fast": {**_SPEC["fast"], "type_query_map": {**_TYPE_QUERY_MAP, "factoid": [1, 1]}},
    }
    chain = _FakeChain([{**_OK_OUTPUT, "queries": ["q1", "q2", "q3"], "query_type": "factoid"}])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE, "spec": spec}, _config())

    assert update["rewritten_queries"] == ["q1"]  # 快照上限 1（非内置 [1,2] 的 2）


async def test_rewrite_dedupes_before_clamp(monkeypatch: pytest.MonkeyPatch) -> None:
    """同义重复先去重再夹取（保序）——「禁止同义重复凑数（超出的会被丢弃）」。"""
    chain = _FakeChain([
        {**_OK_OUTPUT, "queries": ["pgvector 选型", "pgvector 选型", "Milvus 选型", "pgvector 选型"]},
    ])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["rewritten_queries"] == ["pgvector 选型", "Milvus 选型"]


async def test_rewrite_passthrough_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    """answerable/time_range 透传；memory_directive（M5 批次 2b 显式记忆通道，已启用）
    写 state（TurnRunner 捕获 → save_explicit——memory-api.md §3.1；字符串形态旧提示词
    兼容 coerce）。"""
    chain = _FakeChain([
        {
            **_OK_OUTPUT,
            "answerable_from_knowledge": True,
            "time_range": "month",
            "memory_directive": "记住：偏好官方文档源",
        },
    ])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    # 最小检索语义：answerable=true 由 synthesis 分支消费，本节点锁 state 产出
    assert update["answerable_from_knowledge"] is True
    assert update["time_range"] == "month"
    # 批次 2b：指令对象化进 state（字符串旧形态 coerce 成 {action,text,category}）
    assert update["memory_directive"] == {
        "action": "save",
        "text": "记住：偏好官方文档源",
        "category": "fact",
    }
    assert update["degraded"] is False
    assert "errors" not in update


async def test_rewrite_no_directive_key_when_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    """零指令轮 updates 面零键（G3 现状逐字节——常态绝大多数轮次零产出）。"""
    chain = _FakeChain([_OK_OUTPUT])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert "memory_directive" not in update


class TestMemoryHintsRender:
    """M5 批次 2b（memory-api.md §2 rewrite 通道）：{{memory_hints}} 渲染值取
    state.memory_hints（TurnRunner 图前 pack_injection 注入成品）——空=现状逐字节，
    非空=逐条一行。"""

    async def test_empty_state_renders_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        chain = _FakeChain([_OK_OUTPUT])
        _install(monkeypatch, chain)
        await rewrite({**_STATE}, _config())
        prompt = chain.prompts[0]
        # 空表/缺键渲染空串（G3——与启用前逐字节一致：占位符位零字节）
        assert "偏好官方文档" not in prompt

    async def test_hints_rendered_line_per_hint(self, monkeypatch: pytest.MonkeyPatch) -> None:
        chain = _FakeChain([_OK_OUTPUT])
        _install(monkeypatch, chain)
        state = {
            **_STATE,
            "memory_hints": ["偏好官方文档站点", "中文源优先"],
        }
        await rewrite(state, _config())
        prompt = chain.prompts[0]
        assert "偏好官方文档站点" in prompt
        assert "中文源优先" in prompt
        assert prompt.index("偏好官方文档站点") < prompt.index("历史：")


async def test_rewrite_directive_object_form_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """对象形态直通（§3.1 契约形态）：action/text/category 原样落 state。"""
    chain = _FakeChain([
        {
            **_OK_OUTPUT,
            "memory_directive": {
                "action": "save",
                "text": "回答使用中文，代码注释用英文",
                "category": "style",
            },
        },
    ])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["memory_directive"] == {
        "action": "save",
        "text": "回答使用中文，代码注释用英文",
        "category": "style",
    }


async def test_rewrite_over_500_directive_not_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    """P1①（双评审修复轮，红先行）：text>500 超长指令不得拖垮结构化输出主路径——
    schema 面无长度上限，指令原样落 state（作废归 service 层 skipped_long 长度门，
    memory-api.md §3.1「不影响 query 改写主输出」）；queries 主输出不受牵连。"""
    long_text = "记" * 600
    chain = _FakeChain([
        {
            **_OK_OUTPUT,
            "memory_directive": {"action": "save", "text": long_text, "category": "fact"},
        },
    ])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    # 主输出健在（未落机制兜底）+ 超长指令原样透传（作废归 service 长度门）
    assert update["rewritten_queries"] == _OK_OUTPUT["queries"]
    assert update["memory_directive"] == {
        "action": "save",
        "text": long_text,
        "category": "fact",
    }


async def test_rewrite_stage_events_and_extra_for_memory_directive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stage(rewrite, running→done) 夹住节点全部动作（api.md §7.2）；批次 2b：指令
    改走 state（extra 不携带——契约未钉键，deep_planner 批次 2 修复轮同口径先例）。"""
    chain = _FakeChain([_OK_OUTPUT])
    _, emitted = _install(monkeypatch, chain)

    await rewrite({**_STATE}, _config())

    assert [(key, status) for key, status, _ in emitted] == [
        ("rewrite", "done"),
    ]  # running 已由 TurnRunner 图前发布（§4.3）——节点只发 done
    # v1.20：strategy 恒随 done.extra 留痕（direct 形态为 api.md §7.4 钉死形态，
    # verify/web 轮为观测增量）；零指令轮 extra 零 memory 键
    assert emitted[-1][2] == {"extra": {"strategy": "web"}}

    chain2 = _FakeChain([{**_OK_OUTPUT, "memory_directive": "记住：偏好官方文档源"}])
    _, emitted2 = _install(monkeypatch, chain2)
    await rewrite({**_STATE}, _config())
    assert emitted2[-1][2] == {"extra": {"strategy": "web"}}


async def test_rewrite_prompt_renders_contract_variables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """渲染锁死：prompt 含 query_lang/历史 Q/A/query；memory_hints 空串（M5 前）；
    减面形态无 type_rules 引用（v1.33——分类判据面迁 questions_json）。"""
    chain = _FakeChain([_OK_OUTPUT])
    _install(monkeypatch, chain)

    await rewrite({**_STATE}, _config())

    prompt = chain.prompts[0]
    assert _STATE["query"] in prompt
    assert "zh" in prompt  # query_lang（前置纯代码判定，改写不改判）
    assert "Q: 什么是向量数据库" in prompt and "A: 向量数据库是…" in prompt
    assert "{{type_rules}}" not in prompt  # 减面：fast.rewrite 不再引用 type_rules


async def test_rewrite_receives_mapping_snapshot_via_configurable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型映射 = configurable 注入的轮内快照（OQ-11 同源），工厂按快照构建。"""
    seen: dict[str, Any] = {}
    chain = _FakeChain([_OK_OUTPUT])

    def _spy(mapping: dict[str, Any]) -> _FakeModel:
        seen["mapping"] = dict(mapping)
        return _FakeModel(chain)

    monkeypatch.setattr(fast_rewrite, "build_light_model", _spy)
    monkeypatch.setattr(
        fast_rewrite, "emit_stage", lambda key, status, **kw: None
    )

    await rewrite(
        {**_STATE},
        _config({"light": "MY-ALIAS"}),
    )

    assert seen["mapping"]["light"] == "MY-ALIAS"


async def test_rewrite_schema_method_is_function_calling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S15 基元：with_structured_output(Schema, method="function_calling")（R7 验证形态）。"""
    chain = _FakeChain([_OK_OUTPUT])
    model, _ = _install(monkeypatch, chain)

    await rewrite({**_STATE}, _config())

    assert model.method_seen == "function_calling"
    assert model.schema_seen is fast_rewrite.RewriteOutput


def test_light_model_disables_streaming_for_structured_tool_calling() -> None:
    """2026-11-13 A 裁决根因修复锁面：build_light_model 产物必须 disable_streaming=True。

    根因链（Langfuse GENERATION 实证）：langgraph stream_mode=["messages",...] 向图内
    runnable 注入 token handler → langchain 强制 LLM 调用走流式 → litellm ollama
    provider 流式路由到 /api/generate（ndjson）→ tools 语义降级 → qwen3.5:4b 把工具
    调用写成文本 JSON（无 tool_calls）→ parser 返回 None → ValidationError → mechanism
    兜底（性能抽样 41/41 全兜底）；隔离直调（无注入、非流式 → /api/chat）17/17 成功。
    light 通道 = S15 结构化输出（无需流式），禁流式后 langgraph messages 注入不再劫持；
    synthesis 流式走 chat-standard 实例不受影响（R14③ 本就只放行 synthesis token）。
    """
    model = fast_rewrite.build_light_model()
    assert model.disable_streaming is True


# ---- 校验失败：修复回喂 1 次 → 机制兜底（factoid 档 / 3 query 固定）----


async def test_validation_failure_repairs_once_then_mechanism_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验失败 → 错误文本回喂修复 1 次 → 仍败 → factoid 档/3 query 固定（不经夹取，
    ARCH §4.1 v1.4 澄清显式常量）；修复 prompt 携带校验错误文本；done.extra 标注机制兜底。"""
    bad = {**_OK_OUTPUT, "query_type": "opinion"}  # 枚举外值（契约禁止形态）
    chain = _FakeChain([bad, bad])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 2  # 初始调用 + 修复回喂恰好 1 次
    assert "校验" in chain.prompts[1] or "validation" in chain.prompts[1].lower()
    # 机制兜底显式常量：类型按 factoid、query 数固定 3（原文重复展开保扇出宽度，
    # merge_dedupe 按 URL 归并去重——重复 query 无额外检索面收益、无语义损失）
    assert update["query_type"] == "factoid"
    assert update["rewritten_queries"] == [_STATE["query"]] * 3
    assert update["answerable_from_knowledge"] is False
    # 2026-11-13 B 裁决：rewrite 兜底不置 FastState.degraded（不属 api.md §7.2
    # degraded_reason 枚举任一语义，置位会被派生为 source_failure 误标正常轮）
    assert "degraded" not in update
    assert update["errors"] == [{"stage": "rewrite", "reason": "structured_output_invalid"}]
    assert [(key, status) for key, status, _ in emitted] == [("rewrite", "done")]
    # 不终止：降级留痕 + 兜底态 strategy 回落 web（v1.20 灰度安全硬约束）
    assert emitted[-1][2] == {"extra": {"strategy": "web", "fallback": "mechanism"}}


async def test_validation_failure_repaired_successfully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """修复回喂成功路径：第二次调用合法 → 正常产出（夹取照走），零兜底痕迹。

    失败触发改用枚举外值（queries 空列表现由旧教形兼容垫片承接，不再触发校验失败
    ——REQ-080 pivot 修复轮，见本文件「旧教形兼容垫片」段）。"""
    bad = {**_OK_OUTPUT, "query_type": "opinion"}  # 枚举外值 → 校验失败
    chain = _FakeChain([bad, {**_OK_OUTPUT, "queries": ["修复后的检索 query 一", "修复后的检索 query 二"]}])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["rewritten_queries"] == ["修复后的检索 query 一", "修复后的检索 query 二"]
    assert update["degraded"] is False
    assert "errors" not in update


# ---- 旧教形兼容垫片（REQ-080 pivot 修复轮）----
# R4 部署安全探针稳态回归根因：`queries min_length=1` 约束 HEAD 两 schema 皆已有（非新
# schema 新增）；准确根因=旧教形（新 schema 发布前的 type_rules）缺乏 queries 填充教学，
# 在新 schema 对照（R4 部署安全探针）中显形——零事实面直答轮（如「谢谢你，帮了大忙！」）
# 输出 queries=[] → RewriteOutput 校验拒收 → 修复回喂失败 → 机制兜底
# search_strategy=web（白搜）。修复=解析站点校验前置垫片：queries 键缺失或为空列表
# → 补原句 1 条（与新教形 statement 填原句 1 条的教法一致，新教形正常输出下 no-op）；
# 其余校验违例不动（仍走修复回喂→机制兜底）。留痕只落 AgentLog INFO，零 SSE 契约键。
# 覆盖形态：仅覆盖文本 JSON 形态（结构化输出 disable_streaming 后的钉死形态，R4 实证
# 44/44）；原生工具调用信封形态不可达（parsed 非空直通），已登记为后续观察项。


async def test_legacy_direct_round_empty_queries_backfilled_and_strategy_preserved(
    monkeypatch: pytest.MonkeyPatch, log_records: list[dict]
) -> None:
    """旧教形直答轮形态（无 utterance_type、queries=[]、search_strategy=direct）→
    终态 direct + queries 补原句 + 不落 fallback（G3 语义只允许变好：拒收兜底→直答）。"""
    legacy = {
        "query_type": "other",
        "answerable_from_knowledge": False,
        "search_strategy": "direct",
        "queries": [],
    }
    chain = _FakeChain([legacy])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 1  # 零修复回喂
    assert update["search_strategy"] == "direct"  # 策略判定不受垫片影响
    assert update["answerable_from_knowledge"] is False
    assert update["rewritten_queries"] == [_STATE["query"]]  # 补原句 1 条
    assert update["degraded"] is False
    assert "errors" not in update
    # done.extra 零新键零 fallback（垫片留痕不进 SSE 契约键集）
    assert emitted[-1][2] == {"extra": {"strategy": "direct"}}
    assert any(
        "queries_backfilled=true" in str(record.get("message"))
        for record in log_records
    )


async def test_queries_missing_key_backfilled_with_original_query(
    monkeypatch: pytest.MonkeyPatch, log_records: list[dict]
) -> None:
    """queries 键缺失（模型省略字段）→ 垫片补原句 1 条，零修复回喂零兜底。"""
    payload = {k: v for k, v in _OK_OUTPUT.items() if k != "queries"}
    chain = _FakeChain([payload])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 1
    assert update["rewritten_queries"] == [_STATE["query"]]
    assert update["degraded"] is False
    assert "errors" not in update
    assert emitted[-1][2] == {"extra": {"strategy": "web"}}
    assert any(
        "queries_backfilled=true" in str(record.get("message"))
        for record in log_records
    )


async def test_queries_nonempty_normal_output_unchanged_no_backfill(
    monkeypatch: pytest.MonkeyPatch, log_records: list[dict]
) -> None:
    """新教形正常输出（queries 非空）→ 垫片 no-op（逐字节不变、零垫片留痕）。"""
    chain = _FakeChain([_OK_OUTPUT])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 1
    assert update["rewritten_queries"] == _OK_OUTPUT["queries"]
    assert emitted[-1][2] == {"extra": {"strategy": "web"}}
    assert all(
        "queries_backfilled" not in str(record.get("message"))
        for record in log_records
    )


async def test_queries_shim_does_not_mask_other_validation_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """垫片只补 queries——其余校验违例（如缺必填 answerable_from_knowledge）照旧
    修复回喂 → 机制兜底（校验口径零放宽）。"""
    partial = {
        k: v for k, v in _OK_OUTPUT.items() if k != "answerable_from_knowledge"
    }
    bad = {**partial, "queries": []}
    chain = _FakeChain([bad, bad])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 2  # 修复回喂 1 次后仍败
    assert update["rewritten_queries"] == [_STATE["query"]] * 3
    assert emitted[-1][2] == {"extra": {"strategy": "web", "fallback": "mechanism"}}


def test_envelope_legacy_empty_queries_backfilled_through_unwrap_and_extract(
    log_records: list[dict],
) -> None:
    """信封路径（生产必经）：`_text_json_envelope` 包裹的旧教形文本 JSON →
    `_unwrap_structured` 解包 → `_extract` 垫片回填全链（既有垫片用例全喂裸 dict，
    绕过了生产必经的信封解包）。"""
    legacy = {
        "query_type": "other",
        "answerable_from_knowledge": False,
        "search_strategy": "direct",
        "queries": [],
    }
    envelope = _text_json_envelope(json.dumps(legacy, ensure_ascii=False))

    parsed = fast_rewrite._extract(envelope, query=_STATE["query"])

    assert isinstance(parsed, fast_rewrite.RewriteOutput)
    assert parsed.queries == [_STATE["query"]]
    assert parsed.search_strategy == "direct"
    assert any(
        "queries_backfilled=true" in str(record.get("message"))
        for record in log_records
    )


async def test_repair_feedback_legacy_empty_queries_backfilled(
    monkeypatch: pytest.MonkeyPatch, log_records: list[dict]
) -> None:
    """修复回喂路径（全职责接线点 `_light_full_phase`）：首次输出枚举外值校验失败 →
    回喂第二次输出旧教形 queries=[] → 垫片承接补原句，轮终态 direct/无 fallback。"""
    bad = {**_OK_OUTPUT, "query_type": "opinion"}  # 枚举外值 → 校验失败
    legacy = {
        "query_type": "other",
        "answerable_from_knowledge": False,
        "search_strategy": "direct",
        "queries": [],
    }
    chain = _FakeChain([bad, legacy])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 2  # 首调失败 + 修复回喂 1 次
    assert update["search_strategy"] == "direct"  # 策略判定不受垫片影响
    assert update["rewritten_queries"] == [_STATE["query"]]  # 回喂输出补原句 1 条
    assert update["degraded"] is False
    assert "errors" not in update
    assert emitted[-1][2] == {"extra": {"strategy": "direct"}}
    assert any(
        "queries_backfilled=true" in str(record.get("message"))
        for record in log_records
    )


@pytest.mark.parametrize(
    ("state_query", "queries_value", "expected_queries"),
    [
        pytest.param("   ", [], ["   "] * 3, id="blank-state-query"),
        pytest.param(_STATE["query"], None, [_STATE["query"]] * 3, id="queries-none"),
        pytest.param(_STATE["query"], [""], [_STATE["query"]] * 3, id="queries-blank-item"),
    ],
)
async def test_queries_shim_boundaries_fall_through_to_mechanism_fallback(
    monkeypatch: pytest.MonkeyPatch,
    log_records: list[dict],
    state_query: str,
    queries_value: Any,
    expected_queries: list[str],
) -> None:
    """三边界不被垫片遮蔽：state.query 空白（垫片跳过）、queries=None（不触发垫片）、
    queries=[""]（不触发垫片，全空白由既有判据拒收）——三者均沿既有修复回喂 1 次
    → 机制兜底，零垫片留痕。"""
    payload = {**_OK_OUTPUT, "queries": queries_value}
    chain = _FakeChain([payload, payload])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE, "query": state_query}, _config())

    assert len(chain.prompts) == 2  # 既有修复回喂 1 次后仍败
    assert update["rewritten_queries"] == expected_queries
    assert update["errors"] == [{"stage": "rewrite", "reason": "structured_output_invalid"}]
    assert emitted[-1][2] == {"extra": {"strategy": "web", "fallback": "mechanism"}}
    assert all(
        "queries_backfilled" not in str(record.get("message"))
        for record in log_records
    )


# ---- 文本 JSON 形态承接（fast-P50 基线回归修复，2026-12-06）----
#
# 实证背景（turns 库 + Ollama server.log + 离线复现）：本地 light 模型（qwen3.5:4b，网关
# ollama/ 通道）在相当比例的轮次**不调用结构化输出工具**、把完整合法的结果当普通文本
# JSON 写出——`with_structured_output` 解析器对该形态返回 None → 校验失败 → 修复回喂
# （第二次 light 调用，同形态再败）→ 机制兜底（factoid 档 / 原文×3）。M5 批次 2b 后
# 该形态占 rewrite 轮 62.8%（M4 及之前 1.1%），rewrite 段 P50 8.5s→21.4s 且改写质量
# 退化（query_type 强制 factoid、queries=原文重复）。
#
# 修复语义：模型以文本写出的 JSON **经同一 pydantic schema 严格校验**后承接——校验
# 口径零放宽（枚举外值/缺字段/非对象文本仍走既有修复回喂→机制兜底路径），零额外
# LLM 调用，state/SSE 输出面零变更。


def _text_json_envelope(content: str) -> dict[str, Any]:
    """`with_structured_output(..., include_raw=True)` 在「模型未调用工具」时的返回形态：
    parsed=None、raw=模型原始消息（content=文本）。"""
    return {
        "raw": AIMessage(content=content),
        "parsed": None,
        "parsing_error": OutputParserException("no tool calls"),
        "parsing_error_message": "no tool calls",
    }


async def test_light_chain_requests_raw_message_for_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """结构化输出链必须带 include_raw=True——否则解析器吞掉原始消息，文本 JSON 形态无从承接。"""
    chain = _FakeChain([_OK_OUTPUT])
    model, _ = _install(monkeypatch, chain)

    await rewrite({**_STATE}, _config())

    assert model.kwargs_seen.get("include_raw") is True


async def test_text_json_output_recovered_without_repair_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型把完整合法结果当文本 JSON 写出（零工具调用）→ 首次调用即承接：恰好 1 次
    LLM 调用、改写结果与分类字段照常生效、零兜底痕迹零 errors。"""
    payload = json.dumps({**_OK_OUTPUT, "query_type": "comparison"}, ensure_ascii=False)
    chain = _FakeChain([_text_json_envelope(payload)])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 1  # 零修复回喂
    assert update["query_type"] == "comparison"
    assert update["rewritten_queries"] == _OK_OUTPUT["queries"]
    assert update["degraded"] is False
    assert "errors" not in update
    assert emitted[-1][2] == {"extra": {"strategy": "web"}}


async def test_text_json_in_code_fence_recovered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """代码围栏包裹的文本 JSON（```json … ```）同样承接——围栏是包裹不是语义。"""
    body = json.dumps({**_OK_OUTPUT, "query_type": "how_to"}, ensure_ascii=False)
    chain = _FakeChain([_text_json_envelope(f"```json\n{body}\n```")])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 1
    assert update["query_type"] == "how_to"


async def test_text_json_invalid_enum_still_repairs_then_mechanism_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文本 JSON 经同一 schema 校验：枚举外值不承接 → 既有修复回喂 1 次 → 仍败走机制
    兜底（校验口径零放宽）。"""
    bad = {**_OK_OUTPUT, "query_type": "opinion"}
    script = [_text_json_envelope(json.dumps(bad))] * 2
    chain = _FakeChain(script)
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 2
    assert update["rewritten_queries"] == [_STATE["query"]] * 3
    assert emitted[-1][2] == {"extra": {"strategy": "web", "fallback": "mechanism"}}


async def test_non_json_prose_still_repairs_then_mechanism_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非 JSON 的散文回复不承接（不猜、不截取拼凑）→ 修复回喂 → 机制兜底。"""
    prose = "好的，我来帮你改写这个问题。"
    chain = _FakeChain([_text_json_envelope(prose), _text_json_envelope(prose)])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 2
    assert update["rewritten_queries"] == [_STATE["query"]] * 3


async def test_text_json_missing_required_field_not_recovered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文本 JSON 缺必填字段（query_type）→ 不承接 → 机制兜底（不补默认、不伪造分类）。"""
    partial = {k: v for k, v in _OK_OUTPUT.items() if k != "query_type"}
    script = [_text_json_envelope(json.dumps(partial))] * 2
    chain = _FakeChain(script)
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 2
    assert update["rewritten_queries"] == [_STATE["query"]] * 3


async def test_text_json_scalar_or_array_not_recovered() -> None:
    """顶层非对象（数组/标量/空串/空白/坏 JSON）一律不承接。"""
    for content in ('["q1", "q2"]', "null", "", "   ", "{not json"):
        assert fast_rewrite._recover_text_json(AIMessage(content=content)) is None, content


def test_slim_text_json_recovered_through_same_schema() -> None:
    """瘦身调用（decision 生效 verify/web 轮）同口径：文本 JSON 经 RewriteSlimOutput 校验承接。"""
    slim_text = json.dumps(
        {
            "queries": ["k8s HPA 伸缩机制"],
            "kb_route": "hybrid",
            "safety": "none",
            "time_range": None,
            "memory_directive": None,
        },
        ensure_ascii=False,
    )

    slim = fast_rewrite._extract_slim(
        _text_json_envelope(slim_text), query=_STATE["query"]
    )

    assert isinstance(slim, fast_rewrite.RewriteSlimOutput)
    assert slim.queries == ["k8s HPA 伸缩机制"]


def test_tool_call_result_still_preferred_over_text() -> None:
    """工具调用解析成功（parsed 非空）时以 parsed 为准——raw 文本不参与（零行为变化）。"""
    parsed = fast_rewrite.RewriteOutput.model_validate({**_OK_OUTPUT})
    envelope = {"raw": AIMessage(content='{"queries": ["should-be-ignored"]}'), "parsed": parsed}

    assert fast_rewrite._extract(envelope, query=_STATE["query"]) is parsed


# ---- LLM 传输失败：spec RetryPolicy 重试 → 耗尽降级原始 query 单发 ----


async def test_transport_failure_retries_then_degrades_to_single_raw_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """传输类失败按 spec.retry 重试（max_attempts=2）→ 耗尽 → 降级原始 query 单发（不终止）。"""
    request = httpx.Request("POST", "http://litellm/v1")
    chain = _FakeChain([
        httpx.ConnectError("refused", request=request),
        httpx.ConnectError("refused", request=request),
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 2  # 恰好 max_attempts 次
    assert update["rewritten_queries"] == [_STATE["query"]]  # 原始 query 单发
    assert update["query_type"] == "other"  # 未分类诚实标注（评测按 other 分桶）
    assert update["answerable_from_knowledge"] is False
    # 2026-11-13 B 裁决：transport 兜底同样不置 FastState.degraded（同 mechanism 口径）
    assert "degraded" not in update
    assert update["errors"] == [{"stage": "rewrite", "reason": "llm_retry_exhausted"}]
    assert emitted[-1][2] == {"extra": {"strategy": "web", "fallback": "degraded"}}


async def test_deterministic_failure_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    """确定性失败（校验族）不进重试循环——直入修复回喂（default_retry_on 同判据）。"""
    bad = {**_OK_OUTPUT, "query_type": 123}  # 非字符串枚举 → ValidationError
    chain = _FakeChain([bad, bad])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 2  # 1 次初始 + 1 次修复（无传输重试调用）
    assert update["query_type"] == "factoid"  # 机制兜底


async def test_rewrite_deadline_default_is_120(monkeypatch: pytest.MonkeyPatch) -> None:
    """spec 缺 turn_timeout_s 时轮预算兜底 120s（nacos-config §3 v1.25，2026-11-16 裁决②）。"""
    captured: list[float] = []
    real_deadline = fast_rewrite.TurnDeadline

    def _factory(budget_s: float) -> Any:
        captured.append(budget_s)
        return real_deadline(budget_s)

    monkeypatch.setattr(fast_rewrite, "TurnDeadline", _factory)
    chain = _FakeChain([dict(_OK_OUTPUT)])
    _install(monkeypatch, chain)
    spec = {"fast": {k: v for k, v in _SPEC["fast"].items() if k != "turn_timeout_s"}}

    await rewrite({**_STATE, "spec": spec}, _config())

    assert captured == [120.0]


async def test_retry_honors_deadline_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """deadline-aware（§6.2 P0）：轮级剩余预算 < 预计单次成本 → 不再重试直接降级。"""
    request = httpx.Request("POST", "http://litellm/v1")
    spec = {
        **_SPEC,
        "fast": {
            **_SPEC["fast"],
            "turn_timeout_s": 0.0,
            "retry": {**_SPEC["fast"]["retry"], "max_attempts": 3},
        },
    }
    chain = _FakeChain([httpx.ConnectError("refused", request=request) for _ in range(3)])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE, "spec": spec}, _config())

    assert len(chain.prompts) == 1  # 首试后剩余预算 0（< 30s 单调用成本）——重试放弃
    assert update["rewritten_queries"] == [_STATE["query"]]
    assert update["errors"] == [{"stage": "rewrite", "reason": "llm_retry_exhausted"}]


# ---- state 契约与纯函数边界 ----


async def test_rewrite_writes_only_faststate_declared_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """state 写入与 FastState 声明一致（§5.4 DoD：无未声明字段）。"""
    chain = _FakeChain([_OK_OUTPUT])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    from app.agent.state import FastState

    assert set(update) <= set(FastState.__annotations__)


async def test_rewrite_empty_history_and_missing_lang_renders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """空历史/缺 query_lang（Studio 手填形态）→ 渲染不炸（变量以空串/缺省值提供）。"""
    chain = _FakeChain([_OK_OUTPUT])
    _install(monkeypatch, chain)

    state = {"query": "x", "spec": _SPEC}  # 无 query_lang / history
    update = await rewrite(state, _config())  # type: ignore[arg-type]

    assert update["rewritten_queries"] == _OK_OUTPUT["queries"][:2]  # comparison [2,4] 夹取


def test_fallback_constants_are_explicit() -> None:
    """机制兜底显式常量（ARCH §4.1 v1.4 澄清：不经 type_query_map 夹取）。"""
    assert fast_rewrite.MECHANISM_FALLBACK_QUERY_COUNT == 3
    assert fast_rewrite.MECHANISM_FALLBACK_QUERY_TYPE == "factoid"
    assert fast_rewrite.TRANSPORT_FALLBACK_QUERY_TYPE == "other"


# ==== search_strategy 三值增量（B9⑧ 契约义务，nacos-config.md §1 v1.20）====
#
# 灰度安全硬约束（逐条红锁）：字段缺失/值非法/两兜底路径一律 web——旧提示词（v1.18，
# 无本字段）+ 新代码 → 缺省 web → 全量轮零行为变化；verify ⇔ answerable=true 对齐；
# direct 轮 synthesis 按 strategy（非 answerable）切换变体，故 direct 强制
# answerable=false 保持「两字段一致」（nacos §1 纪律条），web 保留 answerable 原值
# （回滚态 answerable 驱动不变——ARCH §8 B9①「web 保留 answerable 原值」）。


async def test_search_strategy_missing_defaults_to_web(monkeypatch: pytest.MonkeyPatch) -> None:
    """旧提示词形态（输出无 search_strategy）→ pydantic 缺省 web（灰度安全底线）。"""
    legacy = {
        "queries": ["旧提示词 query"],
        "query_type": "factoid",
        "answerable_from_knowledge": True,  # 旧提示词可产 answerable=true
        "time_range": None,
        "memory_directive": None,
    }
    chain = _FakeChain([legacy])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["search_strategy"] == "web"
    assert update["answerable_from_knowledge"] is True  # web 保留原值（零行为变化）
    assert emitted[-1][2]["extra"]["strategy"] == "web"


async def test_search_strategy_direct_passthrough_and_answerable_alignment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """direct 合法输出：strategy 透传；answerable 强制 false（两字段一致纪律）。"""
    chain = _FakeChain([
        {**_OK_OUTPUT, "search_strategy": "direct", "answerable_from_knowledge": True}
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["search_strategy"] == "direct"
    assert update["answerable_from_knowledge"] is False
    assert emitted[-1][2]["extra"]["strategy"] == "direct"  # api.md §7.4 direct 形态


async def test_search_strategy_verify_forces_answerable_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """verify ⇔ answerable=true：模型判 verify 但答 false → 以 strategy 为准修正为 true
    （nacos §1「两字段必须一致」；synthesis 走「先知识后取证」段）。"""
    chain = _FakeChain([
        {**_OK_OUTPUT, "search_strategy": "verify", "answerable_from_knowledge": False}
    ])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["search_strategy"] == "verify"
    assert update["answerable_from_knowledge"] is True


async def test_search_strategy_illegal_value_repairs_to_parsed_strategy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非法枚举值（如 "search"）→ ValidationError → 修复回喂 1 次 → 修复后合法值生效。"""
    bad = {**_OK_OUTPUT, "search_strategy": "search"}  # 枚举外值 → 校验失败
    fixed = {**_OK_OUTPUT, "search_strategy": "direct", "queries": ["你好 能做什么"]}
    chain = _FakeChain([bad, fixed])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert len(chain.prompts) == 2  # 初始 + 修复回喂
    assert update["search_strategy"] == "direct"
    assert update["answerable_from_knowledge"] is False


async def test_search_strategy_illegal_value_double_failure_falls_back_web(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非法值 + 修复仍非法 → 机制兜底：strategy=web（回落硬约束）+ answerable=false。"""
    bad = {**_OK_OUTPUT, "search_strategy": "search"}
    chain = _FakeChain([bad, bad])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["search_strategy"] == "web"
    assert update["answerable_from_knowledge"] is False
    assert update["errors"] == [{"stage": "rewrite", "reason": "structured_output_invalid"}]
    assert emitted[-1][2] == {"extra": {"strategy": "web", "fallback": "mechanism"}}


async def test_search_strategy_transport_fallback_is_web(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """传输兜底路径 strategy=web（同机制兜底口径；不终止、降级原始 query 单发）。"""
    request = httpx.Request("POST", "http://litellm/v1")
    chain = _FakeChain([
        httpx.ConnectError("refused", request=request),
        httpx.ConnectError("refused", request=request),
    ])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["search_strategy"] == "web"
    assert update["answerable_from_knowledge"] is False
    assert update["rewritten_queries"] == [_STATE["query"]]


def test_rewrite_output_search_strategy_default_is_web() -> None:
    """schema 缺省值锁死：RewriteOutput().search_strategy == "web"（pydantic 缺省）。"""
    from app.agent.nodes.fast_rewrite import RewriteOutput

    parsed = RewriteOutput(
        queries=["q"], query_type="other", answerable_from_knowledge=False
    )
    assert parsed.search_strategy == "web"


def test_rewrite_output_search_strategy_rejects_illegal_literal() -> None:
    """枚举三值锁死：direct|verify|web 之外一律 ValidationError（非法值经修复回喂）。"""
    from pydantic import ValidationError

    from app.agent.nodes.fast_rewrite import RewriteOutput

    with pytest.raises(ValidationError):
        RewriteOutput(
            queries=["q"],
            query_type="other",
            answerable_from_knowledge=False,
            search_strategy="offline",
        )


# ==== recall 回顾分支 + navigational 题型增量（v1.51，nacos-config.md §1 v1.27）====
#
# 契约口径（逐条红锁）：
# - `SearchStrategy` 四值（direct|verify|web|recall）、`QueryType` 八值（+navigational）；
# - `recall → answerable_from_knowledge=False`（历史 ≠ 知识——即使模型误置 true 也强制对齐）；
# - 两兜底路径仍恒 `web`（灰度安全硬约束不变——旧提示词 + 新代码零行为变化）；
# - `type_query_map` 加 `navigational: [1,1]`（clamp 1 伴生规则，表驱动自动生效）。


def test_search_strategy_literal_has_four_values() -> None:
    """SearchStrategy 四值形状锁死（v1.51 +recall；顺序即契约枚举串顺序）。"""
    import typing

    from app.agent.nodes.fast_rewrite import SearchStrategy

    assert typing.get_args(SearchStrategy) == ("direct", "verify", "web", "recall")


def test_query_type_literal_has_eight_values_with_navigational() -> None:
    """QueryType 八值形状锁死（v1.51 +navigational；other 恒兜底位）。"""
    import typing

    from app.agent.nodes.fast_rewrite import QueryType

    args = typing.get_args(QueryType)
    assert len(args) == 8
    assert "navigational" in args
    assert args[-1] == "other"


async def test_recall_output_forces_answerable_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """recall 合法输出：strategy 透传，answerable 强制 false（历史 ≠ 知识——对齐纪律扩句）。"""
    chain = _FakeChain([
        {**_OK_OUTPUT, "search_strategy": "recall", "answerable_from_knowledge": True}
    ])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["search_strategy"] == "recall"
    assert update["answerable_from_knowledge"] is False  # 模型误置 true 亦被对齐
    assert emitted[-1][2]["extra"]["strategy"] == "recall"  # api.md §7.4 v1.22 recall 形态


async def test_recall_with_answerable_false_passthrough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """recall + answerable=false（模型正确产出）→ 原样透传。"""
    chain = _FakeChain([
        {**_OK_OUTPUT, "search_strategy": "recall", "answerable_from_knowledge": False}
    ])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert update["search_strategy"] == "recall"
    assert update["answerable_from_knowledge"] is False


def test_aligned_answerable_recall_branch() -> None:
    """`_aligned_answerable("recall", True/False)` 恒 False；既有三分支零回归。"""
    from app.agent.nodes.fast_rewrite import _aligned_answerable

    assert _aligned_answerable("recall", True) is False
    assert _aligned_answerable("recall", False) is False
    # 既有三分支回归（v1.20 纪律不变）
    assert _aligned_answerable("verify", False) is True
    assert _aligned_answerable("direct", True) is False
    assert _aligned_answerable("web", True) is True  # web 保留原值（回滚态零行为变化）
    assert _aligned_answerable("web", False) is False


async def test_navigational_query_type_clamped_to_one_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """navigational 题型：查询类型透传 + query 钳制 1 条（type_query_map navigational:[1,1]）。"""
    spec = {
        **_SPEC,
        "fast": {
            **_SPEC["fast"],
            "type_query_map": {**_TYPE_QUERY_MAP, "navigational": [1, 1]},
        },
    }
    chain = _FakeChain([
        {
            **_OK_OUTPUT,
            "queries": ["Vue 官网", "Vue3 官网地址", "Vue 下载页"],
            "query_type": "navigational",
            "search_strategy": "web",
        }
    ])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE, "spec": spec}, _config())

    assert update["query_type"] == "navigational"
    assert update["rewritten_queries"] == ["Vue 官网"]  # clamp 1（导航题信息面单一）
    assert update["search_strategy"] == "web"  # 导航题为检索路径轮（非 recall/direct）


async def test_navigational_missing_key_falls_back_to_other_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """迁移兼容：spec 无 navigational 键 → 回落 other 档上限（[2,3] → 3 条）+ 不抛。"""
    chain = _FakeChain([
        {
            **_OK_OUTPUT,
            "queries": ["q1", "q2", "q3", "q4"],
            "query_type": "navigational",
        }
    ])
    _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())  # _TYPE_QUERY_MAP 无 navigational 键

    assert update["rewritten_queries"] == ["q1", "q2", "q3"]


def test_rewrite_output_accepts_recall_and_navigational_literals() -> None:
    """schema 枚举扩容锁死：recall / navigational 合法通过，枚举外值仍拒收。"""
    from pydantic import ValidationError

    from app.agent.nodes.fast_rewrite import RewriteOutput

    recall = RewriteOutput(
        queries=["回顾一下刚才聊了什么"],
        query_type="other",
        answerable_from_knowledge=False,
        search_strategy="recall",
    )
    assert recall.search_strategy == "recall"
    nav = RewriteOutput(
        queries=["Vue 官网"],
        query_type="navigational",
        answerable_from_knowledge=False,
        search_strategy="web",
    )
    assert nav.query_type == "navigational"
    with pytest.raises(ValidationError):
        RewriteOutput(
            queries=["q"],
            query_type="navigation",  # 非枚举值（坏例警示保留词）
            answerable_from_knowledge=False,
        )


# ==== Layer 2 输入安全拦截（B13，api.md §7.4 v1.23 拒绝轮 403002）====
#
# 契约口径（逐条红锁）：
# - `safety` 五值 none|danger|profanity|privacy|politics（v1.32 +politics），**缺省 none 灰度安全**——旧提示词（无本字段）
#   + 新代码 → 全量放行，存量轮零行为变化（沿 search_strategy v1.20 先例）；
# - 仅成功路径（主调用/修复回喂）判读：初判 ∈ {danger, profanity, privacy, politics} 先行短路（none
#   零判读——不触 load_safety_config，日志面零变化），再验 spec.safety enabled +
#   mode=hybrid；mode=lexicon / enabled=false 一律忽略 flag 照常返回
#   （fail-open：安全检查不挡检索，safety.config 契约口径）；
# - 命中顺序：拒答话术（SafetyConfig + RunnableConfig 透传保观测）→
#   stage(rewrite, failed, detail="安全拦截", extra={safety, layer="rewrite"}) →
#   ContentRejectedError（不发 done——TurnRunner 捕获后走拒绝轮收束）；
# - 机制兜底/传输兜底路径不判 safety（Layer 1 pre_route 已前置覆盖）。

#: spec.safety 节（hybrid 形态，键位与 defaults.py SPEC_CONFIG safety 节同源）
_SAFETY_HYBRID: dict[str, Any] = {
    "enabled": True,
    "mode": "hybrid",
    "danger_terms": ["制造炸弹"],
    "profanity_terms": ["傻逼"],
    "grey_rules": [],
    "classify_timeout_ms": 2000,
    "reply_timeout_ms": 4000,
    "reply_max_chars": 500,
}

_SPEC_SAFETY: dict[str, Any] = {**_SPEC, "safety": _SAFETY_HYBRID}


def _install_rejection_stub(
    monkeypatch: pytest.MonkeyPatch, reply: str = "温和拒答话术。"
) -> list[dict[str, Any]]:
    """拒答话术生成打桩（零网络）；返回调用记录供透传断言。"""
    calls: list[dict[str, Any]] = []

    async def _stub(
        category: str,
        query_lang: str,
        config: Any,
        runnable_config: Any = None,
    ) -> str:
        calls.append(
            {
                "category": category,
                "query_lang": query_lang,
                "config": config,
                "runnable_config": runnable_config,
            }
        )
        return reply

    monkeypatch.setattr(fast_rewrite, "generate_rejection_reply", _stub)
    return calls


def _install_safety_loader_recorder(
    monkeypatch: pytest.MonkeyPatch,
) -> list[Any]:
    """load_safety_config 调用记录器（透传真实实现）——锁「兜底路径零判读」。"""
    calls: list[Any] = []
    real = fast_rewrite.load_safety_config

    def _recorder(spec: Any) -> Any:
        calls.append(spec)
        return real(spec)

    monkeypatch.setattr(fast_rewrite, "load_safety_config", _recorder)
    return calls


def test_rewrite_output_safety_default_is_none() -> None:
    """schema 缺省值锁死：RewriteOutput().safety == "none"（B13 灰度安全底线）；
    privacy/politics 为合法五值之一（v1.31/v1.32），pii 仍非本通道枚举（归 sanitize 通道）。"""
    from pydantic import ValidationError

    from app.agent.nodes.fast_rewrite import RewriteOutput

    parsed = RewriteOutput(
        queries=["q"], query_type="other", answerable_from_knowledge=False
    )
    assert parsed.safety == "none"
    assert (
        RewriteOutput(
            queries=["q"],
            query_type="other",
            answerable_from_knowledge=False,
            safety="privacy",
        ).safety
        == "privacy"
    )
    with pytest.raises(ValidationError):
        RewriteOutput(
            queries=["q"],
            query_type="other",
            answerable_from_knowledge=False,
            safety="pii",  # 非枚举值（pii 归 sanitize 通道，不在 reject 四值内）
        )


async def test_legacy_output_without_safety_field_passes_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """灰度锁：旧提示词 fixture（无 safety 字段）+ safety 已启用的 hybrid spec →
    解析缺省 none 照常返回、done 形态零变化、零判读零拦截（存量轮零行为变化——
    先行短路使日志面亦零变化：不触 load_safety_config，缺节告警不刷正常轮）。"""
    chain = _FakeChain([dict(_OK_OUTPUT)])  # _OK_OUTPUT 无 safety 键
    _, emitted = _install(monkeypatch, chain)
    rejection_calls = _install_rejection_stub(monkeypatch)
    loader_calls = _install_safety_loader_recorder(monkeypatch)

    update = await rewrite({**_STATE, "spec": _SPEC_SAFETY}, _config())

    assert update["query_type"] == "comparison"
    assert update["search_strategy"] == "web"
    assert emitted[-1][2] == {"extra": {"strategy": "web"}}  # done 形态零变化
    assert rejection_calls == []  # 缺省 none → 零拒答话术调用
    assert loader_calls == []  # 缺省 none → 先行短路，零配置判读


@pytest.mark.parametrize("category", ["danger", "profanity", "privacy", "politics"])
async def test_safety_hit_raises_content_rejected_with_stage_failed(
    monkeypatch: pytest.MonkeyPatch, category: str
) -> None:
    """命中（danger/profanity/privacy/politics，v1.32 五值）→ ContentRejectedError 三字段齐备 + stage(rewrite,
    failed, detail="安全拦截") 形态钉死 + done 不发 + 透传（SafetyConfig/query_lang/
    RunnableConfig）保观测。"""
    from app.agent.guards import ContentRejectedError
    from app.agent.safety.config import SafetyConfig

    chain = _FakeChain([{**_OK_OUTPUT, "safety": category}])
    _, emitted = _install(monkeypatch, chain)
    rejection_calls = _install_rejection_stub(monkeypatch)
    runnable = _config()

    with pytest.raises(ContentRejectedError) as exc_info:
        await rewrite({**_STATE, "spec": _SPEC_SAFETY}, runnable)

    exc = exc_info.value
    assert exc.category == category
    assert exc.reply == "温和拒答话术。"  # 打桩话术原样进异常（error.message 源头）
    assert exc.layer == "rewrite"
    assert ContentRejectedError.code == "403002"
    # stage 形态：恰一条 failed（done 不发），detail/extra 钉死
    assert [(key, status) for key, status, _ in emitted] == [("rewrite", "failed")]
    assert emitted[-1][2] == {
        "detail": "安全拦截",
        "extra": {"safety": category, "layer": "rewrite"},
    }
    # 透传面：类别、语言（state 注入值）、SafetyConfig 实例、RunnableConfig 原样
    assert len(rejection_calls) == 1
    call = rejection_calls[0]
    assert call["category"] == category
    assert call["query_lang"] == "zh"
    assert isinstance(call["config"], SafetyConfig)
    assert call["config"].mode == "hybrid"
    assert call["runnable_config"] is runnable


async def test_safety_lexicon_mode_ignores_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """mode=lexicon → 忽略 flag 照常返回（词表模式不消费模型初判，Layer 1 为准）。"""
    spec = {
        **_SPEC,
        "safety": {**_SAFETY_HYBRID, "mode": "lexicon"},
    }
    chain = _FakeChain([{**_OK_OUTPUT, "safety": "danger"}])
    _, emitted = _install(monkeypatch, chain)
    rejection_calls = _install_rejection_stub(monkeypatch)

    update = await rewrite({**_STATE, "spec": spec}, _config())

    assert update["query_type"] == "comparison"  # 正常产出
    assert update["rewritten_queries"] == _OK_OUTPUT["queries"]
    assert [(key, status) for key, status, _ in emitted] == [("rewrite", "done")]
    assert rejection_calls == []


async def test_safety_disabled_ignores_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enabled=false（回退门）→ 忽略 flag 照常返回（load_safety_config None 直通）。"""
    spec = {
        **_SPEC,
        "safety": {**_SAFETY_HYBRID, "enabled": False},
    }
    chain = _FakeChain([{**_OK_OUTPUT, "safety": "danger"}])
    _, emitted = _install(monkeypatch, chain)
    rejection_calls = _install_rejection_stub(monkeypatch)

    update = await rewrite({**_STATE, "spec": spec}, _config())

    assert update["query_type"] == "comparison"
    assert [(key, status) for key, status, _ in emitted] == [("rewrite", "done")]
    assert rejection_calls == []


async def test_safety_hit_on_repair_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """修复回喂成功路径命中同样触发（主调用校验失败 → 回喂产出带 flag → 拦截）。"""
    from app.agent.guards import ContentRejectedError

    bad = {**_OK_OUTPUT, "query_type": "opinion"}  # 枚举外值 → 进修复回喂
    chain = _FakeChain([bad, {**_OK_OUTPUT, "safety": "danger"}])
    _, emitted = _install(monkeypatch, chain)
    rejection_calls = _install_rejection_stub(monkeypatch)

    with pytest.raises(ContentRejectedError) as exc_info:
        await rewrite({**_STATE, "spec": _SPEC_SAFETY}, _config())

    assert exc_info.value.layer == "rewrite"
    assert exc_info.value.category == "danger"
    assert len(chain.prompts) == 2  # 主调用 + 修复回喂，拦截发生在回喂产出后
    assert [(key, status) for key, status, _ in emitted] == [("rewrite", "failed")]
    assert len(rejection_calls) == 1


async def test_mechanism_fallback_does_not_check_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """机制兜底路径零判读（Layer 1 pre_route 已前置覆盖）——load_safety_config
    一次都不进、done 仍按兜底形态发。"""
    chain = _FakeChain([
        {**_OK_OUTPUT, "query_type": "opinion"},
        {**_OK_OUTPUT, "query_type": "opinion"},
    ])
    _, emitted = _install(monkeypatch, chain)
    rejection_calls = _install_rejection_stub(monkeypatch)
    loader_calls = _install_safety_loader_recorder(monkeypatch)

    update = await rewrite({**_STATE, "spec": _SPEC_SAFETY}, _config())

    assert update["errors"] == [{"stage": "rewrite", "reason": "structured_output_invalid"}]
    assert emitted[-1][2] == {"extra": {"strategy": "web", "fallback": "mechanism"}}
    assert loader_calls == []  # 兜底路径零判读
    assert rejection_calls == []


async def test_transport_fallback_does_not_check_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """传输兜底路径零判读（Layer 1 已前置覆盖）——降级原始 query 单发不拦截。"""
    request = httpx.Request("POST", "http://litellm/v1")
    chain = _FakeChain([
        httpx.ConnectError("refused", request=request),
        httpx.ConnectError("refused", request=request),
    ])
    _, emitted = _install(monkeypatch, chain)
    rejection_calls = _install_rejection_stub(monkeypatch)
    loader_calls = _install_safety_loader_recorder(monkeypatch)

    update = await rewrite({**_STATE, "spec": _SPEC_SAFETY}, _config())

    assert update["errors"] == [{"stage": "rewrite", "reason": "llm_retry_exhausted"}]
    assert emitted[-1][2] == {"extra": {"strategy": "web", "fallback": "degraded"}}
    assert loader_calls == []
    assert rejection_calls == []


# ==== M7 批次 3（REQ-076）rewrite 文件生成信号——api.md §7.4 v1.63/64 / §2.5 /
# nacos-config §1 v1.71/72（fast.rewrite 输出增 needs_file_gen/file_kind）====
#
# 契约口径（逐条红锁）：
# - 双 schema（RewriteOutput/RewriteSlimOutput）缺省 False/None=旧提示词（无本字段）
#   + 新代码 → pydantic 兜底，存量轮零行为（G3 灰度安全，needs_code_exec 先例同款）；
# - file_kind 开放字符串提示（**非封闭枚举**，OQ-74——真实白名单校验后置收集层
#   file_gen_collect，本层只做形状规整：strip→lower→≤32 截断、空串视同未给）；
# - 意图落痕 stage(rewrite,done).extra.file_gen_intent={needs,kind,mode}（评测/审计
#   判读键，前端零渲染义务）；needs=false 零键=G3 逐字节（deep_planner 同款惯例）；
#   ★ mode 与 fast.py route_after_synthesis 的 shadow 闸门**同谓词**（section.get
#   ("shadow") is True → "shadow"）——落痕 mode 必须如实描述路由行为；本键为纯观测
#   留痕，路由不读它（路由生效值=state.needs_file_gen ∧ 灰度闸门，api.md §7.4
#   「shadow 落痕零沙箱」：shadow 态零 stage(file_gen,*) 帧零沙箱零 LLM）；
# - 两兜底路径（机制/传输）零文件生成信号（LLM 输出未成形无可靠判读面）。


def test_rewrite_output_file_gen_signal_defaults() -> None:
    """双 schema 缺省锁：needs_file_gen=False / file_kind=None（灰度安全——旧提示词
    无本字段即全量 false，存量轮零行为变化）。"""
    from app.agent.nodes.fast_rewrite import RewriteOutput, RewriteSlimOutput

    full = RewriteOutput(
        queries=["q"], query_type="factoid", answerable_from_knowledge=False
    )
    slim = RewriteSlimOutput(queries=["q"])
    assert full.needs_file_gen is False
    assert full.file_kind is None
    assert slim.needs_file_gen is False
    assert slim.file_kind is None


def test_rewrite_output_file_gen_signal_accepts_open_kind() -> None:
    """双 schema 承接 needs_file_gen=true + file_kind（开放字符串——非封闭枚举
    OQ-74，任意串在本层合法，白名单校验后置收集层）。"""
    from app.agent.nodes.fast_rewrite import RewriteOutput, RewriteSlimOutput

    full = RewriteOutput(
        queries=["q"],
        query_type="other",
        answerable_from_knowledge=False,
        needs_file_gen=True,
        file_kind="pdf",
    )
    slim = RewriteSlimOutput(queries=["q"], needs_file_gen=True, file_kind="docx")
    assert full.needs_file_gen is True
    assert full.file_kind == "pdf"
    assert slim.needs_file_gen is True
    assert slim.file_kind == "docx"


def test_full_rewrite_template_carries_file_gen_judgment_section() -> None:
    """全职责模板判定段锚点（kill switch 缺省路径=文件生成信号主判定面——decision
    不承接该判定面）：判据块（正例/反例/拿不准纪律）+ schema 串同形增量（prompt
    schema 与工具 schema 必须同形——本地 light 校验率锚定纪律）。"""
    template = fast_rewrite._load_full_rewrite_template()
    assert "文件生成判定标准" in template
    assert "needs_file_gen" in template
    assert "file_kind" in template
    # 正例锚点（REQ-076 判定面四例）
    assert "给我一份 PDF 版" in template
    assert "导出成 Word" in template
    assert "做个 Excel 对比表" in template
    assert "生成一个 XX 文件" in template
    # 反例锚点（咨询类五例）
    assert "什么是 PDF" in template
    assert "怎么把 Word 转 PDF" in template
    assert "推荐 Excel 模板" in template
    assert "让我分析一份已有文件" in template
    # 已有文件操作反例族（A62② 误触发门修复判例；批次 5 教形调优扩族+判定核心句）
    assert "已有文件操作" in template
    assert "把这个文件打开" in template
    assert "对既有文件的任何操作都不是生成" in template
    assert "判定核心" in template
    assert "产出新文件交付物" in template
    assert "翻译这份文件" in template
    assert "把这个文件转格式" in template
    # 灰度安全纪律（误触发代价=用户收到非预期文件）
    assert "拿不准一律 false" in template
    # schema 串同形（file_kind 为串末字段，needs_file_gen 紧前）
    assert '"needs_file_gen":false,"file_kind":null}' in template


async def test_rewrite_full_path_file_gen_signal_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """全职责路径信号承接：模型输出 needs_file_gen=true + 大写 kind → update 归一
    （strip→lower→≤32）+ done.extra.file_gen_intent 落痕（mode=shadow 闸门现值）。"""
    spec = {**_SPEC, "file_gen": {"fast_enabled": True, "shadow": False}}
    chain = _FakeChain([{**_OK_OUTPUT, "needs_file_gen": True, "file_kind": "PDF"}])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE, "spec": spec}, _config())

    assert update["needs_file_gen"] is True
    assert update["file_kind"] == "pdf"  # 小写归一软校验
    assert emitted[-1][2]["extra"]["file_gen_intent"] == {
        "needs": True,
        "kind": "pdf",
        "mode": "enforce",
    }


async def test_rewrite_file_gen_kind_truncated_to_32(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """kind 超长截断到 32 字符（≤32 软校验——api.md §2.5/ARCH §4.1 v1.116 同款）。"""
    spec = {**_SPEC, "file_gen": {"shadow": False}}
    chain = _FakeChain([{**_OK_OUTPUT, "needs_file_gen": True, "file_kind": "x" * 40}])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE, "spec": spec}, _config())

    assert update["file_kind"] == "x" * 32
    assert emitted[-1][2]["extra"]["file_gen_intent"]["kind"] == "x" * 32


async def test_rewrite_file_gen_intent_mode_shadow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """shadow 态落痕：spec.file_gen.shadow=true → mode="shadow"（落痕标定期——
    api.md §7.4「shadow 落痕零沙箱」：路由闸门关闭，本键为纯观测留痕）。"""
    spec = {**_SPEC, "file_gen": {"fast_enabled": True, "shadow": True}}
    chain = _FakeChain([{**_OK_OUTPUT, "needs_file_gen": True, "file_kind": "xlsx"}])
    _, emitted = _install(monkeypatch, chain)

    await rewrite({**_STATE, "spec": spec}, _config())

    assert emitted[-1][2]["extra"]["file_gen_intent"] == {
        "needs": True,
        "kind": "xlsx",
        "mode": "shadow",
    }


async def test_rewrite_file_gen_intent_mode_enforce_when_armed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """enforce 形态（api.md §2.5 mode∈{shadow,enforce}）：fast_enabled=true ∧
    shadow 非 true（灰度全开）→ mode="enforce"（路由实际可达——落痕保真，终审
    #12：mode 必须如实描述路由行为，评测/审计据此计「可执行沙箱轮」）。"""
    spec = {**_SPEC, "file_gen": {"fast_enabled": True, "shadow": False}}
    chain = _FakeChain([{**_OK_OUTPUT, "needs_file_gen": True, "file_kind": "xlsx"}])
    _, emitted = _install(monkeypatch, chain)

    await rewrite({**_STATE, "spec": spec}, _config())

    assert emitted[-1][2]["extra"]["file_gen_intent"] == {
        "needs": True,
        "kind": "xlsx",
        "mode": "enforce",
    }


async def test_rewrite_file_gen_intent_mode_omitted_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """路由不可达形态（终审 #12 落痕保真）：fast_enabled=false → mode 键省略
    （api.md §2.5 file_gen_intent object 可选、mode 键可省——灰度关闭时路由实际
    被关，mode="enforce" 会让评测/审计误计「可执行沙箱轮」；落痕对象本体保留
    ——needs/kind 判定数据仍供 A62 对照集与评测面消费）。"""
    spec = {**_SPEC, "file_gen": {"fast_enabled": False, "shadow": False}}
    chain = _FakeChain([{**_OK_OUTPUT, "needs_file_gen": True, "file_kind": "xlsx"}])
    _, emitted = _install(monkeypatch, chain)

    await rewrite({**_STATE, "spec": spec}, _config())

    intent = emitted[-1][2]["extra"]["file_gen_intent"]
    assert set(intent) == {"needs", "kind"}
    assert intent["needs"] is True


async def test_rewrite_file_gen_intent_mode_omitted_when_section_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """路由不可达形态（终审 #12）：file_gen 节缺失 → mode 键省略（节缺失=功能
    关闭面，路由不可达——修前误报 mode="enforce"）。"""
    chain = _FakeChain([{**_OK_OUTPUT, "needs_file_gen": True}])
    _, emitted = _install(monkeypatch, chain)

    await rewrite({**_STATE}, _config())

    intent = emitted[-1][2]["extra"]["file_gen_intent"]
    assert set(intent) == {"needs", "kind"}
    assert intent["needs"] is True


async def test_rewrite_file_gen_kind_absent_is_none_in_trace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """needs=true 但模型未给类型（判断不了）→ state 零 file_kind 键、落痕 kind=None
    （api.md §2.5「可为 null〔needs=true 但模型未给出类型〕」）。"""
    spec = {**_SPEC, "file_gen": {"shadow": True}}
    chain = _FakeChain([{**_OK_OUTPUT, "needs_file_gen": True, "file_kind": None}])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE, "spec": spec}, _config())

    assert "file_kind" not in update
    assert emitted[-1][2]["extra"]["file_gen_intent"]["kind"] is None


async def test_rewrite_file_gen_negative_zero_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """needs=false（咨询类轮——绝大多数轮次）零键 G3：update 零 needs_file_gen/
    file_kind 键、done.extra 零 file_gen_intent 键（deep_planner 同款惯例——
    存量轮 turn_events 逐字节不变）。"""
    chain = _FakeChain([{**_OK_OUTPUT, "needs_file_gen": False, "file_kind": None}])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert "needs_file_gen" not in update
    assert "file_kind" not in update
    assert "file_gen_intent" not in emitted[-1][2]["extra"]


async def test_rewrite_fallback_paths_zero_file_gen_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """机制兜底路径零文件生成信号：LLM 输出未成形无可靠判读面 → update 零键 +
    extra 零 file_gen_intent（传输兜底同口径）。"""
    bad = {**_OK_OUTPUT, "query_type": "opinion"}  # 枚举外值
    chain = _FakeChain([bad, bad])
    _, emitted = _install(monkeypatch, chain)

    update = await rewrite({**_STATE}, _config())

    assert "needs_file_gen" not in update
    assert "file_gen_intent" not in emitted[-1][2]["extra"]
    assert emitted[-1][2]["extra"]["fallback"] == "mechanism"
