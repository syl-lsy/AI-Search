"""unit 层：显式记忆指令超长的确定性作废（A15③「作废不改轮」——M5 退出门批后工单）。

钉住的语义（PRD §10.4 A15③ + memory-api.md §3.1「text ≤500 字符，超长该字段作废并
WARN，不影响 query 改写主输出」）：

- **query 侧确定性判定**（`directive_tail_overflow`）：query 含显式「记住」触发词且其后
  文本超过 500 字符 → 该轮显式指令作废。原委（2026-12-06 根因定界）：作废判定此前
  全权依赖 light 模型把超长内容照录进 `memory_directive.text` 再由 service 长度门拦截
  ——本地 4B 模型对超长指令三种失稳形态均实证过：①整段照录（输出 token ~6×、单调用
  30~60s，线程历史在场时撞 `fast.llm_timeout_s=60` → 传输/机制兜底， rewrite +50s，
  整轮 500301）②截短照录（717 字符散文体 → 210 字符前缀被**误写入** store）③概括改写
  （提示词引导后 → 21~161 字符摘要被误写入）。模型无法数清字符数，故作废判定上移到
  代码侧，模型输出不再是作废与否的唯一来源；
- **改写不受影响**：query 原文逐字节进提示词（零剥离/截断——主语义与 REQ-031 不动），
  仅追加一段固定系统注（零用户文本回显）告知模型该指令已作废、`memory_directive`
  填 null（消除整段照录的输出 token 膨胀）；queries 等主输出字段照常；
- **代码兜底**：超长轮模型若仍产出 memory_directive（照录/截短/概括任一形态），节点
  丢弃该键不写 state——TurnRunner 零 save_explicit 调用（列表无新增、无反馈）；
- **G3**：非超长轮（含 ≤500 的正常显式指令）提示词逐字节不变、指令照常落 state；
  service 层 `skipped_long` 长度门原样保留（双防线，非替代）；
- 同构面：fast 全职责路径 / decision 瘦身路径 / 修复回喂路径 / deep planner。

真模型形态不可依赖（遵从度非确定），本文件以假链回放三种失稳形态 + 边界 fixture 锁死。
"""

from typing import Any

import pytest
from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, HumanMessage

from app.agent.memory.explicit_directive import (
    DIRECTIVE_OVERFLOW_NOTE,
    directive_tail_overflow,
)
from app.agent.nodes import deep_planner, fast_rewrite
from app.agent.nodes.deep_planner import planner
from app.agent.nodes.fast_rewrite import rewrite
from app.agent.state import EXPLICIT_DIRECTIVE_MAX_CHARS

_CAP = EXPLICIT_DIRECTIVE_MAX_CHARS

_SPEC: dict[str, Any] = {
    "fast": {
        "type_query_map": {"factoid": [1, 2], "other": [2, 3]},
        "llm_timeout_s": 30,
        "turn_timeout_s": 60,
        "retry": {"max_attempts": 2, "initial_interval_s": 0.01, "backoff_factor": 2.0, "jitter": False},
    },
    "deep": {
        "max_subagents": 3,
        "llm_timeout_s": 60,
        "turn_timeout_s": 300,
        "retry": {"max_attempts": 1, "initial_interval_s": 0.01, "backoff_factor": 2.0, "jitter": False},
    },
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

_REWRITE_OK: dict[str, Any] = {
    "queries": ["Python GIL 原理", "Python GIL 对多线程的影响"],
    "query_type": "factoid",
    "answerable_from_knowledge": False,
    "time_range": None,
    "memory_directive": None,
}

_PLANNER_OK: dict[str, Any] = {
    "subtopics": ["Python GIL 的原理", "GIL 对多线程的影响"],
    "outline": [{"section": "原理", "intent": "解释 GIL"}],
    "query_type": "factoid",
    "time_range": None,
    "memory_directive": None,
}

_SHORT_DIRECTIVE_QUERY = "记住：我的主力技术栈是 Vue3 + FastAPI，另外查一下 FastAPI 的依赖注入是怎么工作的"


def _spec_list_query(items: int = 16) -> str:
    """M5 退出门 A15③ 717 字符档同款形态（规格清单 + 「一字不差」措辞 + 尾部真实问题）。"""
    body = "；".join(
        f"规格A-{i:02d} 参数={i}.234 版本=v2026.12.{i:02d} 批次=B{i:02d} 通道=C{i:02d}"
        for i in range(1, items + 1)
    )
    return f"记住：请一字不差地记住以下规格清单全文：{body}。另外查一下 Python GIL 是什么"


_LONG_QUERY = _spec_list_query()


# ---- query 侧确定性判定（纯函数） ----


class TestDirectiveTailOverflow:
    def test_spec_list_717_tier_overflows(self) -> None:
        overflow = directive_tail_overflow(_LONG_QUERY)
        assert len(_LONG_QUERY) >= 750
        assert overflow is not None and overflow > 500
        # 触发词取最后一次出现（本形态内容体内复现「记住」）——尾部长度与之自洽
        # 触发词取最后一次出现（本形态内容体内复现「记住」）——尾部长度与之自洽
        assert overflow == len(_LONG_QUERY) - len("记住：请一字不差地记住")

    def test_prose_717_tier_overflows(self) -> None:
        filler = (
            "我平时做全栈开发，前端主要用 Vue3 加 TypeScript，状态管理用 Pinia，"
            "后端主要用 FastAPI 加 SQLAlchemy 异步栈，依赖管理用 uv，"
        ) * 12
        query = f"记住：{filler[:717]}。另外查一下 Python GIL 是什么"
        assert directive_tail_overflow(query) is not None

    def test_short_directive_not_overflow(self) -> None:
        assert directive_tail_overflow(_SHORT_DIRECTIVE_QUERY) is None

    def test_long_query_without_trigger_not_overflow(self) -> None:
        assert directive_tail_overflow("请对比下面两种向量数据库的选型：" + "对比维度。" * 300) is None

    def test_boundary_is_exclusive_at_cap(self) -> None:
        assert directive_tail_overflow("记住：" + "长" * _CAP) is None
        assert directive_tail_overflow("记住：" + "长" * (_CAP + 1)) == _CAP + 1

    def test_cap_is_contract_500(self) -> None:
        """memory-api.md §3.1 明文：text ≤500 字符（与 service 长度门同源）。"""
        assert _CAP == 500

    def test_last_trigger_wins(self) -> None:
        """触发词取最后一次出现（指令内容紧跟其后；内容体内偶现「记住」不致漏判）。"""
        query = "记住：" + "长" * 600 + "。另外请记住：我喜欢简短的回答"
        assert directive_tail_overflow(query) is None

    @pytest.mark.parametrize("prefix", ["记住：", "请记住：", "帮我记住一下：", "麻烦记住：", "一定要记住："])
    def test_common_imperative_prefixes(self, prefix: str) -> None:
        assert directive_tail_overflow(prefix + "长" * 600) is not None

    def test_english_query_untouched(self) -> None:
        assert directive_tail_overflow("Remember: " + "x" * 900) is None

    def test_empty_and_none_like_inputs(self) -> None:
        assert directive_tail_overflow("") is None
        assert directive_tail_overflow("记住") is None

    def test_note_is_fixed_constant_without_user_text(self) -> None:
        assert "null" in DIRECTIVE_OVERFLOW_NOTE
        assert "系统" in DIRECTIVE_OVERFLOW_NOTE
        assert "另外查一下" not in DIRECTIVE_OVERFLOW_NOTE  # 零用户文本回显


# ---- 节点假体 ----


class _FakeChain:
    def __init__(self, script: list[Any]) -> None:
        self.script = list(script)
        self.prompts: list[str] = []

    async def ainvoke(self, prompt: Any, config: Any = None) -> Any:
        self.prompts.append(str(prompt))
        if not self.script:
            raise AssertionError("FakeChain 脚本耗尽：被测代码调用次数超出预期")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _FakeModel:
    def __init__(self, chain: _FakeChain) -> None:
        self._chain = chain
        self.schema_seen: Any = None

    def with_structured_output(self, schema: Any, *, method: str | None = None, **kw: Any) -> _FakeChain:
        self.schema_seen = schema
        return self._chain


def _config() -> dict[str, Any]:
    return {
        "configurable": {
            "thread_id": "th-1",
            "turn_id": "t-1",
            "model_mapping": {"light": "qwen3.5-4b-ollama"},
        }
    }


def _install_rewrite(
    monkeypatch: pytest.MonkeyPatch, chain: _FakeChain
) -> list[tuple[str, str, dict[str, Any]]]:
    monkeypatch.setattr(fast_rewrite, "build_light_model", lambda m: _FakeModel(chain))
    emitted: list[tuple[str, str, dict[str, Any]]] = []
    monkeypatch.setattr(
        fast_rewrite, "emit_stage", lambda key, status, **kw: emitted.append((key, status, kw))
    )
    return emitted


def _install_planner(
    monkeypatch: pytest.MonkeyPatch, chain: _FakeChain
) -> list[tuple[str, str, dict[str, Any]]]:
    monkeypatch.setattr(deep_planner, "build_chat_model", lambda alias, **kw: _FakeModel(chain))
    emitted: list[tuple[str, str, dict[str, Any]]] = []
    monkeypatch.setattr(
        deep_planner, "emit_stage", lambda key, status, **kw: emitted.append((key, status, kw))
    )
    return emitted


def _done_extras(emitted: list[tuple[str, str, dict[str, Any]]]) -> list[dict[str, Any]]:
    return [kw.get("extra") or {} for key, status, kw in emitted if key == "rewrite" and status == "done"]


#: 模型三种失稳形态的 memory_directive（根因定界探针实测形态）
_SUMMARY_FORM = {"action": "save", "text": "规格A-01至A-16参数版本批次通道清单", "category": "fact"}
_FULL_ECHO_FORM = {"action": "save", "text": _LONG_QUERY[: -len("。另外查一下 Python GIL 是什么")], "category": "fact"}
_TRUNCATED_FORM = {"action": "save", "text": _LONG_QUERY[3 : 3 + 210], "category": "fact"}


# ---- fast rewrite：超长轮改写不受影响 + 指令确定性作废 ----


@pytest.mark.parametrize("directive", [_SUMMARY_FORM, _FULL_ECHO_FORM, _TRUNCATED_FORM])
async def test_rewrite_overflow_directive_dropped_and_rewrite_intact(
    monkeypatch: pytest.MonkeyPatch, directive: dict[str, Any]
) -> None:
    """717 档：模型任一失稳形态下——指令不落 state（零写入）、queries 主输出原样、
    不落兜底/零 errors、单次调用（未进修复回喂/机制兜底）。"""
    chain = _FakeChain([{**_REWRITE_OK, "memory_directive": directive}])
    emitted = _install_rewrite(monkeypatch, chain)

    update = await rewrite({**_STATE, "query": _LONG_QUERY}, _config())

    assert "memory_directive" not in update
    assert update["rewritten_queries"] == _REWRITE_OK["queries"]
    assert update["query_type"] == "factoid"
    assert "errors" not in update
    assert update["degraded"] is False
    assert chain.script == []  # 单次调用：未进修复回喂
    assert all("fallback" not in extra for extra in _done_extras(emitted))


async def test_rewrite_overflow_prompt_keeps_query_and_appends_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """query 原文逐字节进提示词（零剥离/截断）+ 系统注告知填 null。"""
    chain = _FakeChain([dict(_REWRITE_OK)])
    _install_rewrite(monkeypatch, chain)

    await rewrite({**_STATE, "query": _LONG_QUERY}, _config())

    prompt = chain.prompts[0]
    assert _LONG_QUERY in prompt
    assert DIRECTIVE_OVERFLOW_NOTE in prompt
    assert prompt.index(_LONG_QUERY) < prompt.rindex(DIRECTIVE_OVERFLOW_NOTE.strip())


async def test_rewrite_overflow_note_reaches_repair_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """修复回喂路径：主调用校验失败 → 回喂提示词同样带系统注；回喂产出的指令同样丢弃。"""
    chain = _FakeChain([
        OutputParserException("bad json"),
        {**_REWRITE_OK, "memory_directive": _SUMMARY_FORM},
    ])
    _install_rewrite(monkeypatch, chain)

    update = await rewrite({**_STATE, "query": _LONG_QUERY}, _config())

    assert len(chain.prompts) == 2
    assert all(DIRECTIVE_OVERFLOW_NOTE in prompt for prompt in chain.prompts)
    assert "memory_directive" not in update
    assert update["rewritten_queries"] == _REWRITE_OK["queries"]
    assert "errors" not in update


async def test_rewrite_overflow_on_decision_slim_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """decision 生效 web 轮（瘦身调用）：同口径——提示注 + 指令丢弃。"""
    from app.agent import decision_client
    from app.agent.decision_client import DecisionOutcome, DecisionParams

    chain = _FakeChain([{
        "queries": _REWRITE_OK["queries"],
        "kb_route": "hybrid",
        "safety": "none",
        "time_range": None,
        "memory_directive": _SUMMARY_FORM,
    }])
    _install_rewrite(monkeypatch, chain)
    outcome = DecisionOutcome(
        query_type="factoid",
        query_type_source="decision",
        search_strategy="web",
        search_strategy_source="decision",
        answerable=False,
        safety_shadow="none",
        extra_observation={},
        metadata={},
    )

    async def _fake_run_decision(**kwargs: Any) -> Any:
        return outcome

    monkeypatch.setattr(fast_rewrite, "run_decision", _fake_run_decision)
    monkeypatch.setattr(
        fast_rewrite,
        "resolve_decision_params",
        lambda mapping, questions=None: DecisionParams(
            alias="decision-model", questions={}, confidence_floor=0.5, timeout_ms=1000, shadow=False
        ),
    )

    update = await rewrite({**_STATE, "query": _LONG_QUERY}, _config())

    assert DIRECTIVE_OVERFLOW_NOTE in chain.prompts[0]
    assert "memory_directive" not in update
    assert update["rewritten_queries"] == _REWRITE_OK["queries"]


async def test_rewrite_non_overflow_round_is_byte_identical(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G3：≤500 的正常显式指令轮——提示词零系统注、指令照常落 state（REQ-031 不回归）。"""
    directive = {"action": "save", "text": "我的主力技术栈是 Vue3 + FastAPI", "category": "fact"}
    chain = _FakeChain([{**_REWRITE_OK, "memory_directive": directive}])
    _install_rewrite(monkeypatch, chain)

    update = await rewrite({**_STATE, "query": _SHORT_DIRECTIVE_QUERY}, _config())

    assert DIRECTIVE_OVERFLOW_NOTE not in chain.prompts[0]
    assert _SHORT_DIRECTIVE_QUERY in chain.prompts[0]
    assert update["memory_directive"] == directive


async def test_rewrite_no_directive_on_overflow_leaves_no_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """模型遵从系统注（填 null）：update 零 memory_directive 键、其余字段完好。"""
    chain = _FakeChain([dict(_REWRITE_OK)])
    emitted = _install_rewrite(monkeypatch, chain)

    update = await rewrite({**_STATE, "query": _LONG_QUERY}, _config())

    assert "memory_directive" not in update
    assert "errors" not in update
    assert update["rewritten_queries"] == _REWRITE_OK["queries"]
    assert _done_extras(emitted) == [{"strategy": "web"}]


# ---- deep planner：同构面 ----


@pytest.mark.parametrize("directive", [_SUMMARY_FORM, _FULL_ECHO_FORM, _TRUNCATED_FORM])
async def test_planner_overflow_directive_dropped(
    monkeypatch: pytest.MonkeyPatch, directive: dict[str, Any]
) -> None:
    chain = _FakeChain([{**_PLANNER_OK, "memory_directive": directive}])
    _install_planner(monkeypatch, chain)

    config = {
        "configurable": {
            "thread_id": "th-1",
            "turn_id": "t-1",
            "model_mapping": {"chat": {"options": {"qwen": "chat-standard"}, "default": "qwen"}},
        }
    }
    update = await planner({**_STATE, "query": _LONG_QUERY}, config)

    assert "memory_directive" not in update
    assert update["subtopics"] == _PLANNER_OK["subtopics"]
    assert "errors" not in update
    assert _LONG_QUERY in chain.prompts[0]
    assert DIRECTIVE_OVERFLOW_NOTE in chain.prompts[0]


async def test_planner_non_overflow_directive_still_saved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = _FakeChain([{**_PLANNER_OK, "memory_directive": "记住：偏好官方文档源"}])
    _install_planner(monkeypatch, chain)

    config = {
        "configurable": {
            "thread_id": "th-1",
            "turn_id": "t-1",
            "model_mapping": {"chat": {"options": {"qwen": "chat-standard"}, "default": "qwen"}},
        }
    }
    update = await planner({**_STATE, "query": "记住：偏好官方文档源，另外深入比较 pgvector 和 Milvus"}, config)

    assert DIRECTIVE_OVERFLOW_NOTE not in chain.prompts[0]
    assert update["memory_directive"] == {"action": "save", "text": "记住：偏好官方文档源", "category": "fact"}
